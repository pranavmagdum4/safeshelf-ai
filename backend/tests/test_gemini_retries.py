"""Timeout + bounded retry policy for the Gemini path (app.llm_provider).
The genai client is mocked and sleeps are captured, so nothing waits."""

import json
from unittest.mock import MagicMock, patch

import pytest
from google.genai import errors as genai_errors
from google.genai import types

from app import llm_provider, vlm
from app.llm_provider import GenerationUnavailable, generate_text


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    s = llm_provider.settings
    monkeypatch.setattr(s, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(s, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(s, "GOOGLE_GENAI_USE_VERTEXAI", False)
    monkeypatch.setattr(s, "GEMINI_TIMEOUT_SECONDS", 30.0)
    monkeypatch.setattr(s, "GEMINI_MAX_RETRIES", 3)
    monkeypatch.setattr(s, "GEMINI_RETRY_BASE_SECONDS", 2.0)


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(llm_provider, "_sleep", calls.append)
    return calls


def _api_error(code):
    cls = genai_errors.ClientError if code < 500 else genai_errors.ServerError
    return cls(code, {"error": {"code": code, "message": "test", "status": "X"}})


WIRE = {
    "product_name": "Taaza Toned Milk", "brand": "Amul", "batch_or_lot": "AMLK261126",
    "manufacturing_date": "2026-11-26", "expiry_or_use_by_date": "2026-11-30", "net_quantity": "500 ml",
    "barcode_digits": None, "confidence_expiry_or_use_by_date": 0.98, "confidence_manufacturing_date": 0.97,
    "confidence_batch_or_lot": 0.96, "confidence_product_name": 0.99, "overall_confidence": 0.96, "notes": None,
}


def _ok(text=json.dumps(WIRE)):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]),
                                    finish_reason=types.FinishReason.STOP)]
    )


def _client(*effects):
    client = MagicMock()
    client.models.generate_content.side_effect = list(effects)
    return client


def test_client_has_30s_timeout_and_sdk_retries_disabled():
    with patch.object(llm_provider.genai, "Client") as client_cls:
        llm_provider._genai_client()
    opts = client_cls.call_args.kwargs["http_options"]
    assert opts.timeout == 30_000  # milliseconds
    assert opts.retry_options.attempts == 1  # our loop is the only retry policy


@pytest.mark.parametrize("code", [429, 503])
def test_retries_transient_then_succeeds(code, sleeps):
    client = _client(_api_error(code), _api_error(code), _ok())
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert extraction.overall_confidence == 0.96
    assert client.models.generate_content.call_count == 3
    assert len(sleeps) == 2


def test_backoff_is_exponential_with_jitter_bounds(sleeps):
    client = _client(_api_error(503), _api_error(503), _api_error(503), _ok())
    with patch.object(llm_provider.genai, "Client", return_value=client):
        vlm.extract_label(b"x", "image/jpeg")
    # base 2s: retry n waits within [2*2^n / 2, 2*2^n]
    assert len(sleeps) == 3
    for n, waited in enumerate(sleeps):
        delay = 2.0 * 2**n
        assert delay / 2 <= waited <= delay


def test_exhausted_retries_fail_safely_to_review(sleeps):
    client = _client(*[_api_error(503)] * 4)
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    assert client.models.generate_content.call_count == 4  # 1 + 3 retries
    assert len(sleeps) == 3
    assert extraction.notes == "vlm_call_failed"
    assert extraction.overall_confidence == 0.0  # -> LOW_CONFIDENCE -> human review
    assert "503" in raw


@pytest.mark.parametrize(
    "exc", [_api_error(400), _api_error(403), _api_error(500), TimeoutError("read timed out")],
    ids=["400", "403", "500", "timeout"],
)
def test_non_retryable_errors_fail_immediately(exc, sleeps):
    client = _client(exc, _ok())
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert client.models.generate_content.call_count == 1
    assert sleeps == []
    assert extraction.notes == "vlm_call_failed"


def test_retry_count_is_configurable(monkeypatch, sleeps):
    monkeypatch.setattr(llm_provider.settings, "GEMINI_MAX_RETRIES", 0)
    client = _client(_api_error(429), _ok())
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extraction, _ = vlm.extract_label(b"x", "image/jpeg")
    assert client.models.generate_content.call_count == 1
    assert extraction.notes == "vlm_call_failed"


