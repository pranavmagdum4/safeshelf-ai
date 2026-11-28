"""Model provider layer - the single vendor seam (CLAUDE.md hard rule 6).

"Which model, which key, which SDK" lives here and nowhere else. Feature
modules (vlm.py, po_ingest.py, compliance.py, root_cause_narration.py) call
the two helpers below and never import a vendor SDK themselves:

- extract_structured(): one file (image or PDF) + a prompt -> a value
  validated against a Pydantic schema. Used for label/pallet/barcode
  extraction and PDF document parsing. Never raises.
- generate_text(): plain text generation for RAG answers and root-cause
  narration. Raises GenerationUnavailable, which callers always catch.

LLM_PROVIDER selects the backend: "gemini" (default; google-genai SDK, AI
Studio key for dev or Vertex AI with ADC) or "anthropic" (the original
Claude path, kept as an option).

The model only extracts. Nothing here decides whether something is a
mismatch, safe, or approved - that stays deterministic in reconciliation.py
and friends.
"""

import base64
import logging
import re
import time
from typing import Any, Optional

import anthropic
from google import genai
from google.genai import types as genai_types
from pydantic import TypeAdapter, ValidationError

from app.config import settings

# Failure notes. These are the diagnostic strings the rest of the codebase
# already uses on a confidence-0.0 fallback extraction.
VLM_CALL_FAILED = "vlm_call_failed"
RESPONSE_TRUNCATED = "response_truncated_at_max_tokens"
PARSE_FAILED = "parse_failed"

logger = logging.getLogger("safeshelf.llm")
if not logger.handlers:
    # The app has no global logging config; make sure per-call telemetry is
    # visible under uvicorn without touching anything else.
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


class GenerationUnavailable(Exception):
    """Raised - and always caught by the caller - when a text generation
    call can't be produced for any reason: missing key, network/model
    failure, rate limit, truncation, safety block, or an empty response.
    Callers must degrade gracefully (a code-templated fallback for root-cause
    narration; a "couldn't answer" response for RAG); a model call is never a
    hard dependency for anything in this codebase.
    """


# --------------------------------------------------------------------------
# Telemetry
# --------------------------------------------------------------------------


def _log_call(
    *,
    op: str,
    provider: str,
    model: str,
    started: float,
    outcome: str,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    thinking_tokens: Optional[int] = None,
) -> None:
    stats = {
        "op": op,
        "provider": provider,
        "model": model,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens,
        "outcome": outcome,
    }
    logger.info(
        "llm_call " + " ".join(f"{k}={v}" for k, v in stats.items()),
        extra={"llm_call": stats},
    )


def _gemini_usage(response: Any) -> dict:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return {}
    return {
        "input_tokens": getattr(usage, "prompt_token_count", None),
        "output_tokens": getattr(usage, "candidates_token_count", None),
        "thinking_tokens": getattr(usage, "thoughts_token_count", None),
    }


def _anthropic_usage(response: Any) -> dict:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    return {
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
    }


# --------------------------------------------------------------------------
# Clients
# --------------------------------------------------------------------------


def _genai_client() -> genai.Client:
    """AI Studio (API key) by default; Vertex AI with Application Default
    Credentials when GOOGLE_GENAI_USE_VERTEXAI is set. vertexai is always
    passed explicitly so a stray shell env var can't silently flip modes.
    """
    if settings.GOOGLE_GENAI_USE_VERTEXAI:
        return genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT or None,
            location=settings.GOOGLE_CLOUD_LOCATION or None,
        )
    if not settings.GEMINI_API_KEY:
        raise GenerationUnavailable("GEMINI_API_KEY not configured")
    return genai.Client(vertexai=False, api_key=settings.GEMINI_API_KEY)


def _anthropic_client() -> anthropic.Anthropic:
    if not settings.ANTHROPIC_API_KEY:
        raise GenerationUnavailable("ANTHROPIC_API_KEY not configured")
    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)


# --------------------------------------------------------------------------
# Response helpers
# --------------------------------------------------------------------------


def _gemini_text(response: Any) -> str:
    """Concatenates the answer text parts of the first candidate, skipping
    thought parts. Never raises."""
    try:
        candidate = response.candidates[0]
        parts = candidate.content.parts or []
    except (AttributeError, IndexError, TypeError):
        return ""
    return "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))


def _gemini_finish(response: Any) -> tuple[Optional[Any], Optional[str]]:
    """(finish_reason, block_reason_name). block_reason is set when the
    prompt itself was blocked and no candidate came back."""
    feedback = getattr(response, "prompt_feedback", None)
    block = getattr(feedback, "block_reason", None) if feedback else None
    block_name = getattr(block, "name", None) if block else None
    candidates = getattr(response, "candidates", None) or []
    finish = getattr(candidates[0], "finish_reason", None) if candidates else None
    return finish, block_name


