from datetime import date
from enum import Enum
from math import floor
from typing import Optional

from app.config import settings
from app.models import Category

PERISHABLE_CATEGORIES = {Category.DAIRY, Category.BAKERY, Category.PRODUCE}


# SEAM: Engine 2 ML model plugs in here. v0 = deterministic rule.
def remaining_life_days(printed_expiry: date, category: Category, today: date) -> int:
    base = (printed_expiry - today).days
    # Conservative haircut for high-perishability categories (documented, not learned).
    factor = 0.9 if category in PERISHABLE_CATEGORIES else 1.0
    return floor(base * factor)


class WorklistBucket(str, Enum):
    PULL_NOW = "PULL_NOW"
    WATCH = "WATCH"
    OK = "OK"


def remaining_pct_for_batch(remaining_life_days_value: int, total_shelf_life_days: Optional[int]) -> Optional[float]:
    if not total_shelf_life_days:
        return None
    return remaining_life_days_value / total_shelf_life_days


def bucket_for(remaining_life_days_value: int, total_shelf_life_days: Optional[int]) -> WorklistBucket:
    pct = remaining_pct_for_batch(remaining_life_days_value, total_shelf_life_days)
    if remaining_life_days_value <= 0 or pct is None or pct < settings.FSSAI_MIN_REMAINING_PCT:
        return WorklistBucket.PULL_NOW
    if pct < settings.WORKLIST_WATCH_THRESHOLD_PCT:
        return WorklistBucket.WATCH
    return WorklistBucket.OK
