import base64
import csv
import difflib
import io
import json
import re
from datetime import date, datetime
from typing import Optional

import anthropic
from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session, select

from app.config import settings
from app.models import DocumentType, POLine, POSource, POStatus, Product, PurchaseOrder, Supplier
from app.reconciliation import FLAG_SEVERITY, FlagCode

DOCUMENT_PARSE_PROMPT = """You are a precise document-extraction engine for purchase orders, invoices,
delivery challans, and ASNs used in Indian FMCG retail receiving.

First classify what kind of document this is, then extract identity and line-item data.

Return a SINGLE valid JSON object and nothing else (no markdown, no prose):
{
  "document_type": "PO" | "INVOICE" | "DELIVERY_CHALLAN" | "ASN" | "UNKNOWN",
  "po_number": string | null,
  "supplier_name": string | null,
  "expected_delivery_date": "YYYY-MM-DD" | null,
  "lines": [
    {
      "product_text": string,
      "qty": integer | null,
      "expected_batch": string | null,
      "expected_mfg_date": "YYYY-MM-DD" | null,
      "expected_expiry_date": "YYYY-MM-DD" | null,
      "unit_cost": number | null,
      "confidence": 0.0-1.0
    }
  ],
  "overall_confidence": 0.0-1.0,
  "notes": string | null
}

Rules:
- Indian dates are DD/MM/YYYY. Interpret "10/11/2025" as 10 November 2025.
- Purchase orders almost NEVER carry batch numbers or expiry dates - their absence is
  normal and expected, NOT a failure. Only populate expected_batch/expected_mfg_date/
  expected_expiry_date if a value is LITERALLY printed in the document (more common on
  delivery challans, invoices, and ASNs than on plain POs).
- unit_cost is the per-unit buying price (not MRP/retail price). Many POs and challans
  never state one at all - that is normal, not a failure. Only populate it if a per-unit
  price is LITERALLY printed for that line; never derive it from a line total divided by
  quantity unless both numbers are explicitly printed for that same line.
- NEVER invent a SKU, quantity, date, price, or supplier name. If a line's product or
  quantity is unreadable, set that line's confidence low rather than guessing.
- If the document has no discernible PO/invoice/challan/ASN structure at all, set
  document_type to "UNKNOWN", leave lines empty, and set overall_confidence to 0.0.
"""

ALLOWED_PDF_MEDIA_TYPE = "application/pdf"


class ParsedLine(BaseModel):
    product_text: str
    qty: int
    expected_batch: Optional[str] = None
    expected_mfg_date: Optional[date] = None
    expected_expiry_date: Optional[date] = None
    unit_cost: Optional[float] = None
    confidence: float = 1.0


class ParsedPO(BaseModel):
    document_type: DocumentType = DocumentType.UNKNOWN
    po_number: Optional[str] = None
    supplier_name: Optional[str] = None
    expected_delivery_date: Optional[date] = None
    lines: list[ParsedLine] = Field(default_factory=list)
    overall_confidence: float = 0.0
    parse_failed: bool = False
    raw_response: str = ""
    lines_skipped: int = 0
    notes: Optional[str] = None


class StructuredLine(BaseModel):
    product_text: str = ""
    qty: Optional[int] = None
    expected_batch: Optional[str] = None
    expected_mfg_date: Optional[date] = None
    expected_expiry_date: Optional[date] = None
    unit_cost: Optional[float] = None
    confidence: float = 0.0


class StructuredExtraction(BaseModel):
    document_type: DocumentType = DocumentType.UNKNOWN
    po_number: Optional[str] = None
    supplier_name: Optional[str] = None
    expected_delivery_date: Optional[date] = None
    lines: list[StructuredLine] = Field(default_factory=list)
    overall_confidence: float = 0.0
    notes: Optional[str] = None


def _strip_code_fences(text: str) -> str:
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return match.group(1) if match else text


def parse_date_flexible(value: Optional[str]) -> Optional[date]:
    """Accepts ISO (YYYY-MM-DD) or Indian (DD/MM/YYYY) dates from a CSV cell.
    Never raises - unparseable input just yields None rather than a fabricated date.
    """
    if not value or not value.strip():
        return None
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def structured_to_parsed_po(structured: StructuredExtraction, raw_response: str = "") -> ParsedPO:
    """Pure function: maps Claude's validated structured JSON output into our
    ParsedPO/ParsedLine shape. A line missing product_text or qty is skipped
    (and counted) rather than persisted with invented data.
    """
    lines: list[ParsedLine] = []
    skipped = 0
    for line in structured.lines:
        if not line.product_text.strip() or line.qty is None:
            skipped += 1
            continue
        lines.append(
            ParsedLine(
                product_text=line.product_text.strip(),
                qty=line.qty,
                expected_batch=line.expected_batch,
                expected_mfg_date=line.expected_mfg_date,
                expected_expiry_date=line.expected_expiry_date,
                unit_cost=line.unit_cost,
                confidence=line.confidence,
            )
        )

    return ParsedPO(
        document_type=structured.document_type,
        po_number=structured.po_number,
        supplier_name=structured.supplier_name,
        expected_delivery_date=structured.expected_delivery_date,
        lines=lines,
        overall_confidence=structured.overall_confidence,
        parse_failed=False,
        raw_response=raw_response,
        lines_skipped=skipped,
        notes=structured.notes,
    )


