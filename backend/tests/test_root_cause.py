from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.actions import get_or_compute_supplier_root_cause, record_complaint
from app.auth import hash_password
from app.db import engine
from app.main import app
from app.models import (
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Category,
    Complaint,
    ComplaintType,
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
from app.root_cause import RootCauseCategory, build_root_cause_for_complaint, build_root_cause_for_supplier_cluster, categorize

TODAY = date(2031, 4, 1)


# --- categorize() - pure, no DB ---


def test_categorize_supplier_quality_flags():
    assert categorize(["EXPIRED_ON_ARRIVAL"]) == RootCauseCategory.SUPPLIER_QUALITY
    assert categorize(["INSUFFICIENT_SHELF_LIFE"]) == RootCauseCategory.SUPPLIER_QUALITY
    assert categorize(["SUPPLIER_ANOMALY"]) == RootCauseCategory.SUPPLIER_QUALITY


def test_categorize_documentation_mismatch_flags():
    assert categorize(["SKU_MISMATCH"]) == RootCauseCategory.DOCUMENTATION_MISMATCH
    assert categorize(["NO_PO_MATCH"]) == RootCauseCategory.DOCUMENTATION_MISMATCH


def test_categorize_extraction_quality_flags():
    assert categorize(["LOW_CONFIDENCE"]) == RootCauseCategory.EXTRACTION_QUALITY
    assert categorize(["MANUAL_ENTRY"]) == RootCauseCategory.EXTRACTION_QUALITY


def test_categorize_in_store_handling_from_complaint_type_when_no_flags():
    assert categorize([], "SPOILED") == RootCauseCategory.IN_STORE_HANDLING
    assert categorize([], "PACKAGING") == RootCauseCategory.IN_STORE_HANDLING


def test_categorize_insufficient_data_when_nothing_to_go_on():
    assert categorize([], None) == RootCauseCategory.INSUFFICIENT_DATA
    assert categorize([], "OTHER") == RootCauseCategory.INSUFFICIENT_DATA


def test_categorize_priority_order_prefers_supplier_quality_over_others():
    # A scan can carry flags spanning categories - supplier-attributable
    # ones win, per the documented priority order.
    assert categorize(["LOW_CONFIDENCE", "EXPIRED_ON_ARRIVAL"]) == RootCauseCategory.SUPPLIER_QUALITY
    assert categorize(["LOW_CONFIDENCE", "SKU_MISMATCH"]) == RootCauseCategory.DOCUMENTATION_MISMATCH


# --- isolated test store, per the recurring Phase 19-23 pattern ---


@pytest.fixture
def rc_store():
    with Session(engine) as session:
        store = Store(name="Root Cause Test Store", code="TEST-RC-01")
        supplier = Supplier(name="RC Test Supplier", code="RC-SUP-1")
        product = Product(
            sku_code="RC-SKU-1", name="RC Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=30,
        )
        session.add_all([store, supplier, product])
        session.commit()
        store_id, supplier_id, product_id = store.id, supplier.id, product.id

        po = PurchaseOrder(supplier_id=supplier_id, store_id=store_id, po_number="PO-RC-1", status=POStatus.OPEN)
        session.add(po)
        session.commit()
        po_id = po.id

        user = User(
            username="rc_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

        yield {
            "store_id": store_id, "supplier_id": supplier_id, "product_id": product_id,
            "po_id": po_id, "user_id": user_id,
        }

    with Session(engine) as session:
        for c in session.exec(select(Complaint).where(Complaint.store_id == store_id)).all():
            session.delete(c)
        for e in session.exec(select(AuditEvent).where(AuditEvent.store_id == store_id)).all():
            session.delete(e)
        for b in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(b)
        for s in session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all():
            session.delete(s)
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


def _scan_and_batch(session, store_id, supplier_id, product_id, po_id, status, flags, batch_code):
    scan = ScanEvent(
        store_id=store_id, po_id=po_id, matched_product_id=product_id,
        image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
        vlm_confidence=0.9, flags=flags, status=status,
    )
    session.add(scan)
    session.commit()

    batch = Batch(
        store_id=store_id, product_id=product_id, supplier_id=supplier_id,
        batch_code=batch_code, printed_expiry=date(2031, 5, 1), received_date=TODAY,
        unit_count=10, remaining_life_days=15, status=BatchStatus.ACTIVE, source_scan_id=scan.id,
    )
    session.add(batch)
    session.commit()
    session.refresh(batch)
    return batch


# --- build_root_cause_for_complaint ---


def test_build_root_cause_for_complaint_walks_chain_and_computes_supplier_stats(rc_store):
    ids = rc_store
    with Session(engine) as session:
        # Background history: one clean approval, so rejection_rate isn't trivially 1.0/undefined.
        _scan_and_batch(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.APPROVED, [], "B-CLEAN")
        rejected_batch = _scan_and_batch(
            session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.REJECTED,
            [{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "expired"}], "B-REJECTED",
        )

        complaint = Complaint(
            store_id=ids["store_id"], batch_id=rejected_batch.id,
            complaint_type=ComplaintType.EXPIRED_ON_DELIVERY, notes="arrived expired",
        )
        session.add(complaint)
        session.commit()
        session.refresh(complaint)

        record = build_root_cause_for_complaint(session, complaint)

    assert record.category == RootCauseCategory.SUPPLIER_QUALITY
    assert record.supplier_name == "RC Test Supplier"
    assert record.product_name == "RC Test Product"
    assert record.contributing_flags[0]["code"] == "EXPIRED_ON_ARRIVAL"
    assert record.supplier_rejection_rate == pytest.approx(0.5)  # 1 approved, 1 rejected
    assert record.evidence["po_number"] == "PO-RC-1"
    assert record.narrative == record.summary  # narration not yet attached by this pure function


def test_build_root_cause_for_complaint_no_flags_categorizes_by_complaint_type(rc_store):
    ids = rc_store
    with Session(engine) as session:
        clean_batch = _scan_and_batch(
            session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.APPROVED, [], "B-CLEAN2"
        )
        complaint = Complaint(store_id=ids["store_id"], batch_id=clean_batch.id, complaint_type=ComplaintType.SPOILED)
        session.add(complaint)
        session.commit()
        session.refresh(complaint)

        record = build_root_cause_for_complaint(session, complaint)

    assert record.category == RootCauseCategory.IN_STORE_HANDLING
    assert record.contributing_flags == []


# --- build_root_cause_for_supplier_cluster ---


def test_cluster_returns_none_below_minimum_rejection_count(rc_store):
    ids = rc_store
    with Session(engine) as session:
        _scan_and_batch(
            session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.REJECTED,
            [{"code": "SKU_MISMATCH", "severity": "warning", "detail": "x"}], "B-ONE-REJECT",
        )
        record = build_root_cause_for_supplier_cluster(session, ids["store_id"], ids["supplier_id"])

    assert record is None  # 1 rejection < ROOT_CAUSE_MIN_REJECTIONS_FOR_CLUSTER (default 3)


def test_cluster_returns_record_when_threshold_met(rc_store):
    ids = rc_store
    with Session(engine) as session:
        for i in range(3):
            _scan_and_batch(
                session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.REJECTED,
                [{"code": "SKU_MISMATCH", "severity": "warning", "detail": "x"}], f"B-CLUSTER-{i}",
            )
        _scan_and_batch(session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.APPROVED, [], "B-CLUSTER-OK")

        record = build_root_cause_for_supplier_cluster(session, ids["store_id"], ids["supplier_id"])

    assert record is not None
    assert record.trigger == "REJECTION_CLUSTER"
    assert record.category == RootCauseCategory.DOCUMENTATION_MISMATCH
    assert record.supplier_rejection_rate == pytest.approx(0.75)  # 3 of 4 decided


def test_cluster_returns_none_for_supplier_this_store_never_dealt_with(rc_store):
    ids = rc_store
    with Session(engine) as session:
        unrelated_supplier = Supplier(name="Unrelated RC Supplier", code="RC-UNRELATED")
        session.add(unrelated_supplier)
        session.commit()
        unrelated_id = unrelated_supplier.id

        record = build_root_cause_for_supplier_cluster(session, ids["store_id"], unrelated_id)
        session.delete(session.get(Supplier, unrelated_id))
        session.commit()

    assert record is None


# --- action layer: record_complaint / get_or_compute_supplier_root_cause ---


def test_record_complaint_writes_audit_event_with_narration_disabled_by_default(rc_store):
    ids = rc_store
    with Session(engine) as session:
        rejected_batch = _scan_and_batch(
            session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.REJECTED,
            [{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "expired"}], "B-ACTION-COMPLAINT",
        )
        user = session.get(User, ids["user_id"])

        complaint, record = record_complaint(session, user, rejected_batch, ComplaintType.EXPIRED_ON_DELIVERY, "notes here")

        assert complaint.id is not None
        assert record.narrative_is_llm_generated is False
        assert record.narrative == record.summary

        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_type == AuditEntityType.SUPPLIER, AuditEvent.entity_id == ids["supplier_id"])
        ).all()
        assert len(events) == 1
        assert events[0].action == "SUPPLIER_ROOT_CAUSE_COMPUTED"
        assert events[0].emitted_by == "root_cause_agent"
        assert events[0].evidence["complaint_id"] == complaint.id


