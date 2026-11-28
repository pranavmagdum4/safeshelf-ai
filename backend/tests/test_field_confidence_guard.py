"""Per-field confidence guard: no low-confidence model value reaches the
reviewer pre-filled. Covers the pure guard, the extraction paths (via a
mocked genai client, so the real guard runs), reconcile() routing, and the
API + approval rule end to end against DATABASE_URL.
"""

import io
import json
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from google.genai import types
from sqlmodel import Session, select

from app import llm_provider, vlm
from app.db import engine
from app.main import app
from app.models import AuditEntityType, AuditEvent, Batch, ScanEvent
from app.reconciliation import FlagCode, ReconciliationStatus, reconcile
from app.vlm import FieldConfidence, VLMExtraction, apply_field_confidence_guard

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    s = llm_provider.settings
    monkeypatch.setattr(s, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(s, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(s, "GOOGLE_GENAI_USE_VERTEXAI", False)
    monkeypatch.setattr(s, "FIELD_CONFIDENCE_MIN", 0.80)
    monkeypatch.setattr(s, "VLM_CONFIDENCE_THRESHOLD", 0.85)


def _extraction(**conf):
    fc = {"expiry_or_use_by_date": 0.95, "manufacturing_date": 0.95, "batch_or_lot": 0.95, "product_name": 0.95, **conf}
    return VLMExtraction(
        product_name="Masti Dahi",
        brand="Amul",
        batch_or_lot="ADH240624",
        manufacturing_date=date(2024, 6, 24),
        expiry_or_use_by_date=date(2024, 7, 9),
        barcode_digits="8901262090315",
        field_confidence=FieldConfidence(**fc),
        overall_confidence=0.9,
    )


# --------------------------------------------------------------------------
# Pure guard
# --------------------------------------------------------------------------


def test_guard_blanks_only_fields_below_threshold():
    out = apply_field_confidence_guard(_extraction(batch_or_lot=0.65, expiry_or_use_by_date=0.79))
    assert out.batch_or_lot is None
    assert out.expiry_or_use_by_date is None
    assert out.manufacturing_date == date(2024, 6, 24)
    assert out.product_name == "Masti Dahi"
    assert out.unverified_fields == ["expiry", "batch"]
    # Unguarded fields and the model's own confidences are untouched.
    assert out.brand == "Amul" and out.barcode_digits == "8901262090315"
    assert out.overall_confidence == 0.9
    assert out.field_confidence.batch_or_lot == 0.65


def test_guard_threshold_is_inclusive_at_080():
    out = apply_field_confidence_guard(_extraction(batch_or_lot=0.80))
    assert out.batch_or_lot == "ADH240624"
    assert out.unverified_fields == []


def test_guard_run5_replica_blanks_wrong_values():
    # The live run-5 response: wrong year/batch at 0.65-0.75 field confidence.
    out = apply_field_confidence_guard(
        _extraction(expiry_or_use_by_date=0.75, manufacturing_date=0.75, batch_or_lot=0.65, product_name=0.8)
    )
    assert (out.expiry_or_use_by_date, out.manufacturing_date, out.batch_or_lot) == (None, None, None)
    assert out.unverified_fields == ["expiry", "mfg", "batch"]


def test_guard_does_not_mutate_input():
    original = _extraction(batch_or_lot=0.1)
    apply_field_confidence_guard(original)
    assert original.batch_or_lot == "ADH240624"
    assert original.unverified_fields == []


# --------------------------------------------------------------------------
# Extraction paths (real guard behind a mocked genai client)
# --------------------------------------------------------------------------


WIRE = {
    "product_name": "Masti Dahi", "brand": "Amul", "batch_or_lot": "ADH240624",
    "manufacturing_date": "2024-06-24", "expiry_or_use_by_date": "2024-07-09", "net_quantity": None,
    "barcode_digits": None, "confidence_expiry_or_use_by_date": 0.75, "confidence_manufacturing_date": 0.75,
    "confidence_batch_or_lot": 0.65, "confidence_product_name": 0.8, "overall_confidence": 0.7,
    "notes": "Image is heavily blurred",
}


def _client_returning(text):
    client = MagicMock()
    client.models.generate_content.return_value = types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]),
                                    finish_reason=types.FinishReason.STOP)]
    )
    return client


def test_extract_label_applies_guard_and_raw_keeps_model_value():
    with patch.object(llm_provider.genai, "Client", return_value=_client_returning(json.dumps(WIRE))):
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.expiry_or_use_by_date is None
    assert extraction.batch_or_lot is None
    assert extraction.product_name == "Masti Dahi"
    assert extraction.unverified_fields == ["expiry", "mfg", "batch"]
    # The original model output is still available for audit, only there.
    assert json.loads(raw)["expiry_or_use_by_date"] == "2024-07-09"
    assert json.loads(raw)["batch_or_lot"] == "ADH240624"


def test_pallet_guard_is_per_case():
    clear = {**WIRE, "case_position": "left", "confidence_expiry_or_use_by_date": 0.99,
             "confidence_manufacturing_date": 0.99, "confidence_batch_or_lot": 0.99, "confidence_product_name": 0.99}
    blurry = {**WIRE, "case_position": "right"}
    with patch.object(llm_provider.genai, "Client", return_value=_client_returning(json.dumps([clear, blurry]))):
        extractions, _ = vlm.extract_labels_multi(b"x", "image/jpeg")
    assert extractions[0].unverified_fields == []
    assert extractions[0].batch_or_lot == "ADH240624"
    assert extractions[1].unverified_fields == ["expiry", "mfg", "batch"]


