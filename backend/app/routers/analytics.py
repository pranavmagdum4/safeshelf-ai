from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from app.actions import get_or_compute_supplier_root_cause
from app.analytics import build_scan_quality_summary
from app.auth import require_supervisor
from app.db import get_session
from app.models import User
from app.schemas import RootCauseOut, ScanQualitySummary, SupplierDetail, SupplierScorecardRow
from app.supplier_scorecard import build_supplier_detail, build_supplier_scorecard

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@router.get("/scan-quality", response_model=ScanQualitySummary)
def get_scan_quality(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> ScanQualitySummary:
    data = build_scan_quality_summary(session, current_user.store_id, date_from, date_to)
    return ScanQualitySummary(**data)


@router.get("/suppliers", response_model=list[SupplierScorecardRow])
def get_supplier_scorecard(
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> list[SupplierScorecardRow]:
    rows = build_supplier_scorecard(session, current_user.store_id)
    return [SupplierScorecardRow(**row) for row in rows]


@router.get("/suppliers/{supplier_id}", response_model=SupplierDetail)
def get_supplier_detail(
    supplier_id: int,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> SupplierDetail:
    data = build_supplier_detail(session, current_user.store_id, supplier_id)
    if data is None:
        raise HTTPException(status_code=404, detail="supplier not found")

    # Phase 24: only present when this supplier currently has a rejection
    # cluster - None (not omitted) otherwise, same "no data" honesty as
    # every other optional stat on this page.
    root_cause = get_or_compute_supplier_root_cause(session, current_user.store_id, supplier_id)
    data["root_cause"] = RootCauseOut(**root_cause.__dict__) if root_cause else None

    return SupplierDetail(**data)
