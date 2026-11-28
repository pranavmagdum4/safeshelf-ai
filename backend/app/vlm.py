import re
from datetime import date
from typing import Optional

from pydantic import BaseModel, Field, ValidationError

from app import gs1
from app.config import settings
from app.llm_provider import PARSE_FAILED, extract_structured

EXTRACTION_PROMPT = """You are a precise label-extraction engine for food/grocery packaging in India.
Extract ONLY what is visibly printed on the label in this image. Do not guess.
Dates are ISO "YYYY-MM-DD". Confidences are 0.0-1.0.

Rules:
- Indian dates are DD/MM/YYYY. Interpret "10/11/2025" as 10 November 2025.
- Handle formats like "USE BY 10 NOV 2025", "EXP 11/26" (=> 2026-11 last day unclear => set day if printed else null with lower confidence), "MFG 05/2025".
- If a label says "BEST BEFORE N MONTHS FROM MFG/PKD" and a mfg date is clearly printed, COMPUTE expiry = mfg + N months and set expiry_or_use_by_date; note the computation in "notes" and lower confidence to <=0.8.
- If a field is unreadable or absent, use null and set its confidence low. NEVER invent a date.
- LEGIBILITY: if a field is not clearly legible, return null for it and give it a low confidence.
  NEVER infer, guess or "complete" a year, date or batch from partial characters, blur, context,
  other fields, or what is typical - a null that a human fills in is always better than a plausible guess.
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
    # Fields blanked by apply_field_confidence_guard(), by API name
    # ("expiry", "mfg", "batch", "sku_text"). Set by code, never by the model.
    unverified_fields: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Wire schemas: what the model is constrained to return (response_schema).
# Flat (no nested objects), dates as plain strings, no defaults, so every
# field is required-but-nullable. They are mapped into VLMExtraction - the
# only shape downstream code sees - and validated exactly as before, so a
# malformed date still fails validation and routes to review.
# --------------------------------------------------------------------------


class _WireLabel(BaseModel):
    product_name: Optional[str]
    brand: Optional[str]
    batch_or_lot: Optional[str]
    manufacturing_date: Optional[str] = Field(description="YYYY-MM-DD or null")
    expiry_or_use_by_date: Optional[str] = Field(description="YYYY-MM-DD or null")
    net_quantity: Optional[str]
    barcode_digits: Optional[str]
    confidence_expiry_or_use_by_date: float = Field(description="0.0-1.0")
    confidence_manufacturing_date: float = Field(description="0.0-1.0")
    confidence_batch_or_lot: float = Field(description="0.0-1.0")
    confidence_product_name: float = Field(description="0.0-1.0")
    overall_confidence: float = Field(description="0.0-1.0; the worst of the safety-critical fields")
    notes: Optional[str]


class _WireCase(_WireLabel):
    case_position: str = Field(description='coarse position in the photo, e.g. "top-left", "center"')


class _WireBarcode(BaseModel):
    ai_text: Optional[str] = Field(description='AI groups exactly as printed, e.g. "(01)00614141007349(17)261231(10)ABC123"')
    confidence: float = Field(description="0.0-1.0")
    notes: Optional[str]


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    return value if value is None or value.strip() else None


def _wire_to_extraction_dict(wire: _WireLabel) -> dict:
    data = {
        "product_name": wire.product_name,
        "brand": wire.brand,
        "batch_or_lot": wire.batch_or_lot,
        "manufacturing_date": _blank_to_none(wire.manufacturing_date),
        "expiry_or_use_by_date": _blank_to_none(wire.expiry_or_use_by_date),
        "net_quantity": wire.net_quantity,
        "barcode_digits": wire.barcode_digits,
        "field_confidence": {
            "expiry_or_use_by_date": wire.confidence_expiry_or_use_by_date,
            "manufacturing_date": wire.confidence_manufacturing_date,
            "batch_or_lot": wire.confidence_batch_or_lot,
            "product_name": wire.confidence_product_name,
        },
        "overall_confidence": wire.overall_confidence,
        "notes": wire.notes,
    }
    if isinstance(wire, _WireCase):
        data["case_position"] = wire.case_position
    return data


def _empty_fallback(notes: str) -> VLMExtraction:
    return apply_field_confidence_guard(VLMExtraction(overall_confidence=0.0, notes=notes))


# Model-read field -> the name the API/ScanEvent/review screen use for it.
GUARDED_FIELDS = {
    "expiry_or_use_by_date": "expiry",
    "manufacturing_date": "mfg",
    "batch_or_lot": "batch",
    "product_name": "sku_text",
}


def apply_field_confidence_guard(extraction: VLMExtraction) -> VLMExtraction:
    """Deterministic: any guarded field whose field_confidence is below
    FIELD_CONFIDENCE_MIN is set to None and listed in unverified_fields, so
    no low-confidence model value is ever pre-filled for a reviewer. The
    original value stays only in the raw model response (ScanEvent.vlm_raw).
    Not applied to the GS1 path, whose values come from the deterministic
    parser rather than from model reading.
    """
    unverified = []
    updates = {}
    for field, api_name in GUARDED_FIELDS.items():
        if getattr(extraction.field_confidence, field) < settings.FIELD_CONFIDENCE_MIN:
            updates[field] = None
            unverified.append(api_name)
    return extraction.model_copy(update={**updates, "unverified_fields": unverified})


def extract_label(image_bytes: bytes, media_type: str) -> tuple[VLMExtraction, str]:
    """Runs the configured vision model on the label image. Never raises:
    any API, parse, or validation failure returns a low-confidence empty
    extraction so the scan always routes to human review instead of crashing
    or hallucinating.
    """
    if media_type not in ALLOWED_MEDIA_TYPES:
        media_type = "image/jpeg"

    # Headroom for cartons that prompt a long "notes" field (e.g. multi-label
    # ambiguity) plus any model reasoning tokens - 1024 was observed
    # truncating mid-JSON.
    parsed, raw_text, failure = extract_structured(image_bytes, media_type, EXTRACTION_PROMPT, _WireLabel, 4096)
    if failure:
        return _empty_fallback(failure), raw_text

    try:
        extraction = VLMExtraction.model_validate(_wire_to_extraction_dict(parsed))
    except ValidationError:
        return _empty_fallback(PARSE_FAILED), raw_text

    return apply_field_confidence_guard(extraction), raw_text


MULTI_EXTRACTION_PROMPT = """You are a precise label-extraction engine for food/grocery packaging in India.
This photo may show MULTIPLE distinct product cases/labels (e.g. a stacked pallet or a shelf of cartons).
Identify EVERY distinct case/label visible and extract each one separately. Do not guess.
Return one entry per distinct case. Dates are ISO "YYYY-MM-DD". Confidences are 0.0-1.0.