def test_failure_fallback_marks_everything_unverified():
    client = MagicMock()
    client.models.generate_content.side_effect = RuntimeError("boom")
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "vlm_call_failed"
    assert extraction.unverified_fields == ["expiry", "mfg", "batch", "sku_text"]


def test_gs1_path_is_not_guarded():
    # Values come from the deterministic GS1 parser; per-field confidences are
    # 0.0 on this path, so guarding it would blank a correct barcode read.
    wire = {"ai_text": "(01)00614141007349(17)261231(10)ABC123", "confidence": 0.9, "notes": None}
    with patch.object(llm_provider.genai, "Client", return_value=_client_returning(json.dumps(wire))):
        extraction, _ = vlm.extract_barcode_gs1(b"x", "image/jpeg")
    assert extraction.batch_or_lot == "ABC123"
    assert extraction.expiry_or_use_by_date == date(2026, 12, 31)
    assert extraction.unverified_fields == []


# --------------------------------------------------------------------------
# reconcile(): an unverified field always routes to review
# --------------------------------------------------------------------------


def test_unverified_field_forces_review_even_with_high_overall_confidence():
    extraction = VLMExtraction(
        product_name="x", expiry_or_use_by_date=date(2099, 1, 1), overall_confidence=0.97,
        unverified_fields=["batch"],
    )
    flags, status = reconcile(extraction, None, None, None, date(2026, 11, 28))
    low = [f for f in flags if f.code == FlagCode.LOW_CONFIDENCE]
    assert len(low) == 1
    assert "unverified" in low[0].detail and "batch" in low[0].detail
    assert "overall_confidence" not in low[0].detail
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_low_overall_and_unverified_produce_one_combined_flag():
    extraction = VLMExtraction(overall_confidence=0.7, unverified_fields=["expiry", "batch"])
    flags, _ = reconcile(extraction, None, None, None, date(2026, 11, 28))
    low = [f for f in flags if f.code == FlagCode.LOW_CONFIDENCE]
    assert len(low) == 1
    assert "overall_confidence 0.70 is below threshold 0.85" in low[0].detail
    assert "expiry, batch" in low[0].detail
    # Blanked expiry also trips the existing unreadable-expiry rule.
    assert FlagCode.UNREADABLE_EXPIRY in {f.code for f in flags}


def test_no_unverified_fields_leaves_low_confidence_rule_unchanged():
    extraction = VLMExtraction(expiry_or_use_by_date=date(2099, 1, 1), overall_confidence=0.9)
    flags, _ = reconcile(extraction, None, None, None, date(2026, 11, 28))
    assert FlagCode.LOW_CONFIDENCE not in {f.code for f in flags}


# --------------------------------------------------------------------------
# API + approval: unverified fields are empty and must be typed
# --------------------------------------------------------------------------


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def cleanup():
    created = []
    yield created
    with Session(engine) as session:
        for scan_id in created:
            for batch in session.exec(select(Batch).where(Batch.source_scan_id == scan_id)).all():
                session.delete(batch)
            for event in session.exec(
                select(AuditEvent).where(AuditEvent.entity_type == AuditEntityType.SCAN, AuditEvent.entity_id == scan_id)
            ).all():
                session.delete(event)
            scan = session.get(ScanEvent, scan_id)
            if scan:
                session.delete(scan)
        session.commit()


def _headers(client, username):
    res = client.post("/api/auth/login", json={"username": username, "password": "demo1234"})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_api_stores_blank_unverified_fields_and_approval_requires_typing(client, cleanup):
    wire = {**WIRE, "product_name": "Taaza Toned Milk 500ml", "brand": "Amul",
            "confidence_product_name": 0.95, "overall_confidence": 0.9}
    with patch.object(llm_provider.genai, "Client", return_value=_client_returning(json.dumps(wire))):
        res = client.post(
            "/api/scans",
            headers=_headers(client, "worker1"),
            data={"po_number": "PO-1001"},
            files={"image": ("label.jpg", io.BytesIO(b"fake image bytes"), "image/jpeg")},
        )
    assert res.status_code == 200, res.text
    body = res.json()
    cleanup.append(body["id"])

    assert body["status"] == "NEEDS_REVIEW"
    assert body["extracted"]["expiry"] is None
    assert body["extracted"]["batch"] is None
    assert body["extracted"]["unverified"] == ["expiry", "mfg", "batch"]
    assert "LOW_CONFIDENCE" in {f["code"] for f in body["flags"]}

    sup = _headers(client, "super1")
    detail = client.get(f"/api/scans/{body['id']}", headers=sup).json()
    assert detail["extracted"]["unverified"] == ["expiry", "mfg", "batch"]
    assert "2024-07-09" in detail["vlm_raw"]  # raw model value kept for audit only

    base = {"decision": "approve", "unit_count": 10}
    res = client.post(f"/api/scans/{body['id']}/review", headers=sup, json={**base, "corrected_batch": "AMLK261126"})
    assert res.status_code == 400 and "expiry is unverified" in res.json()["detail"]

    res = client.post(f"/api/scans/{body['id']}/review", headers=sup, json={**base, "corrected_expiry": "2026-11-30"})
    assert res.status_code == 400 and "batch is unverified" in res.json()["detail"]

    res = client.post(
        f"/api/scans/{body['id']}/review",
        headers=sup,
        json={**base, "corrected_expiry": "2026-11-30", "corrected_batch": "AMLK261126"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "APPROVED"
    with Session(engine) as session:
        scan = session.get(ScanEvent, body["id"])
        assert scan.final_expiry == date(2026, 11, 30)
        assert scan.final_batch == "AMLK261126"
