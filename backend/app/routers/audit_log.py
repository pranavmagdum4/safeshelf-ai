from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.audit_log import build_audit_log
from app.auth import require_supervisor
from app.db import get_session
from app.models import AuditEntityType, User
from app.schemas import AuditLogItem, AuditLogResponse

router = APIRouter(prefix="/api/audit-log", tags=["audit-log"])


@router.get("", response_model=AuditLogResponse)
def get_audit_log(
    limit: int = 50,
    offset: int = 0,
    entity_type: Optional[AuditEntityType] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> AuditLogResponse:
    rows, total = build_audit_log(session, current_user.store_id, limit, offset, entity_type, date_from, date_to)
    return AuditLogResponse(items=[AuditLogItem(**r) for r in rows], total=total)
