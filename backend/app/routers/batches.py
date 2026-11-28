from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from app.actions import release_batch_from_quarantine
from app.auth import require_supervisor
from app.db import get_session
from app.models import Batch, Product, User
from app.schemas import UnquarantineRequest, UnquarantineResponse

router = APIRouter(prefix="/api/batches", tags=["batches"])


@router.post("/{batch_id}/unquarantine", response_model=UnquarantineResponse)
def unquarantine_batch(
    batch_id: int,
    body: UnquarantineRequest,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> UnquarantineResponse:
    """Releases a batch from quarantine back into normal circulation.

    SUPERVISOR-only: quarantine can be set by resolving a complaint as a
    safety issue, but undoing it is a decision about putting stock back in
    front of customers.

    Ownership/existence check stays here (an auth concern); the mandatory-
    reason rule and the mutation both live in app.actions.
    """
    batch = session.get(Batch, batch_id)
    if batch is None or batch.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="batch not found")

    was_quarantined = batch.quarantined
    product = session.get(Product, batch.product_id) if batch.product_id else None
    batch = release_batch_from_quarantine(session, current_user, batch, body.reason, product)

    return UnquarantineResponse(
        batch_id=batch.id,
        batch_code=batch.batch_code,
        quarantined=batch.quarantined,
        reason=(body.reason or "").strip(),
        was_quarantined=was_quarantined,
    )
