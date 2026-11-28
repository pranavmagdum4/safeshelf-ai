from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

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