Rules:
- "case_position" is a coarse description of where this case sits in the photo, e.g. "top-left",
  "center", "bottom-right".
- Identify EVERY distinct case. If only one case is visible, return exactly one entry.
- NEVER merge two distinct cases into a single entry, and NEVER invent a case that isn't visibly present.
- If a case's label is unreadable or ambiguous, STILL include it as its own entry with null fields
  and low overall_confidence - never silently drop an unreadable case. A missing row in the results is
  worse than a flagged one; that case must still route to human review, not vanish.
- Indian dates are DD/MM/YYYY. Interpret "10/11/2025" as 10 November 2025.
- Handle formats like "USE BY 10 NOV 2025", "EXP 11/26", "MFG 05/2025".
- If a label says "BEST BEFORE N MONTHS FROM MFG/PKD" and a mfg date is clearly printed, COMPUTE expiry = mfg + N
  months for that case, note the computation in "notes", and lower confidence to <=0.8.
- NEVER invent a date, SKU, brand, or case for any entry.
- LEGIBILITY: if a field is not clearly legible, return null for it and give it a low confidence.
  NEVER infer, guess or "complete" a year, date or batch from partial characters, blur, context,
  other fields, or what is typical - a null that a human fills in is always better than a plausible guess.
"""


def extract_labels_multi(image_bytes: bytes, media_type: str) -> tuple[list[VLMExtraction], str]:
    """Like extract_label, but identifies every distinct case in one photo
    (Phase 12). Never raises: any API, parse, or validation failure returns a
    single-item list containing a low-confidence empty extraction, so the
    whole group still routes to review instead of vanishing.
    """
    if media_type not in ALLOWED_MEDIA_TYPES:
        media_type = "image/jpeg"

    parsed, raw_text, failure = extract_structured(
        image_bytes, media_type, MULTI_EXTRACTION_PROMPT, list[_WireCase], settings.VLM_MULTI_MAX_TOKENS
    )
    if failure:
        return [_empty_fallback(failure)], raw_text

    if not parsed:
        # An empty array means "no cases" - never treat that as success.
        return [_empty_fallback(PARSE_FAILED)], raw_text

    try:
        extractions = [VLMExtraction.model_validate(_wire_to_extraction_dict(item)) for item in parsed]
    except ValidationError:
        return [_empty_fallback(PARSE_FAILED)], raw_text

    return [apply_field_confidence_guard(e) for e in extractions], raw_text


BARCODE_EXTRACTION_PROMPT = """You are reading a GS1-128 case barcode printed on food/grocery packaging in India.
Below or beside the barcode there is usually a Human-Readable Interpretation (HRI) line that prints each
GS1 Application Identifier in parentheses followed by its value, e.g. "(01)00614141007349(17)261231(10)ABC123".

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

    parsed, raw_text, failure = extract_structured(
        image_bytes, media_type, BARCODE_EXTRACTION_PROMPT, _WireBarcode, 1024
    )
    if failure:
        return _empty_fallback(failure), raw_text

    ai_text = parsed.ai_text
    read_confidence = float(parsed.confidence or 0.0)
    notes = parsed.notes

    if not ai_text:
        return VLMExtraction(overall_confidence=read_confidence, notes=notes or "barcode unreadable"), raw_text

    # Deterministic: the model only transcribes; parsing is pure code.
    parsed_gs1 = gs1.parse_gs1(_gs1_stream_from_ai_text(ai_text))
    confidence = 0.95 if "expiry_date" in parsed_gs1 else read_confidence

    extraction = VLMExtraction(
        barcode_digits=parsed_gs1.get("gtin"),
        batch_or_lot=parsed_gs1.get("batch"),
        expiry_or_use_by_date=parsed_gs1.get("expiry_date"),
        overall_confidence=confidence,
        notes=notes,
    )
    return extraction, raw_text
