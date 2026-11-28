import io

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import po_ingest
from app.config import settings
from app.db import engine
from app.main import app
from app.models import EmailIngest, POLine, POStatus, PurchaseOrder, Store


def test_poller_disabled_by_default():
    # Non-negotiable per SPEC.md Phase 11: the app/tests must never hang or
    # attempt a real IMAP connection with no email env vars set.
    assert settings.EMAIL_POLL_ENABLED is False


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def cleanup():
    created = {"ingest_ids": [], "po_ids": []}
    yield created
    with Session(engine) as session:
        # EmailIngest.po_id FKs to PurchaseOrder, so it must go first.
        for ingest_id in created["ingest_ids"]:
            obj = session.get(EmailIngest, ingest_id)
            if obj:
                session.delete(obj)
        session.flush()
        for po_id in created["po_ids"]:
            for line in session.exec(select(POLine).where(POLine.po_id == po_id)).all():
                session.delete(line)
            po = session.get(PurchaseOrder, po_id)
            if po:
                session.delete(po)
        session.commit()


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def _auth_headers(client: TestClient, username: str = "super1") -> dict:
    return {"Authorization": f"Bearer {_login(client, username)}"}


def test_simulate_no_attachment(client, cleanup):
    res = client.post(
        "/api/email/simulate",
        headers=_auth_headers(client),
        data={"from_addr": "supplier@example.com", "subject": "Hello, just checking in"},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["ingest_ids"].append(body["id"])

    assert body["status"] == "NO_ATTACHMENT"
    assert body["po_id"] is None


def test_simulate_csv_attachment_creates_draft_po(client, cleanup):
    csv_bytes = b"product,qty\nTaaza Toned Milk 500ml,150\n"
    res = client.post(
        "/api/email/simulate",
        headers=_auth_headers(client),
        data={"from_addr": "supplier@example.com", "subject": "PO attached, no store code here"},
        files={"file": ("po.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["ingest_ids"].append(body["id"])
    if body["po_id"]:
        cleanup["po_ids"].append(body["po_id"])

    assert body["status"] == "PARSED"
    assert body["po_id"] is not None

    with Session(engine) as session:
        po = session.get(PurchaseOrder, body["po_id"])
        assert po.status == POStatus.DRAFT
        assert po.source.value == "EMAIL"
        # No store code in subject -> should route to DEFAULT_STORE_CODE.
        store = session.get(Store, po.store_id)
        assert store.code == settings.DEFAULT_STORE_CODE


def test_simulate_unparseable_attachment_yields_parse_failed(client, cleanup):
    # Invalid UTF-8 bytes trigger the CSV decode-failure path locally - no
    # VLM/API call needed to exercise this.
    garbage_bytes = b"\xff\xfe\x00\x01not valid utf-8"
    res = client.post(
        "/api/email/simulate",
        headers=_auth_headers(client),
        data={"from_addr": "supplier@example.com", "subject": "Garbage attachment"},
        files={"file": ("garbage.csv", io.BytesIO(garbage_bytes), "text/csv")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["ingest_ids"].append(body["id"])
    if body["po_id"]:
        cleanup["po_ids"].append(body["po_id"])

    assert body["status"] == "PARSE_FAILED"


def test_simulate_routes_to_store_by_subject_code(client, cleanup):
    csv_bytes = b"product,qty\nWhole Wheat Bread 400g,80\n"
    res = client.post(
        "/api/email/simulate",
        headers=_auth_headers(client),
        data={"from_addr": "supplier@example.com", "subject": "PO for BLR-KOR-02 store, please process"},
        files={"file": ("po.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["ingest_ids"].append(body["id"])
    if body["po_id"]:
        cleanup["po_ids"].append(body["po_id"])

    with Session(engine) as session:
        po = session.get(PurchaseOrder, body["po_id"])
        store = session.get(Store, po.store_id)
        assert store.code == "BLR-KOR-02"


def test_simulate_pdf_attachment_creates_draft_po(client, cleanup, monkeypatch):
    # Mocks the Claude-calling function (not our own mapping/persistence
    # logic) so this test is fast, free, and deterministic - the live PDF
    # path was already verified manually against the real API in Phase 10.
    def fake_parse_via_claude(file_bytes: bytes) -> po_ingest.ParsedPO:
        return po_ingest.ParsedPO(
            document_type=po_ingest.DocumentType.PO,
            po_number="PO-EMAIL-PDF-1",
            supplier_name="Britannia Industries",
            lines=[po_ingest.ParsedLine(product_text="Whole Wheat Bread 400g", qty=200, confidence=0.9)],
            overall_confidence=0.9,
            raw_response="{}",
        )

    monkeypatch.setattr(po_ingest, "_parse_via_claude", fake_parse_via_claude)

    res = client.post(
        "/api/email/simulate",
        headers=_auth_headers(client),
        data={"from_addr": "supplier@example.com", "subject": "PO PDF attached"},
        files={"file": ("po.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["ingest_ids"].append(body["id"])
    if body["po_id"]:
        cleanup["po_ids"].append(body["po_id"])

    assert body["status"] == "PARSED"
    assert body["po_number"] == "PO-EMAIL-PDF-1"

    with Session(engine) as session:
        po = session.get(PurchaseOrder, body["po_id"])
        assert po.status == POStatus.DRAFT
        assert po.source.value == "EMAIL"


def test_create_draft_po_raises_on_duplicate_po_number(cleanup):
    # Direct unit test of the conflict path (used by both upload and email
    # ingestion) - doesn't need the HTTP layer or an attachment at all.
    with Session(engine) as session:
        with pytest.raises(po_ingest.POConflictError):
            po_ingest.create_draft_po(
                session,
                po_ingest.ParsedPO(po_number="PO-1001"),  # PO-1001 is seeded, always exists
                store_id=1,
                source=po_ingest.POSource.EMAIL,
            )


def test_poll_now_requires_supervisor(client):
    res = client.post("/api/email/poll-now", headers=_auth_headers(client, "worker1"))
    assert res.status_code == 403


def test_poll_now_returns_cleanly_on_empty_inbox(client, monkeypatch):
    """Patches poll_once (the IMAP-touching function) rather than the pipeline
    under it, so no real mailbox is contacted. An empty inbox must be a
    perfectly ordinary 200 with zeros - not an error, and not a 404.
    """
    from app.routers import email as email_router

    monkeypatch.setattr(email_router, "poll_once", lambda: [])

    res = client.post("/api/email/poll-now", headers=_auth_headers(client))
    assert res.status_code == 200
    body = res.json()
    assert body["messages_found"] == 0
    assert body["ingests"] == []
    assert body["pos_created"] == 0
    assert body["routed_elsewhere"] == 0
    assert body["error"] is None


def test_poll_now_works_while_background_poller_disabled(client, monkeypatch):
    """EMAIL_POLL_ENABLED governs the background scheduler, not manual
    invocation - the manual trigger must still work with the flag off, which
    is exactly the demo configuration.
    """
    from app.routers import email as email_router

    assert settings.EMAIL_POLL_ENABLED is False
    monkeypatch.setattr(email_router, "poll_once", lambda: [])

    res = client.post("/api/email/poll-now", headers=_auth_headers(client))
    assert res.status_code == 200


def test_poll_now_reports_unreachable_mailbox_instead_of_crashing(client, monkeypatch):
    """Degrade, never crash: a dead mailbox is a 200 carrying the reason, so
    the Check-inbox button can show it.
    """
    from app.routers import email as email_router

    def boom():
        raise OSError("imap unreachable")

    monkeypatch.setattr(email_router, "poll_once", boom)

    res = client.post("/api/email/poll-now", headers=_auth_headers(client))
    assert res.status_code == 200
    body = res.json()
    assert body["messages_found"] == 0
    assert "imap unreachable" in body["error"]


def test_worker_cannot_simulate_email(client, cleanup):
    res = client.post(
        "/api/email/simulate",
        headers=_auth_headers(client, "worker1"),
        data={"from_addr": "supplier@example.com", "subject": "Should be forbidden"},
    )
    assert res.status_code == 403
