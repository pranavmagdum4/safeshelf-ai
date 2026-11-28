"""Live smoke test against the configured model (Gemini by default).

Runs ONE real extraction and pretty-prints the result: extracted fields,
per-field confidence, the flags/status reconcile() assigns, latency and
token counts. Makes a real, billed API call - never run it from tests.

    cd backend
    .venv/bin/python scripts/smoke_gemini.py uploads/<photo>.jpg
    .venv/bin/python scripts/smoke_gemini.py uploads/<pallet>.jpg --mode multi
    .venv/bin/python scripts/smoke_gemini.py uploads/<barcode>.jpg --mode barcode
    .venv/bin/python scripts/smoke_gemini.py path/to/po.pdf
    .venv/bin/python scripts/smoke_gemini.py photo.jpg --po PO-1001 --json

--mode auto (default): .pdf -> PO/document parse; "pallet" in the filename
-> multi; "barcode" -> barcode; anything else -> single label.

Reconciliation uses the same product/PO matching as POST /api/scans,
read-only, against DATABASE_URL. Without --po there is no PO line, so
NO_PO_MATCH always appears - that's expected, not a model problem.
Never prints keys or connection strings.
"""

import argparse
import json
import logging
import mimetypes
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import llm_provider, po_ingest, vlm  # noqa: E402
from app.config import settings  # noqa: E402


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.calls = []

    def emit(self, record):
        if hasattr(record, "llm_call"):
            self.calls.append(record.llm_call)


def _mode_for(path: Path, mode: str) -> str:
    if mode != "auto":
        return mode
    name = path.name.lower()
    if name.endswith(".pdf"):
        return "pdf"
    if "pallet" in name:
        return "multi"
    if "barcode" in name:
        return "barcode"
    return "label"


def _reconcile(extraction: vlm.VLMExtraction, po_number: str | None) -> dict:
    """Same matching + reconcile() as the scans router, read-only."""
    from sqlmodel import Session, select

    from app.db import engine
    from app.models import PurchaseOrder
    from app.reconciliation import reconcile
    from app.routers.scans import _match_po_line, _match_product

    try:
        with Session(engine) as session:
            product = _match_product(session, extraction)
            po = None
            if po_number:
                po = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number)).first()
            po_line = _match_po_line(session, po, product)
            flags, status = reconcile(extraction, po_line, product, None, date.today())
            return {
                "matched_product": f"{product.sku_code} {product.name}" if product else None,
                "po_line_matched": po_line is not None,
                "status": status.value,
                "flags": [f.code.value for f in flags],
            }
    except Exception as exc:  # DB not reachable/seeded - still show the model result
        flags, status = reconcile(extraction, None, None, None, date.today())
        return {
            "matched_product": None,
            "po_line_matched": False,
            "status": status.value,
            "flags": [f.code.value for f in flags],
            "db_note": f"product/PO matching skipped ({type(exc).__name__})",
        }


def _summarise_extraction(extraction: vlm.VLMExtraction, po_number: str | None) -> dict:
    return {
        "product_name": extraction.product_name,
        "brand": extraction.brand,
        "batch_or_lot": extraction.batch_or_lot,
        "manufacturing_date": str(extraction.manufacturing_date) if extraction.manufacturing_date else None,
        "expiry_or_use_by_date": str(extraction.expiry_or_use_by_date) if extraction.expiry_or_use_by_date else None,
        "net_quantity": extraction.net_quantity,
        "barcode_digits": extraction.barcode_digits,
        "case_position": extraction.case_position,
        "field_confidence": extraction.field_confidence.model_dump(),
        "overall_confidence": extraction.overall_confidence,
        "below_threshold": extraction.overall_confidence < settings.VLM_CONFIDENCE_THRESHOLD,
        "unverified_fields": extraction.unverified_fields,
        "notes": extraction.notes,
        "reconcile": _reconcile(extraction, po_number),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", type=Path)
    parser.add_argument("--mode", choices=["auto", "label", "multi", "barcode", "pdf"], default="auto")
    parser.add_argument("--po", help="PO number to reconcile against (optional)")
    parser.add_argument("--json", action="store_true", help="print one JSON object instead of the readable report")
    parser.add_argument("--raw", action="store_true", help="also print the raw model response")
    args = parser.parse_args()

    if not args.path.is_file():
        print(f"not a file: {args.path}", file=sys.stderr)
        return 2

    if args.json:
        # Keep stdout pure JSON: quiet the console handler, not the logger.
        for handler in llm_provider.logger.handlers:
            handler.setLevel(logging.WARNING)
    capture = _Capture()
    llm_provider.logger.addHandler(capture)

    data = args.path.read_bytes()
    mode = _mode_for(args.path, args.mode)
    media_type = mimetypes.guess_type(args.path.name)[0] or "image/jpeg"

    if mode == "pdf":
        parsed = po_ingest.parse_po_document(data, "application/pdf", args.path.name)
        raw = parsed.raw_response
        result = {
            "document_type": parsed.document_type.value,
            "po_number": parsed.po_number,
            "supplier_name": parsed.supplier_name,
            "expected_delivery_date": str(parsed.expected_delivery_date) if parsed.expected_delivery_date else None,
            "overall_confidence": parsed.overall_confidence,
            "parse_failed": parsed.parse_failed,
            "notes": parsed.notes,
            "lines_skipped": parsed.lines_skipped,
            "lines": [line.model_dump(mode="json") for line in parsed.lines],
        }
    elif mode == "multi":
        extractions, raw = vlm.extract_labels_multi(data, media_type)
        result = {"cases": [_summarise_extraction(e, args.po) for e in extractions]}
    elif mode == "barcode":
        extraction, raw = vlm.extract_barcode_gs1(data, media_type)
        result = _summarise_extraction(extraction, args.po)
    else:
        extraction, raw = vlm.extract_label(data, media_type)
        result = _summarise_extraction(extraction, args.po)

    call = capture.calls[-1] if capture.calls else {}
    report = {
        "file": args.path.name,
        "mode": mode,
        "provider": call.get("provider", settings.LLM_PROVIDER),
        "model": call.get("model", settings.VLM_MODEL),
        "vertex": settings.GOOGLE_GENAI_USE_VERTEXAI,
        "outcome": call.get("outcome"),
        "latency_ms": call.get("latency_ms"),
        "input_tokens": call.get("input_tokens"),
        "output_tokens": call.get("output_tokens"),
        "thinking_tokens": call.get("thinking_tokens"),
        "threshold": settings.VLM_CONFIDENCE_THRESHOLD,
        "result": result,
    }
    if args.raw:
        report["raw_response"] = raw

    if args.json:
        print(json.dumps(report, default=str))
    else:
        print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
