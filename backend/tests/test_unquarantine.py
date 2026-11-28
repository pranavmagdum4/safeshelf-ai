from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.auth import hash_password
from app.db import engine
from app.dispatch import DispatchDecision, evaluate_dispatch
from app.main import app
from app.models import (
    ActorType,
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Category,
    Product,
    Role,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
    User,
)

# evaluate_dispatch does its day arithmetic against evaluated_at.date(), and
# the app stores naive UTC throughout. Anchoring the fixture's dates to the
# SAME clock (rather than local date.today()) keeps the two consistent -
# otherwise, between 00:00 and 05:30 IST, local "today" is a day ahead of UTC
# "today" and every day-count assertion here is off by one.
NOW = datetime.utcnow()
TODAY = NOW.date()


@pytest.fixture
def unq_store():
    """Disposable store, with one ACTIVE batch that starts out quarantined
    and is comfortably dispatch-eligible on the dates alone (60 of 100 days),
    so the only thing keeping it blocked is the quarantine hold itself.
    """
    with Session(engine) as session:
        store = Store(name="Unq Test Store", code="TEST-UNQ-01")
        supplier = Supplier(name="Unq Test Supplier", code="UNQ-SUP-1")
        product = Product(
            sku_code="UNQ-SKU-1", name="Unq Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=100,
        )
        session.add_all([store, supplier, product])
        session.commit()
        session.refresh(store)
        session.refresh(supplier)
        session.refresh(product)
        store_id, supplier_id, product_id = store.id, supplier.id, product.id

        scan = ScanEvent(
            store_id=store_id, matched_product_id=product_id,
            image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
            vlm_confidence=0.9, flags=[], status=ScanStatus.APPROVED,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)

        batch = Batch(
            store_id=store_id, product_id=product_id, supplier_id=supplier_id,
            batch_code="UNQ-BATCH-1", printed_expiry=TODAY + timedelta(days=60),
            received_date=TODAY, unit_count=10, remaining_life_days=60,
            status=BatchStatus.ACTIVE, quarantined=True, source_scan_id=scan.id,
        )
        session.add(batch)
        session.commit()
        session.refresh(batch)

        session.add_all([
            User(username="unq_super", password_hash=hash_password("demo1234"),
                 role=Role.SUPERVISOR, store_id=store_id),
            User(username="unq_worker", password_hash=hash_password("demo1234"),
                 role=Role.WORKER, store_id=store_id),
        ])
        session.commit()

        ids = {
            "store_id": store_id, "product_id": product_id,
            "supplier_id": supplier_id, "batch_id": batch.id, "scan_id": scan.id,
        }
        yield ids

    with Session(engine) as session:
        for row in session.exec(select(AuditEvent).where(AuditEvent.store_id == store_id)).all():
            session.delete(row)
        for row in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(row)
        session.commit()
        for row in session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all():
            session.delete(row)
        for row in session.exec(select(User).where(User.store_id == store_id)).all():
            session.delete(row)
        session.commit()
        session.delete(session.get(Product, ids["product_id"]))
        session.delete(session.get(Supplier, ids["supplier_id"]))
        session.delete(session.get(Store, store_id))
        session.commit()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _headers(client, username="unq_super"):
    res = client.post("/api/auth/login", json={"username": username, "password": "demo1234"})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _unq_events(session, batch_id):
    return session.exec(
        select(AuditEvent).where(
            AuditEvent.entity_type == AuditEntityType.BATCH,
            AuditEvent.entity_id == batch_id,
            AuditEvent.action == "BATCH_UNQUARANTINED",
        )
    ).all()


def test_unquarantine_is_supervisor_gated(client, unq_store):
    ids = unq_store
    res = client.post(
        f"/api/batches/{ids['batch_id']}/unquarantine",
        headers=_headers(client, "unq_worker"),
        json={"reason": "worker should not be able to do this"},
    )
    assert res.status_code == 403

    with Session(engine) as session:
        # Nothing changed, and nothing was logged.
        assert session.get(Batch, ids["batch_id"]).quarantined is True
        assert _unq_events(session, ids["batch_id"]) == []


def test_unquarantine_requires_authentication(client, unq_store):
    ids = unq_store
    res = client.post(f"/api/batches/{ids['batch_id']}/unquarantine", json={"reason": "no token"})
    assert res.status_code == 401


@pytest.mark.parametrize(
    "payload, label",
    [
        ({}, "missing reason"),
        ({"reason": None}, "null reason"),
        ({"reason": ""}, "empty reason"),
        ({"reason": "   "}, "whitespace-only reason"),
        ({"reason": "\t\n  "}, "tabs and newlines only"),
    ],
)
def test_unquarantine_rejects_blank_or_missing_reason(client, unq_store, payload, label):
    """The written justification is the point of the feature - every one of
    these must be a clear 400, not a 422 and not a silent release.
    """
    ids = unq_store
    res = client.post(
        f"/api/batches/{ids['batch_id']}/unquarantine", headers=_headers(client), json=payload
    )
    assert res.status_code == 400, f"{label} should be rejected with 400"
    assert "reason is required" in res.json()["detail"]

    with Session(engine) as session:
        # Critically: the batch must still be held, and nothing logged.
        assert session.get(Batch, ids["batch_id"]).quarantined is True
        assert _unq_events(session, ids["batch_id"]) == []


