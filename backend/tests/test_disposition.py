from app.disposition import markdown_floor_for_cost, recommend_disposition
from app.models import DispositionAction

TOTAL_SHELF_LIFE = 30  # so remaining_pct = remaining_life_days / 30


# --- markdown_floor_for_cost ---


def test_markdown_floor_is_never_below_cost():
    floor = markdown_floor_for_cost(100.0)
    assert floor is not None
    assert floor > 100.0


def test_markdown_floor_is_none_when_cost_unknown():
    assert markdown_floor_for_cost(None) is None


# --- recommend_disposition: one test per action path ---


def test_ok_bucket_recommends_no_action():
    rec = recommend_disposition(remaining_life_days=25, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=10, unit_cost=50.0)
    assert rec.action == DispositionAction.NO_ACTION
    assert rec.markdown_floor is None
    assert "25 days" in rec.rationale


def test_watch_bucket_recommends_prioritize_picking():
    # pct = 12/30 = 40%, within WATCH (30% <= pct < 50%).
    rec = recommend_disposition(remaining_life_days=12, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=10, unit_cost=50.0)
    assert rec.action == DispositionAction.PRIORITIZE_PICKING
    assert rec.markdown_floor is None
    assert "10 units" in rec.rationale


def test_expired_batch_recommends_write_off():
    rec = recommend_disposition(remaining_life_days=0, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=15, unit_cost=50.0)
    assert rec.action == DispositionAction.RECOMMEND_WRITE_OFF
    assert rec.markdown_floor is None
    assert "expired" in rec.rationale.lower()


def test_negative_remaining_life_days_recommends_write_off():
    rec = recommend_disposition(remaining_life_days=-3, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=5, unit_cost=50.0)
    assert rec.action == DispositionAction.RECOMMEND_WRITE_OFF


def test_pull_now_high_volume_recommends_transfer():
    # pct = 3/30 = 10%, below FSSAI_MIN_REMAINING_PCT (30%) -> PULL_NOW.
    # unit_count above DISPOSITION_TRANSFER_MIN_UNITS (default 20).
    rec = recommend_disposition(remaining_life_days=3, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=25, unit_cost=50.0)
    assert rec.action == DispositionAction.RECOMMEND_TRANSFER
    assert rec.markdown_floor is None
    assert "25 units" in rec.rationale


def test_pull_now_low_volume_with_known_cost_recommends_markdown_with_floor():
    rec = recommend_disposition(remaining_life_days=3, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=5, unit_cost=100.0)
    assert rec.action == DispositionAction.RECOMMEND_MARKDOWN
    assert rec.markdown_floor is not None
    assert rec.markdown_floor > 100.0
    assert "floor" in rec.rationale.lower()


def test_pull_now_low_volume_with_unknown_cost_recommends_markdown_without_floor():
    rec = recommend_disposition(remaining_life_days=3, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=5, unit_cost=None)
    assert rec.action == DispositionAction.RECOMMEND_MARKDOWN
    assert rec.markdown_floor is None
    assert "unknown" in rec.rationale.lower()
    assert "verify manually" in rec.rationale.lower()


# --- edge cases ---


def test_transfer_threshold_boundary_is_inclusive():
    # DISPOSITION_TRANSFER_MIN_UNITS default is 20 - exactly 20 units should
    # already tip to TRANSFER, not MARKDOWN.
    rec = recommend_disposition(remaining_life_days=3, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=20, unit_cost=50.0)
    assert rec.action == DispositionAction.RECOMMEND_TRANSFER


def test_unknown_total_shelf_life_still_reaches_pull_now_and_markdown():
    # No total_shelf_life_days (unmatched/unknown product) -> remaining_pct
    # is None -> bucket_for treats it as PULL_NOW regardless of days left.
    rec = recommend_disposition(remaining_life_days=10, total_shelf_life_days=None, unit_count=5, unit_cost=None)
    assert rec.action == DispositionAction.RECOMMEND_MARKDOWN
    assert "unknown" in rec.rationale  # both "pct unknown" and "cost unknown" phrasing


def test_zero_unit_cost_still_computes_a_floor_not_treated_as_unknown():
    # unit_cost=0.0 is a known (if unusual) cost, not "unknown" - falsy-but-
    # not-None must still go through the floor calculation (floor of a zero
    # cost is zero, which is still "never below cost").
    rec = recommend_disposition(remaining_life_days=3, total_shelf_life_days=TOTAL_SHELF_LIFE, unit_count=5, unit_cost=0.0)
    assert rec.action == DispositionAction.RECOMMEND_MARKDOWN
    assert rec.markdown_floor == 0.0
    assert "unknown" not in rec.rationale.lower()
