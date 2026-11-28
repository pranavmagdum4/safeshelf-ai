"""Scan Quality analytics aggregation (Phase 20).

Pure aggregation over ScanEvent rows for one store, optionally bounded by a
date range. No new state, no invented metrics - every number here is a
direct count/average/percentage over real rows. None (not 0) is returned
for any rate when there's no data to compute it from, same discipline as
Phase 18's dashboard quality numbers.
"""

from datetime import date, datetime, time
from typing import Optional

from sqlmodel import Session, select

from app.models import EntryMethod, ScanEvent, ScanStatus

CONFIDENCE_BUCKET_COUNT = 10

# Friendly labels for non-default entry methods - each represents a
# fallback-ladder rung, itself a proxy for the standard VLM-label read
# failing (glare, curved label, faded thermal print, etc).
ENTRY_METHOD_LABELS = {
    EntryMethod.BARCODE_GS1: "GS1 barcode fallback used",
    EntryMethod.INNER_UNIT: "Inner-unit photo fallback used",
    EntryMethod.MANUAL: "Manual entry fallback used",
}


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    return datetime.combine(day, time.min), datetime.combine(day, time.max)


def _confidence_bucket_index(confidence: float) -> int:
    # Clamp confidence == 1.0 into the last bucket rather than spilling into
    # an eleventh one.
    return min(int(confidence * CONFIDENCE_BUCKET_COUNT), CONFIDENCE_BUCKET_COUNT - 1)


def _confidence_bucket_label(index: int) -> str:
    lo = index * 100 // CONFIDENCE_BUCKET_COUNT
    hi = (index + 1) * 100 // CONFIDENCE_BUCKET_COUNT
    return f"{lo}-{hi}%"


def build_scan_quality_summary(
    session: Session, store_id: int, date_from: Optional[date], date_to: Optional[date]
) -> dict:
    query = select(ScanEvent).where(ScanEvent.store_id == store_id)
    if date_from is not None:
        query = query.where(ScanEvent.created_at >= _day_bounds(date_from)[0])
    if date_to is not None:
        query = query.where(ScanEvent.created_at <= _day_bounds(date_to)[1])
    scans = session.exec(query).all()

    total = len(scans)

    bucket_counts = [0] * CONFIDENCE_BUCKET_COUNT
    for scan in scans:
        bucket_counts[_confidence_bucket_index(scan.vlm_confidence)] += 1
    confidence_distribution = [
        {"range_label": _confidence_bucket_label(i), "count": bucket_counts[i]}
        for i in range(CONFIDENCE_BUCKET_COUNT)
    ]

    auto_approved = sum(1 for s in scans if s.status == ScanStatus.AUTO_APPROVED)
    human_reviewed = sum(1 for s in scans if s.status in (ScanStatus.APPROVED, ScanStatus.REJECTED))
    pending = sum(1 for s in scans if s.status == ScanStatus.NEEDS_REVIEW)

    # One combined, ranked "failure reasons" list mixing flag-code counts
    # (why a scan needed attention) with non-default entry-method counts
    # (how often the standard VLM-label read failed outright) - the entry
    # method itself is a failure signal, not just a flag.
    reason_counts: dict[tuple[str, str], int] = {}
    for scan in scans:
        for flag in scan.flags:
            key = ("flag", flag["code"])
            reason_counts[key] = reason_counts.get(key, 0) + 1
        if scan.entry_method != EntryMethod.VLM_LABEL:
            key = ("entry_method", scan.entry_method.value)
            reason_counts[key] = reason_counts.get(key, 0) + 1

    top_failure_reasons = [
        {
            "kind": kind,
            "code": code,
            "label": ENTRY_METHOD_LABELS.get(EntryMethod(code), code) if kind == "entry_method" else code,
            "count": count,
        }
        for (kind, code), count in sorted(reason_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    return {
        "total_scans": total,
        "confidence_distribution": confidence_distribution,
        "auto_approved_pct": (auto_approved / total) if total else None,
        "human_reviewed_pct": (human_reviewed / total) if total else None,
        "pending_pct": (pending / total) if total else None,
        "top_failure_reasons": top_failure_reasons,
    }
