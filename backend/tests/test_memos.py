import io
import os
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import vlm
from app.db import engine
from app.main import app
from app.memos import allocate_memo_number, build_rejection_memo_data, render_rejection_memo
from app.models import AuditEntityType, AuditEvent, Batch, POLine, Product, PurchaseOrder, ScanEvent, ScanStatus, Store, Supplier

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def cleanup():
    created = {"scan_ids": [], "memo_paths": []}
    yield created
    with Session(engine) as session:
        for scan_id in created["scan_ids"]:
            for batch in session.exec(select(Batch).where(Batch.source_scan_id == scan_id)).all():
                session.delete(batch)
        # Phase 22: approve_scan/reject_scan (hit for real here via
        # TestClient) each write an AuditEvent - without this, every test
        # run leaves rows behind in the real dev store's audit trail.
        for scan_id in created["scan_ids"]:
            for event in session.exec(
                select(AuditEvent).where(AuditEvent.entity_type == AuditEntityType.SCAN, AuditEvent.entity_id == scan_id)
            ).all():
                session.delete(event)
        for scan_id in created["scan_ids"]:
            scan = session.get(ScanEvent, scan_id)
            if scan:
                session.delete(scan)
        session.commit()
    for path in created["memo_paths"]:
        if path and os.path.exists(path):
            os.remove(path)


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def _auth_headers(client: TestClient, username: str) -> dict:
    return {"Authorization": f"Bearer {_login(client, username)}"}


# --- pure data assembly ---