def test_get_or_compute_supplier_root_cause_is_idempotent(rc_store):
    ids = rc_store
    with Session(engine) as session:
        for i in range(3):
            _scan_and_batch(
                session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.REJECTED,
                [{"code": "SKU_MISMATCH", "severity": "warning", "detail": "x"}], f"B-IDEMPOTENT-{i}",
            )

        first = get_or_compute_supplier_root_cause(session, ids["store_id"], ids["supplier_id"])
        second = get_or_compute_supplier_root_cause(session, ids["store_id"], ids["supplier_id"])

        assert first is not None and second is not None
        assert first.category == second.category

        events = session.exec(
            select(AuditEvent).where(
                AuditEvent.entity_type == AuditEntityType.SUPPLIER,
                AuditEvent.entity_id == ids["supplier_id"],
                AuditEvent.action == "SUPPLIER_ROOT_CAUSE_COMPUTED",
            )
        ).all()
        assert len(events) == 1  # second call reused the existing analysis, no duplicate


def test_get_or_compute_supplier_root_cause_returns_none_and_writes_nothing_without_a_cluster(rc_store):
    ids = rc_store
    with Session(engine) as session:
        record = get_or_compute_supplier_root_cause(session, ids["store_id"], ids["supplier_id"])

        assert record is None
        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_type == AuditEntityType.SUPPLIER, AuditEvent.entity_id == ids["supplier_id"])
        ).all()
        assert events == []


