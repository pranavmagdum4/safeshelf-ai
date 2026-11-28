import base64
import json
import re
from datetime import date
from typing import Optional

import anthropic
from pydantic import BaseModel, Field, ValidationError

from app import gs1
from app.config import settings

EXTRACTION_PROMPT = """You are a precise label-extraction engine for food/grocery packaging in India.
Extract ONLY what is visibly printed on the label in this image. Do not guess.

Return a SINGLE valid JSON object and nothing else (no markdown, no prose):
{
  "product_name": string | null,
  "brand": string | null,
  "batch_or_lot": string | null,
  "manufacturing_date": "YYYY-MM-DD" | null,
  "expiry_or_use_by_date": "YYYY-MM-DD" | null,
  "net_quantity": string | null,
  "barcode_digits": string | null,
  "field_confidence": {
     "expiry_or_use_by_date": 0.0-1.0,
     "manufacturing_date": 0.0-1.0,
     "batch_or_lot": 0.0-1.0,
     "product_name": 0.0-1.0
  },
  "overall_confidence": 0.0-1.0,
  "notes": string | null
}

Rules:
- Indian dates are DD/MM/YYYY. Interpret "10/11/2025" as 10 November 2025.
- Handle formats like "USE BY 10 NOV 2025", "EXP 11/26" (=> 2026-11 last day unclear => set day if printed else null with lower confidence), "MFG 05/2025".
- If a label says "BEST BEFORE N MONTHS FROM MFG/PKD" and a mfg date is visible, COMPUTE expiry = mfg + N months and set expiry_or_use_by_date; note the computation in "notes" and lower confidence to <=0.8.
- If a field is unreadable or absent, use null and set its confidence low. NEVER invent a date.
- overall_confidence should reflect the worst of the safety-critical fields (expiry, product identity).
"""

ALLOWED_MEDIA_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


class FieldConfidence(BaseModel):
    expiry_or_use_by_date: float = 0.0
    manufacturing_date: float = 0.0
    batch_or_lot: float = 0.0
    product_name: float = 0.0


class VLMExtraction(BaseModel):
    product_name: Optional[str] = None
    brand: Optional[str] = None
    batch_or_lot: Optional[str] = None
    manufacturing_date: Optional[date] = None
    expiry_or_use_by_date: Optional[date] = None
    net_quantity: Optional[str] = None
    barcode_digits: Optional[str] = None
    field_confidence: FieldConfidence = Field(default_factory=FieldConfidence)
    overall_confidence: float = 0.0
    notes: Optional[str] = None
    # Phase 12 (multi-case scanning only): coarse position in the photo,
    # e.g. "top-left", "center". Always None for single-case extractions.
    case_position: Optional[str] = None


def _empty_fallback(notes: str) -> VLMExtraction:
    return VLMExtraction(overall_confidence=0.0, notes=notes)


def _strip_code_fences(text: str) -> str:
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return match.group(1) if match else text


def extract_label(image_bytes: bytes, media_type: str) -> tuple[VLMExtraction, str]:
    """Calls Claude vision on the label image. Never raises: any API, parse,
    or validation failure returns a low-confidence empty extraction so the
    scan always routes to human review instead of crashing or hallucinating.
    """
    if media_type not in ALLOWED_MEDIA_TYPES:
        media_type = "image/jpeg"

    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    image_b64 = base64.standard_b64encode(image_bytes).decode("utf-8")

    try:
        response = client.messages.create(
            model=settings.VLM_MODEL,
            # Headroom for cartons that prompt a long "notes" field (e.g.
            # multi-label ambiguity) plus any model reasoning tokens before
            # the JSON text block - 1024 was observed truncating mid-JSON.
            max_tokens=4096,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": media_type, "data": image_b64},
                        },
                        {"type": "text", "text": EXTRACTION_PROMPT},
                    ],
                }
            ],
        )
        raw_text = next((block.text for block in response.content if block.type == "text"), "")
    except Exception as exc:
        raw_text = f"vlm_call_failed: {exc}"
        return _empty_fallback("vlm_call_failed"), raw_text

    if response.stop_reason == "max_tokens":
        # Response was cut off mid-generation - the JSON is almost certainly
        # incomplete. Distinguish this from a genuine parse failure so it's
        # diagnosable later, and never try to parse known-truncated text.
        return _empty_fallback("response_truncated_at_max_tokens"), raw_text

    try:
        cleaned = _strip_code_fences(raw_text)
        data = json.loads(cleaned)
        extraction = VLMExtraction.model_validate(data)
    except (json.JSONDecodeError, ValidationError):
        return _empty_fallback("parse_failed"), raw_text

    return extraction, raw_text


