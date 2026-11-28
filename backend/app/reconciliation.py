from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from typing import Optional

from app.config import settings
from app.models import POLine, Product
from app.vlm import VLMExtraction


class FlagCode(str, Enum):
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    EXPIRED_ON_ARRIVAL = "EXPIRED_ON_ARRIVAL"
    INSUFFICIENT_SHELF_LIFE = "INSUFFICIENT_SHELF_LIFE"
    SKU_MISMATCH = "SKU_MISMATCH"
    EXPIRY_MISMATCH = "EXPIRY_MISMATCH"
    SHELF_LIFE_INCONSISTENT = "SHELF_LIFE_INCONSISTENT"
    SUPPLIER_ANOMALY = "SUPPLIER_ANOMALY"
    NO_PO_MATCH = "NO_PO_MATCH"
    UNREADABLE_EXPIRY = "UNREADABLE_EXPIRY"
    UNMATCHED_PRODUCT = "UNMATCHED_PRODUCT"  # Phase 10: PO line couldn't be matched to SKU master
    MANUAL_ENTRY = "MANUAL_ENTRY"  # Phase 13: fields were hand-typed, not read from a label/barcode


class Severity(str, Enum):
    CRITICAL = "critical"
    WARNING = "warning"


FLAG_SEVERITY: dict[FlagCode, Severity] = {
    FlagCode.LOW_CONFIDENCE: Severity.CRITICAL,
    FlagCode.EXPIRED_ON_ARRIVAL: Severity.CRITICAL,
    FlagCode.INSUFFICIENT_SHELF_LIFE: Severity.CRITICAL,
    FlagCode.SKU_MISMATCH: Severity.CRITICAL,
    FlagCode.EXPIRY_MISMATCH: Severity.WARNING,
    FlagCode.SHELF_LIFE_INCONSISTENT: Severity.WARNING,
    FlagCode.SUPPLIER_ANOMALY: Severity.WARNING,
    FlagCode.NO_PO_MATCH: Severity.WARNING,
    FlagCode.UNREADABLE_EXPIRY: Severity.CRITICAL,
    FlagCode.UNMATCHED_PRODUCT: Severity.WARNING,
    FlagCode.MANUAL_ENTRY: Severity.WARNING,
}


class ReconciliationStatus(str, Enum):
    AUTO_APPROVED = "AUTO_APPROVED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


@dataclass
class Flag:
    code: FlagCode
    severity: Severity
    detail: str


@dataclass
class SupplierStats:
    # SEAM: v0 computes a trivial local mean from this store's own scan
    # history. Cross-operator/benchmarked supplier stats are OUT of scope.
    prior_scan_count: int
    mean_remaining_pct: float


def _flag(code: FlagCode, detail: str) -> Flag:
    return Flag(code=code, severity=FLAG_SEVERITY[code], detail=detail)


def _total_shelf_life_days(extraction: VLMExtraction, product: Optional[Product]) -> Optional[int]:
    if product is not None:
        return product.default_shelf_life_days
    if extraction.manufacturing_date is not None and extraction.expiry_or_use_by_date is not None:
        return (extraction.expiry_or_use_by_date - extraction.manufacturing_date).days
    return None


def compute_remaining(
    extraction: VLMExtraction, product: Optional[Product], today: date
) -> tuple[Optional[int], Optional[float]]:
    """Public so callers (e.g. the scans router) can surface remaining_days /
    remaining_pct without re-deriving the total-shelf-life fallback logic."""
    if extraction.expiry_or_use_by_date is None:
        return None, None
    remaining_days = (extraction.expiry_or_use_by_date - today).days
    total_shelf_life = _total_shelf_life_days(extraction, product)
    if not total_shelf_life:
        return remaining_days, None
    return remaining_days, remaining_days / total_shelf_life


