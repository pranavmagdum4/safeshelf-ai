from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.actions import quarantine_batch_for_complaint, record_complaint
from app.auth import get_current_user, require_supervisor
from app.db import get_session
from app.models import Batch, Complaint, Product, User
from app.provenance import build_complaint_provenance
from app.schemas import (
    ComplaintListItem,
    ComplaintProvenanceResponse,
    ComplaintRequest,
    ComplaintResponse,
    QuarantineResponse,
    RootCauseOut,
)

router = APIRouter(prefix="/api/complaints", tags=["complaints"])


def _load_complaint(session: Session, complaint_id: int, current_user: User) -> Complaint:
    """Shared fetch + ownership check. Store scoping is on the complaint
    itself, so a complaint from another store is a plain 404 - never a
    partial answer that leaks its existence.
    """
    complaint = session.get(Complaint, complaint_id)
    if complaint is None or complaint.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="complaint not found")
    return complaint


@router.post("", response_model=ComplaintResponse)
def create_complaint(
    body: ComplaintRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> ComplaintResponse:
    # Ownership/existence check stays here (an auth concern); the mutation
    # (Complaint creation + root-cause analysis + AuditEvent) lives in
    # app.actions.record_complaint.
    batch = session.get(Batch, body.batch_id)
    if batch is None or batch.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="batch not found")

    # SEAM: complaints are labeled failures that will train Engine 2. v0 only captures them.
    complaint, root_cause = record_complaint(session, current_user, batch, body.complaint_type, body.notes)

    return ComplaintResponse(id=complaint.id, root_cause=RootCauseOut(**root_cause.__dict__))


@router.get("", response_model=list[ComplaintListItem])
def list_complaints(
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> list[ComplaintListItem]:
    """Store-scoped complaint list, newest first - the Root Cause screen's
    selector. Added in D2a because there was no way to reach a complaint by
    id from the UI at all.
    """
    complaints = session.exec(
        select(Complaint)
        .where(Complaint.store_id == current_user.store_id)
        .order_by(Complaint.created_at.desc(), Complaint.id.desc())
    ).all()

    rows: list[ComplaintListItem] = []
    for complaint in complaints:
        batch = session.get(Batch, complaint.batch_id)
        product = session.get(Product, batch.product_id) if batch and batch.product_id else None
        rows.append(
            ComplaintListItem(
                id=complaint.id,
                created_at=complaint.created_at,
                complaint_type=complaint.complaint_type,
                notes=complaint.notes,
                batch_id=complaint.batch_id,
                batch_code=batch.batch_code if batch else "(batch not found)",
                product_name=product.name if product else None,
                quarantined=batch.quarantined if batch else False,
            )
        )
    return rows


@router.get("/{complaint_id}/provenance", response_model=ComplaintProvenanceResponse)
def get_complaint_provenance(
    complaint_id: int,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> ComplaintProvenanceResponse:
    """The complete chain behind a complaint, as one ordered timeline.

    Read-only: opening a complaint must never mutate anything, so unlike the
    supplier detail route this does not trigger a root-cause recompute.
    """
    complaint = _load_complaint(session, complaint_id, current_user)
    data = build_complaint_provenance(session, complaint, datetime.utcnow())
    return ComplaintProvenanceResponse(**data)


@router.post("/{complaint_id}/quarantine", response_model=QuarantineResponse)
def quarantine_complaint_batch(
    complaint_id: int,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> QuarantineResponse:
    """Resolve a complaint as a product-safety issue: puts the implicated
    batch on hold. The mutation and its AuditEvent live in app.actions.
    """
    complaint = _load_complaint(session, complaint_id, current_user)

    batch = session.get(Batch, complaint.batch_id)
    if batch is None or batch.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="batch not found")

    product = session.get(Product, batch.product_id) if batch.product_id else None
    batch = quarantine_batch_for_complaint(session, current_user, complaint, batch, product)

    return QuarantineResponse(
        batch_id=batch.id,
        batch_code=batch.batch_code,
        quarantined=batch.quarantined,
        complaint_id=complaint.id,
    )
