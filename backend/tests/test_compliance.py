import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import compliance as compliance_module
from app.actions import record_compliance_query
from app.auth import hash_password
from app.compliance import ask_compliance_question, retrieve_top_k
from app.db import engine
from app.embeddings import embed_text
from app.llm_provider import GenerationUnavailable
from app.main import app
from app.models import ActorType, AuditEntityType, AuditEvent, ComplianceQuery, FssaiChunk, Role, Store, User

EXPIRY_TEXT = "The expiry date or use-by date is the date after which food shall not be sold."
NET_QTY_TEXT = "The net quantity of the commodity must be declared on the package in standard units."
QUESTION = "When can a food product no longer be sold because of its date?"


@pytest.fixture
def compliance_chunks():
    with Session(engine) as session:
        chunks = [
            FssaiChunk(title="Test: Expiry date rule", source_ref="Test Source A", chunk_text=EXPIRY_TEXT, embedding=embed_text(EXPIRY_TEXT)),
            FssaiChunk(title="Test: Net quantity rule", source_ref="Test Source B", chunk_text=NET_QTY_TEXT, embedding=embed_text(NET_QTY_TEXT)),
        ]
        session.add_all(chunks)
        session.commit()
        chunk_ids = [c.id for c in chunks]

    yield chunk_ids

    with Session(engine) as session:
        for chunk_id in chunk_ids:
            chunk = session.get(FssaiChunk, chunk_id)
            if chunk:
                session.delete(chunk)
        session.commit()


@pytest.fixture
def empty_corpus():
    # The real corpus (app/seed_fssai_corpus.py) is persistent reference
    # data in the dev DB, not test data - the "no chunks at all" code path
    # can't be exercised by just checking an assumed-empty table. Save it,
    # clear it, run the test, then always restore it (even on failure) so a
    # test run never permanently wipes out the real seeded corpus.
    with Session(engine) as session:
        existing = session.exec(select(FssaiChunk)).all()
        saved = [(c.title, c.source_ref, c.chunk_text, c.embedding) for c in existing]
        for chunk in existing:
            session.delete(chunk)
        session.commit()

    try:
        yield
    finally:
        with Session(engine) as session:
            for title, source_ref, chunk_text, embedding in saved:
                session.add(FssaiChunk(title=title, source_ref=source_ref, chunk_text=chunk_text, embedding=embedding))
            session.commit()


