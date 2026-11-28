import mimetypes
import os
import uuid
from datetime import date
from typing import Optional, Union

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from sqlmodel import Session, select

from app.actions import approve_scan, escalate_scan, record_auto_approval, reject_scan
from app.auth import get_current_user, require_supervisor
from app.db import get_session
from app.models import EntryMethod, POLine, Product, PurchaseOrder, ScanEvent, ScanStatus, User
from app.po_ingest import parse_date_flexible
from app.reconciliation import FLAG_SEVERITY, Flag, FlagCode, ReconciliationStatus, Severity, compute_remaining, reconcile
from app.schemas import (
    ExpectedFields,
    ExtractedFields,
    FlagOut,
    MultiScanResponse,
    ReviewDecision,
    ReviewRequest,
    ReviewResponse,
    ScanDetail,
    ScanGroupSummary,
    ScanMode,
    ScanResult,
)
from app.vlm import VLMExtraction, extract_barcode_gs1, extract_label, extract_labels_multi

router = APIRouter(prefix="/api/scans", tags=["scans"])

UPLOAD_DIR = "uploads"

# How much of a product's registered name must appear (by word overlap) in
# the VLM's extracted product_name text before we call it a match. Deliberately
# forgiving since the model paraphrases label text rather than quoting our
# catalog strings verbatim.
PRODUCT_NAME_MATCH_THRESHOLD = 0.5

# Lower rank = shown first in the review queue. Scans with no flags (rank 2)
# shouldn't normally be NEEDS_REVIEW, but rank them last defensively.
SEVERITY_RANK = {Severity.CRITICAL.value: 0, Severity.WARNING.value: 1}


def _flags_to_stored(flags) -> list[dict]:
    return [{"code": f.code.value, "severity": f.severity.value, "detail": f.detail} for f in flags]


def _flags_out_from_stored(stored: list[dict]) -> list[FlagOut]:
    return [FlagOut(code=f["code"], severity=f["severity"], detail=f["detail"]) for f in stored]


def _name_overlap(product_name: str, extracted_text: str) -> float:
    product_words = set(product_name.lower().split())
    if not product_words:
        return 0.0
    text_words = set(extracted_text.lower().split())
    return len(product_words & text_words) / len(product_words)


def _match_product(session: Session, extraction: VLMExtraction) -> Optional[Product]:
    if extraction.barcode_digits:
        product = session.exec(select(Product).where(Product.gs1_barcode == extraction.barcode_digits)).first()
        if product:
            return product

    text = f"{extraction.product_name or ''} {extraction.brand or ''}".strip()
    if not text:
        return None

    candidates = session.exec(select(Product)).all()
    matches = [p for p in candidates if _name_overlap(p.name, text) >= PRODUCT_NAME_MATCH_THRESHOLD]
    return matches[0] if len(matches) == 1 else None


def _match_po_line(session: Session, po: Optional[PurchaseOrder], product: Optional[Product]) -> Optional[POLine]:
    if po is None:
        return None
    if product is not None:
        return session.exec(
            select(POLine).where(POLine.po_id == po.id, POLine.product_id == product.id)
        ).first()
    # No product match to disambiguate with — only safe to guess if the PO has a single line.
    lines = session.exec(select(POLine).where(POLine.po_id == po.id)).all()
    return lines[0] if len(lines) == 1 else None


def _worst_severity_rank(stored_flags: list[dict]) -> int:
    if not stored_flags:
        return 2
    return min(SEVERITY_RANK[f["severity"]] for f in stored_flags)


def _to_scan_result(scan: ScanEvent, session: Session) -> ScanResult:
    product = session.get(Product, scan.matched_product_id) if scan.matched_product_id else None
    po = session.get(PurchaseOrder, scan.po_id) if scan.po_id else None

    # Reuses the same pure remaining-days/pct math as scan creation, built
    # from the persisted fields rather than a live VLM extraction.
    extraction_like = VLMExtraction(
        manufacturing_date=scan.extracted_mfg,
        expiry_or_use_by_date=scan.extracted_expiry,
        overall_confidence=scan.vlm_confidence,
    )
    remaining_days, remaining_pct = compute_remaining(extraction_like, product, date.today())

    return ScanResult(
        id=scan.id,
        extracted=ExtractedFields(
            expiry=scan.extracted_expiry,
            mfg=scan.extracted_mfg,
            batch=scan.extracted_batch,
            sku_text=scan.extracted_sku_text,
            barcode=scan.extracted_barcode,
            unverified=scan.unverified_fields or [],
        ),
        vlm_confidence=scan.vlm_confidence,
        matched_product=product.sku_code if product else None,
        matched_po_number=po.po_number if po else None,
        flags=_flags_out_from_stored(scan.flags),
        status=scan.status,
        remaining_days=remaining_days,
        remaining_pct=remaining_pct,
        notes=None,
        scan_group_id=scan.scan_group_id,
        case_position=scan.case_position,
        entry_method=scan.entry_method,
    )


