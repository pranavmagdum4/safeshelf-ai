from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.audit_log import build_audit_log
from app.auth import hash_password
from app.db import engine
from app.main import app
from app.models import ActorType, AuditEntityType, AuditEvent, Role, Store, User


@pytest.fixture
def audit_log_store():
    with Session(engine) as session:
        store = Store(name="Audit Log Test Store", code="TEST-AUDITLOG-01")
        session.add(store)
        session.commit()
        store_id = store.id

        user = User(
            username="auditlog_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

    yield {"store_id": store_id, "user_id": user_id}

    with Session(engine) as session:
        for event in session.exec(select(AuditEvent).where(AuditEvent.store_id == store_id)).all():
            session.delete(event)
        user_row = session.get(User, user_id)
        if user_row:
            session.delete(user_row)
        session.commit()
        session.delete(session.get(Store, store_id))
        session.commit()


def _event(store_id, entity_type, entity_id, action, actor_type, actor_name, when, evidence=None, rationale=None):
    return AuditEvent(
        store_id=store_id, entity_type=entity_type, entity_id=entity_id, action=action,
        actor_type=actor_type, actor_name=actor_name, created_at=when,
        evidence=evidence or {}, rationale=rationale,
    )


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def test_build_audit_log_returns_all_entity_types_including_compliance_query(audit_log_store):
    ids = audit_log_store
    t0, t1, t2, t3, t4 = (
        datetime(2031, 6, 1, 8, 0), datetime(2031, 6, 1, 9, 0), datetime(2031, 6, 1, 10, 0),
        datetime(2031, 6, 1, 11, 0), datetime(2031, 6, 1, 12, 0),
    )
    with Session(engine) as session:
        session.add_all(
            [
                _event(ids["store_id"], AuditEntityType.SCAN, 1, "SCAN_APPROVED", ActorType.HUMAN, "super1", t0),
                _event(ids["store_id"], AuditEntityType.PO, 2, "PO_CONFIRMED", ActorType.HUMAN, "super1", t1),
                _event(ids["store_id"], AuditEntityType.DISPOSITION, 3, "DISPOSITION_ACCEPTED", ActorType.HUMAN, "super1", t2),
                _event(ids["store_id"], AuditEntityType.SUPPLIER, 4, "SUPPLIER_ROOT_CAUSE_COMPUTED", ActorType.SYSTEM, "System", t3),
                _event(ids["store_id"], AuditEntityType.COMPLIANCE_QUERY, 5, "COMPLIANCE_QUERY_ASKED", ActorType.HUMAN, "super1", t4),
            ]
        )
        session.commit()

    with Session(engine) as session:
        rows, total = build_audit_log(session, ids["store_id"], limit=20, offset=0)

    assert total == 5
    assert [r["entity_type"] for r in rows] == ["COMPLIANCE_QUERY", "SUPPLIER", "DISPOSITION", "PO", "SCAN"]


def test_build_audit_log_filters_by_entity_type(audit_log_store):
    ids = audit_log_store
    with Session(engine) as session:
        session.add_all(
            [
                _event(ids["store_id"], AuditEntityType.SCAN, 1, "SCAN_APPROVED", ActorType.HUMAN, "super1", datetime(2031, 6, 1, 8, 0)),
                _event(ids["store_id"], AuditEntityType.PO, 2, "PO_CONFIRMED", ActorType.HUMAN, "super1", datetime(2031, 6, 1, 9, 0)),
            ]
        )
        session.commit()

    with Session(engine) as session:
        rows, total = build_audit_log(session, ids["store_id"], limit=20, offset=0, entity_type=AuditEntityType.PO)

    assert total == 1
    assert rows[0]["entity_type"] == "PO"


def test_build_audit_log_filters_by_date_range(audit_log_store):
    ids = audit_log_store
    with Session(engine) as session:
        session.add_all(
            [
                _event(ids["store_id"], AuditEntityType.SCAN, 1, "SCAN_APPROVED", ActorType.HUMAN, "super1", datetime(2031, 1, 1, 8, 0)),
                _event(ids["store_id"], AuditEntityType.SCAN, 2, "SCAN_APPROVED", ActorType.HUMAN, "super1", datetime(2031, 6, 15, 8, 0)),
                _event(ids["store_id"], AuditEntityType.SCAN, 3, "SCAN_APPROVED", ActorType.HUMAN, "super1", datetime(2031, 12, 31, 8, 0)),
            ]
        )
        session.commit()

    with Session(engine) as session:
        rows, total = build_audit_log(
            session, ids["store_id"], limit=20, offset=0, date_from=date(2031, 3, 1), date_to=date(2031, 9, 1)
        )

    assert total == 1
    assert rows[0]["entity_id"] == 2


def test_build_audit_log_pagination_and_total_count(audit_log_store):
    ids = audit_log_store
    with Session(engine) as session:
        session.add_all(
            [
                _event(ids["store_id"], AuditEntityType.SCAN, 100 + i, "SCAN_APPROVED", ActorType.HUMAN, "super1", datetime(2031, 6, 1, 8, i))
                for i in range(5)
            ]
        )
        session.commit()

    with Session(engine) as session:
        page1, total1 = build_audit_log(session, ids["store_id"], limit=2, offset=0)
        page2, total2 = build_audit_log(session, ids["store_id"], limit=2, offset=2)

    assert total1 == 5
    assert total2 == 5
    assert len(page1) == 2
    assert len(page2) == 2
    assert {r["entity_id"] for r in page1}.isdisjoint({r["entity_id"] for r in page2})


def test_build_audit_log_is_deterministic_when_timestamps_tie(audit_log_store):
    ids = audit_log_store
    same_when = datetime(2031, 6, 1, 8, 0)
    with Session(engine) as session:
        events = [
            _event(ids["store_id"], AuditEntityType.SCAN, 200 + i, "SCAN_APPROVED", ActorType.HUMAN, "super1", same_when)
            for i in range(4)
        ]
        session.add_all(events)
        session.commit()
        for e in events:
            session.refresh(e)
        expected_ids = sorted((e.entity_id for e in events), reverse=True)

    with Session(engine) as session:
        rows, _total = build_audit_log(session, ids["store_id"], limit=20, offset=0)

    assert [r["entity_id"] for r in rows] == expected_ids


def test_audit_log_endpoint_requires_supervisor(audit_log_store):
    with TestClient(app) as client:
        worker_token = _login(client, "worker1")
        worker_res = client.get("/api/audit-log", headers={"Authorization": f"Bearer {worker_token}"})
        assert worker_res.status_code == 403

        super_token = _login(client, "auditlog_test_super")
        super_res = client.get("/api/audit-log", headers={"Authorization": f"Bearer {super_token}"})
        assert super_res.status_code == 200
        assert super_res.json() == {"items": [], "total": 0}
