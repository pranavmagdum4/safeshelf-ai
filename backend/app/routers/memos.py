from sqlmodel import Session, select

from fastapi import APIRouter, Depends

from app.auth import require_supervisor
from app.db import get_session
from app.models import Product, PurchaseOrder, ScanEvent, Supplier, User
from app.schemas import MemoOut

router = APIRouter(prefix="/api/memos", tags=["memos"])


@router.get("", response_model=list[MemoOut])
def list_memos(
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> list[MemoOut]:
    scans = session.exec(
        select(ScanEvent)
        .where(ScanEvent.store_id == current_user.store_id, ScanEvent.rejection_memo_path.is_not(None))
        .order_by(ScanEvent.reviewed_at.desc())
    ).all()

    out = []
    for scan in scans:
        product = session.get(Product, scan.matched_product_id) if scan.matched_product_id else None
        po = session.get(PurchaseOrder, scan.po_id) if scan.po_id else None
        supplier = session.get(Supplier, po.supplier_id) if po else None
        out.append(
            MemoOut(
                id=scan.id,
                date=(scan.reviewed_at.date() if scan.reviewed_at else scan.created_at.date()),
                supplier=supplier.name if supplier else None,
                product=product.name if product else None,
                link=f"/api/scans/{scan.id}/rejection-memo.pdf",
            )
        )
    return out
