"""Audit Log screen aggregation (ad-hoc follow-up after Phase 25).

The nav item "Audit Log" (SPEC.md's Phase 16 nav list) sat as a
ComingSoonPage stub through every phase from 16 to 25 - no phase ever
claimed the full screen as a deliverable; Phase 18 only built the
Dashboard's abbreviated "Recent Staff Actions" widget. This closes that gap
with a proper, filterable, paginated view over the complete AuditEvent
trail.

Deliberately reads ALL entity types with no curated subset - unlike
dashboard.py's build_recent_actions (which intentionally excludes
COMPLIANCE_QUERY as "not a staff action" for the dashboard feed), a full
audit/compliance review needs literally everything, including compliance
questions asked. Same read-only pattern as dashboard.py: attribution and
evidence-derived context come straight from what was snapshotted at
write-time in app.actions - no re-joining against current entity state.
"""

from datetime import date, datetime, time
from typing import Optional

from sqlmodel import Session, select

from app.models import AuditEntityType, AuditEvent


def build_audit_log(
    session: Session,
    store_id: int,
    limit: int,
    offset: int,
    entity_type: Optional[AuditEntityType] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> tuple[list[dict], int]:
    query = select(AuditEvent).where(AuditEvent.store_id == store_id)
    if entity_type is not None:
        query = query.where(AuditEvent.entity_type == entity_type)
    if date_from is not None:
        query = query.where(AuditEvent.created_at >= datetime.combine(date_from, time.min))
    if date_to is not None:
        query = query.where(AuditEvent.created_at <= datetime.combine(date_to, time.max))

    events = session.exec(query).all()
    # id as a secondary sort key: two events can share the exact same
    # timestamp, and the query above has no ORDER BY of its own - same
    # tiebreaker discipline as dashboard.py's build_recent_actions.
    events_sorted = sorted(events, key=lambda e: (e.created_at, e.id), reverse=True)
    total = len(events_sorted)
    page = events_sorted[offset : offset + limit]

    rows = []
    for event in page:
        flags = event.evidence.get("flags") or []
        rows.append(
            {
                "id": event.id,
                "entity_type": event.entity_type.value,
                "entity_id": event.entity_id,
                "action": event.action,
                "actor_type": event.actor_type.value,
                "actor_name": event.actor_name,
                "when": event.created_at,
                "rationale": event.rationale,
                "product": event.evidence.get("product_name"),
                "key_flag": flags[0]["code"] if flags else None,
                "emitted_by": event.emitted_by,
            }
        )
    return rows, total
