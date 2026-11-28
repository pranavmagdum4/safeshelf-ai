from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from google.genai import types as genai_types

from app import llm_provider
from app.llm_provider import GenerationUnavailable, generate_text


@pytest.fixture(autouse=True)
def _anthropic_provider(monkeypatch):
    # These tests cover the Anthropic option; Gemini is covered in test_vlm_gemini.py.
    monkeypatch.setattr(llm_provider.settings, "LLM_PROVIDER", "anthropic")


def _fake_response(text="A generated response.", stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)])


def test_raises_when_api_key_missing(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "")
    with pytest.raises(GenerationUnavailable):
        generate_text("test prompt")


def test_returns_stripped_text_on_success(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "fake-key")
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _fake_response("  A generated response.  ")

    with patch.object(llm_provider.anthropic, "Anthropic", return_value=mock_client):
        result = generate_text("test prompt")

    assert result == "A generated response."


def test_raises_on_truncated_response(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "fake-key")
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _fake_response(stop_reason="max_tokens")

    with patch.object(llm_provider.anthropic, "Anthropic", return_value=mock_client):
        with pytest.raises(GenerationUnavailable):
            generate_text("test prompt")


def test_raises_on_empty_text(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "fake-key")
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _fake_response("")

    with patch.object(llm_provider.anthropic, "Anthropic", return_value=mock_client):
        with pytest.raises(GenerationUnavailable):
            generate_text("test prompt")


def test_raises_on_sdk_exception(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "fake-key")
    mock_client = MagicMock()
    mock_client.messages.create.side_effect = RuntimeError("network error")

    with patch.object(llm_provider.anthropic, "Anthropic", return_value=mock_client):
        with pytest.raises(GenerationUnavailable):
            generate_text("test prompt")


def test_no_text_block_in_content_raises_unavailable(monkeypatch):
    # Defensive: a response with no text-type block at all (shouldn't
    # normally happen for a plain generation call, but must still degrade).
    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "fake-key")
    mock_client = MagicMock()
    mock_client.messages.create.return_value = SimpleNamespace(stop_reason="end_turn", content=[])

    with patch.object(llm_provider.anthropic, "Anthropic", return_value=mock_client):
        with pytest.raises(GenerationUnavailable):
            generate_text("test prompt")


# --------------------------------------------------------------------------
# Gemini (default provider). Each test switches LLM_PROVIDER back to gemini,
# overriding the file-level anthropic fixture.
# --------------------------------------------------------------------------

@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm_provider.settings, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(llm_provider.settings, "GOOGLE_GENAI_USE_VERTEXAI", False)
    monkeypatch.setattr(llm_provider.settings, "RAG_MODEL", "gemini-test-flash")


def _gemini_response(text="A generated response.", finish=genai_types.FinishReason.STOP):
    parts = [genai_types.Part(text=text)] if text is not None else []
    return genai_types.GenerateContentResponse(
        candidates=[genai_types.Candidate(content=genai_types.Content(role="model", parts=parts), finish_reason=finish)]
    )


def _gemini_client(response=None, side_effect=None):
    client = MagicMock()
    if side_effect is not None:
        client.models.generate_content.side_effect = side_effect
    else:
        client.models.generate_content.return_value = response
    return client


def test_default_provider_is_gemini():
    from app.config import Settings

    assert Settings.model_fields["LLM_PROVIDER"].default == "gemini"
    assert Settings.model_fields["VLM_MODEL"].default.startswith("gemini-")
    assert Settings.model_fields["RAG_MODEL"].default.startswith("gemini-")


def test_gemini_generate_text_success_passes_system_and_limits(gemini):
    client = _gemini_client(_gemini_response("  Grounded answer.  "))
    with patch.object(llm_provider.genai, "Client", return_value=client), patch.object(
        llm_provider.anthropic, "Anthropic"
    ) as anthropic_cls:
        result = generate_text("question", system="be grounded", max_tokens=512)

    assert result == "Grounded answer."
    anthropic_cls.assert_not_called()
    kwargs = client.models.generate_content.call_args.kwargs
    assert kwargs["model"] == "gemini-test-flash"
    assert kwargs["contents"] == "question"
    assert kwargs["config"].system_instruction == "be grounded"
    assert kwargs["config"].max_output_tokens == 512


def test_gemini_generate_text_missing_key(gemini, monkeypatch):
    monkeypatch.setattr(llm_provider.settings, "GEMINI_API_KEY", "")
    with patch.object(llm_provider.genai, "Client") as client_cls:
        with pytest.raises(GenerationUnavailable):
            generate_text("q")
    client_cls.assert_not_called()


@pytest.mark.parametrize(
    "response,side_effect",
    [
        (_gemini_response("partial", finish=genai_types.FinishReason.MAX_TOKENS), None),
        (_gemini_response("", finish=genai_types.FinishReason.STOP), None),
        (_gemini_response(None, finish=genai_types.FinishReason.SAFETY), None),
        (None, RuntimeError("429 RESOURCE_EXHAUSTED")),
    ],
    ids=["truncated", "empty", "safety", "exception"],
)
def test_gemini_generate_text_failures_raise_unavailable(gemini, response, side_effect):
    client = _gemini_client(response, side_effect)
    with patch.object(llm_provider.genai, "Client", return_value=client):
        with pytest.raises(GenerationUnavailable):
            generate_text("q")


# --------------------------------------------------------------------------
# Anthropic option for extract_structured stays working.
# --------------------------------------------------------------------------


def test_anthropic_extract_structured_validates_against_schema(monkeypatch):
    from pydantic import BaseModel

    class Wire(BaseModel):
        value: str
        confidence: float

    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "fake-key")
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _fake_response('```json\n{"value": "x", "confidence": 0.9}\n```')
    with patch.object(llm_provider.anthropic, "Anthropic", return_value=mock_client), patch.object(
        llm_provider.genai, "Client"
    ) as genai_cls:
        parsed, raw, failure = llm_provider.extract_structured(b"%PDF", "application/pdf", "prompt", Wire, 100)

    genai_cls.assert_not_called()
    assert failure is None and parsed.value == "x"
    content = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert content[0]["type"] == "document"
    assert "JSON Schema" in content[1]["text"]


@pytest.mark.parametrize(
    "response,side_effect,note",
    [
        (_fake_response("{", stop_reason="max_tokens"), None, "response_truncated_at_max_tokens"),
        (_fake_response("not json"), None, "parse_failed"),
        (None, RuntimeError("boom"), "vlm_call_failed"),
    ],
)
def test_anthropic_extract_structured_failures(monkeypatch, response, side_effect, note):
    from pydantic import BaseModel

    class Wire(BaseModel):
        value: str

    monkeypatch.setattr(llm_provider.settings, "ANTHROPIC_API_KEY", "fake-key")
    mock_client = MagicMock()
    if side_effect:
        mock_client.messages.create.side_effect = side_effect
    else:
        mock_client.messages.create.return_value = response
    with patch.object(llm_provider.anthropic, "Anthropic", return_value=mock_client):
        parsed, _, failure = llm_provider.extract_structured(b"x", "image/jpeg", "p", Wire, 100)
    assert parsed is None and failure == note
