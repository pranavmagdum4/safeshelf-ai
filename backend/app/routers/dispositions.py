from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.actions import decide_disposition, get_or_create_disposition
from app.auth import get_current_user, require_supervisor
from app.db import get_session
from app.models import Batch, BatchStatus, Disposition, Product, Supplier, User
from app.prediction import remaining_pct_for_batch
from app.schemas import DispositionDecideRequest, DispositionDecideResponse, DispositionOut

router = APIRouter(prefix="/api/dispositions", tags=["dispositions"])


def _disposition_out(disposition: Disposition, batch: Batch, product, supplier) -> DispositionOut:
    total_shelf_life = product.default_shelf_life_days if product else None
    return DispositionOut(
        id=disposition.id,
        batch_id=batch.id,
        product_sku=product.sku_code if product else "unknown",
        product_name=product.name if product else "unknown",
        supplier_name=supplier.name if supplier else "unknown",
        batch_code=batch.batch_code,
        printed_expiry=batch.printed_expiry,
        unit_count=batch.unit_count,
        remaining_life_days=batch.remaining_life_days,
        remaining_pct=remaining_pct_for_batch(batch.remaining_life_days, total_shelf_life),
        recommended_action=disposition.recommended_action,
        rationale=disposition.rationale,
        markdown_floor=disposition.markdown_floor,
        status=disposition.status,
        decided_by=disposition.decided_by,
        decided_at=disposition.decided_at,
    )


@router.get("", response_model=list[DispositionOut])
def list_dispositions(
    current_user: User = Depends(get_current_user), session: Session = Depends(get_session)
) -> list[DispositionOut]:
    """At-risk ACTIVE batches with a recommendation - a batch currently
    recommending NO_ACTION is not "at risk" and doesn't appear. Any
    authenticated store user can view (same as the Worklist this is meant to
    sit alongside); only a SUPERVISOR can accept/reject (see decide below).
    """
    batches = session.exec(
        select(Batch).where(Batch.status == BatchStatus.ACTIVE, Batch.store_id == current_user.store_id)
    ).all()

    rows: list[DispositionOut] = []
    for batch in batches:
        disposition = get_or_create_disposition(session, batch, current_user.store_id)
        if disposition is None:
            continue
        product = session.get(Product, batch.product_id)
        supplier = session.get(Supplier, batch.supplier_id)
        rows.append(_disposition_out(disposition, batch, product, supplier))

    rows.sort(key=lambda r: r.remaining_life_days)
    return rows


@router.post("/{disposition_id}/decide", response_model=DispositionDecideResponse)
def decide(
    disposition_id: int,
    body: DispositionDecideRequest,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> DispositionDecideResponse:
    # Ownership/existence check stays here (an auth concern); the "already
    # decided" domain check and the mutation itself live in app.actions.
    disposition = session.get(Disposition, disposition_id)
    if disposition is None or disposition.store_id != current_user.store_id:
        raise HTTPException(status_code=404, detail="disposition not found")

    disposition = decide_disposition(session, disposition, current_user, body.decision, body.notes)
    return DispositionDecideResponse(id=disposition.id, status=disposition.status)
