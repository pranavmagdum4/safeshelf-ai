from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.auth import get_current_user
from app.db import get_session
from app.models import Batch, BatchStatus, Product, Supplier, User
from app.prediction import WorklistBucket, bucket_for, remaining_pct_for_batch
from app.schemas import WorklistItem, WorklistResponse

router = APIRouter(prefix="/api/worklist", tags=["worklist"])


@router.get("", response_model=WorklistResponse)
def get_worklist(
    current_user: User = Depends(get_current_user), session: Session = Depends(get_session)
) -> WorklistResponse:
    # Phase D2a: quarantined batches are excluded outright. A batch held
    # after a product-safety complaint must not be offered for picking at
    # all - leaving it in the list with a badge would still put it in a
    # picker's hands.
    batches = session.exec(
        select(Batch).where(
            Batch.status == BatchStatus.ACTIVE,
            Batch.store_id == current_user.store_id,
            Batch.quarantined == False,  # noqa: E712 - SQL comparison, not a Python truth test
        )
    ).all()

    buckets: dict[WorklistBucket, list[WorklistItem]] = {
        WorklistBucket.PULL_NOW: [],
        WorklistBucket.WATCH: [],
        WorklistBucket.OK: [],
    }

    for batch in batches:
        product = session.get(Product, batch.product_id)
        supplier = session.get(Supplier, batch.supplier_id)
        total_shelf_life = product.default_shelf_life_days if product else None

        item = WorklistItem(
            batch_id=batch.id,
            product_sku=product.sku_code if product else "unknown",
            product_name=product.name if product else "unknown",
            supplier_name=supplier.name if supplier else "unknown",
            batch_code=batch.batch_code,
            printed_expiry=batch.printed_expiry,
            unit_count=batch.unit_count,
            remaining_life_days=batch.remaining_life_days,
            remaining_pct=remaining_pct_for_batch(batch.remaining_life_days, total_shelf_life),
            received_date=batch.received_date,
        )
        bucket = bucket_for(batch.remaining_life_days, total_shelf_life)
        buckets[bucket].append(item)

    for items in buckets.values():
        items.sort(key=lambda item: item.remaining_life_days)

    return WorklistResponse(
        pull_now=buckets[WorklistBucket.PULL_NOW],
        watch=buckets[WorklistBucket.WATCH],
        ok=buckets[WorklistBucket.OK],
        counts={bucket.value.lower(): len(items) for bucket, items in buckets.items()},
    )
