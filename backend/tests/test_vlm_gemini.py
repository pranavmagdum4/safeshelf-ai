"""Gemini path for vision/document extraction (app.vlm, app.po_ingest via
app.llm_provider.extract_structured). The genai client is mocked; responses
are built from real google.genai types so envelope handling is exercised.
No network calls.
"""

import json
import logging
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from google.genai import types

from app import llm_provider, po_ingest, vlm


@pytest.fixture(autouse=True)
def _gemini_settings(monkeypatch):
    s = llm_provider.settings
    monkeypatch.setattr(s, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(s, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(s, "GOOGLE_GENAI_USE_VERTEXAI", False)
    monkeypatch.setattr(s, "GOOGLE_CLOUD_PROJECT", "demo-project")
    monkeypatch.setattr(s, "GOOGLE_CLOUD_LOCATION", "us-central1")
    monkeypatch.setattr(s, "VLM_MODEL", "gemini-test-flash")
    monkeypatch.setattr(s, "GEMINI_THINKING_LEVEL", "low")


def _response(text=None, finish=types.FinishReason.STOP, *, thought=None, block_reason=None, candidates=True):
    parts = []
    if thought:
        parts.append(types.Part(text=thought, thought=True))
    if text is not None:
        parts.append(types.Part(text=text))
    cands = (
        [types.Candidate(content=types.Content(role="model", parts=parts), finish_reason=finish)] if candidates else None
    )
    feedback = types.GenerateContentResponsePromptFeedback(block_reason=block_reason) if block_reason else None
    return types.GenerateContentResponse(
        candidates=cands,
        prompt_feedback=feedback,
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=1200, candidates_token_count=180, thoughts_token_count=40
        ),
    )


def _mock_client(response=None, side_effect=None):
    client = MagicMock()
    if side_effect is not None:
        client.models.generate_content.side_effect = side_effect
    else:
        client.models.generate_content.return_value = response
    return client


def _wire_label(**overrides):
    data = {
        "product_name": "Whole Wheat Bread",
        "brand": "Britannia",
        "batch_or_lot": "B2611A",
        "manufacturing_date": "2026-11-20",
        "expiry_or_use_by_date": "2026-11-27",
        "net_quantity": "400 g",
        "barcode_digits": "8901063010123",
        "confidence_expiry_or_use_by_date": 0.96,
        "confidence_manufacturing_date": 0.93,
        "confidence_batch_or_lot": 0.9,
        "confidence_product_name": 0.98,
        "overall_confidence": 0.92,
        "notes": None,
    }
    data.update(overrides)
    return data


def _call_kwargs(client):
    return client.models.generate_content.call_args.kwargs


# --------------------------------------------------------------------------
# Single label
# --------------------------------------------------------------------------


def test_extract_label_success_maps_wire_to_vlm_extraction():
    client = _mock_client(_response(json.dumps(_wire_label())))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, raw = vlm.extract_label(b"jpeg-bytes", "image/jpeg")

    assert isinstance(extraction, vlm.VLMExtraction)
    assert extraction.product_name == "Whole Wheat Bread"
    assert extraction.expiry_or_use_by_date == date(2026, 11, 27)
    assert extraction.manufacturing_date == date(2026, 11, 20)
    assert extraction.field_confidence.expiry_or_use_by_date == 0.96
    assert extraction.field_confidence.product_name == 0.98
    assert extraction.overall_confidence == 0.92
    assert extraction.case_position is None
    assert json.loads(raw)["batch_or_lot"] == "B2611A"


def test_extract_label_request_shape():
    client = _mock_client(_response(json.dumps(_wire_label())))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        vlm.extract_label(b"jpeg-bytes", "image/jpeg")

    kwargs = _call_kwargs(client)
    assert kwargs["model"] == "gemini-test-flash"
    config = kwargs["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_schema is vlm._WireLabel
    assert config.temperature == 0
    assert config.max_output_tokens == 4096
    assert config.thinking_config.thinking_level == types.ThinkingLevel.LOW
    image_part, prompt = kwargs["contents"]
    assert image_part.inline_data.mime_type == "image/jpeg"
    assert image_part.inline_data.data == b"jpeg-bytes"
    assert prompt == vlm.EXTRACTION_PROMPT
    assert "nothing else" not in prompt  # JSON-only boilerplate dropped


def test_extract_label_ignores_thought_parts():
    client = _mock_client(_response(json.dumps(_wire_label()), thought="thinking about the label..."))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, raw = vlm.extract_label(b"x", "image/png")
    assert extraction.overall_confidence == 0.92
    assert "thinking" not in raw


def test_extract_label_blank_date_string_becomes_none():
    client = _mock_client(_response(json.dumps(_wire_label(manufacturing_date="", confidence_manufacturing_date=0.1))))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.manufacturing_date is None
    assert extraction.expiry_or_use_by_date == date(2026, 11, 27)


def test_extract_label_truncation():
    client = _mock_client(_response('{"product_name": "Whole Wh', finish=types.FinishReason.MAX_TOKENS))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "response_truncated_at_max_tokens"
    assert extraction.overall_confidence == 0.0
    assert extraction.expiry_or_use_by_date is None
    assert raw.startswith('{"product_name"')


def test_extract_label_exception():
    client = _mock_client(side_effect=RuntimeError("503 UNAVAILABLE"))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "vlm_call_failed"
    assert extraction.overall_confidence == 0.0
    assert "503 UNAVAILABLE" in raw


def test_extract_label_bad_json():
    client = _mock_client(_response("not json at all {"))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "parse_failed"
    assert extraction.overall_confidence == 0.0
    assert raw == "not json at all {"


def test_extract_label_invalid_date_is_parse_failed():
    # Schema-valid JSON whose date string isn't a real date still fails the
    # VLMExtraction contract - never coerced into an invented date.
    client = _mock_client(_response(json.dumps(_wire_label(expiry_or_use_by_date="2026-13-45"))))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "parse_failed"
    assert extraction.expiry_or_use_by_date is None


def test_extract_label_missing_required_field_is_parse_failed():
    data = _wire_label()
    del data["overall_confidence"]
    client = _mock_client(_response(json.dumps(data)))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "parse_failed"


def test_extract_label_no_text_is_parse_failed():
    client = _mock_client(_response(None, candidates=False))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "parse_failed"
    assert extraction.overall_confidence == 0.0


def test_extract_label_safety_finish_is_parse_failed():
    # Even if some text came back, a SAFETY stop is never trusted.
    client = _mock_client(_response(json.dumps(_wire_label()), finish=types.FinishReason.SAFETY))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "parse_failed"
    assert extraction.overall_confidence == 0.0


def test_extract_label_prompt_blocked_is_parse_failed():
    client = _mock_client(_response(None, candidates=False, block_reason=types.BlockedReason.PROHIBITED_CONTENT))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.notes == "parse_failed"
    assert "PROHIBITED_CONTENT" in raw


def test_unsupported_media_type_falls_back_to_jpeg():
    client = _mock_client(_response(json.dumps(_wire_label())))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        vlm.extract_label(b"x", "application/octet-stream")
    image_part, _ = _call_kwargs(client)["contents"]
    assert image_part.inline_data.mime_type == "image/jpeg"


# --------------------------------------------------------------------------
# Pallet / multi-case
# --------------------------------------------------------------------------


def test_extract_labels_multi_success():
    cases = [
        {**_wire_label(), "case_position": "top-left"},
        {**_wire_label(batch_or_lot="B2611B", overall_confidence=0.4), "case_position": "bottom-right"},
    ]
    client = _mock_client(_response(json.dumps(cases)))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extractions, _ = vlm.extract_labels_multi(b"x", "image/jpeg")

    assert [e.case_position for e in extractions] == ["top-left", "bottom-right"]
    assert extractions[1].batch_or_lot == "B2611B"
    assert extractions[1].overall_confidence == 0.4
    config = _call_kwargs(client)["config"]
    assert config.response_schema == list[vlm._WireCase]
    assert config.max_output_tokens == llm_provider.settings.VLM_MULTI_MAX_TOKENS


def test_extract_labels_multi_empty_array_is_parse_failed():
    client = _mock_client(_response("[]"))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extractions, raw = vlm.extract_labels_multi(b"x", "image/jpeg")
    assert len(extractions) == 1
    assert extractions[0].notes == "parse_failed"
    assert extractions[0].overall_confidence == 0.0
    assert raw == "[]"


def test_extract_labels_multi_object_instead_of_array_is_parse_failed():
    client = _mock_client(_response(json.dumps({**_wire_label(), "case_position": "center"})))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extractions, _ = vlm.extract_labels_multi(b"x", "image/jpeg")
    assert [e.notes for e in extractions] == ["parse_failed"]


def test_extract_labels_multi_truncation_and_exception():
    trunc = _mock_client(_response('[{"case_position": "top', finish=types.FinishReason.MAX_TOKENS))
    with patch.object(llm_provider.genai, "Client", return_value=trunc):
        extractions, _ = vlm.extract_labels_multi(b"x", "image/jpeg")
    assert [e.notes for e in extractions] == ["response_truncated_at_max_tokens"]

    boom = _mock_client(side_effect=TimeoutError("deadline"))
    with patch.object(llm_provider.genai, "Client", return_value=boom):
        extractions, _ = vlm.extract_labels_multi(b"x", "image/jpeg")
    assert [e.notes for e in extractions] == ["vlm_call_failed"]


# --------------------------------------------------------------------------
# GS1 barcode
# --------------------------------------------------------------------------


def test_extract_barcode_gs1_uses_deterministic_parser():
    wire = {"ai_text": "(01)00614141007349(17)261231(10)ABC123", "confidence": 0.7, "notes": None}
    client = _mock_client(_response(json.dumps(wire)))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_barcode_gs1(b"x", "image/jpeg")

    assert extraction.barcode_digits == "00614141007349"
    assert extraction.batch_or_lot == "ABC123"
    assert extraction.expiry_or_use_by_date == date(2026, 12, 31)
    assert extraction.overall_confidence == 0.95  # AI 17 parsed -> fixed 0.95, not the model's 0.7
    assert _call_kwargs(client)["config"].response_schema is vlm._WireBarcode


def test_extract_barcode_gs1_unreadable_keeps_model_confidence():
    client = _mock_client(_response(json.dumps({"ai_text": None, "confidence": 0.2, "notes": None})))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_barcode_gs1(b"x", "image/jpeg")
    assert extraction.overall_confidence == 0.2
    assert extraction.notes == "barcode unreadable"


def test_extract_barcode_gs1_failures():
    for response, side_effect, note in [
        (_response("{bad"), None, "parse_failed"),
        (_response('{"ai_text": "(01)', finish=types.FinishReason.MAX_TOKENS), None, "response_truncated_at_max_tokens"),
        (None, ConnectionError("reset"), "vlm_call_failed"),
    ]:
        client = _mock_client(response, side_effect)
        with patch.object(llm_provider.genai, "Client", return_value=client):
            extraction, _ = vlm.extract_barcode_gs1(b"x", "image/jpeg")
        assert extraction.notes == note
        assert extraction.overall_confidence == 0.0


# --------------------------------------------------------------------------
# PDF documents (po_ingest)
# --------------------------------------------------------------------------


def _wire_document(**overrides):
    data = {
        "document_type": "DELIVERY_CHALLAN",
        "po_number": "PO-2026-0042",
        "supplier_name": "Britannia Industries",
        "expected_delivery_date": "2026-11-29",
        "lines": [
            {
                "product_text": "Whole Wheat Bread 400g",
                "qty": 120,
                "expected_batch": "B2611A",
                "expected_mfg_date": "",
                "expected_expiry_date": "2026-11-27",
                "unit_cost": 32.5,
                "confidence": 0.9,
            },
            {
                "product_text": "Smudged line",
                "qty": None,
                "expected_batch": None,
                "expected_mfg_date": None,
                "expected_expiry_date": None,
                "unit_cost": None,
                "confidence": 0.2,
            },
        ],
        "overall_confidence": 0.88,
        "notes": None,
    }
    data.update(overrides)
    return data


def test_pdf_sent_as_application_pdf_part_and_mapped():
    client = _mock_client(_response(json.dumps(_wire_document())))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        parsed = po_ingest.parse_po_document(b"%PDF-1.4 bytes", "application/pdf", "challan.pdf")

    pdf_part, prompt = _call_kwargs(client)["contents"]
    assert pdf_part.inline_data.mime_type == "application/pdf"
    assert pdf_part.inline_data.data == b"%PDF-1.4 bytes"
    assert prompt == po_ingest.DOCUMENT_PARSE_PROMPT
    assert _call_kwargs(client)["config"].response_schema is po_ingest._WireDocument

    assert parsed.parse_failed is False
    assert parsed.document_type == po_ingest.DocumentType.DELIVERY_CHALLAN
    assert parsed.po_number == "PO-2026-0042"
    assert parsed.expected_delivery_date == date(2026, 11, 29)
    assert len(parsed.lines) == 1 and parsed.lines_skipped == 1  # qty=None line skipped, not invented
    line = parsed.lines[0]
    assert line.expected_expiry_date == date(2026, 11, 27)
    assert line.expected_mfg_date is None
    assert line.unit_cost == 32.5


def test_pdf_failures_keep_existing_notes():
    cases = [
        (None, RuntimeError("quota"), "api_call_failed"),
        (_response('{"lines": [', finish=types.FinishReason.MAX_TOKENS), None, "response_truncated_at_max_tokens"),
        (_response("nope"), None, "parse_failed"),
        (_response(json.dumps(_wire_document(document_type="RECEIPT"))), None, "parse_failed"),
        (_response(json.dumps(_wire_document()), finish=types.FinishReason.RECITATION), None, "parse_failed"),
    ]
    for response, side_effect, note in cases:
        client = _mock_client(response, side_effect)
        with patch.object(llm_provider.genai, "Client", return_value=client):
            parsed = po_ingest.parse_po_document(b"%PDF", "application/pdf", "po.pdf")
        assert parsed.parse_failed is True, note
        assert parsed.notes == note
        assert parsed.lines == []

    client = _mock_client(side_effect=RuntimeError("quota exceeded"))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        parsed = po_ingest.parse_po_document(b"%PDF", "application/pdf", "po.pdf")
    assert parsed.raw_response == "api_call_failed: quota exceeded"


def test_csv_never_calls_model():
    with patch.object(llm_provider.genai, "Client") as client_cls:
        parsed = po_ingest.parse_po_document(b"product,qty\nBread,10\n", "text/csv", "po.csv")
    client_cls.assert_not_called()
    assert parsed.lines[0].qty == 10


# --------------------------------------------------------------------------
# Client selection: AI Studio vs Vertex AI
# --------------------------------------------------------------------------


def test_ai_studio_client_by_default():
    with patch.object(llm_provider.genai, "Client") as client_cls:
        llm_provider._genai_client()
    client_cls.assert_called_once()
    kwargs = client_cls.call_args.kwargs
    assert kwargs["vertexai"] is False and kwargs["api_key"] == "fake-key"
    assert kwargs["http_options"].timeout == 30_000


def test_vertex_client_when_flag_set(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "GOOGLE_GENAI_USE_VERTEXAI", True)
    monkeypatch.setattr(llm_provider.settings, "GEMINI_API_KEY", "")
    with patch.object(llm_provider.genai, "Client") as client_cls:
        llm_provider._genai_client()
    # ADC: no api_key passed.
    client_cls.assert_called_once()
    kwargs = client_cls.call_args.kwargs
    assert (kwargs["vertexai"], kwargs["project"], kwargs["location"]) == (True, "demo-project", "us-central1")
    assert "api_key" not in kwargs
    assert kwargs["http_options"].timeout == 30_000


def test_vertex_extraction_end_to_end(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "GOOGLE_GENAI_USE_VERTEXAI", True)
    client = _mock_client(_response(json.dumps(_wire_label())))
    with patch.object(llm_provider.genai, "Client", return_value=client) as client_cls:
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert client_cls.call_args.kwargs["vertexai"] is True
    assert "api_key" not in client_cls.call_args.kwargs
    assert extraction.overall_confidence == 0.92


def test_missing_ai_studio_key_degrades_without_calling_sdk(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "GEMINI_API_KEY", "")
    with patch.object(llm_provider.genai, "Client") as client_cls:
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    client_cls.assert_not_called()
    assert extraction.notes == "vlm_call_failed"
    assert "GEMINI_API_KEY not configured" in raw


# --------------------------------------------------------------------------
# Telemetry
# --------------------------------------------------------------------------


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.stats = []

    def emit(self, record):
        if hasattr(record, "llm_call"):
            self.stats.append(record.llm_call)


def test_every_call_logs_provider_model_latency_tokens():
    capture = _Capture()
    llm_provider.logger.addHandler(capture)
    try:
        ok = _mock_client(_response(json.dumps(_wire_label())))
        with patch.object(llm_provider.genai, "Client", return_value=ok):
            vlm.extract_label(b"x", "image/jpeg")
        boom = _mock_client(side_effect=RuntimeError("x"))
        with patch.object(llm_provider.genai, "Client", return_value=boom):
            vlm.extract_label(b"x", "image/jpeg")
    finally:
        llm_provider.logger.removeHandler(capture)

    assert len(capture.stats) == 2
    first, second = capture.stats
    assert first["provider"] == "gemini"
    assert first["model"] == "gemini-test-flash"
    assert first["input_tokens"] == 1200
    assert first["output_tokens"] == 180
    assert first["thinking_tokens"] == 40
    assert isinstance(first["latency_ms"], int) and first["latency_ms"] >= 0
    assert first["outcome"] == "ok"
    assert second["outcome"] == "vlm_call_failed"