def _detect_delimiter(csv_text: str) -> str:
    """"CSV" exports are frequently actually tab- or semicolon-delimited
    (common when copy-pasted from Excel/Sheets). Sniff the real delimiter
    instead of assuming comma; fall back to comma if sniffing can't decide.
    """
    sample = csv_text[:4096]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;").delimiter
    except csv.Error:
        return ","


def parse_csv_to_lines(csv_text: str) -> tuple[list[ParsedLine], int]:
    """Pure function: parses a CSV of PO line items (columns like
    product/qty/batch/mfg_date/expiry_date, flexible on naming) into
    ParsedLine objects. Rows missing a usable product or qty are skipped and
    counted, never crash. CSV is "clean, structured" input, so this never
    calls the VLM - fully deterministic and cheap.
    """
    reader = csv.DictReader(io.StringIO(csv_text), delimiter=_detect_delimiter(csv_text))
    lines: list[ParsedLine] = []
    skipped = 0

    for row in reader:
        normalized = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        product_text = normalized.get("product") or normalized.get("product_text") or normalized.get("sku") or ""
        qty_raw = normalized.get("qty") or normalized.get("quantity") or ""

        qty: Optional[int] = None
        try:
            qty = int(qty_raw)
        except (TypeError, ValueError):
            qty = None

        if not product_text or qty is None:
            skipped += 1
            continue

        unit_cost_raw = normalized.get("unit_cost") or normalized.get("cost") or normalized.get("price")
        unit_cost: Optional[float] = None
        if unit_cost_raw:
            try:
                unit_cost = float(unit_cost_raw)
            except ValueError:
                unit_cost = None

        lines.append(
            ParsedLine(
                product_text=product_text,
                qty=qty,
                expected_batch=normalized.get("batch") or normalized.get("expected_batch") or None,
                expected_mfg_date=parse_date_flexible(normalized.get("mfg_date") or normalized.get("expected_mfg_date")),
                expected_expiry_date=parse_date_flexible(
                    normalized.get("expiry_date") or normalized.get("expected_expiry_date")
                ),
                unit_cost=unit_cost,
                confidence=1.0,
            )
        )

    return lines, skipped


def _parse_csv(file_bytes: bytes) -> ParsedPO:
    try:
        text = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ParsedPO(parse_failed=True, raw_response="csv_decode_failed", notes="parse_failed")

    try:
        lines, skipped = parse_csv_to_lines(text)
    except csv.Error:
        return ParsedPO(parse_failed=True, raw_response=text[:2000], notes="parse_failed")

    return ParsedPO(
        document_type=DocumentType.PO,
        lines=lines,
        overall_confidence=1.0 if lines else 0.0,
        parse_failed=False,
        raw_response=text[:5000],
        lines_skipped=skipped,
    )


def _parse_via_claude(file_bytes: bytes) -> ParsedPO:
    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    doc_b64 = base64.standard_b64encode(file_bytes).decode("utf-8")

    try:
        response = client.messages.create(
            model=settings.VLM_MODEL,
            max_tokens=4096,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "document",
                            "source": {"type": "base64", "media_type": ALLOWED_PDF_MEDIA_TYPE, "data": doc_b64},
                        },
                        {"type": "text", "text": DOCUMENT_PARSE_PROMPT},
                    ],
                }
            ],
        )
        raw_text = next((block.text for block in response.content if block.type == "text"), "")
    except Exception as exc:
        return ParsedPO(parse_failed=True, raw_response=f"api_call_failed: {exc}", notes="api_call_failed")

    if response.stop_reason == "max_tokens":
        return ParsedPO(parse_failed=True, raw_response=raw_text, notes="response_truncated_at_max_tokens")

    try:
        cleaned = _strip_code_fences(raw_text)
        data = json.loads(cleaned)
        structured = StructuredExtraction.model_validate(data)
    except (json.JSONDecodeError, ValidationError):
        return ParsedPO(parse_failed=True, raw_response=raw_text, notes="parse_failed")

    return structured_to_parsed_po(structured, raw_response=raw_text)


