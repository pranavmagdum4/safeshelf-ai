from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.auth import hash_password
from app.db import engine
from app.main import app
from app.models import (
    Batch,
    BatchStatus,
    Category,
    Product,
    PurchaseOrder,
    Role,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
    User,
)
from app.supplier_scorecard import build_supplier_detail, build_supplier_scorecard

WHEN = datetime(2031, 4, 1)


@pytest.fixture
def scorecard_store():
    with Session(engine) as session:
        store = Store(name="Scorecard Test Store", code="TEST-SCORECARD-01")
        supplier_a = Supplier(name="Supplier A", code="SUP-A-SC")
        supplier_b = Supplier(name="Supplier B", code="SUP-B-SC")
        supplier_unrelated = Supplier(name="Unrelated Supplier", code="SUP-U-SC")
        product = Product(
            sku_code="SC-SKU-1", name="Scorecard Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=30,
        )
        session.add_all([store, supplier_a, supplier_b, supplier_unrelated, product])
        session.commit()
        store_id, a_id, b_id, u_id, product_id = store.id, supplier_a.id, supplier_b.id, supplier_unrelated.id, product.id

        po_a = PurchaseOrder(supplier_id=a_id, store_id=store_id)
        po_b = PurchaseOrder(supplier_id=b_id, store_id=store_id)
        session.add_all([po_a, po_b])
        session.commit()
        po_a_id, po_b_id = po_a.id, po_b.id

        user = User(
            username="sc_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()

        yield {
            "store_id": store_id, "a_id": a_id, "b_id": b_id, "u_id": u_id,
            "product_id": product_id, "po_a_id": po_a_id, "po_b_id": po_b_id,
        }

    with Session(engine) as session:
        for batch in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(batch)
        for scan in session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all():
            session.delete(scan)
        for po in session.exec(select(PurchaseOrder).where(PurchaseOrder.store_id == store_id)).all():
            session.delete(po)
        user_row = session.exec(select(User).where(User.username == "sc_test_super")).first()
        if user_row:
            session.delete(user_row)
        session.commit()
        session.delete(session.get(Product, product_id))
        session.delete(session.get(Supplier, a_id))
        session.delete(session.get(Supplier, b_id))
        session.delete(session.get(Supplier, u_id))
        session.delete(session.get(Store, store_id))
        session.commit()


def _scan(store_id, po_id, status, flags, product_id=None):
    return ScanEvent(
        store_id=store_id, po_id=po_id, matched_product_id=product_id,
        image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
        vlm_confidence=0.9, flags=flags, status=status, created_at=WHEN,
    )


def _batch(store_id, supplier_id, product_id, remaining_life_days, source_scan_id):
    return Batch(
        store_id=store_id, product_id=product_id, supplier_id=supplier_id,
        batch_code=f"B-{remaining_life_days}", printed_expiry=date(2031, 5, 1),
        received_date=date(2031, 4, 1), unit_count=10,
        remaining_life_days=remaining_life_days, status=BatchStatus.ACTIVE,
        source_scan_id=source_scan_id,
    )


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def test_build_supplier_scorecard_computes_correct_stats_and_sorts_worst_first(scorecard_store):
    ids = scorecard_store
    with Session(engine) as session:
        # Supplier A: 1 approved, 1 rejected (50% rejection rate), 1 pending.
        a_approved = _scan(ids["store_id"], ids["po_a_id"], ScanStatus.APPROVED, [], ids["product_id"])
        a_rejected = _scan(
            ids["store_id"], ids["po_a_id"], ScanStatus.REJECTED,
            [{"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "x"}], ids["product_id"],
        )
        a_pending = _scan(ids["store_id"], ids["po_a_id"], ScanStatus.NEEDS_REVIEW, [{"code": "NO_PO_MATCH", "severity": "warning", "detail": "y"}], ids["product_id"])
        # Supplier B: 2 approved, 0 rejected (0% rejection rate).
        b_approved_1 = _scan(ids["store_id"], ids["po_b_id"], ScanStatus.APPROVED, [], ids["product_id"])
        b_approved_2 = _scan(ids["store_id"], ids["po_b_id"], ScanStatus.APPROVED, [], ids["product_id"])
        session.add_all([a_approved, a_rejected, a_pending, b_approved_1, b_approved_2])
        session.commit()
        session.refresh(a_approved)
        session.refresh(b_approved_1)
        session.refresh(b_approved_2)

        batch_a1 = _batch(ids["store_id"], ids["a_id"], ids["product_id"], 15, a_approved.id)  # 15/30 = 50%
        batch_b1 = _batch(ids["store_id"], ids["b_id"], ids["product_id"], 6, b_approved_1.id)  # 6/30 = 20%
        batch_b2 = _batch(ids["store_id"], ids["b_id"], ids["product_id"], 24, b_approved_2.id)  # 24/30 = 80%
        session.add_all([batch_a1, batch_b1, batch_b2])
        session.commit()

    with Session(engine) as session:
        rows = build_supplier_scorecard(session, ids["store_id"])

    assert [r["supplier_code"] for r in rows] == ["SUP-A-SC", "SUP-B-SC"]  # worst rejection rate first

    row_a = rows[0]
    assert row_a["scan_volume"] == 3
    assert row_a["approved_count"] == 1
    assert row_a["rejected_count"] == 1
    assert row_a["rejection_rate"] == pytest.approx(0.5)
    assert row_a["avg_remaining_life_days_at_receipt"] == pytest.approx(15)
    assert row_a["avg_remaining_pct_at_receipt"] == pytest.approx(0.5)
    assert row_a["top_rejection_reasons"] == [{"code": "EXPIRY_MISMATCH", "count": 1}]

    row_b = rows[1]
    assert row_b["scan_volume"] == 2
    assert row_b["rejected_count"] == 0
    assert row_b["rejection_rate"] == pytest.approx(0.0)
    assert row_b["avg_remaining_life_days_at_receipt"] == pytest.approx(15)  # (6+24)/2
    assert row_b["avg_remaining_pct_at_receipt"] == pytest.approx(0.5)  # (0.2+0.8)/2
    assert row_b["top_rejection_reasons"] == []


def test_build_supplier_scorecard_empty_store_returns_empty_list(scorecard_store):
    ids = scorecard_store
    with Session(engine) as session:
        rows = build_supplier_scorecard(session, ids["store_id"])
    assert rows == []


def test_build_supplier_detail_returns_none_for_supplier_unrelated_to_store(scorecard_store):
    ids = scorecard_store
    with Session(engine) as session:
        detail = build_supplier_detail(session, ids["store_id"], ids["u_id"])
    assert detail is None


def test_build_supplier_detail_returns_none_for_nonexistent_supplier(scorecard_store):
    ids = scorecard_store
    with Session(engine) as session:
        detail = build_supplier_detail(session, ids["store_id"], 9_999_999)
    assert detail is None


def test_build_supplier_detail_includes_flagged_receipts_with_evidence(scorecard_store):
    ids = scorecard_store
    with Session(engine) as session:
        rejected = _scan(
            ids["store_id"], ids["po_a_id"], ScanStatus.REJECTED,
            [{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "expired"}], ids["product_id"],
        )
        auto_approved = _scan(ids["store_id"], ids["po_a_id"], ScanStatus.AUTO_APPROVED, [], ids["product_id"])
        session.add_all([rejected, auto_approved])
        session.commit()
        session.refresh(rejected)

    with Session(engine) as session:
        detail = build_supplier_detail(session, ids["store_id"], ids["a_id"])

    assert detail["supplier_code"] == "SUP-A-SC"
    assert len(detail["flagged_receipts"]) == 1  # AUTO_APPROVED (no flags) excluded
    receipt = detail["flagged_receipts"][0]
    assert receipt["scan_id"] == rejected.id
    assert receipt["status"] == "REJECTED"
    assert receipt["product"] == "Scorecard Test Product"
    assert receipt["flags"][0]["code"] == "EXPIRED_ON_ARRIVAL"
    # Phase 22: no server-provided evidence_url anymore - the frontend
    # fetches GET /api/scans/{scan_id}/image itself (authed).
    assert "evidence_url" not in receipt


def test_supplier_endpoints_supervisor_ok_worker_403_and_404_for_unrelated(scorecard_store):
    ids = scorecard_store
    with TestClient(app) as client:
        super_token = _login(client, "sc_test_super")

        scorecard_res = client.get("/api/analytics/suppliers", headers={"Authorization": f"Bearer {super_token}"})
        assert scorecard_res.status_code == 200

        detail_404 = client.get(
            f"/api/analytics/suppliers/{ids['u_id']}", headers={"Authorization": f"Bearer {super_token}"}
        )
        assert detail_404.status_code == 404

        worker_token = _login(client, "worker1")
        worker_res = client.get("/api/analytics/suppliers", headers={"Authorization": f"Bearer {worker_token}"})
        assert worker_res.status_code == 403
        worker_detail_res = client.get(
            f"/api/analytics/suppliers/{ids['a_id']}", headers={"Authorization": f"Bearer {worker_token}"}
        )
        assert worker_detail_res.status_code == 403