def test_build_rejection_memo_data_assembles_correct_fields(cleanup):
    with Session(engine) as session:
        store = session.exec(select(Store).where(Store.code == "BLR-HSR-01")).first()
        product = session.exec(select(Product).where(Product.sku_code == "AMUL-MILK-500")).first()
        po = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-1001")).first()
        po_line = session.exec(
            select(POLine).where(POLine.po_id == po.id, POLine.product_id == product.id)
        ).first()
        supplier = session.get(Supplier, po.supplier_id)

        scan = ScanEvent(
            store_id=store.id,
            po_id=po.id,
            matched_product_id=product.id,
            image_path="uploads/does_not_exist_for_testing.jpg",
            vlm_raw="{}",
            vlm_confidence=0.9,
            extracted_expiry=date(2026, 1, 1),
            extracted_batch="TESTBATCH1",
            extracted_mfg=date(2025, 12, 1),
            flags=[{"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "test detail"}],
            status=ScanStatus.REJECTED,
            reviewed_by="super1",
            reviewed_at=datetime(2026, 1, 5, 10, 30),
            review_notes="looks spoiled",
            unit_count=12,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)
        cleanup["scan_ids"].append(scan.id)

        data = build_rejection_memo_data(session, scan.id, "RM-TEST-1")

    assert data["memo_number"] == "RM-TEST-1"
    assert data["date"] == date(2026, 1, 5)
    assert data["store"]["code"] == "BLR-HSR-01"
    assert data["supplier"]["code"] == supplier.code
    assert data["po_number"] == "PO-1001"
    assert data["po_line_id"] == po_line.id
    assert data["product"]["sku"] == "AMUL-MILK-500"
    assert data["unit_count"] == 12
    assert data["extracted"]["batch"] == "TESTBATCH1"
    assert data["expected"]["qty"] == po_line.expected_qty
    assert data["reviewed_by"] == "super1"
    assert data["review_notes"] == "looks spoiled"
    assert data["flags"][0]["code"] == "EXPIRY_MISMATCH"


def test_build_rejection_memo_data_handles_unmatched_scan(cleanup):
    with Session(engine) as session:
        store = session.exec(select(Store).where(Store.code == "BLR-HSR-01")).first()
        scan = ScanEvent(
            store_id=store.id,
            image_path="uploads/does_not_exist_for_testing.jpg",
            vlm_raw="{}",
            vlm_confidence=0.1,
            flags=[],
            status=ScanStatus.REJECTED,
            reviewed_by="super1",
            reviewed_at=datetime(2026, 1, 5, 10, 30),
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)
        cleanup["scan_ids"].append(scan.id)

        data = build_rejection_memo_data(session, scan.id, "RM-TEST-2")

    assert data["supplier"] is None
    assert data["product"] is None
    assert data["po_number"] is None
    assert data["expected"] is None


def test_allocate_memo_number_is_sequential_and_non_colliding():
    with Session(engine) as session:
        store = session.exec(select(Store).where(Store.code == "BLR-HSR-01")).first()
        n1 = allocate_memo_number(session, store)
        session.commit()
        n2 = allocate_memo_number(session, store)
        session.commit()

    assert n1.startswith("RM-BLR-HSR-01-")
    seq1 = int(n1.rsplit("-", 1)[1])
    seq2 = int(n2.rsplit("-", 1)[1])
    assert seq2 == seq1 + 1


# --- rendering smoke tests ---


def test_render_rejection_memo_produces_valid_pdf():
    data = {
        "memo_number": "RM-TEST-3",
        "date": date(2026, 1, 5),
        "store": {"name": "Demo Dark Store HSR", "code": "BLR-HSR-01"},
        "supplier": {"name": "Test Supplier", "code": "SUP-1"},
        "po_number": "PO-1001",
        "po_line_id": 1,
        "product": {"name": "Taaza Toned Milk 500ml", "sku": "AMUL-MILK-500"},
        "unit_count": 5,
        "image_path": "uploads/does_not_exist_for_testing.jpg",
        "flags": [{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "test"}],
        "review_notes": "spoiled",
        "extracted": {"expiry": date(2026, 1, 1), "batch": "B1", "mfg": date(2025, 12, 1)},
        "expected": {"batch": "B1", "mfg": date(2025, 12, 1), "expiry": date(2026, 2, 1), "qty": 10},
        "reviewed_by": "super1",
        "reviewed_at": datetime(2026, 1, 5, 10, 30),
    }
    pdf_bytes = render_rejection_memo(data)
    assert pdf_bytes.startswith(b"%PDF")


def test_render_rejection_memo_handles_missing_photo_and_no_supplier_or_product():
    data = {
        "memo_number": "RM-TEST-4",
        "date": date(2026, 1, 5),
        "store": {"name": "Demo Dark Store HSR", "code": "BLR-HSR-01"},
        "supplier": None,
        "po_number": None,
        "po_line_id": None,
        "product": None,
        "unit_count": None,
        "image_path": None,
        "flags": [],
        "review_notes": None,
        "extracted": {"expiry": None, "batch": None, "mfg": None},
        "expected": None,
        "reviewed_by": None,
        "reviewed_at": None,
    }
    pdf_bytes = render_rejection_memo(data)
    assert pdf_bytes.startswith(b"%PDF")


# --- full reject/approve flow via TestClient ---


def test_reject_flow_generates_memo_and_is_idempotent(client, cleanup, monkeypatch):
    def fake_extract_label(image_bytes, media_type):
        extraction = vlm.VLMExtraction(
            product_name="Taaza Toned Milk 500ml",
            brand="Amul",
            expiry_or_use_by_date=date(2026, 1, 1),
            manufacturing_date=date(2025, 12, 1),
            batch_or_lot="REJBATCH1",
            overall_confidence=0.95,
        )
        return extraction, "{}"

    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_label", fake_extract_label)

    worker_headers = _auth_headers(client, "worker1")
    res = client.post(
        "/api/scans",
        headers=worker_headers,
        data={"po_number": "PO-1001"},
        files={"image": ("label.jpg", io.BytesIO(b"fake"), "image/jpeg")},
    )
    assert res.status_code == 200
    scan_id = res.json()["id"]
    cleanup["scan_ids"].append(scan_id)

    super_headers = _auth_headers(client, "super1")
    reject_res = client.post(
        f"/api/scans/{scan_id}/review",
        headers=super_headers,
        json={"decision": "reject", "unit_count": 8, "review_notes": "batch looks bad"},
    )
    assert reject_res.status_code == 200
    assert reject_res.json()["status"] == "REJECTED"

    with Session(engine) as session:
        scan = session.get(ScanEvent, scan_id)
        assert scan.rejection_memo_path is not None
        assert scan.unit_count == 8
        first_path = scan.rejection_memo_path
    cleanup["memo_paths"].append(first_path)

    memo_res = client.get(f"/api/scans/{scan_id}/rejection-memo.pdf", headers=super_headers)
    assert memo_res.status_code == 200
    assert memo_res.content.startswith(b"%PDF")

    list_res = client.get("/api/memos", headers=super_headers)
    assert list_res.status_code == 200
    memo_entries = [m for m in list_res.json() if m["id"] == scan_id]
    assert len(memo_entries) == 1
    assert memo_entries[0]["link"] == f"/api/scans/{scan_id}/rejection-memo.pdf"

    # Reject again (however that might happen) - must not double-generate or
    # move the memo, and must not appear twice in the memos list.
    reject_res2 = client.post(
        f"/api/scans/{scan_id}/review",
        headers=super_headers,
        json={"decision": "reject", "unit_count": 8, "review_notes": "still bad"},
    )
    assert reject_res2.status_code == 200
    with Session(engine) as session:
        scan = session.get(ScanEvent, scan_id)
        assert scan.rejection_memo_path == first_path

    list_res2 = client.get("/api/memos", headers=super_headers)
    memo_entries2 = [m for m in list_res2.json() if m["id"] == scan_id]
    assert len(memo_entries2) == 1


def test_approve_flow_is_unaffected(client, cleanup, monkeypatch):
    def fake_extract_label(image_bytes, media_type):
        extraction = vlm.VLMExtraction(
            product_name="Taaza Toned Milk 500ml",
            brand="Amul",
            expiry_or_use_by_date=date(2030, 1, 1),
            manufacturing_date=date(2029, 12, 1),
            batch_or_lot="APPROVEBATCH1",
            overall_confidence=0.95,
        )
        return extraction, "{}"

    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_label", fake_extract_label)

    worker_headers = _auth_headers(client, "worker1")
    res = client.post(
        "/api/scans",
        headers=worker_headers,
        data={"po_number": "PO-1001"},
        files={"image": ("label.jpg", io.BytesIO(b"fake"), "image/jpeg")},
    )
    assert res.status_code == 200
    scan_id = res.json()["id"]
    cleanup["scan_ids"].append(scan_id)

    super_headers = _auth_headers(client, "super1")
    approve_res = client.post(
        f"/api/scans/{scan_id}/review",
        headers=super_headers,
        json={"decision": "approve", "unit_count": 6},
    )
    assert approve_res.status_code == 200
    body = approve_res.json()
    assert body["status"] == "APPROVED"
    assert body["batch_id"] is not None

    with Session(engine) as session:
        scan = session.get(ScanEvent, scan_id)
        assert scan.rejection_memo_path is None
        assert scan.unit_count == 6

    memo_res = client.get(f"/api/scans/{scan_id}/rejection-memo.pdf", headers=super_headers)
    assert memo_res.status_code == 404