def parse_po_document(file_bytes: bytes, media_type: str, filename: str) -> ParsedPO:
    """Sends CSV as local structured parsing (no VLM call - it's already
    structured data), PDF as a Claude document block (per convention, no OCR
    library). Never raises: any failure returns ParsedPO(parse_failed=True).
    """
    is_csv = media_type in ("text/csv", "application/vnd.ms-excel") or filename.lower().endswith(".csv")
    if is_csv:
        return _parse_csv(file_bytes)
    return _parse_via_claude(file_bytes)


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def match_line_to_product(product_text: str, products: list[Product]) -> tuple[Optional[int], float]:
    """Pure function: fuzzy-matches product_text (as literally written in a
    source document) against the SKU master using normalized string
    similarity, tolerant of minor typos/spacing/casing differences. Returns
    (product_id, confidence); product_id is None if nothing clears
    PO_MATCH_THRESHOLD.
    """
    if not product_text or not product_text.strip():
        return None, 0.0

    best_id: Optional[int] = None
    best_score = 0.0
    normalized_text = _normalize(product_text)

    for product in products:
        candidate = _normalize(f"{product.brand} {product.name}")
        score = difflib.SequenceMatcher(None, normalized_text, candidate).ratio()
        if score > best_score:
            best_score = score
            best_id = product.id

    if best_score < settings.PO_MATCH_THRESHOLD:
        return None, best_score
    return best_id, best_score


class POConflictError(Exception):
    """Raised by create_draft_po when the resolved po_number already exists.
    Callers decide how to surface this - a 409 for an interactive upload,
    a PARSE_FAILED EmailIngest for an unattended email (no one to show an
    error to).
    """

    def __init__(self, po_number: str):
        self.po_number = po_number
        super().__init__(f"PO number {po_number} already exists")


def _generate_supplier_code(session: Session, name: str) -> str:
    base = re.sub(r"[^A-Z0-9]", "", name.upper())[:8] or "SUPP"
    existing_codes = {s.code for s in session.exec(select(Supplier)).all()}
    code = base
    suffix = 1
    while code in existing_codes:
        suffix += 1
        code = f"{base}{suffix}"
    return code


def match_or_create_supplier(session: Session, supplier_name: Optional[str]) -> Supplier:
    """Matches by case-insensitive containment against existing suppliers,
    else auto-creates one with a generated code. Shared by the upload and
    email ingestion paths.
    """
    if supplier_name and supplier_name.strip():
        name_lower = supplier_name.strip().lower()
        for supplier in session.exec(select(Supplier)).all():
            if name_lower in supplier.name.lower() or supplier.name.lower() in name_lower:
                return supplier

    name = supplier_name.strip() if supplier_name and supplier_name.strip() else "Unknown Supplier"
    supplier = Supplier(name=name, code=_generate_supplier_code(session, name))
    session.add(supplier)
    session.flush()
    return supplier


def create_draft_po(
    session: Session,
    parsed: ParsedPO,
    store_id: int,
    source: POSource,
    po_number_override: Optional[str] = None,
    supplier_name_override: Optional[str] = None,
    expected_delivery_date_override: Optional[date] = None,
    source_file_path: Optional[str] = None,
) -> PurchaseOrder:
    """The shared Phase 10 pipeline: given a ParsedPO, resolves/creates the
    supplier, persists the PurchaseOrder + POLines with product matching
    (UNMATCHED_PRODUCT-flagging lines that don't confidently match), and
    returns the created PO. Used by both POST /api/pos/upload and email
    ingestion so neither reimplements the other's logic.

    Raises POConflictError if the resolved po_number already exists.
    """
    resolved_po_number = po_number_override or parsed.po_number
    if resolved_po_number:
        existing = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number == resolved_po_number)).first()
        if existing is not None:
            raise POConflictError(resolved_po_number)

    resolved_delivery_date = expected_delivery_date_override or parsed.expected_delivery_date
    po_status = POStatus.PARSE_FAILED if parsed.parse_failed else POStatus.DRAFT
    supplier = match_or_create_supplier(session, supplier_name_override or parsed.supplier_name)

    po = PurchaseOrder(
        po_number=resolved_po_number,
        supplier_id=supplier.id,
        store_id=store_id,
        expected_delivery_date=resolved_delivery_date,
        status=po_status,
        source=source,
        document_type=parsed.document_type,
        source_file_path=source_file_path,
        parse_confidence=parsed.overall_confidence,
        parse_raw_response=parsed.raw_response[:20000] if parsed.raw_response else None,
    )
    session.add(po)
    session.flush()

    products = session.exec(select(Product)).all()
    for parsed_line in parsed.lines:
        product_id, match_confidence = match_line_to_product(parsed_line.product_text, products)
        flags = []
        if product_id is None:
            flags.append(
                {
                    "code": FlagCode.UNMATCHED_PRODUCT.value,
                    "severity": FLAG_SEVERITY[FlagCode.UNMATCHED_PRODUCT].value,
                    "detail": f"no confident match for '{parsed_line.product_text}' (best score {match_confidence:.2f})",
                }
            )
        line = POLine(
            po_id=po.id,
            product_id=product_id,
            raw_product_text=parsed_line.product_text,
            match_confidence=match_confidence,
            expected_qty=parsed_line.qty,
            expected_batch=parsed_line.expected_batch,
            expected_mfg_date=parsed_line.expected_mfg_date,
            expected_expiry_date=parsed_line.expected_expiry_date,
            unit_cost=parsed_line.unit_cost,
            flags=flags,
        )
        session.add(line)

    session.commit()
    session.refresh(po)
    return po
