from datetime import date

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session

from app.auth import require_supervisor
from app.db import get_session
from app.models import User
from app.reports import build_inspection_data, render_inspection_pack
from app.schemas import ReportsRangeSummary

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/inspection-pack/summary", response_model=ReportsRangeSummary)
def get_inspection_pack_summary(
    date_from: date,
    date_to: date,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> ReportsRangeSummary:
    # Reuses Phase 14's build_inspection_data (already unit-tested for count
    # correctness) but skips PDF rendering entirely - just the cheap summary,
    # so the Reports screen can preview a range before exporting it.
    data = build_inspection_data(session, current_user.store_id, date_from, date_to)
    return ReportsRangeSummary(**data["summary"])


@router.get("/inspection-pack")
def get_inspection_pack(
    date_from: date,
    date_to: date,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> Response:
    data = build_inspection_data(session, current_user.store_id, date_from, date_to)
    pdf_bytes = render_inspection_pack(data)
    filename = f"fssai-inspection-pack_{date_from.isoformat()}_{date_to.isoformat()}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