@pytest.fixture
def compliance_store():
    with Session(engine) as session:
        store = Store(name="Compliance Test Store", code="TEST-COMPLIANCE-01")
        session.add(store)
        session.commit()
        store_id = store.id

        user = User(
            username="compliance_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

    yield {"store_id": store_id, "user_id": user_id}

    with Session(engine) as session:
        for q in session.exec(select(ComplianceQuery).where(ComplianceQuery.store_id == store_id)).all():
            session.delete(q)
        for e in session.exec(select(AuditEvent).where(AuditEvent.store_id == store_id)).all():
            session.delete(e)
        user_row = session.get(User, user_id)
        if user_row:
            session.delete(user_row)
        session.commit()
        session.delete(session.get(Store, store_id))
        session.commit()


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


# --- retrieve_top_k: real local embeddings, no mocking (zero API cost) ---


def test_retrieve_top_k_ranks_most_relevant_chunk_first(compliance_chunks):
    with Session(engine) as session:
        results = retrieve_top_k(session, QUESTION, k=2)

    assert len(results) == 2
    assert results[0].title == "Test: Expiry date rule"
    assert results[0].similarity > results[1].similarity


def test_retrieve_top_k_respects_k(compliance_chunks):
    with Session(engine) as session:
        results = retrieve_top_k(session, QUESTION, k=1)

    assert len(results) == 1


def test_retrieve_top_k_empty_corpus_returns_empty_list(empty_corpus):
    with Session(engine) as session:
        results = retrieve_top_k(session, QUESTION, k=3)

    assert results == []


# --- ask_compliance_question: generation mocked, exactly like Phase 24 narration ---


def test_ask_refuses_when_similarity_floor_not_met(compliance_chunks, monkeypatch):
    # Force the refusal branch deterministically, regardless of the real
    # (small, imperfect) similarity score - never fabricate an answer when
    # the corpus doesn't clearly support the question.
    monkeypatch.setattr(compliance_module.settings, "RAG_MIN_SIMILARITY", 1.01)

    with Session(engine) as session:
        answer = ask_compliance_question(session, QUESTION)

    assert answer.was_refused is True
    assert answer.cited_chunks == []
    assert answer.is_llm_generated is False


def test_ask_refuses_when_corpus_is_empty(empty_corpus):
    with Session(engine) as session:
        answer = ask_compliance_question(session, QUESTION)

    assert answer.was_refused is True
    assert answer.cited_chunks == []


def test_ask_returns_grounded_answer_when_generation_succeeds(compliance_chunks, monkeypatch):
    monkeypatch.setattr(compliance_module, "generate_text", lambda prompt, max_tokens=512: "Grounded answer citing [1].")

    with Session(engine) as session:
        answer = ask_compliance_question(session, QUESTION)

    assert answer.was_refused is False
    assert answer.is_llm_generated is True
    assert answer.answer == "Grounded answer citing [1]."
    assert len(answer.cited_chunks) > 0


def test_ask_degrades_gracefully_when_generation_unavailable(compliance_chunks, monkeypatch):
    def _raise(prompt, max_tokens=512):
        raise GenerationUnavailable("boom")

    monkeypatch.setattr(compliance_module, "generate_text", _raise)

    with Session(engine) as session:
        answer = ask_compliance_question(session, QUESTION)

    assert answer.was_refused is False  # the corpus DID match - this is a generation failure, not a refusal
    assert answer.is_llm_generated is False
    assert len(answer.cited_chunks) > 0  # still surfaces the matched sources for manual review


# --- action layer: record_compliance_query ---


def test_record_compliance_query_writes_query_row_and_audit_event(compliance_store, compliance_chunks, monkeypatch):
    monkeypatch.setattr(compliance_module, "generate_text", lambda prompt, max_tokens=512: "Grounded answer citing [1].")
    ids = compliance_store

    with Session(engine) as session:
        user = session.get(User, ids["user_id"])
        answer = record_compliance_query(session, user, QUESTION)

        assert answer.is_llm_generated is True

        queries = session.exec(select(ComplianceQuery).where(ComplianceQuery.store_id == ids["store_id"])).all()
        assert len(queries) == 1
        assert queries[0].asked_by == "compliance_test_super"
        assert queries[0].was_refused is False
        assert queries[0].question == QUESTION

        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_type == AuditEntityType.COMPLIANCE_QUERY, AuditEvent.store_id == ids["store_id"])
        ).all()
        assert len(events) == 1
        assert events[0].actor_type == ActorType.HUMAN
        assert events[0].actor_name == "compliance_test_super"
        assert events[0].action == "COMPLIANCE_QUERY_ASKED"
        assert events[0].evidence["is_llm_generated"] is True


def test_record_compliance_query_logs_refusal_too(compliance_store, empty_corpus, monkeypatch):
    # An empty corpus must still log the query (marked was_refused), not
    # silently skip the audit trail.
    ids = compliance_store

    with Session(engine) as session:
        user = session.get(User, ids["user_id"])
        answer = record_compliance_query(session, user, QUESTION)

        assert answer.was_refused is True

        queries = session.exec(select(ComplianceQuery).where(ComplianceQuery.store_id == ids["store_id"])).all()
        assert len(queries) == 1
        assert queries[0].was_refused is True


# --- router level ---


def test_ask_endpoint_requires_supervisor_and_returns_citations(compliance_store, compliance_chunks, monkeypatch):
    monkeypatch.setattr(compliance_module, "generate_text", lambda prompt, max_tokens=512: "Grounded answer citing [1].")
    ids = compliance_store

    with TestClient(app) as client:
        worker_token = _login(client, "worker1")
        worker_res = client.post(
            "/api/compliance/ask", headers={"Authorization": f"Bearer {worker_token}"}, json={"question": QUESTION}
        )
        assert worker_res.status_code == 403

        super_token = _login(client, "compliance_test_super")
        super_res = client.post(
            "/api/compliance/ask", headers={"Authorization": f"Bearer {super_token}"}, json={"question": QUESTION}
        )

    assert super_res.status_code == 200
    body = super_res.json()
    assert body["was_refused"] is False
    assert body["is_llm_generated"] is True
    assert len(body["citations"]) > 0
    assert body["citations"][0]["source_ref"] == "Test Source A"
