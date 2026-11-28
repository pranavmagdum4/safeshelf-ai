from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.actions import decide_disposition, get_or_create_disposition
from app.auth import hash_password
from app.db import engine
from app.main import app
from app.models import (
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Category,
    Disposition,
    DispositionAction,
    DispositionStatus,
    POLine,
    POStatus,
    Product,
    PurchaseOrder,
    Role,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
    User,
)
from app.schemas import DispositionDecision

TODAY = date(2031, 4, 1)


@pytest.fixture
def disposition_store():
    with Session(engine) as session:
        store = Store(name="Disposition Test Store", code="TEST-DISP-01")
        supplier = Supplier(name="Disposition Test Supplier", code="DISP-SUP-1")
        product = Product(
            sku_code="DISP-SKU-1", name="Disposition Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=30,
        )
        session.add_all([store, supplier, product])
        session.commit()
        store_id, supplier_id, product_id = store.id, supplier.id, product.id

        po = PurchaseOrder(supplier_id=supplier_id, store_id=store_id, po_number="PO-DISP-1", status=POStatus.OPEN)
        session.add(po)
        session.commit()
        po_id = po.id

        # unit_cost known here (100.0) - used by the "floor present" tests.
        # A second PO with a line that has NO unit_cost backs the
        # "floor absent" tests.
        po_line = POLine(po_id=po_id, product_id=product_id, expected_qty=100, unit_cost=100.0)
        session.add(po_line)
        session.commit()

        po_no_cost = PurchaseOrder(supplier_id=supplier_id, store_id=store_id, po_number="PO-DISP-2", status=POStatus.OPEN)
        session.add(po_no_cost)
        session.commit()
        po_no_cost_id = po_no_cost.id
        po_line_no_cost = POLine(po_id=po_no_cost_id, product_id=product_id, expected_qty=100, unit_cost=None)
        session.add(po_line_no_cost)
        session.commit()

        user = User(
            username="disp_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

        yield {
            "store_id": store_id, "supplier_id": supplier_id, "product_id": product_id,
            "po_id": po_id, "po_no_cost_id": po_no_cost_id, "user_id": user_id,
        }

    with Session(engine) as session:
        for d in session.exec(select(Disposition).where(Disposition.store_id == store_id)).all():
            session.delete(d)
        for event in session.exec(select(AuditEvent).where(AuditEvent.store_id == store_id)).all():
            session.delete(event)
        for batch in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(batch)
        for scan in session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all():
            session.delete(scan)
        for po_row in session.exec(select(PurchaseOrder).where(PurchaseOrder.store_id == store_id)).all():
            for line in session.exec(select(POLine).where(POLine.po_id == po_row.id)).all():
                session.delete(line)
            session.delete(po_row)
        user_row = session.get(User, user_id)
        if user_row:
            session.delete(user_row)
        session.commit()
        session.delete(session.get(Product, product_id))
        session.delete(session.get(Supplier, supplier_id))
        session.delete(session.get(Store, store_id))
        session.commit()


def _batch_via_scan(session, store_id, supplier_id, product_id, po_id, remaining_life_days, unit_count, batch_code):
    scan = ScanEvent(
        store_id=store_id, po_id=po_id, matched_product_id=product_id,
        image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
        vlm_confidence=0.9, flags=[], status=ScanStatus.APPROVED,
    )
    session.add(scan)
    session.commit()

    batch = Batch(
        store_id=store_id, product_id=product_id, supplier_id=supplier_id,
        batch_code=batch_code, printed_expiry=date(2031, 5, 1), received_date=TODAY,
        unit_count=unit_count, remaining_life_days=remaining_life_days,
        status=BatchStatus.ACTIVE, source_scan_id=scan.id,
    )
    session.add(batch)
    session.commit()
    session.refresh(batch)
    return batch


# --- get_or_create_disposition ---


def test_creates_recommendation_with_cost_aware_floor_and_writes_audit_event(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        # pct = 3/30 = 10% -> PULL_NOW; unit_count 5 < transfer threshold -> MARKDOWN.
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 5, "B-FLOOR")

        disposition = get_or_create_disposition(session, batch, ids["store_id"])

        assert disposition is not None
        assert disposition.recommended_action == DispositionAction.RECOMMEND_MARKDOWN
        assert disposition.markdown_floor is not None
        assert disposition.markdown_floor > 100.0  # unit_cost was 100.0
        assert disposition.status == DispositionStatus.RECOMMENDED

        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_id == disposition.id, AuditEvent.entity_type == AuditEntityType.DISPOSITION)
        ).all()
        assert len(events) == 1
        assert events[0].action == "DISPOSITION_RECOMMENDED"
        assert events[0].evidence["batch_id"] == batch.id


