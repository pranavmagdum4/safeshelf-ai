"""Dispatch-Eligibility Gate (Phase D1).

FSSAI requires an e-commerce FBO to deliver products retaining at least 30%
of shelf life OR at least 45 days before expiry. It is a numeric,
machine-checkable rule, so this is a deterministic function - not a model,
and not a heuristic. An auditor can read the rule and re-derive any decision
this module ever made from the numbers in the reason string.

Pure and DB/IO-free, same discipline as reconciliation.py and disposition.py:
`batch` and `product` are already-resolved records (the caller does the
lookup), so this is trivially unit-testable with plain objects.

Two deliberate choices worth stating, because both could reasonably have
gone the other way:

1. Days remaining is computed from `batch.printed_expiry` against the
   evaluation date - NOT read from the stored `batch.remaining_life_days`
   column. That column is written once at approval time and never
   recomputed, so it goes stale, and it carries a 0.9 conservative haircut
   for perishable categories (see prediction.py). That haircut is the right
   input for internal FEFO picking priority; it is the wrong input for a
   statutory test, which is about the actual date printed on the case.

2. Total shelf life comes from `product.default_shelf_life_days`, the same
   source worklist.py and dispositions.py already use. `batch.mfg_date`
   would give the true per-batch figure (printed_expiry - mfg_date) but is
   nullable, and introducing a second definition of "total shelf life" in
   this codebase would make two screens disagree.

Thresholds are module-level constants rather than config.py settings (the
usual home for thresholds here) because these two numbers are statutory,
not operational: an operator tuning FSSAI's 30%/45-day rule per deployment
would be defeating the point of the gate. See PHASE SUMMARY.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional

from app.models import Batch, Product
from app.prediction import remaining_pct_for_batch

# Bump when the rule itself changes, never for a refactor. Stamped onto every
# decision and onto the AuditEvent, so a decision made months ago can be
# explained by the rule that was actually in force when it was made.
RULE_VERSION = "fssai-dispatch-v1"

# FSSAI e-commerce delivery rule: at least 30% of shelf life remaining, OR at
# least 45 days before expiry. The two limbs are an OR - a long-life product
# can fail the percentage test and still be lawfully dispatchable on the
# absolute test, and a short-life product the reverse.
MIN_REMAINING_SHELF_LIFE_PCT = 0.30
MIN_REMAINING_DAYS_ABSOLUTE = 45


class DispatchDecision(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    BLOCKED = "BLOCKED"
    # Cannot be decided from the data available - never a silent pass.
    REVIEW = "REVIEW"


@dataclass
class DispatchEvaluation:
    decision: DispatchDecision
    reason: str
    rule_version: str
    remaining_days: int
    # None when total shelf life is unknown - never a guessed number.
    remaining_pct: Optional[float]
    total_shelf_life_days: Optional[int]


def _pct_text(pct: Optional[float]) -> str:
    return f"{pct * 100:.1f}%" if pct is not None else "unknown"


def evaluate_dispatch(
    batch: Batch, product: Optional[Product], evaluated_at: datetime
) -> DispatchEvaluation:
    """Decides whether one batch may be dispatched, as at `evaluated_at`.

    Order of tests matters and is deliberate: quarantine beats everything
    (it is a human's explicit hold), expiry beats the eligibility maths (an
    expired case cannot be rescued by a percentage), and an unknown shelf
    life can never produce ELIGIBLE.
    """
    remaining_days = (batch.printed_expiry - evaluated_at.date()).days
    total_shelf_life_days = product.default_shelf_life_days if product else None
    # Reuses the existing helper, which already treats 0/None as "unknown"
    # rather than dividing by zero.
    remaining_pct = remaining_pct_for_batch(remaining_days, total_shelf_life_days)

    def result(decision: DispatchDecision, reason: str) -> DispatchEvaluation:
        return DispatchEvaluation(
            decision=decision,
            reason=reason,
            rule_version=RULE_VERSION,
            remaining_days=remaining_days,
            remaining_pct=remaining_pct,
            total_shelf_life_days=total_shelf_life_days,
        )

    # 1. Quarantine is a human's explicit hold and outranks every date test.
    if batch.quarantined:
        return result(
            DispatchDecision.BLOCKED,
            f"Batch {batch.batch_code} is quarantined; a quarantine hold blocks dispatch "
            f"regardless of remaining shelf life ({remaining_days} days).",
        )

    # 2. Expired, or expiring today. Same-day expiry is not dispatchable: the
    #    product would be at or past its printed expiry on arrival.
    if remaining_days <= 0:
        detail = (
            "expires today" if remaining_days == 0 else f"expired {abs(remaining_days)} day(s) ago"
        )
        return result(
            DispatchDecision.BLOCKED,
            f"Batch {batch.batch_code} {detail} (printed expiry {batch.printed_expiry.isoformat()}); "
            "expired or same-day stock can never be dispatched.",
        )

    # 3. Total shelf life unknown - apply the absolute limb only, and never
    #    return ELIGIBLE off half the rule. The percentage limb could still
    #    have passed (a 20-day-old 30-day product is at 66%), so this is not
    #    BLOCKED either; it is a human decision.
    if remaining_pct is None:
        missing = (
            "no Product record could be resolved for this batch"
            if product is None
            else "Product.default_shelf_life_days is not set"
        )
        absolute = (
            f"passes the {MIN_REMAINING_DAYS_ABSOLUTE}-day absolute test"
            if remaining_days >= MIN_REMAINING_DAYS_ABSOLUTE
            else f"fails the {MIN_REMAINING_DAYS_ABSOLUTE}-day absolute test"
        )
        return result(
            DispatchDecision.REVIEW,
            f"Cannot verify the {MIN_REMAINING_SHELF_LIFE_PCT:.0%} shelf-life rule: {missing}. "
            f"{remaining_days} days remain, which {absolute}. "
            "Needs a human decision - not passed automatically.",
        )

    # 4. The rule proper. Either limb is sufficient.
    if remaining_pct >= MIN_REMAINING_SHELF_LIFE_PCT:
        return result(
            DispatchDecision.ELIGIBLE,
            f"{remaining_days} of {total_shelf_life_days} days remain ({_pct_text(remaining_pct)}), "
            f"at or above the {MIN_REMAINING_SHELF_LIFE_PCT:.0%} minimum.",
        )

    if remaining_days >= MIN_REMAINING_DAYS_ABSOLUTE:
        return result(
            DispatchDecision.ELIGIBLE,
            f"{remaining_days} days remain, at or above the {MIN_REMAINING_DAYS_ABSOLUTE}-day minimum "
            f"(shelf life is {_pct_text(remaining_pct)}, below the {MIN_REMAINING_SHELF_LIFE_PCT:.0%} "
            "threshold, but the absolute limb is satisfied).",
        )

    return result(
        DispatchDecision.BLOCKED,
        f"Only {remaining_days} of {total_shelf_life_days} days remain ({_pct_text(remaining_pct)}): "
        f"below the {MIN_REMAINING_SHELF_LIFE_PCT:.0%} minimum and under the "
        f"{MIN_REMAINING_DAYS_ABSOLUTE}-day absolute minimum.",
    )