def summarize_group(statuses: list[ScanStatus]) -> ScanGroupSummary:
    """Pure function: counts a multi-case group's outcomes. Kept separate
    from the DB/VLM-touching endpoint so it's trivially unit-testable.
    """
    total = len(statuses)
    auto_approved = sum(1 for s in statuses if s == ScanStatus.AUTO_APPROVED)
    return ScanGroupSummary(total=total, auto_approved=auto_approved, needs_review=total - auto_approved)


def _create_multi_scan(
    image_bytes: bytes,
    media_type: str,
    image_path: str,
    po: Optional[PurchaseOrder],
    current_user: User,
    session: Session,
) -> MultiScanResponse:
    """One photo -> N ScanEvents sharing a scan_group_id, each reconciled
    independently against the same selected PO (product/line matching per
    extraction - a pallet can mix multiple products). Review queue handles
    each resulting scan exactly like any other; no group-aware logic there.
    """
    extractions, raw_text = extract_labels_multi(image_bytes, media_type)
    scan_group_id = str(uuid.uuid4())
    today = date.today()

    results: list[ScanResult] = []
    statuses: list[ScanStatus] = []

    for extraction in extractions:
        product = _match_product(session, extraction)
        po_line = _match_po_line(session, po, product)

        # SEAM: supplier_stats needs real batch history — same as single mode.
        flags, status = reconcile(extraction, po_line, product, None, today)
        remaining_days, remaining_pct = compute_remaining(extraction, product, today)

        scan = ScanEvent(
            store_id=current_user.store_id,
            po_id=po.id if po else None,
            matched_product_id=product.id if product else None,
            image_path=image_path,
            vlm_raw=raw_text,
            extracted_expiry=extraction.expiry_or_use_by_date,
            extracted_mfg=extraction.manufacturing_date,
            extracted_batch=extraction.batch_or_lot,
            extracted_sku_text=extraction.product_name,
            extracted_barcode=extraction.barcode_digits,
            vlm_confidence=extraction.overall_confidence,
            flags=_flags_to_stored(flags),
            status=ScanStatus(status.value),
            scan_group_id=scan_group_id,
            case_position=extraction.case_position,
            unverified_fields=extraction.unverified_fields,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)
        statuses.append(scan.status)

        # Without this, an auto-approved scan would never appear in the
        # AuditEvent-backed recent-actions feed - no human ever calls
        # review_scan on it.
        if scan.status == ScanStatus.AUTO_APPROVED:
            record_auto_approval(session, scan, current_user.store_id)
            session.commit()

        results.append(
            ScanResult(
                id=scan.id,
                extracted=ExtractedFields(
                    expiry=scan.extracted_expiry,
                    mfg=scan.extracted_mfg,
                    batch=scan.extracted_batch,
                    sku_text=scan.extracted_sku_text,
                    barcode=scan.extracted_barcode,
                    unverified=scan.unverified_fields or [],
                ),
                vlm_confidence=scan.vlm_confidence,
                matched_product=product.sku_code if product else None,
                matched_po_number=po.po_number if po else None,
                flags=[FlagOut(code=f.code.value, severity=f.severity.value, detail=f.detail) for f in flags],
                status=scan.status,
                remaining_days=remaining_days,
                remaining_pct=remaining_pct,
                notes=extraction.notes,
                scan_group_id=scan_group_id,
                case_position=scan.case_position,
                entry_method=scan.entry_method,
            )
        )

    return MultiScanResponse(scan_group_id=scan_group_id, results=results, summary=summarize_group(statuses))


