"""FSSAI inspection-pack PDF export (Phase 14).

Data assembly is kept fully separate from PDF layout, per SPEC: build_inspection_data
is a plain dict-returning function so its summary counts are unit-testable without
ever rendering a page; render_inspection_pack consumes that dict and does no
querying of its own.
"""

import io
from datetime import date, datetime, time
from typing import Optional

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlmodel import Session, select

from app.config import settings
from app.models import Product, ScanEvent, ScanStatus, Store


def build_inspection_data(session: Session, store_id: int, date_from: date, date_to: date) -> dict:
    """Pure data assembly: queries once, returns a plain dict. The renderer
    below consumes exactly this shape and does no querying of its own, so
    the summary counts are testable without rendering a single PDF page.
    date_from/date_to are inclusive calendar-day bounds.
    """
    store = session.get(Store, store_id)

    range_start = datetime.combine(date_from, time.min)
    range_end = datetime.combine(date_to, time.max)

    scans = session.exec(
        select(ScanEvent)
        .where(
            ScanEvent.store_id == store_id,
            ScanEvent.created_at >= range_start,
            ScanEvent.created_at <= range_end,
        )
        # id as a tiebreaker: several scans can share the exact same
        # created_at (e.g. a multi-case pallet scan), and ORDER BY on a
        # column alone with ties is not guaranteed stable across query plans.
        .order_by(ScanEvent.created_at, ScanEvent.id)
    ).all()

    flag_counts: dict[str, int] = {}
    expired_on_arrival = 0
    insufficient_shelf_life = 0
    auto_approved = 0
    reviewed = 0
    rejected = 0
    scan_rows = []

    for scan in scans:
        if scan.status == ScanStatus.AUTO_APPROVED:
            auto_approved += 1
        elif scan.status == ScanStatus.APPROVED:
            reviewed += 1
        elif scan.status == ScanStatus.REJECTED:
            rejected += 1

        for flag in scan.flags:
            code = flag["code"]
            flag_counts[code] = flag_counts.get(code, 0) + 1
            if code == "EXPIRED_ON_ARRIVAL":
                expired_on_arrival += 1
            elif code == "INSUFFICIENT_SHELF_LIFE":
                insufficient_shelf_life += 1

        product = session.get(Product, scan.matched_product_id) if scan.matched_product_id else None

        scan_rows.append(
            {
                "id": scan.id,
                "created_at": scan.created_at,
                "image_path": scan.image_path,
                "product_name": product.name if product else None,
                "product_sku": product.sku_code if product else None,
                "extracted_expiry": scan.extracted_expiry,
                "extracted_batch": scan.extracted_batch,
                "flags": scan.flags,
                "status": scan.status.value,
                "reviewed_by": scan.reviewed_by,
                "reviewed_at": scan.reviewed_at,
                "entry_method": scan.entry_method.value,
            }
        )

    return {
        "store": {"name": store.name if store else "", "code": store.code if store else ""},
        "fssai_license_no": settings.FSSAI_LICENSE_NO,
        "date_from": date_from,
        "date_to": date_to,
        "generated_at": datetime.utcnow(),
        "summary": {
            "total_scans": len(scans),
            "auto_approved": auto_approved,
            "reviewed": reviewed,
            "rejected": rejected,
            "expired_on_arrival": expired_on_arrival,
            "insufficient_shelf_life": insufficient_shelf_life,
            "flag_counts": flag_counts,
        },
        "scans": scan_rows,
    }


# --- PDF rendering (reportlab) ---

STYLES = getSampleStyleSheet()
TITLE_STYLE = ParagraphStyle("SafeShelfTitle", parent=STYLES["Title"], fontSize=22)
H2_STYLE = STYLES["Heading2"]
BODY_STYLE = STYLES["BodyText"]
SMALL_STYLE = ParagraphStyle("Small", parent=STYLES["BodyText"], fontSize=8, textColor=colors.grey)

THUMB_SIZE = 1.6 * inch

TABLE_STYLE = TableStyle(
    [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2a5adf")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f5f5")]),
    ]
)

PHOTO_ROW_STYLE = TableStyle(
    [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.grey),
        ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]
)


def photo_flowable(image_path: Optional[str]):
    """Never raises: a missing/unreadable photo degrades to a text
    placeholder rather than crashing the whole pack. reportlab's Image
    flowable decodes lazily (only when the document is actually built), so
    constructing it successfully does NOT guarantee the file is valid - a
    present-but-corrupt file passes construction and only blows up deep
    inside doc.build(). Eagerly decoding with PIL first catches that case
    up front, before reportlab ever sees the file.
    """
    if image_path:
        try:
            with PILImage.open(image_path) as im:
                im.load()
            return Image(image_path, width=THUMB_SIZE, height=THUMB_SIZE, kind="proportional")
        except Exception:
            pass
    return Paragraph("[photo unavailable]", SMALL_STYLE)