def reconcile(
    extraction: VLMExtraction,
    po_line: Optional[POLine],
    product: Optional[Product],
    supplier_stats: Optional[SupplierStats],
    today: date,
) -> tuple[list[Flag], ReconciliationStatus]:
    """Pure, DB-independent decision function. `po_line` and `product` are
    already-resolved records (matching itself happens in the caller, e.g. a
    router doing PO/SKU lookups) — this function only judges what it's given.
    No DB session, no I/O, safe to call from a unit test with plain objects.
    """
    flags: list[Flag] = []

    low_overall = extraction.overall_confidence < settings.VLM_CONFIDENCE_THRESHOLD
    if low_overall or extraction.unverified_fields:
        # One LOW_CONFIDENCE flag covers both triggers. A field the per-field
        # guard blanked must be typed by a human, so it can never auto-approve
        # even when overall_confidence clears the threshold.
        reasons = []
        if low_overall:
            reasons.append(
                f"overall_confidence {extraction.overall_confidence:.2f} is below "
                f"threshold {settings.VLM_CONFIDENCE_THRESHOLD:.2f}"
            )
        if extraction.unverified_fields:
            reasons.append(
                f"unverified (field confidence below {settings.FIELD_CONFIDENCE_MIN:.2f}, left blank "
                f"for the reviewer): {', '.join(extraction.unverified_fields)}"
            )
        flags.append(_flag(FlagCode.LOW_CONFIDENCE, "; ".join(reasons)))

    if extraction.expiry_or_use_by_date is None:
        flags.append(_flag(FlagCode.UNREADABLE_EXPIRY, "no expiry date could be extracted from the label"))

    if po_line is None:
        flags.append(_flag(FlagCode.NO_PO_MATCH, "no PO/line matched to this scan"))

    if product is not None and po_line is not None and product.id != po_line.product_id:
        flags.append(
            _flag(
                FlagCode.SKU_MISMATCH,
                f"extracted product (id={product.id}, sku={product.sku_code}) does not match "
                f"the PO line's expected product (id={po_line.product_id})",
            )
        )

    if extraction.expiry_or_use_by_date is not None and extraction.expiry_or_use_by_date < today:
        flags.append(
            _flag(
                FlagCode.EXPIRED_ON_ARRIVAL,
                f"extracted expiry {extraction.expiry_or_use_by_date} is before today ({today})",
            )
        )

    remaining_days, remaining_pct = compute_remaining(extraction, product, today)

    if remaining_pct is not None and remaining_pct < settings.FSSAI_MIN_REMAINING_PCT:
        flags.append(
            _flag(
                FlagCode.INSUFFICIENT_SHELF_LIFE,
                f"remaining shelf life {remaining_pct:.0%} is below the FSSAI minimum "
                f"{settings.FSSAI_MIN_REMAINING_PCT:.0%}",
            )
        )

    if (
        po_line is not None
        and po_line.expected_expiry_date is not None
        and extraction.expiry_or_use_by_date is not None
    ):
        diff_days = abs((extraction.expiry_or_use_by_date - po_line.expected_expiry_date).days)
        if diff_days > settings.EXPIRY_TOLERANCE_DAYS:
            flags.append(
                _flag(
                    FlagCode.EXPIRY_MISMATCH,
                    f"extracted expiry {extraction.expiry_or_use_by_date} differs from PO expected expiry "
                    f"{po_line.expected_expiry_date} by {diff_days} days (tolerance {settings.EXPIRY_TOLERANCE_DAYS})",
                )
            )

    if (
        product is not None
        and extraction.manufacturing_date is not None
        and extraction.expiry_or_use_by_date is not None
    ):
        implied_expiry = extraction.manufacturing_date + timedelta(days=product.default_shelf_life_days)
        diff_days = abs((implied_expiry - extraction.expiry_or_use_by_date).days)
        tolerance_days = settings.SHELF_LIFE_INCONSISTENCY_PCT * product.default_shelf_life_days
        if diff_days > tolerance_days:
            flags.append(
                _flag(
                    FlagCode.SHELF_LIFE_INCONSISTENT,
                    f"mfg date + product shelf life implies expiry {implied_expiry}, which differs from "
                    f"the extracted expiry {extraction.expiry_or_use_by_date} by {diff_days} days "
                    f"(tolerance {settings.SHELF_LIFE_INCONSISTENCY_PCT:.0%} of the "
                    f"{product.default_shelf_life_days}-day shelf life)",
                )
            )

    if (
        supplier_stats is not None
        and supplier_stats.prior_scan_count >= 10
        and remaining_pct is not None
        and (supplier_stats.mean_remaining_pct - remaining_pct) > settings.SUPPLIER_ANOMALY_GAP
    ):
        flags.append(
            _flag(
                FlagCode.SUPPLIER_ANOMALY,
                f"remaining shelf life {remaining_pct:.0%} is "
                f"{(supplier_stats.mean_remaining_pct - remaining_pct):.0%} below this supplier's "
                f"historical mean {supplier_stats.mean_remaining_pct:.0%} (n={supplier_stats.prior_scan_count})",
            )
        )

    # SEAM: auto-reject policy. v0 keeps it simple: any flag at all routes to
    # human review; severity is stored for UI ordering only, not used to
    # auto-reject. A future policy could reject outright on certain criticals.
    status = ReconciliationStatus.NEEDS_REVIEW if flags else ReconciliationStatus.AUTO_APPROVED

    return flags, status