def _build_single_extraction(
    entry_method: EntryMethod,
    image_bytes: bytes,
    content_type: str,
    manual_expiry: Optional[str],
    manual_mfg: Optional[str],
    manual_batch: Optional[str],
    manual_sku_text: Optional[str],
) -> tuple[VLMExtraction, str]:
    """Resolves a single-case extraction per the entry_method ladder rung.
    MANUAL never touches the VLM at all - fields come straight from the
    request body. The other three rungs each produce a normal VLMExtraction
    (BARCODE_GS1 via the GS1 element string, INNER_UNIT via the ordinary
    label prompt with a note appended, VLM_LABEL unchanged).
    """
    if entry_method == EntryMethod.MANUAL:
        extraction = VLMExtraction(
            product_name=manual_sku_text,
            batch_or_lot=manual_batch,
            manufacturing_date=parse_date_flexible(manual_mfg),
            expiry_or_use_by_date=parse_date_flexible(manual_expiry),
            # Forced low so LOW_CONFIDENCE fires via the normal reconcile()
            # threshold check - no hand-typed entry is auto-trustworthy.
            overall_confidence=0.0,
            notes="Manual entry (no legible label, barcode, or inner-unit photo).",
        )
        return extraction, "manual_entry"

    if entry_method == EntryMethod.BARCODE_GS1:
        return extract_barcode_gs1(image_bytes, content_type)

    if entry_method == EntryMethod.INNER_UNIT:
        extraction, raw_text = extract_label(image_bytes, content_type)
        sampled_note = "Sampled inner unit (case label/barcode unreadable)."
        extraction.notes = f"{sampled_note} {extraction.notes}" if extraction.notes else sampled_note
        return extraction, raw_text

    return extract_label(image_bytes, content_type)