def test_successful_release_clears_flag_and_writes_audit_event_with_reason(client, unq_store):
    ids = unq_store
    reason = "Supplier provided a clean CoA; batch re-inspected and found sound."

    res = client.post(
        f"/api/batches/{ids['batch_id']}/unquarantine", headers=_headers(client), json={"reason": reason}
    )
    assert res.status_code == 200
    body = res.json()
    assert body["quarantined"] is False
    assert body["was_quarantined"] is True
    assert body["batch_code"] == "UNQ-BATCH-1"

    with Session(engine) as session:
        assert session.get(Batch, ids["batch_id"]).quarantined is False

        events = _unq_events(session, ids["batch_id"])
        assert len(events) == 1
        event = events[0]
        assert event.actor_type == ActorType.HUMAN
        assert event.actor_name == "unq_super"
        assert event.rationale == reason
        assert event.evidence["reason"] == reason
        assert event.evidence["previous_quarantined"] is True
        assert event.evidence["batch_code"] == "UNQ-BATCH-1"


def test_reason_is_stored_trimmed(client, unq_store):
    ids = unq_store
    res = client.post(
        f"/api/batches/{ids['batch_id']}/unquarantine",
        headers=_headers(client),
        json={"reason": "   Re-inspected and cleared.   "},
    )
    assert res.status_code == 200
    with Session(engine) as session:
        assert _unq_events(session, ids["batch_id"])[0].evidence["reason"] == "Re-inspected and cleared."


def test_releasing_a_batch_that_was_not_quarantined_returns_cleanly(client, unq_store):
    """A supervisor acting on a stale screen must not get an error for asking
    for a state that already holds.
    """
    ids = unq_store
    headers = _headers(client)

    first = client.post(
        f"/api/batches/{ids['batch_id']}/unquarantine", headers=headers, json={"reason": "first release"}
    )
    assert first.status_code == 200
    assert first.json()["was_quarantined"] is True

    second = client.post(
        f"/api/batches/{ids['batch_id']}/unquarantine", headers=headers, json={"reason": "second release"}
    )
    assert second.status_code == 200
    assert second.json()["quarantined"] is False
    assert second.json()["was_quarantined"] is False

    with Session(engine) as session:
        events = sorted(_unq_events(session, ids["batch_id"]), key=lambda e: e.id)
        assert len(events) == 2
        # The no-op is distinguishable from the real release in the trail.
        assert events[0].evidence["previous_quarantined"] is True
        assert events[1].evidence["previous_quarantined"] is False


def test_released_batch_reappears_in_the_fefo_worklist(client, unq_store):
    ids = unq_store
    worker_headers = _headers(client, "unq_worker")

    before = client.get("/api/worklist", headers=worker_headers).json()
    ids_before = [b["batch_id"] for b in before["pull_now"] + before["watch"] + before["ok"]]
    assert ids["batch_id"] not in ids_before  # quarantined, so hidden

    assert (
        client.post(
            f"/api/batches/{ids['batch_id']}/unquarantine",
            headers=_headers(client),
            json={"reason": "cleared for picking"},
        ).status_code
        == 200
    )

    after = client.get("/api/worklist", headers=worker_headers).json()
    ids_after = [b["batch_id"] for b in after["pull_now"] + after["watch"] + after["ok"]]
    assert ids["batch_id"] in ids_after


def test_released_batch_is_re_evaluated_normally_by_evaluate_dispatch(client, unq_store):
    """Before release the block is the quarantine hold; after release the
    batch is judged on its dates like any other - here 60 of 100 days, which
    clears the 30% floor.
    """
    ids = unq_store
    with Session(engine) as session:
        batch = session.get(Batch, ids["batch_id"])
        product = session.get(Product, ids["product_id"])
        before = evaluate_dispatch(batch, product, NOW)
        assert before.decision == DispatchDecision.BLOCKED
        assert "quarantined" in before.reason

    assert (
        client.post(
            f"/api/batches/{ids['batch_id']}/unquarantine",
            headers=_headers(client),
            json={"reason": "re-inspected"},
        ).status_code
        == 200
    )

    with Session(engine) as session:
        batch = session.get(Batch, ids["batch_id"])
        product = session.get(Product, ids["product_id"])
        after = evaluate_dispatch(batch, product, NOW)
        assert after.decision == DispatchDecision.ELIGIBLE
        assert "quarantined" not in after.reason
        assert after.remaining_days == 60

    # And through the HTTP gate.
    res = client.post(
        "/api/dispatch/check",
        headers=_headers(client, "unq_worker"),
        json={"batch_ids": [ids["batch_id"]]},
    )
    assert res.status_code == 200
    assert res.json()["results"][0]["decision"] == "ELIGIBLE"


def test_unquarantine_is_store_scoped(client, unq_store):
    ids = unq_store
    res = client.post(
        "/api/batches/99999999/unquarantine", headers=_headers(client), json={"reason": "no such batch"}
    )
    assert res.status_code == 404
