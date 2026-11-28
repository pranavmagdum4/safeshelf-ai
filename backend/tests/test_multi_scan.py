import io

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import vlm
from app.db import engine
from app.main import app
from app.models import AuditEntityType, AuditEvent, Batch, POLine, ScanEvent, ScanStatus
from app.routers.scans import summarize_group


# --- pure summarize_group ---


def test_summarize_group_all_auto_approved():
    summary = summarize_group([ScanStatus.AUTO_APPROVED, ScanStatus.AUTO_APPROVED])
    assert summary.total == 2
    assert summary.auto_approved == 2
    assert summary.needs_review == 0


def test_summarize_group_mixed():
    summary = summarize_group(
        [ScanStatus.AUTO_APPROVED, ScanStatus.NEEDS_REVIEW, ScanStatus.NEEDS_REVIEW]
    )
    assert summary.total == 3
    assert summary.auto_approved == 1
    assert summary.needs_review == 2


def test_summarize_group_empty():
    summary = summarize_group([])
    assert summary.total == 0
    assert summary.auto_approved == 0
    assert summary.needs_review == 0


# --- TestClient-based, VLM calls mocked (same approach as Phase 11) ---


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def cleanup():
    created = {"scan_ids": []}
    yield created
    with Session(engine) as session:
        for scan_id in created["scan_ids"]:
            for batch in session.exec(select(Batch).where(Batch.source_scan_id == scan_id)).all():
                session.delete(batch)
        # Phase 22: an AUTO_APPROVED case here calls record_auto_approval for
        # real via TestClient, writing a live AuditEvent - clean it up too.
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


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def _auth_headers(client: TestClient, username: str = "worker1") -> dict:
    return {"Authorization": f"Bearer {_login(client, username)}"}


def test_multi_scan_creates_grouped_scans_with_shared_group_id(client, cleanup, monkeypatch):
    def fake_extract_labels_multi(image_bytes: bytes, media_type: str):
        return (
            [
                vlm.VLMExtraction(
                    case_position="top-left",
                    product_name="Taaza Toned Milk 500ml",
                    brand="Amul",
                    expiry_or_use_by_date="2027-01-01",
                    manufacturing_date="2026-01-01",
                    overall_confidence=0.95,
                ),
                vlm.VLMExtraction(
                    case_position="top-right",
                    product_name="Whole Wheat Bread 400g",
                    brand="Britannia",
                    expiry_or_use_by_date="2027-01-01",
                    manufacturing_date="2026-01-01",
                    overall_confidence=0.95,
                ),
                # Unreadable case - must still appear as its own row, not vanish.
                vlm.VLMExtraction(case_position="bottom-center", overall_confidence=0.0),
            ],
            "{}",
        )

    monkeypatch.setattr(vlm, "extract_labels_multi", fake_extract_labels_multi)
    # scans.py imported the name directly, so patch it there too.
    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_labels_multi", fake_extract_labels_multi)

    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        data={"mode": "multi"},
        files={"image": ("pallet.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()

    assert len(body["results"]) == 3
    scan_ids = [r["id"] for r in body["results"]]
    cleanup["scan_ids"].extend(scan_ids)

    # All three share one scan_group_id.
    group_ids = {r["scan_group_id"] for r in body["results"]}
    assert group_ids == {body["scan_group_id"]}

    # case_position carried through per result.
    positions = {r["case_position"] for r in body["results"]}
    assert positions == {"top-left", "top-right", "bottom-center"}

    # The unreadable case is NOT dropped - it's present with NEEDS_REVIEW.
    unreadable = next(r for r in body["results"] if r["case_position"] == "bottom-center")
    assert unreadable["status"] == "NEEDS_REVIEW"

    # Summary counts match.
    assert body["summary"]["total"] == 3
    assert body["summary"]["needs_review"] >= 1

    # Confirm persisted rows actually share the group id in the DB too.
    with Session(engine) as session:
        scans = session.exec(select(ScanEvent).where(ScanEvent.id.in_(scan_ids))).all()
        assert len({s.scan_group_id for s in scans}) == 1
        assert {s.case_position for s in scans} == {"top-left", "top-right", "bottom-center"}


def test_multi_scan_reconciles_each_case_against_matching_po_line(client, cleanup, monkeypatch):
    # Two different products in one pallet photo, matched against two
    # different lines of the same PO ("line matching per extraction").
    def fake_extract_labels_multi(image_bytes: bytes, media_type: str):
        return (
            [
                vlm.VLMExtraction(
                    case_position="left",
                    product_name="Taaza Toned Milk 500ml",
                    brand="Amul",
                    expiry_or_use_by_date="2026-07-04",
                    manufacturing_date="2026-06-30",
                    overall_confidence=0.95,
                ),
                vlm.VLMExtraction(
                    case_position="right",
                    product_name="Masti Dahi 400g",
                    brand="Amul",
                    expiry_or_use_by_date="2026-07-05",
                    manufacturing_date="2026-06-20",
                    overall_confidence=0.95,
                ),
            ],
            "{}",
        )

    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_labels_multi", fake_extract_labels_multi)

    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        data={"mode": "multi", "po_number": "PO-1001"},
        files={"image": ("pallet.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()
    scan_ids = [r["id"] for r in body["results"]]
    cleanup["scan_ids"].extend(scan_ids)

    milk_result = next(r for r in body["results"] if r["case_position"] == "left")
    dahi_result = next(r for r in body["results"] if r["case_position"] == "right")
    assert milk_result["matched_product"] == "AMUL-MILK-500"
    assert dahi_result["matched_product"] == "AMUL-DAHI-400"
    assert milk_result["matched_po_number"] == "PO-1001"
    assert dahi_result["matched_po_number"] == "PO-1001"


def test_single_mode_unchanged(client, cleanup, monkeypatch):
    def fake_extract_label(image_bytes: bytes, media_type: str):
        extraction = vlm.VLMExtraction(
            product_name="Taaza Toned Milk 500ml",
            brand="Amul",
            expiry_or_use_by_date="2027-01-01",
            manufacturing_date="2026-01-01",
            overall_confidence=0.95,
        )
        return extraction, "{}"

    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_label", fake_extract_label)

    # Omitting `mode` entirely - defaults to single, exactly as before Phase 12.
    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        files={"image": ("label.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()

    # Bare ScanResult shape, not wrapped in {results, summary}.
    assert "results" not in body
    assert "summary" not in body
    assert "id" in body
    assert body["scan_group_id"] is None
    assert body["case_position"] is None

    cleanup["scan_ids"].append(body["id"])
