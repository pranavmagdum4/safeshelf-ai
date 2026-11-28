import os
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlmodel import Session, select

from app.actions import confirm_po as confirm_po_action, discard_po as discard_po_action
from app.auth import get_current_user, require_supervisor
from app.db import get_session
from app.models import POLine, POSource, POStatus, Product, PurchaseOrder, User
from app.po_ingest import POConflictError, create_draft_po, parse_date_flexible, parse_po_document
from app.schemas import FlagOut, POActionResponse, POLineOut, POUploadResponse

router = APIRouter(prefix="/api/pos", tags=["pos"])

UPLOAD_DIR = os.path.join("uploads", "pos")


def _line_out(line: POLine, product: Optional[Product]) -> POLineOut:
    return POLineOut(
        id=line.id,
        raw_product_text=line.raw_product_text,
        matched_product=product.sku_code if product else None,
        expected_qty=line.expected_qty,
        expected_batch=line.expected_batch,
        expected_mfg_date=line.expected_mfg_date,
        expected_expiry_date=line.expected_expiry_date,
        match_confidence=line.match_confidence,
        flags=[FlagOut(**f) for f in line.flags],
        unit_cost=line.unit_cost,
    )


@router.get("")
def list_pos(
    status: POStatus = POStatus.OPEN,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    pos = session.exec(
        select(PurchaseOrder).where(PurchaseOrder.status == status, PurchaseOrder.store_id == current_user.store_id)
    ).all()

    result = []
    for po in pos:
        lines = session.exec(select(POLine).where(POLine.po_id == po.id)).all()
        # Reuses the same POLineOut shape as the upload response (_line_out)
        # so the frontend doesn't have to handle two different per-line
        # shapes depending on which endpoint it came from.
        line_out = []
        for line in lines:
            product = session.get(Product, line.product_id) if line.product_id else None
            line_out.append(_line_out(line, product))
        result.append(
            {
                "id": po.id,
                "po_number": po.po_number,
                "supplier_id": po.supplier_id,
                "expected_delivery_date": po.expected_delivery_date,
                "status": po.status,
                "document_type": po.document_type,
                "source": po.source,
                "lines": line_out,
            }
        )
    return result


@router.post("/upload", response_model=POUploadResponse)
async def upload_po(
    file: UploadFile = File(...),
    po_number: Optional[str] = Form(default=None),
    supplier_name: Optional[str] = Form(default=None),
    expected_delivery_date: Optional[str] = Form(default=None),
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> POUploadResponse:
    file_bytes = await file.read()

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    filename = f"{uuid.uuid4().hex}_{file.filename or 'upload'}"
    file_path = os.path.join(UPLOAD_DIR, filename)
    with open(file_path, "wb") as f:
        f.write(file_bytes)

    parsed = parse_po_document(file_bytes, file.content_type or "", file.filename or "")

    try:
        po = create_draft_po(
            session,
            parsed,
            store_id=current_user.store_id,
            source=POSource.UPLOAD,
            po_number_override=po_number,
            supplier_name_override=supplier_name,
            expected_delivery_date_override=parse_date_flexible(expected_delivery_date),
            source_file_path=file_path,
        )
    except POConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    lines = session.exec(select(POLine).where(POLine.po_id == po.id)).all()
    lines_out = []
    for line in lines:
        product = session.get(Product, line.product_id) if line.product_id else None
        lines_out.append(_line_out(line, product))

    return POUploadResponse(
        po_id=po.id,
        po_number=po.po_number,
        status=po.status,
        document_type=po.document_type,
        overall_confidence=parsed.overall_confidence,
        lines=lines_out,
        lines_skipped=parsed.lines_skipped,
        notes=parsed.notes,
    )


@router.post("/{po_id}/confirm", response_model=POActionResponse)
def confirm_po(
    po_id: int,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> POActionResponse:
    # Ownership/existence check stays here (an auth concern); the mutation
    # (and its AuditEvent) lives in app.actions after Phase 22.
    po = session.get(PurchaseOrder, po_id)
    if po is None or po.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="PO not found")

    po = confirm_po_action(session, po, current_user)

    return POActionResponse(id=po.id, status=po.status)


@router.delete("/{po_id}", response_model=POActionResponse)
def discard_po(
    po_id: int,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> POActionResponse:
    # Ownership/existence check stays here (an auth concern); the DRAFT/
    # PARSE_FAILED domain check, the deletion itself and its AuditEvent all
    # live in app.actions - no router mutates domain state directly.
    po = session.get(PurchaseOrder, po_id)
    if po is None or po.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="PO not found")

    previous_status = discard_po_action(session, po, current_user)

    return POActionResponse(id=po_id, status=previous_status)