@router.post("", response_model=Union[ScanResult, MultiScanResponse])
async def create_scan(
    image: UploadFile = File(...),
    po_number: Optional[str] = Form(default=None),
    mode: ScanMode = Form(default=ScanMode.SINGLE),
    entry_method: EntryMethod = Form(default=EntryMethod.VLM_LABEL),
    manual_expiry: Optional[str] = Form(default=None),
    manual_mfg: Optional[str] = Form(default=None),
    manual_batch: Optional[str] = Form(default=None),
    manual_sku_text: Optional[str] = Form(default=None),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> Union[ScanResult, MultiScanResponse]:
    image_bytes = await image.read()

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    filename = f"{uuid.uuid4().hex}_{image.filename or 'upload'}"
    image_path = os.path.join(UPLOAD_DIR, filename)
    with open(image_path, "wb") as f:
        f.write(image_bytes)

    po = None
    if po_number:
        po = session.exec(
            select(PurchaseOrder).where(
                PurchaseOrder.po_number == po_number, PurchaseOrder.store_id == current_user.store_id
            )
        ).first()

    if mode == ScanMode.MULTI:
        return _create_multi_scan(image_bytes, image.content_type or "", image_path, po, current_user, session)

    # Single mode (default) - unchanged from Phase 2-9 behavior when
    # entry_method is left at its default VLM_LABEL.
    extraction, raw_text = _build_single_extraction(
        entry_method, image_bytes, image.content_type or "", manual_expiry, manual_mfg, manual_batch, manual_sku_text
    )

    product = _match_product(session, extraction)
    po_line = _match_po_line(session, po, product)

    today = date.today()
    # SEAM: supplier_stats needs real batch history, which doesn't exist until
    # enough Batch rows accumulate — v0 skips SUPPLIER_ANOMALY until then.
    flags, status = reconcile(extraction, po_line, product, None, today)

    if entry_method == EntryMethod.MANUAL:
        # Forced per SPEC: manual entry always lands in review, regardless of
        # what reconcile() alone would have decided.
        flags.append(Flag(code=FlagCode.MANUAL_ENTRY, severity=FLAG_SEVERITY[FlagCode.MANUAL_ENTRY],
                           detail="fields were manually entered - no legible label, barcode, or inner-unit photo"))
        status = ReconciliationStatus.NEEDS_REVIEW

    remaining_days, remaining_pct = compute_remaining(extraction, product, today)

    scan = ScanEvent(
        store_id=current_user.store_id,
        po_id=po.id if po else None,
        matched_product_id=product.id if product else None,
        image_path=image_path,
        vlm_raw=raw_text,
        extracted_expiry=extraction.expiry_or_use_by_date,
        extracted_mfg=extraction.manufacturing_date,
        extracted_batch=extraction.batch_or_lot,
        extracted_sku_text=extraction.product_name,
        extracted_barcode=extraction.barcode_digits,
        vlm_confidence=extraction.overall_confidence,
        flags=_flags_to_stored(flags),
        status=ScanStatus(status.value),
        entry_method=entry_method,
        unverified_fields=extraction.unverified_fields,
    )
    session.add(scan)
    session.commit()
    session.refresh(scan)

    # Without this, an auto-approved scan would never appear in the
    # AuditEvent-backed recent-actions feed - no human ever calls
    # review_scan on it.
    if scan.status == ScanStatus.AUTO_APPROVED:
        record_auto_approval(session, scan, current_user.store_id)
        session.commit()

    return ScanResult(
        id=scan.id,
        extracted=ExtractedFields(
            expiry=scan.extracted_expiry,
            mfg=scan.extracted_mfg,
            batch=scan.extracted_batch,
            sku_text=scan.extracted_sku_text,
            barcode=scan.extracted_barcode,
            unverified=scan.unverified_fields or [],
        ),
        vlm_confidence=scan.vlm_confidence,
        matched_product=product.sku_code if product else None,
        matched_po_number=po.po_number if po else None,
        flags=[FlagOut(code=flag.code.value, severity=flag.severity.value, detail=flag.detail) for flag in flags],
        status=scan.status,
        remaining_days=remaining_days,
        remaining_pct=remaining_pct,
        notes=extraction.notes,
        entry_method=scan.entry_method,
    )


@router.get("", response_model=list[ScanResult])
def list_scans(
    status: Optional[ScanStatus] = None,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> list[ScanResult]:
    query = select(ScanEvent).where(ScanEvent.store_id == current_user.store_id)
    if status is not None:
        query = query.where(ScanEvent.status == status)
    scans = session.exec(query).all()
    scans_sorted = sorted(scans, key=lambda s: (_worst_severity_rank(s.flags), s.created_at))
    return [_to_scan_result(scan, session) for scan in scans_sorted]


@router.get("/{scan_id}", response_model=ScanDetail)
def get_scan(
    scan_id: int,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> ScanDetail:
    scan = session.get(ScanEvent, scan_id)
    if scan is None or scan.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="scan not found")

    base = _to_scan_result(scan, session)

    expected = None
    if scan.po_id is not None and scan.matched_product_id is not None:
        po_line = session.exec(
            select(POLine).where(POLine.po_id == scan.po_id, POLine.product_id == scan.matched_product_id)
        ).first()
        if po_line is not None:
            expected = ExpectedFields(
                batch=po_line.expected_batch,
                mfg=po_line.expected_mfg_date,
                expiry=po_line.expected_expiry_date,
                qty=po_line.expected_qty,
            )

    return ScanDetail(
        **base.model_dump(),
        expected=expected,
        reviewed_by=scan.reviewed_by,
        review_notes=scan.review_notes,
        vlm_raw=scan.vlm_raw,
    )


@router.post("/{scan_id}/review", response_model=ReviewResponse)
def review_scan(
    scan_id: int,
    body: ReviewRequest,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> ReviewResponse:
    # Ownership/existence check stays here (an auth concern); every domain
    # mutation lives in app.actions after Phase 22 - no router mutates
    # domain state directly.
    scan = session.get(ScanEvent, scan_id)
    if scan is None or scan.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="scan not found")

    batch_id = None

    if body.decision == ReviewDecision.APPROVE:
        scan, batch_id = approve_scan(session, scan, current_user, body)
    elif body.decision == ReviewDecision.REJECT:
        scan = reject_scan(session, scan, current_user, body)
    else:
        scan = escalate_scan(session, scan, current_user, body)

    return ReviewResponse(scan_id=scan.id, status=scan.status, batch_id=batch_id)


@router.get("/{scan_id}/rejection-memo.pdf")
def get_rejection_memo(
    scan_id: int,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> Response:
    scan = session.get(ScanEvent, scan_id)
    if scan is None or scan.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="scan not found")
    if not scan.rejection_memo_path or not os.path.exists(scan.rejection_memo_path):
        raise HTTPException(status_code=404, detail="no rejection memo for this scan")

    with open(scan.rejection_memo_path, "rb") as f:
        pdf_bytes = f.read()

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{os.path.basename(scan.rejection_memo_path)}"'},
    )


@router.get("/{scan_id}/image")
def get_scan_image(
    scan_id: int,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> Response:
    """Phase 22: evidence photos used to serve from a blanket unauthenticated
    /uploads static mount (removed in this phase) - now gated the same way
    as the rejection-memo PDF. Any authenticated user in the scan's own
    store can view it (not SUPERVISOR-only - workers already see these
    photos in the Review Queue).
    """
    scan = session.get(ScanEvent, scan_id)
    if scan is None or scan.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="scan not found")
    if not scan.image_path or not os.path.exists(scan.image_path):
        raise HTTPException(status_code=404, detail="no image for this scan")

    with open(scan.image_path, "rb") as f:
        image_bytes = f.read()

    media_type = mimetypes.guess_type(scan.image_path)[0] or "application/octet-stream"
    return Response(content=image_bytes, media_type=media_type)