MULTI_EXTRACTION_PROMPT = """You are a precise label-extraction engine for food/grocery packaging in India.
This photo may show MULTIPLE distinct product cases/labels (e.g. a stacked pallet or a shelf of cartons).
Identify EVERY distinct case/label visible and extract each one separately. Do not guess.

Return a SINGLE valid JSON ARRAY and nothing else (no markdown, no prose) - one object per distinct case:
[
  {
    "case_position": string,
    "product_name": string | null,
    "brand": string | null,
    "batch_or_lot": string | null,
    "manufacturing_date": "YYYY-MM-DD" | null,
    "expiry_or_use_by_date": "YYYY-MM-DD" | null,
    "net_quantity": string | null,
    "barcode_digits": string | null,
    "field_confidence": {
       "expiry_or_use_by_date": 0.0-1.0,
       "manufacturing_date": 0.0-1.0,
       "batch_or_lot": 0.0-1.0,
       "product_name": 0.0-1.0
    },
    "overall_confidence": 0.0-1.0,
    "notes": string | null
  }
]

Rules:
- "case_position" is a coarse description of where this case sits in the photo, e.g. "top-left",
  "center", "bottom-right".
- Identify EVERY distinct case. If only one case is visible, return an array of exactly one object.
- NEVER merge two distinct cases into a single entry, and NEVER invent a case that isn't visibly present.
- If a case's label is unreadable or ambiguous, STILL include it as its own array entry with null fields
  and low overall_confidence - never silently drop an unreadable case. A missing row in the results is
  worse than a flagged one; that case must still route to human review, not vanish.
- Indian dates are DD/MM/YYYY. Interpret "10/11/2025" as 10 November 2025.
- Handle formats like "USE BY 10 NOV 2025", "EXP 11/26", "MFG 05/2025".
- If a label says "BEST BEFORE N MONTHS FROM MFG/PKD" and a mfg date is visible, COMPUTE expiry = mfg + N
  months for that case, note the computation in "notes", and lower confidence to <=0.8.
- NEVER invent a date, SKU, brand, or case for any entry.
"""


def extract_labels_multi(image_bytes: bytes, media_type: str) -> tuple[list[VLMExtraction], str]:
    """Like extract_label, but identifies every distinct case in one photo
    (Phase 12). Never raises: any API, parse, or validation failure returns a
    single-item list containing a low-confidence empty extraction, so the
    whole group still routes to review instead of vanishing.
    """
    if media_type not in ALLOWED_MEDIA_TYPES:
        media_type = "image/jpeg"

    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    image_b64 = base64.standard_b64encode(image_bytes).decode("utf-8")

    try:
        response = client.messages.create(
            model=settings.VLM_MODEL,
            max_tokens=settings.VLM_MULTI_MAX_TOKENS,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": media_type, "data": image_b64},
                        },
                        {"type": "text", "text": MULTI_EXTRACTION_PROMPT},
                    ],
                }
            ],
        )
        raw_text = next((block.text for block in response.content if block.type == "text"), "")
    except Exception as exc:
        raw_text = f"vlm_call_failed: {exc}"
        return [_empty_fallback("vlm_call_failed")], raw_text

    if response.stop_reason == "max_tokens":
        return [_empty_fallback("response_truncated_at_max_tokens")], raw_text

    try:
        cleaned = _strip_code_fences(raw_text)
        data = json.loads(cleaned)
        if not isinstance(data, list) or not data:
            raise ValueError("expected a non-empty JSON array")
        extractions = [VLMExtraction.model_validate(item) for item in data]
    except (json.JSONDecodeError, ValidationError, ValueError):
        return [_empty_fallback("parse_failed")], raw_text

    return extractions, raw_text


