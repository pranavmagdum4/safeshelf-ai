from datetime import date

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.auth import require_supervisor
from app.dashboard import build_dashboard_summary, build_recent_actions
from app.db import get_session
from app.models import User
from app.schemas import DashboardSummary, RecentActionItem

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummary)
def get_dashboard_summary(
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> DashboardSummary:
    data = build_dashboard_summary(session, current_user.store_id, date.today())
    return DashboardSummary(**data)


@router.get("/recent-actions", response_model=list[RecentActionItem])
def get_recent_actions(
    limit: int = 20,
    offset: int = 0,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> list[RecentActionItem]:
    rows = build_recent_actions(session, current_user.store_id, limit, offset)
    return [RecentActionItem(**row) for row in rows]