def _cover_page(data: dict) -> list:
    return [
        Spacer(1, 1.5 * inch),
        Paragraph("SafeShelf AI", TITLE_STYLE),
        Paragraph("FSSAI Inspection Pack", H2_STYLE),
        Spacer(1, 0.3 * inch),
        Paragraph(f"Store: {data['store']['name']} ({data['store']['code']})", BODY_STYLE),
        Paragraph(f"FSSAI Licence No.: {data['fssai_license_no']}", BODY_STYLE),
        Paragraph(f"Date range: {data['date_from'].isoformat()} to {data['date_to'].isoformat()}", BODY_STYLE),
        Paragraph(f"Generated at: {data['generated_at'].strftime('%Y-%m-%d %H:%M UTC')}", BODY_STYLE),
        Spacer(1, 0.5 * inch),
        Paragraph("SafeShelf AI &mdash; receiving-gate quality control for quick-commerce dark stores", SMALL_STYLE),
        PageBreak(),
    ]


def _summary_page(data: dict) -> list:
    s = data["summary"]
    totals_table = Table(
        [
            ["Metric", "Count"],
            ["Total scans", s["total_scans"]],
            ["Auto-approved", s["auto_approved"]],
            ["Reviewed (approved)", s["reviewed"]],
            ["Rejected", s["rejected"]],
            ["EXPIRED_ON_ARRIVAL", s["expired_on_arrival"]],
            ["INSUFFICIENT_SHELF_LIFE", s["insufficient_shelf_life"]],
        ],
        colWidths=[3 * inch, 1.5 * inch],
    )
    totals_table.setStyle(TABLE_STYLE)

    flag_items = sorted(s["flag_counts"].items()) or [("(none)", 0)]
    flags_table = Table([["Flag code", "Count"]] + [[code, count] for code, count in flag_items], colWidths=[3 * inch, 1.5 * inch])
    flags_table.setStyle(TABLE_STYLE)

    return [
        Paragraph("Summary", H2_STYLE),
        Spacer(1, 0.2 * inch),
        totals_table,
        Spacer(1, 0.3 * inch),
        Paragraph("Flag counts", H2_STYLE),
        Spacer(1, 0.1 * inch),
        flags_table,
        PageBreak(),
    ]


def flag_color(severity: str) -> str:
    return "#c00000" if severity == "critical" else "#d4a017"


def _evidence_block(scan: dict):
    photo = photo_flowable(scan["image_path"])

    if scan["flags"]:
        flag_text = "<br/>".join(
            f'<font color="{flag_color(f["severity"])}">&#9679;</font> {f["code"]} - {f["detail"]}'
            for f in scan["flags"]
        )
    else:
        flag_text = "Clean - no flags"

    if scan["reviewed_by"]:
        reviewed_at_text = scan["reviewed_at"].strftime("%Y-%m-%d %H:%M UTC") if scan["reviewed_at"] else "-"
        reviewer_line = f"Reviewer: {scan['reviewed_by']} | Decision: {scan['status']} | At: {reviewed_at_text}"
    else:
        reviewer_line = f"Reviewer: - | Decision: {scan['status']} | At: -"

    details = Paragraph(
        f"<b>Scan #{scan['id']}</b> &mdash; {scan['created_at'].strftime('%Y-%m-%d %H:%M UTC')}<br/>"
        f"Product: {scan['product_name'] or 'unmatched'} ({scan['product_sku'] or '-'})<br/>"
        f"Expiry: {scan['extracted_expiry'] or '-'} | Batch: {scan['extracted_batch'] or '-'}<br/>"
        f"Entry method: {scan['entry_method']}<br/>"
        f"{reviewer_line}<br/>"
        f"Flags:<br/>{flag_text}",
        BODY_STYLE,
    )

    row = Table([[photo, details]], colWidths=[THUMB_SIZE + 0.2 * inch, 4.5 * inch])
    row.setStyle(PHOTO_ROW_STYLE)
    # KeepTogether so one scan's evidence block never splits across a page
    # boundary - a photo on one page and its flags on the next would be
    # useless as inspection evidence.
    return KeepTogether([row, Spacer(1, 0.15 * inch)])


def _evidence_pages(data: dict) -> list:
    story = [Paragraph("Evidence", H2_STYLE), Spacer(1, 0.15 * inch)]
    if not data["scans"]:
        story.append(Paragraph("No scans in this date range.", BODY_STYLE))
        return story
    for scan in data["scans"]:
        story.append(_evidence_block(scan))
    return story


def render_inspection_pack(data: dict) -> bytes:
    """Consumes exactly what build_inspection_data returns; does no
    querying of its own. Multi-page safe: reportlab's SimpleDocTemplate
    paginates the story automatically, and each evidence block is wrapped
    in KeepTogether so it never splits across a page boundary.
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
    story = _cover_page(data) + _summary_page(data) + _evidence_pages(data)
    doc.build(story)
    return buffer.getvalue()
