import io
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import vlm
from app.db import engine
from app.gs1 import parse_gs1
from app.main import app
from app.models import AuditEntityType, AuditEvent, Batch, ScanEvent
from app.vlm import _gs1_stream_from_ai_text

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# --- pure bracketed-AI-text -> gs1 stream conversion ---


def test_gs1_stream_from_ai_text_all_three_ais_batch_last():
    stream = _gs1_stream_from_ai_text("(01)00614141007349(17)261231(10)ABC123")
    assert parse_gs1(stream) == {
        "gtin": "00614141007349",
        "expiry_date": date(2026, 12, 31),
        "batch": "ABC123",
    }


def test_gs1_stream_from_ai_text_inserts_fnc1_when_batch_is_not_last():
    stream = _gs1_stream_from_ai_text("(10)ABC123(17)261231")
    assert "\x1d" in stream
    assert parse_gs1(stream) == {"batch": "ABC123", "expiry_date": date(2026, 12, 31)}


def test_gs1_stream_from_ai_text_empty_string():
    assert _gs1_stream_from_ai_text("") == ""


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
        # Phase 22: if any of these ever lands AUTO_APPROVED, record_auto_approval
        # writes a live AuditEvent via TestClient - clean it up defensively.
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


def _login(client: TestClient, username: str = "worker1", password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def _auth_headers(client: TestClient) -> dict:
    return {"Authorization": f"Bearer {_login(client)}"}


def test_barcode_gs1_entry_method_populates_extraction_from_parsed_ai_text(client, cleanup, monkeypatch):
    def fake_extract_barcode_gs1(image_bytes: bytes, media_type: str):
        extraction = vlm.VLMExtraction(
            barcode_digits="00614141007349",
            batch_or_lot="ABC123",
            expiry_or_use_by_date=__import__("datetime").date(2027, 1, 1),
            overall_confidence=0.95,
        )
        return extraction, "{}"

    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_barcode_gs1", fake_extract_barcode_gs1)

    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        data={"entry_method": "BARCODE_GS1"},
        files={"image": ("barcode.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["scan_ids"].append(body["id"])

    assert body["entry_method"] == "BARCODE_GS1"
    assert body["extracted"]["batch"] == "ABC123"
    assert body["extracted"]["expiry"] == "2027-01-01"
    assert body["vlm_confidence"] == 0.95


def test_inner_unit_entry_method_flags_note_and_uses_normal_extraction(client, cleanup, monkeypatch):
    def fake_extract_label(image_bytes: bytes, media_type: str):
        extraction = vlm.VLMExtraction(
            product_name="Taaza Toned Milk 500ml",
            brand="Amul",
            expiry_or_use_by_date=__import__("datetime").date(2027, 1, 1),
            manufacturing_date=__import__("datetime").date(2026, 1, 1),
            overall_confidence=0.95,
        )
        return extraction, "{}"

    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_label", fake_extract_label)

    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        data={"entry_method": "INNER_UNIT"},
        files={"image": ("inner_unit.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["scan_ids"].append(body["id"])

    assert body["entry_method"] == "INNER_UNIT"
    assert "Sampled inner unit" in body["notes"]


def test_manual_entry_always_lands_in_review_with_forced_flags(client, cleanup):
    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        data={
            "entry_method": "MANUAL",
            "manual_expiry": "2027-01-01",
            "manual_batch": "HANDTYPED-1",
            "manual_sku_text": "Some product",
        },
        files={"image": ("case.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["scan_ids"].append(body["id"])

    assert body["entry_method"] == "MANUAL"
    assert body["status"] == "NEEDS_REVIEW"
    codes = {f["code"] for f in body["flags"]}
    assert "MANUAL_ENTRY" in codes
    assert "LOW_CONFIDENCE" in codes
    assert body["extracted"]["batch"] == "HANDTYPED-1"
    assert body["extracted"]["expiry"] == "2027-01-01"

    # No VLM call was made - vlm_confidence stays at the forced 0.0.
    assert body["vlm_confidence"] == 0.0


def test_manual_entry_accepts_indian_date_format(client, cleanup):
    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        data={"entry_method": "MANUAL", "manual_expiry": "01/03/2027"},
        files={"image": ("case.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["scan_ids"].append(body["id"])
    assert body["extracted"]["expiry"] == "2027-03-01"


def test_default_entry_method_is_vlm_label_and_unchanged(client, cleanup, monkeypatch):
    def fake_extract_label(image_bytes: bytes, media_type: str):
        extraction = vlm.VLMExtraction(
            product_name="Taaza Toned Milk 500ml",
            brand="Amul",
            expiry_or_use_by_date=__import__("datetime").date(2027, 1, 1),
            overall_confidence=0.95,
        )
        return extraction, "{}"

    import app.routers.scans as scans_module

    monkeypatch.setattr(scans_module, "extract_label", fake_extract_label)

    res = client.post(
        "/api/scans",
        headers=_auth_headers(client),
        files={"image": ("label.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()
    cleanup["scan_ids"].append(body["id"])
    assert body["entry_method"] == "VLM_LABEL"