def test_no_matched_po_line_yields_no_markdown_floor(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(
            session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_no_cost_id"], 3, 5, "B-NOFLOOR"
        )

        disposition = get_or_create_disposition(session, batch, ids["store_id"])

        assert disposition is not None
        assert disposition.recommended_action == DispositionAction.RECOMMEND_MARKDOWN
        assert disposition.markdown_floor is None
        assert "unknown" in disposition.rationale.lower()


def test_ok_bucket_batch_returns_none_and_creates_no_disposition_row(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 25, 5, "B-OK")

        disposition = get_or_create_disposition(session, batch, ids["store_id"])

        assert disposition is None
        rows = session.exec(select(Disposition).where(Disposition.batch_id == batch.id)).all()
        assert rows == []


def test_repeat_calls_are_idempotent_no_duplicate_row_or_audit_event(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 5, "B-IDEMPOTENT")

        first = get_or_create_disposition(session, batch, ids["store_id"])
        second = get_or_create_disposition(session, batch, ids["store_id"])

        assert first.id == second.id

        rows = session.exec(select(Disposition).where(Disposition.batch_id == batch.id)).all()
        assert len(rows) == 1

        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_id == first.id, AuditEvent.entity_type == AuditEntityType.DISPOSITION)
        ).all()
        assert len(events) == 1


def test_high_volume_pull_now_recommends_transfer(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 25, "B-TRANSFER")

        disposition = get_or_create_disposition(session, batch, ids["store_id"])

        assert disposition.recommended_action == DispositionAction.RECOMMEND_TRANSFER
        assert disposition.markdown_floor is None


def test_expired_batch_recommends_write_off(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 0, 5, "B-EXPIRED")

        disposition = get_or_create_disposition(session, batch, ids["store_id"])

        assert disposition.recommended_action == DispositionAction.RECOMMEND_WRITE_OFF


# --- decide_disposition ---


def test_decide_accept_sets_fields_and_writes_audit_event(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 5, "B-ACCEPT")
        disposition = get_or_create_disposition(session, batch, ids["store_id"])
        user = session.get(User, ids["user_id"])

        decided = decide_disposition(session, disposition, user, DispositionDecision.ACCEPT, "agreed, markdown it")

        assert decided.status == DispositionStatus.ACCEPTED
        assert decided.decided_by == "disp_test_super"
        assert decided.decided_at is not None

        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_id == disposition.id, AuditEvent.entity_type == AuditEntityType.DISPOSITION)
        ).all()
        assert len(events) == 2  # DISPOSITION_RECOMMENDED + DISPOSITION_ACCEPTED
        assert events[-1].action == "DISPOSITION_ACCEPTED"
        assert events[-1].rationale == "agreed, markdown it"


def test_decide_reject_writes_audit_event(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 5, "B-REJECT")
        disposition = get_or_create_disposition(session, batch, ids["store_id"])
        user = session.get(User, ids["user_id"])

        decided = decide_disposition(session, disposition, user, DispositionDecision.REJECT, None)

        assert decided.status == DispositionStatus.REJECTED
        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_id == disposition.id, AuditEvent.entity_type == AuditEntityType.DISPOSITION)
        ).all()
        assert events[-1].action == "DISPOSITION_REJECTED"


def test_decide_twice_raises_and_does_not_write_a_second_decision_event(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 5, "B-TWICE")
        disposition = get_or_create_disposition(session, batch, ids["store_id"])
        user = session.get(User, ids["user_id"])

        decide_disposition(session, disposition, user, DispositionDecision.ACCEPT, None)

        with pytest.raises(Exception):
            decide_disposition(session, disposition, user, DispositionDecision.REJECT, None)

        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_id == disposition.id, AuditEvent.entity_type == AuditEntityType.DISPOSITION)
        ).all()
        assert len(events) == 2  # recommended + accepted only, no reject event


# --- router-level: GET /api/dispositions, POST /decide ---


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def test_list_dispositions_endpoint_surfaces_at_risk_batch_only(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 5, "B-ROUTER-ATRISK")
        _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 25, 5, "B-ROUTER-OK")

    with TestClient(app) as client:
        token = _login(client, "disp_test_super")
        res = client.get("/api/dispositions", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 200
    body = res.json()
    assert len(body) == 1
    assert body[0]["recommended_action"] == "RECOMMEND_MARKDOWN"


def test_decide_endpoint_requires_supervisor(disposition_store):
    ids = disposition_store
    with Session(engine) as session:
        batch = _batch_via_scan(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], 3, 5, "B-ROUTER-DECIDE")
        disposition = get_or_create_disposition(session, batch, ids["store_id"])
        disposition_id = disposition.id

    with TestClient(app) as client:
        worker_token = _login(client, "worker1")
        worker_res = client.post(
            f"/api/dispositions/{disposition_id}/decide",
            headers={"Authorization": f"Bearer {worker_token}"},
            json={"decision": "accept"},
        )
        assert worker_res.status_code == 403

        super_token = _login(client, "disp_test_super")
        super_res = client.post(
            f"/api/dispositions/{disposition_id}/decide",
            headers={"Authorization": f"Bearer {super_token}"},
            json={"decision": "accept", "notes": "ok via API"},
        )
        assert super_res.status_code == 200
        assert super_res.json()["status"] == "ACCEPTED"