def test_pallet_and_pdf_paths_also_retry(sleeps):
    from app import po_ingest

    pallet = json.dumps([{**WIRE, "case_position": "center"}])
    client = _client(_api_error(503), _ok(pallet))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        extractions, _ = vlm.extract_labels_multi(b"x", "image/jpeg")
    assert extractions[0].case_position == "center"

    client = _client(*[_api_error(429)] * 4)
    with patch.object(llm_provider.genai, "Client", return_value=client):
        parsed = po_ingest.parse_po_document(b"%PDF", "application/pdf", "po.pdf")
    assert parsed.parse_failed and parsed.notes == "api_call_failed"


def test_generate_text_retries_then_raises_unavailable(sleeps):
    client = _client(_api_error(503), _ok("Grounded answer."))
    with patch.object(llm_provider.genai, "Client", return_value=client):
        assert generate_text("q") == "Grounded answer."

    client = _client(*[_api_error(429)] * 4)
    with patch.object(llm_provider.genai, "Client", return_value=client):
        with pytest.raises(GenerationUnavailable):
            generate_text("q")
    assert client.models.generate_content.call_count == 4


def test_attempts_are_logged(sleeps):
    import logging

    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    llm_provider.logger.addHandler(handler)
    try:
        client = _client(_api_error(503), _ok())
        with patch.object(llm_provider.genai, "Client", return_value=client):
            vlm.extract_label(b"x", "image/jpeg")
        client = _client(*[_api_error(503)] * 4)
        with patch.object(llm_provider.genai, "Client", return_value=client):
            vlm.extract_label(b"x", "image/jpeg")
    finally:
        llm_provider.logger.removeHandler(handler)

    calls = [r.llm_call for r in records if hasattr(r, "llm_call")]
    assert [(c["outcome"], c["attempts"]) for c in calls] == [("ok", 2), ("vlm_call_failed", 4)]
    assert sum(1 for r in records if r.getMessage().startswith("llm_retry")) == 1 + 3


# --------------------------------------------------------------------------
# Wall-clock deadline: a call that never returns is abandoned, not waited on.
# --------------------------------------------------------------------------

import threading  # noqa: E402
import time  # noqa: E402


@pytest.fixture
def hanging_client(monkeypatch):
    """A client whose call blocks until the test releases it (simulates the
    36-minute SYN_SENT hang seen live). Released at teardown so no thread
    outlives the test."""
    monkeypatch.setattr(llm_provider.settings, "GEMINI_TIMEOUT_SECONDS", 0.2)
    release = threading.Event()
    client = MagicMock()
    client.models.generate_content.side_effect = lambda **kwargs: release.wait(30) and _ok()
    yield client
    release.set()


def test_hanging_call_is_abandoned_at_the_deadline_and_fails_safely(hanging_client, sleeps):
    started = time.perf_counter()
    with patch.object(llm_provider.genai, "Client", return_value=hanging_client):
        extraction, raw = vlm.extract_label(b"x", "image/jpeg")
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0  # bounded by the 0.2 s deadline, not by the hang
    assert extraction.notes == "vlm_call_failed"
    assert extraction.overall_confidence == 0.0  # -> LOW_CONFIDENCE -> human review
    assert "wall-clock deadline" in raw
    assert hanging_client.models.generate_content.call_count == 1  # a deadline is not retried
    assert sleeps == []


def test_hanging_generate_text_raises_unavailable(hanging_client, sleeps):
    with patch.object(llm_provider.genai, "Client", return_value=hanging_client):
        with pytest.raises(GenerationUnavailable):
            generate_text("q")


def test_hanging_pdf_parse_fails_safely(hanging_client, sleeps):
    from app import po_ingest

    with patch.object(llm_provider.genai, "Client", return_value=hanging_client):
        parsed = po_ingest.parse_po_document(b"%PDF", "application/pdf", "po.pdf")
    assert parsed.parse_failed and parsed.notes == "api_call_failed"


def test_deadline_does_not_affect_fast_calls_or_swallow_errors(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "GEMINI_TIMEOUT_SECONDS", 5.0)
    assert llm_provider._run_with_deadline(lambda: 42, 5.0) == 42
    with pytest.raises(ValueError, match="boom"):
        llm_provider._run_with_deadline(lambda: (_ for _ in ()).throw(ValueError("boom")), 5.0)


def test_deadline_runs_each_attempt_in_a_fresh_daemon_thread():
    seen = []

    def call():
        seen.append((threading.current_thread().name, threading.current_thread().daemon))
        return "ok"

    llm_provider._run_with_deadline(call, 1.0)
    llm_provider._run_with_deadline(call, 1.0)
    assert seen == [("gemini-call", True), ("gemini-call", True)]
    assert threading.current_thread() is threading.main_thread()
