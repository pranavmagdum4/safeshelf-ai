"""Rejection memo / debit-note PDF generator (Phase 15).

Same split as Phase 14's reports.py: build_rejection_memo_data assembles a
plain dict (pure/testable, does its own querying, no rendering);
render_rejection_memo consumes that dict and does no querying of its own.
Styling is reused from reports.py rather than duplicated.
"""

import io
from datetime import date

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import inch
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table
from sqlmodel import Session, select, text

from app.models import POLine, Product, PurchaseOrder, ScanEvent, Store, Supplier
from app.reports import (
    BODY_STYLE,
    H2_STYLE,
    PHOTO_ROW_STYLE,
    TABLE_STYLE,
    THUMB_SIZE,
    TITLE_STYLE,
    flag_color,
    photo_flowable,
)


def allocate_memo_number(session: Session, store: Store) -> str:
    """Atomically increments Store.memo_seq_counter via a single
    UPDATE...RETURNING and returns the formatted RM-<store_code>-<seq>
    memo number. The atomic increment-and-fetch means two concurrent
    rejects can never be handed the same seq, without needing a separate
    sequence table.
    """
    result = session.exec(
        text("UPDATE store SET memo_seq_counter = memo_seq_counter + 1 WHERE id = :store_id RETURNING memo_seq_counter"),
        params={"store_id": store.id},
    )
    seq = result.one()[0]
    return f"RM-{store.code}-{seq}"


def build_rejection_memo_data(session: Session, scan_id: int, memo_number: str) -> dict:
    """Pure data assembly: queries once, returns a plain dict. The renderer
    below consumes exactly this shape. Called once, at the moment a scan is
    rejected (see routers/scans.py's review_scan) - never re-derived on
    re-download, so the memo a supervisor downloads later is identical to
    the one generated at rejection time.
    """
    scan = session.get(ScanEvent, scan_id)
    store = session.get(Store, scan.store_id)
    product = session.get(Product, scan.matched_product_id) if scan.matched_product_id else None
    po = session.get(PurchaseOrder, scan.po_id) if scan.po_id else None
    supplier = session.get(Supplier, po.supplier_id) if po else None

    po_line = None
    if po is not None and scan.matched_product_id is not None:
        po_line = session.exec(
            select(POLine).where(POLine.po_id == po.id, POLine.product_id == scan.matched_product_id)
        ).first()

    expected = None
    if po_line is not None:
        expected = {
            "batch": po_line.expected_batch,
            "mfg": po_line.expected_mfg_date,
            "expiry": po_line.expected_expiry_date,
            "qty": po_line.expected_qty,
        }

    return {
        "memo_number": memo_number,
        "date": scan.reviewed_at.date() if scan.reviewed_at else date.today(),
        "store": {"name": store.name, "code": store.code} if store else {"name": "", "code": ""},
        "supplier": {"name": supplier.name, "code": supplier.code} if supplier else None,
        "po_number": po.po_number if po else None,
        "po_line_id": po_line.id if po_line else None,
        "product": {"name": product.name, "sku": product.sku_code} if product else None,
        "unit_count": scan.unit_count,
        "image_path": scan.image_path,
        "flags": scan.flags,
        "review_notes": scan.review_notes,
        "extracted": {
            "expiry": scan.extracted_expiry,
            "batch": scan.extracted_batch,
            "mfg": scan.extracted_mfg,
        },
        "expected": expected,
        "reviewed_by": scan.reviewed_by,
        "reviewed_at": scan.reviewed_at,
    }


def render_rejection_memo(data: dict) -> bytes:
    """Consumes exactly what build_rejection_memo_data returns; does no
    querying of its own. Reuses reports.py's paragraph styles, table style,
    and missing-photo-safe photo_flowable rather than duplicating them.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=0.7 * inch,
        bottomMargin=0.7 * inch,
        leftMargin=0.7 * inch,
        rightMargin=0.7 * inch,
    )

    supplier = data["supplier"]
    product = data["product"]
    expected = data["expected"] or {}
    extracted = data["extracted"]

    if data["flags"]:
        flags_text = "<br/>".join(
            f'<font color="{flag_color(f["severity"])}">&#9679;</font> {f["code"]} - {f["detail"]}'
            for f in data["flags"]
        )
    else:
        flags_text = "(no flags recorded)"
    if data["review_notes"]:
        flags_text += f"<br/><br/>Reviewer notes: {data['review_notes']}"

    header = Paragraph(
        f"Memo No.: {data['memo_number']}<br/>"
        f"Date: {data['date'].isoformat()}<br/>"
        f"Supplier: {supplier['name'] + ' (' + supplier['code'] + ')' if supplier else 'unknown'}<br/>"
        f"PO number: {data['po_number'] or '-'} | Line ref: {data['po_line_id'] or '-'}<br/>"
        f"Product: {(product['name'] + ' (' + product['sku'] + ')') if product else 'unmatched'}<br/>"
        f"Qty (unit count): {data['unit_count'] if data['unit_count'] is not None else '-'}",
        BODY_STYLE,
    )

    photo = photo_flowable(data["image_path"])
    photo_row = Table([[photo, header]], colWidths=[THUMB_SIZE + 0.2 * inch, 4.5 * inch])
    photo_row.setStyle(PHOTO_ROW_STYLE)

    values_table = Table(
        [
            ["Field", "Extracted", "Expected"],
            ["Batch", extracted["batch"] or "-", expected.get("batch") or "-"],
            ["Mfg date", extracted["mfg"] or "-", expected.get("mfg") or "-"],
            ["Expiry date", extracted["expiry"] or "-", expected.get("expiry") or "-"],
            ["Qty", data["unit_count"] if data["unit_count"] is not None else "-", expected.get("qty") or "-"],
        ],
        colWidths=[1.5 * inch, 2 * inch, 2 * inch],
    )
    values_table.setStyle(TABLE_STYLE)

    reviewed_at_text = data["reviewed_at"].strftime("%Y-%m-%d %H:%M UTC") if data["reviewed_at"] else "-"

    story = [
        Paragraph("SafeShelf AI", TITLE_STYLE),
        Paragraph("Rejection Memo / Debit Note", H2_STYLE),
        Spacer(1, 0.2 * inch),
        KeepTogether([photo_row]),
        Spacer(1, 0.25 * inch),
        Paragraph("Rejection reasons", H2_STYLE),
        Paragraph(flags_text, BODY_STYLE),
        Spacer(1, 0.25 * inch),
        Paragraph("Extracted vs. expected", H2_STYLE),
        values_table,
        Spacer(1, 0.3 * inch),
        Paragraph("<b>Debit note recommended for value of rejected goods.</b>", BODY_STYLE),
        Spacer(1, 0.2 * inch),
        Paragraph(f"Reviewer: {data['reviewed_by'] or '-'} | Decision: REJECTED | At: {reviewed_at_text}", BODY_STYLE),
    ]
    doc.build(story)
    return buffer.getvalue()
