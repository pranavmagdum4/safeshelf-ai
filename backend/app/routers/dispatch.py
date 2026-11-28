from datetime import datetime

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.actions import record_dispatch_decision
from app.auth import get_current_user
from app.db import get_session
from app.dispatch import evaluate_dispatch
from app.models import Batch, Product, User
from app.schemas import DispatchCheckRequest, DispatchCheckResponse, DispatchResultOut

router = APIRouter(prefix="/api/dispatch", tags=["dispatch"])


@router.post("/check", response_model=DispatchCheckResponse)
def check_dispatch(
    body: DispatchCheckRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> DispatchCheckResponse:
    """Runs the FSSAI dispatch-eligibility gate over a list of batches.

    Any authenticated user may call it - a picker needs to know whether the
    case in their hand may go out, and gating that behind SUPERVISOR would
    push people to skip the check.

    Ownership/existence checks stay here (an auth concern); the rule itself
    lives in app.dispatch (pure) and the AuditEvent write in app.actions.
    A single evaluation timestamp is used for the whole request so every
    batch in one pick list is judged against the same instant.
    """
    evaluated_at = datetime.utcnow()

    results: list[DispatchResultOut] = []
    not_found: list[int] = []
    wrote_audit = False

    for batch_id in body.batch_ids:
        batch = session.get(Batch, batch_id)
        if batch is None or batch.store_id != current_user.store_id:
            not_found.append(batch_id)
            continue

        product = session.get(Product, batch.product_id) if batch.product_id else None
        evaluation = evaluate_dispatch(batch, product, evaluated_at)

        # BLOCKED/REVIEW are audited; ELIGIBLE deliberately is not (see
        # record_dispatch_decision).
        if record_dispatch_decision(session, current_user, batch, evaluation, product) is not None:
            wrote_audit = True

        results.append(
            DispatchResultOut(
                batch_id=batch.id,
                batch_code=batch.batch_code,
                product_sku=product.sku_code if product else None,
                product_name=product.name if product else None,
                printed_expiry=batch.printed_expiry,
                quarantined=batch.quarantined,
                decision=evaluation.decision.value,
                reason=evaluation.reason,
                rule_version=evaluation.rule_version,
                remaining_days=evaluation.remaining_days,
                remaining_pct=evaluation.remaining_pct,
                total_shelf_life_days=evaluation.total_shelf_life_days,
            )
        )

    # record_audit_event only flushes; one commit for the whole request, and
    # none at all when every batch came back ELIGIBLE.
    if wrote_audit:
        session.commit()

    return DispatchCheckResponse(results=results, not_found=not_found)