# --- router level ---


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def test_create_complaint_endpoint_returns_root_cause(rc_store):
    ids = rc_store
    with Session(engine) as session:
        rejected_batch = _scan_and_batch(
            session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.REJECTED,
            [{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "expired"}], "B-ROUTER-COMPLAINT",
        )
        batch_id = rejected_batch.id

    with TestClient(app) as client:
        token = _login(client, "rc_test_super")
        res = client.post(
            "/api/complaints",
            headers={"Authorization": f"Bearer {token}"},
            json={"batch_id": batch_id, "complaint_type": "EXPIRED_ON_DELIVERY", "notes": "bad batch"},
        )

    assert res.status_code == 200
    body = res.json()
    assert body["root_cause"]["category"] == "SUPPLIER_QUALITY"
    assert body["root_cause"]["supplier_name"] == "RC Test Supplier"


def test_supplier_detail_endpoint_includes_root_cause_when_cluster_present(rc_store):
    ids = rc_store
    with Session(engine) as session:
        for i in range(3):
            _scan_and_batch(
                session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.REJECTED,
                [{"code": "SKU_MISMATCH", "severity": "warning", "detail": "x"}], f"B-ROUTER-CLUSTER-{i}",
            )

    with TestClient(app) as client:
        token = _login(client, "rc_test_super")
        res = client.get(f"/api/analytics/suppliers/{ids['supplier_id']}", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 200
    body = res.json()
    assert body["root_cause"] is not None
    assert body["root_cause"]["trigger"] == "REJECTION_CLUSTER"


def test_supplier_detail_endpoint_root_cause_is_none_without_a_cluster(rc_store):
    ids = rc_store
    with Session(engine) as session:
        _scan_and_batch(
            session, ids["store_id"], ids["supplier_id"], ids["product_id"], ids["po_id"], ScanStatus.APPROVED, [], "B-ROUTER-NOCLUSTER"
        )

    with TestClient(app) as client:
        token = _login(client, "rc_test_super")
        res = client.get(f"/api/analytics/suppliers/{ids['supplier_id']}", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 200
    assert res.json()["root_cause"] is None