# Finish reasons that mean "the model completed normally".
_GEMINI_OK_FINISH = {None, genai_types.FinishReason.STOP, genai_types.FinishReason.FINISH_REASON_UNSPECIFIED}


def _strip_code_fences(text: str) -> str:
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return match.group(1) if match else text


def _validate(schema: Any, raw_text: str) -> Optional[Any]:
    """Validates raw JSON text against schema (a Pydantic model class or a
    typing form like list[Model]). None on any failure."""
    if not raw_text or not raw_text.strip():
        return None
    try:
        return TypeAdapter(schema).validate_json(_strip_code_fences(raw_text))
    except (ValidationError, ValueError):
        return None


# --------------------------------------------------------------------------
# Structured extraction (vision + documents)
# --------------------------------------------------------------------------


def extract_structured(
    file_bytes: bytes,
    mime_type: str,
    prompt: str,
    schema: Any,
    max_tokens: int,
) -> tuple[Optional[Any], str, Optional[str]]:
    """Sends one file plus a prompt to the configured VLM and validates the
    reply against `schema`.

    Returns (parsed, raw_text, failure_note):
      - parsed: a schema instance (or list of instances), or None on failure
      - raw_text: the model's raw reply, or a diagnostic string on a call failure
      - failure_note: None on success, else one of VLM_CALL_FAILED,
        RESPONSE_TRUNCATED, PARSE_FAILED

    Never raises.
    """
    if settings.LLM_PROVIDER == "anthropic":
        return _extract_structured_anthropic(file_bytes, mime_type, prompt, schema, max_tokens)
    return _extract_structured_gemini(file_bytes, mime_type, prompt, schema, max_tokens)


def _extract_structured_gemini(file_bytes, mime_type, prompt, schema, max_tokens):
    model = settings.VLM_MODEL
    started = time.perf_counter()
    try:
        client = _genai_client()
        config = genai_types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0,
            max_output_tokens=max_tokens,
            thinking_config=genai_types.ThinkingConfig(thinking_level=settings.GEMINI_THINKING_LEVEL),
        )
        response = client.models.generate_content(
            model=model,
            contents=[genai_types.Part.from_bytes(data=file_bytes, mime_type=mime_type), prompt],
            config=config,
        )
    except Exception as exc:  # network, auth, quota, SDK, bad config - never crash the caller
        _log_call(op="extract", provider="gemini", model=model, started=started, outcome=VLM_CALL_FAILED)
        return None, f"{VLM_CALL_FAILED}: {exc}", VLM_CALL_FAILED

    usage = _gemini_usage(response)
    raw_text = _gemini_text(response)
    finish, block_reason = _gemini_finish(response)

    if finish == genai_types.FinishReason.MAX_TOKENS:
        _log_call(op="extract", provider="gemini", model=model, started=started, outcome=RESPONSE_TRUNCATED, **usage)
        return None, raw_text, RESPONSE_TRUNCATED

    if block_reason or finish not in _GEMINI_OK_FINISH:
        # Safety / recitation / prohibited-content / other abnormal stop.
        # There is nothing trustworthy to parse; route to a human.
        reason = block_reason or getattr(finish, "name", str(finish))
        _log_call(op="extract", provider="gemini", model=model, started=started, outcome=f"blocked:{reason}", **usage)
        return None, raw_text or f"blocked: {reason}", PARSE_FAILED

    parsed = _validate(schema, raw_text)
    if parsed is None:
        _log_call(op="extract", provider="gemini", model=model, started=started, outcome=PARSE_FAILED, **usage)
        return None, raw_text, PARSE_FAILED

    _log_call(op="extract", provider="gemini", model=model, started=started, outcome="ok", **usage)
    return parsed, raw_text, None


