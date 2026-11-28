"""Disposition / Recommended-Action Engine (Engine 3, Phase 23).

Deterministic, not a model - more defensible for a compliance product (an
FSSAI auditor can inspect a rule; they can't inspect "the model decided").
Given a batch's FEFO bucket (from prediction.py, the same source of truth
already used by the Worklist), its unit_count, and unit_cost when known,
recommends one of five actions with a rationale string that names the
numbers. Pure function - no DB access, no side effects; app/actions.py
handles persistence and audit-event writes.

SEAM: SPEC.md names "sell-through signal" as an input, but this system
tracks receiving-gate QC, not POS/sales velocity - there is no real
sell-through data to plug in. unit_count is the only available proxy (a
large surplus of near-expiry stock favors TRANSFER over local MARKDOWN)
until real sell-through data exists, same spirit as prediction.py's
documented Engine-2 ML seam.
"""

from dataclasses import dataclass
from typing import Optional

from app.config import settings
from app.models import DispositionAction
from app.prediction import WorklistBucket, bucket_for, remaining_pct_for_batch


@dataclass
class DispositionRecommendation:
    action: DispositionAction
    rationale: str
    markdown_floor: Optional[float]


def markdown_floor_for_cost(unit_cost: Optional[float]) -> Optional[float]:
    """Never below unit_cost - the floor is cost plus a minimum margin, so
    it's always strictly above cost. Null (not a guessed number) when
    unit_cost is unknown.
    """
    if unit_cost is None:
        return None
    return round(unit_cost * (1 + settings.DISPOSITION_MARKDOWN_MIN_MARGIN_PCT), 2)


def recommend_disposition(
    remaining_life_days: int,
    total_shelf_life_days: Optional[int],
    unit_count: int,
    unit_cost: Optional[float] = None,
) -> DispositionRecommendation:
    bucket = bucket_for(remaining_life_days, total_shelf_life_days)
    pct = remaining_pct_for_batch(remaining_life_days, total_shelf_life_days)
    pct_label = f"{pct * 100:.0f}%" if pct is not None else "unknown"

    if bucket == WorklistBucket.OK:
        return DispositionRecommendation(
            action=DispositionAction.NO_ACTION,
            rationale=(
                f"{remaining_life_days} days remaining ({pct_label} of shelf life) is in the OK range - "
                "no action needed."
            ),
            markdown_floor=None,
        )

    if bucket == WorklistBucket.WATCH:
        return DispositionRecommendation(
            action=DispositionAction.PRIORITIZE_PICKING,
            rationale=(
                f"{remaining_life_days} days remaining ({pct_label} of shelf life) is in the WATCH range - "
                f"prioritize picking this batch of {unit_count} units first under FEFO."
            ),
            markdown_floor=None,
        )

    # bucket == PULL_NOW
    if remaining_life_days <= 0:
        return DispositionRecommendation(
            action=DispositionAction.RECOMMEND_WRITE_OFF,
            rationale=(
                f"remaining_life_days={remaining_life_days} <= 0 - this batch is expired and cannot legally "
                f"be sold; recommend write-off for {unit_count} units."
            ),
            markdown_floor=None,
        )

    if unit_count >= settings.DISPOSITION_TRANSFER_MIN_UNITS:
        return DispositionRecommendation(
            action=DispositionAction.RECOMMEND_TRANSFER,
            rationale=(
                f"{remaining_life_days} days remaining ({pct_label} of shelf life) is below the PULL_NOW "
                f"threshold and {unit_count} units exceeds the local-sale volume of "
                f"{settings.DISPOSITION_TRANSFER_MIN_UNITS} units - recommend transferring to a "
                "higher-velocity location instead of a local markdown."
            ),
            markdown_floor=None,
        )

    floor = markdown_floor_for_cost(unit_cost)
    if floor is not None:
        rationale = (
            f"{remaining_life_days} days remaining ({pct_label} of shelf life) is below the PULL_NOW threshold - "
            f"recommend marking down {unit_count} units, floor Rs.{floor:.2f} (unit cost Rs.{unit_cost:.2f} plus "
            f"{settings.DISPOSITION_MARKDOWN_MIN_MARGIN_PCT * 100:.0f}% minimum margin)."
        )
    else:
        rationale = (
            f"{remaining_life_days} days remaining ({pct_label} of shelf life) is below the PULL_NOW threshold - "
            f"recommend marking down {unit_count} units; unit cost unknown, so no price floor is computed - "
            "verify manually before repricing."
        )
    return DispositionRecommendation(
        action=DispositionAction.RECOMMEND_MARKDOWN,
        rationale=rationale,
        markdown_floor=floor,
    )
