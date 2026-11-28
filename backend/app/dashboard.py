"""Dashboard KPI + Recent Staff Actions aggregation (Phase 18).

Pure aggregation over existing ScanEvent/Batch rows - no new tables, no
invented numbers. Split the same way as Phase 14/15: a data-assembly
function per endpoint, each unit-testable without an HTTP round trip.
"""

from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlmodel import Session, select

from app.models import AuditEntityType, AuditEvent, Batch, BatchStatus, Product, ScanEvent, ScanStatus
from app.prediction import WorklistBucket, bucket_for


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    return datetime.combine(day, time.min), datetime.combine(day, time.max)


def _scans_on_day(session: Session, store_id: int, day: date) -> list[ScanEvent]:
    start, end = _day_bounds(day)
    return session.exec(
        select(ScanEvent).where(
            ScanEvent.store_id == store_id,
            ScanEvent.created_at >= start,
            ScanEvent.created_at <= end,
        )
    ).all()


def _quality_metrics(all_scans: list[ScanEvent]) -> tuple[Optional[float], Optional[float]]:
    """Pure: the two "honest" quality numbers, computed all-time (not
    scoped to today) - a running signal of overall system quality, distinct
    from the day-to-day operational KPIs. None (not 0) when there's no data
    yet, so the frontend can show "no data" instead of a misleading 0%.
    """
    if not all_scans:
        return None, None
    avg_confidence = sum(s.vlm_confidence for s in all_scans) / len(all_scans)
    auto_approved_pct = sum(1 for s in all_scans if s.status == ScanStatus.AUTO_APPROVED) / len(all_scans)
    return avg_confidence, auto_approved_pct


def build_dashboard_summary(session: Session, store_id: int, today: date) -> dict:
    yesterday = today - timedelta(days=1)
    today_scans = _scans_on_day(session, store_id, today)
    yesterday_scans = _scans_on_day(session, store_id, yesterday)

    # "Compliance Flags" counts every individual flag occurrence (same
    # convention as the Phase 14 inspection pack's flag_counts table) rather
    # than just the number of scans that had at least one flag.
    flags_today = sum(len(s.flags) for s in today_scans)
    flags_yesterday = sum(len(s.flags) for s in yesterday_scans)

    pending_review = session.exec(
        select(ScanEvent).where(ScanEvent.store_id == store_id, ScanEvent.status == ScanStatus.NEEDS_REVIEW)
    ).all()

    active_batches = session.exec(
        select(Batch).where(Batch.store_id == store_id, Batch.status == BatchStatus.ACTIVE)
    ).all()
    near_expiry_count = 0
    for batch in active_batches:
        product = session.get(Product, batch.product_id)
        total_shelf_life = product.default_shelf_life_days if product else None
        if bucket_for(batch.remaining_life_days, total_shelf_life) in (WorklistBucket.PULL_NOW, WorklistBucket.WATCH):
            near_expiry_count += 1

    all_scans = session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all()
    avg_confidence, auto_approved_pct = _quality_metrics(all_scans)

    return {
        "cases_scanned_today": len(today_scans),
        "compliance_flags_today": flags_today,
        "compliance_flags_delta": flags_today - flags_yesterday,
        "pending_human_review": len(pending_review),
        "near_expiry_batches": near_expiry_count,
        "avg_vlm_confidence": avg_confidence,
        "auto_approved_pct": auto_approved_pct,
    }


# Phase 22/23/24: reads AuditEvent exclusively (SCAN, PO, DISPOSITION, and
# SUPPLIER entities - BATCH events don't exist yet). Attribution and
# evidence come straight from what was snapshotted at write-time in
# app.actions - no re-joining against current ScanEvent/PurchaseOrder/Batch
# state. Disposition decisions (Phase 23) and root-cause analyses (Phase 24)
# must "appear in the audit feed" per SPEC.
_RECENT_ACTIONS_ENTITY_TYPES = (AuditEntityType.SCAN, AuditEntityType.PO, AuditEntityType.DISPOSITION, AuditEntityType.SUPPLIER)


def build_recent_actions(session: Session, store_id: int, limit: int, offset: int) -> list[dict]:
    events = session.exec(
        select(AuditEvent).where(
            AuditEvent.store_id == store_id,
            AuditEvent.entity_type.in_(_RECENT_ACTIONS_ENTITY_TYPES),
        )
    ).all()

    # id as a secondary key: two actions can share the exact same
    # timestamp, and the underlying query has no ORDER BY of its own, so a
    # tiebreaker keeps this deterministic across runs (same discipline as
    # the Phase 18/19 ordering fix).
    events_sorted = sorted(events, key=lambda e: (e.created_at, e.id), reverse=True)
    page = events_sorted[offset : offset + limit]

    rows = []
    for event in page:
        flags = event.evidence.get("flags") or []
        rows.append(
            {
                "entity_type": event.entity_type.value,
                "entity_id": event.entity_id,
                "action": event.action,
                "actor_type": event.actor_type.value,
                "actor_name": event.actor_name,
                "when": event.created_at,
                "rationale": event.rationale,
                "product": event.evidence.get("product_name"),
                "key_flag": flags[0]["code"] if flags else None,
            }
        )
    return rows