BARCODE_EXTRACTION_PROMPT = """You are reading a GS1-128 case barcode printed on food/grocery packaging in India.
Below or beside the barcode there is usually a Human-Readable Interpretation (HRI) line that prints each
GS1 Application Identifier in parentheses followed by its value, e.g. "(01)00614141007349(17)261231(10)ABC123".

Return a SINGLE valid JSON object and nothing else (no markdown, no prose):
{
  "ai_text": string | null,
  "confidence": 0.0-1.0,
  "notes": string | null
}

Rules:
- "ai_text" must be the AI groups transcribed EXACTLY as printed, each as "(NN)value", concatenated with
  no extra spaces, e.g. "(01)00614141007349(17)261231(10)ABC123". Only include AIs you can actually
  read: (01) GTIN-14 (14 digits), (17) expiry date YYMMDD (6 digits), (10) batch/lot (alphanumeric).
- If the barcode/HRI line is unreadable, absent, or only partially legible, set ai_text to null (or
  include only the AIs you could actually read) and set confidence to reflect how much you could make out.
- NEVER invent digits or a batch value that isn't legibly printed.
"""


def _gs1_stream_from_ai_text(ai_text: str) -> str:
    """Converts a bracketed "(NN)value(NN)value" transcription (what's
    actually printed on a label's HRI line, and what the model is asked to
    transcribe) into the flat element string app.gs1.parse_gs1 expects,
    inserting the real FNC1 separator after a variable-length field (AI 10)
    that isn't the last one - mirroring what a barcode scanner's own decode
    would emit.
    """
    pairs = re.findall(r"\((\d{2})\)([^(]*)", ai_text)
    parts = []
    for idx, (ai, value) in enumerate(pairs):
        parts.append(ai + value)
        is_last = idx == len(pairs) - 1
        if ai == gs1.BATCH_AI and not is_last:
            parts.append(gs1.FNC1)
    return "".join(parts)


def extract_barcode_gs1(image_bytes: bytes, media_type: str) -> tuple[VLMExtraction, str]:
    """BARCODE_GS1 entry method (Phase 13): reads a case barcode's
    human-readable AI text via a dedicated prompt, then runs it through the
    pure app.gs1.parse_gs1 to populate expiry/batch/gtin. Confidence is 0.95
    when AI 17 (expiry) parses, per SPEC; otherwise falls back to whatever
    read confidence the model itself reported. Never raises - any API,
    parse, or truncation failure degrades to a low-confidence empty
    extraction, same discipline as extract_label.
    """
    if media_type not in ALLOWED_MEDIA_TYPES:
        media_type = "image/jpeg"

    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    image_b64 = base64.standard_b64encode(image_bytes).decode("utf-8")

    try:
        response = client.messages.create(
            model=settings.VLM_MODEL,
            max_tokens=1024,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": media_type, "data": image_b64},
                        },
                        {"type": "text", "text": BARCODE_EXTRACTION_PROMPT},
                    ],
                }
            ],
        )
        raw_text = next((block.text for block in response.content if block.type == "text"), "")
    except Exception as exc:
        return _empty_fallback("vlm_call_failed"), f"vlm_call_failed: {exc}"

    if response.stop_reason == "max_tokens":
        return _empty_fallback("response_truncated_at_max_tokens"), raw_text

    try:
        cleaned = _strip_code_fences(raw_text)
        data = json.loads(cleaned)
        ai_text = data.get("ai_text")
        read_confidence = float(data.get("confidence") or 0.0)
        notes = data.get("notes")
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
        return _empty_fallback("parse_failed"), raw_text

    if not ai_text:
        return VLMExtraction(overall_confidence=read_confidence, notes=notes or "barcode unreadable"), raw_text

    parsed = gs1.parse_gs1(_gs1_stream_from_ai_text(ai_text))
    confidence = 0.95 if "expiry_date" in parsed else read_confidence

    extraction = VLMExtraction(
        barcode_digits=parsed.get("gtin"),
        batch_or_lot=parsed.get("batch"),
        expiry_or_use_by_date=parsed.get("expiry_date"),
        overall_confidence=confidence,
        notes=notes,
    )
    return extraction, raw_text