def _extract_structured_anthropic(file_bytes, mime_type, prompt, schema, max_tokens):
    """The original Claude path. Claude has no response_schema here, so the
    JSON Schema is appended to the prompt and the reply is validated the
    same way as Gemini's."""
    model = settings.VLM_MODEL
    started = time.perf_counter()
    json_schema = TypeAdapter(schema).json_schema()
    instruction = (
        f"{prompt}\n\nReturn only valid JSON (no markdown, no prose) matching this JSON Schema:\n{json_schema}"
    )
    data_b64 = base64.standard_b64encode(file_bytes).decode("utf-8")
    block_type = "document" if mime_type == "application/pdf" else "image"

    try:
        client = _anthropic_client()
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": block_type, "source": {"type": "base64", "media_type": mime_type, "data": data_b64}},
                        {"type": "text", "text": instruction},
                    ],
                }
            ],
        )
        raw_text = next((block.text for block in response.content if block.type == "text"), "")
    except Exception as exc:
        _log_call(op="extract", provider="anthropic", model=model, started=started, outcome=VLM_CALL_FAILED)
        return None, f"{VLM_CALL_FAILED}: {exc}", VLM_CALL_FAILED

    usage = _anthropic_usage(response)
    if response.stop_reason == "max_tokens":
        _log_call(op="extract", provider="anthropic", model=model, started=started, outcome=RESPONSE_TRUNCATED, **usage)
        return None, raw_text, RESPONSE_TRUNCATED

    parsed = _validate(schema, raw_text)
    if parsed is None:
        _log_call(op="extract", provider="anthropic", model=model, started=started, outcome=PARSE_FAILED, **usage)
        return None, raw_text, PARSE_FAILED

    _log_call(op="extract", provider="anthropic", model=model, started=started, outcome="ok", **usage)
    return parsed, raw_text, None


# --------------------------------------------------------------------------
# Plain text generation (RAG + root-cause narration)
# --------------------------------------------------------------------------


def generate_text(prompt: str, *, system: str = None, max_tokens: int = 1024) -> str:
    """Low-volume by design: only ever called from an explicit,
    user-initiated action - never automatically, in a loop, on a schedule or
    at startup."""
    if settings.LLM_PROVIDER == "anthropic":
        return _generate_text_anthropic(prompt, system=system, max_tokens=max_tokens)
    return _generate_text_gemini(prompt, system=system, max_tokens=max_tokens)


def _generate_text_gemini(prompt: str, *, system: Optional[str], max_tokens: int) -> str:
    model = settings.RAG_MODEL
    started = time.perf_counter()
    try:
        client = _genai_client()
        config = genai_types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=max_tokens,
            thinking_config=genai_types.ThinkingConfig(thinking_level=settings.GEMINI_THINKING_LEVEL),
        )
        response = client.models.generate_content(model=model, contents=prompt, config=config)
    except GenerationUnavailable:
        _log_call(op="generate", provider="gemini", model=model, started=started, outcome="not_configured")
        raise
    except Exception as exc:
        _log_call(op="generate", provider="gemini", model=model, started=started, outcome="call_failed")
        raise GenerationUnavailable(f"gemini call failed: {exc}") from exc

    usage = _gemini_usage(response)
    finish, block_reason = _gemini_finish(response)
    if finish == genai_types.FinishReason.MAX_TOKENS:
        _log_call(op="generate", provider="gemini", model=model, started=started, outcome=RESPONSE_TRUNCATED, **usage)
        raise GenerationUnavailable("response truncated at max_tokens")
    if block_reason or finish not in _GEMINI_OK_FINISH:
        reason = block_reason or getattr(finish, "name", str(finish))
        _log_call(op="generate", provider="gemini", model=model, started=started, outcome=f"blocked:{reason}", **usage)
        raise GenerationUnavailable(f"response blocked: {reason}")

    text = _gemini_text(response)
    if not text.strip():
        _log_call(op="generate", provider="gemini", model=model, started=started, outcome="empty", **usage)
        raise GenerationUnavailable("empty response from model")

    _log_call(op="generate", provider="gemini", model=model, started=started, outcome="ok", **usage)
    return text.strip()


def _generate_text_anthropic(prompt: str, *, system: Optional[str], max_tokens: int) -> str:
    model = settings.RAG_MODEL
    started = time.perf_counter()
    try:
        client = _anthropic_client()
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system
        response = client.messages.create(**kwargs)
    except GenerationUnavailable:
        _log_call(op="generate", provider="anthropic", model=model, started=started, outcome="not_configured")
        raise
    except Exception as exc:  # network error, model error, SDK exception - never crash the caller
        _log_call(op="generate", provider="anthropic", model=model, started=started, outcome="call_failed")
        raise GenerationUnavailable(f"claude call failed: {exc}") from exc

    usage = _anthropic_usage(response)
    if response.stop_reason == "max_tokens":
        _log_call(op="generate", provider="anthropic", model=model, started=started, outcome=RESPONSE_TRUNCATED, **usage)
        raise GenerationUnavailable("response truncated at max_tokens")

    # content is a list of blocks; pick the first text block defensively.
    text = next((block.text for block in response.content if block.type == "text"), "")
    if not text or not text.strip():
        _log_call(op="generate", provider="anthropic", model=model, started=started, outcome="empty", **usage)
        raise GenerationUnavailable("empty response from model")

    _log_call(op="generate", provider="anthropic", model=model, started=started, outcome="ok", **usage)
    return text.strip()
