"""Model provider layer (Phase 24, refactored Phase 25).

"Which model, which key" lives here - never hard-coded in feature logic
(CLAUDE.md's Tech stack convention). Originally scoped for Gemini (Phase
24), but the Gemini free tier never worked for this account (quota stuck at
0 across two separate keys/projects) - Phase 25 drops Gemini entirely and
uses Claude (Anthropic) as the generation backend instead, reusing the same
ANTHROPIC_API_KEY and anthropic SDK already used for Vision (app/vlm.py),
just a small/fast, inexpensive model (settings.RAG_MODEL) for plain text
generation rather than vision extraction - the two are billed and
configured independently.

Two callers: app/root_cause_narration.py (Phase 24, optional plain-English
narration) and app/compliance.py (Phase 25, RAG-grounded generation) - both
go through generate_text() below, never call the anthropic SDK directly.

Low-volume by design: this is only ever called from an explicit,
user-initiated action (logging a complaint, or a supervisor clicking "Ask"
on the compliance screen) - never automatically, never in a loop, never on
a schedule or at startup.
"""

import anthropic

from app.config import settings


class GenerationUnavailable(Exception):
    """Raised - and always caught by the caller - when a text generation
    call can't be produced for any reason: missing key, network/model
    failure, rate limit, truncation, or an empty response. Callers must
    degrade gracefully (a code-templated fallback for root-cause narration;
    a "couldn't answer" response for RAG); a model call is never a hard
    dependency for anything in this codebase.
    """


def generate_text(prompt: str, *, system: str = None, max_tokens: int = 1024) -> str:
    if not settings.ANTHROPIC_API_KEY:
        raise GenerationUnavailable("ANTHROPIC_API_KEY not configured")

    try:
        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
        kwargs = {
            "model": settings.RAG_MODEL,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system
        response = client.messages.create(**kwargs)
    except Exception as exc:  # network error, model error, SDK exception - never crash the caller
        raise GenerationUnavailable(f"claude call failed: {exc}") from exc

    if response.stop_reason == "max_tokens":
        raise GenerationUnavailable("response truncated at max_tokens")

    # Same envelope-parsing discipline already used for Vision (app/vlm.py):
    # content is a list of blocks: text blocks only expected here (no
    # thinking/tool-use blocks for a plain generation call), but pick the
    # first text block defensively rather than assume content[0].
    text = next((block.text for block in response.content if block.type == "text"), "")

    if not text or not text.strip():
        raise GenerationUnavailable("empty response from model")

    return text.strip()
