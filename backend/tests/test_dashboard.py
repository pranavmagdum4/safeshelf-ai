from datetime import date, datetime, timedelta

import pytest
from sqlmodel import Session, select

from app.dashboard import build_dashboard_summary, build_recent_actions
from app.db import engine
from app.models import (
    ActorType,
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Category,
    Product,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
)

# Everything here uses a dedicated, disposable store so KPI/feed assertions
# are exact - Dashboard's "pending review" and "near-expiry batches" numbers
# are live store-wide counts (not date-scoped), so they can't be isolated
# with a far-future date window the way earlier phases' tests were.
TODAY = date(2031, 2, 15)
YESTERDAY = TODAY - timedelta(days=1)


@pytest.fixture
def dash_store():
    with Session(engine) as session:
        store = Store(name="Dashboard Test Store", code="TEST-DASH-01")
        supplier = Supplier(name="Dash Test Supplier", code="DASH-SUP-1")
        product = Product(
            sku_code="DASH-SKU-1", name="Dash Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=30,
        )
        session.add_all([store, supplier, product])
        session.commit()
        session.refresh(store)
        session.refresh(supplier)
        session.refresh(product)
        yield store, supplier, product

    with Session(engine) as session:
        for event in session.exec(select(AuditEvent).where(AuditEvent.store_id == store.id)).all():
            session.delete(event)
        for batch in session.exec(select(Batch).where(Batch.store_id == store.id)).all():
            session.delete(batch)
        for scan in session.exec(select(ScanEvent).where(ScanEvent.store_id == store.id)).all():
            session.delete(scan)
        session.commit()
        session.delete(session.get(Product, product.id))
        session.delete(session.get(Supplier, supplier.id))
        session.delete(session.get(Store, store.id))
        session.commit()


def _scan(store_id, when, status, flags, product_id=None, reviewed_by=None, reviewed_at=None, confidence=0.9):
    return ScanEvent(
        store_id=store_id,
        matched_product_id=product_id,
        image_path="uploads/does_not_exist_for_testing.jpg",
        vlm_raw="{}",
        vlm_confidence=confidence,
        flags=flags,
        status=status,
        created_at=when,
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
    )


def test_build_dashboard_summary_computes_correct_kpis(dash_store):
    store, supplier, product = dash_store
    today_dt = datetime.combine(TODAY, datetime.min.time())
    yesterday_dt = datetime.combine(YESTERDAY, datetime.min.time())

    with Session(engine) as session:
        # Today: one flagged (2 flags), one clean auto-approved (0 flags).
        s1 = _scan(store.id, today_dt, ScanStatus.NEEDS_REVIEW, [
            {"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "x"},
            {"code": "LOW_CONFIDENCE", "severity": "critical", "detail": "y"},
        ], confidence=0.4)
        s2 = _scan(store.id, today_dt, ScanStatus.AUTO_APPROVED, [], confidence=0.95)
        # Yesterday: one flagged (3 flags) - for the delta calculation.
        s3 = _scan(store.id, yesterday_dt, ScanStatus.APPROVED, [
            {"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "a"},
            {"code": "NO_PO_MATCH", "severity": "warning", "detail": "b"},
            {"code": "SKU_MISMATCH", "severity": "critical", "detail": "c"},
        ], reviewed_by="super1", reviewed_at=yesterday_dt, confidence=0.8)
        session.add_all([s1, s2, s3])
        session.commit()

        batch_pull_now = Batch(
            store_id=store.id, product_id=product.id, supplier_id=supplier.id,
            batch_code="B1", printed_expiry=date(2031, 2, 16), received_date=TODAY,
            unit_count=10, remaining_life_days=0, status=BatchStatus.ACTIVE, source_scan_id=s2.id,
        )
        batch_watch = Batch(
            store_id=store.id, product_id=product.id, supplier_id=supplier.id,
            batch_code="B2", printed_expiry=date(2031, 3, 1), received_date=TODAY,
            unit_count=10, remaining_life_days=10, status=BatchStatus.ACTIVE, source_scan_id=s2.id,
        )
        batch_ok = Batch(
            store_id=store.id, product_id=product.id, supplier_id=supplier.id,
            batch_code="B3", printed_expiry=date(2031, 4, 1), received_date=TODAY,
            unit_count=10, remaining_life_days=25, status=BatchStatus.ACTIVE, source_scan_id=s2.id,
        )
        session.add_all([batch_pull_now, batch_watch, batch_ok])
        session.commit()

    with Session(engine) as session:
        summary = build_dashboard_summary(session, store.id, TODAY)

    assert summary["cases_scanned_today"] == 2
    assert summary["compliance_flags_today"] == 2
    assert summary["compliance_flags_delta"] == 2 - 3
    assert summary["pending_human_review"] == 1
    assert summary["near_expiry_batches"] == 2  # PULL_NOW (0 days) + WATCH (10/30=33%)
    # avg confidence over ALL scans ever for this store (all-time, not "today").
    assert summary["avg_vlm_confidence"] == pytest.approx((0.4 + 0.95 + 0.8) / 3)
    assert summary["auto_approved_pct"] == pytest.approx(1 / 3)


def test_build_dashboard_summary_handles_zero_scans(dash_store):
    store, supplier, _product = dash_store
    with Session(engine) as session:
        summary = build_dashboard_summary(session, store.id, TODAY)

    assert summary["cases_scanned_today"] == 0
    assert summary["compliance_flags_today"] == 0
    assert summary["compliance_flags_delta"] == 0
    assert summary["pending_human_review"] == 0
    assert summary["near_expiry_batches"] == 0
    assert summary["avg_vlm_confidence"] is None
    assert summary["auto_approved_pct"] is None


# --- build_recent_actions (Phase 22: rewritten against AuditEvent) ---
#
# These three tests previously constructed ScanEvent rows directly and
# relied on build_recent_actions inferring HUMAN/SYSTEM attribution from
# reviewed_by. SPEC.md directs that endpoint's data source to migrate to
# AuditEvent, so asserting the old ScanEvent-inference behavior would be
# asserting the very thing being replaced - these three are intentionally
# rewritten to construct AuditEvent rows (as app.actions now does) rather
# than hand-set ScanStatus. The review/PO-confirm test files are untouched.


def _event(store_id, entity_type, entity_id, action, actor_type, actor_name, when, evidence=None, rationale=None):
    return AuditEvent(
        store_id=store_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor_type=actor_type,
        actor_name=actor_name,
        created_at=when,
        evidence=evidence or {},
        rationale=rationale,
    )


def test_build_recent_actions_attribution_and_order(dash_store):
    store, supplier, product = dash_store
    t0 = datetime(2031, 2, 15, 8, 0)
    t1 = datetime(2031, 2, 15, 9, 0)
    t2 = datetime(2031, 2, 15, 10, 0)

    with Session(engine) as session:
        auto_event = _event(
            store.id, AuditEntityType.SCAN, 101, "SCAN_AUTO_APPROVED", ActorType.SYSTEM, "System", t0,
            evidence={"product_name": "Dash Test Product", "flags": []},
        )
        approved_event = _event(
            store.id, AuditEntityType.SCAN, 102, "SCAN_APPROVED", ActorType.HUMAN, "super1", t1,
            evidence={"product_name": "Dash Test Product", "flags": [{"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "x"}]},
        )
        rejected_event = _event(
            store.id, AuditEntityType.SCAN, 103, "SCAN_REJECTED", ActorType.HUMAN, "super1", t2,
            evidence={"product_name": "Dash Test Product", "flags": [{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "y"}]},
        )
        session.add_all([auto_event, approved_event, rejected_event])
        session.commit()

    with Session(engine) as session:
        rows = build_recent_actions(session, store.id, limit=20, offset=0)

    assert len(rows) == 3
    # Most recent `when` first: rejected (t2) > approved (t1) > auto (t0).
    assert [r["entity_id"] for r in rows] == [103, 102, 101]

    auto_row = next(r for r in rows if r["entity_id"] == 101)
    assert auto_row["actor_type"] == "SYSTEM"
    assert auto_row["actor_name"] == "System"
    assert auto_row["key_flag"] is None
    assert auto_row["product"] == "Dash Test Product"

    approved_row = next(r for r in rows if r["entity_id"] == 102)
    assert approved_row["actor_type"] == "HUMAN"
    assert approved_row["actor_name"] == "super1"
    assert approved_row["key_flag"] == "EXPIRY_MISMATCH"


def test_build_recent_actions_includes_po_and_disposition_events_mixed_with_scan_events(dash_store):
    # A genuine widening from the AuditEvent migration: "Recent Staff
    # Actions" is no longer scan-only - PO_CONFIRMED (Phase 22) and
    # DISPOSITION_ACCEPTED/REJECTED/RECOMMENDED (Phase 23) show up too.
    store, supplier, product = dash_store
    t0 = datetime(2031, 2, 15, 8, 0)
    t1 = datetime(2031, 2, 15, 9, 0)
    t2 = datetime(2031, 2, 15, 10, 0)

    with Session(engine) as session:
        scan_event = _event(
            store.id, AuditEntityType.SCAN, 201, "SCAN_APPROVED", ActorType.HUMAN, "super1", t0,
            evidence={"product_name": "Dash Test Product", "flags": []},
        )
        po_event = _event(
            store.id, AuditEntityType.PO, 301, "PO_CONFIRMED", ActorType.HUMAN, "super1", t1,
            evidence={"po_number": "PO-9001"},
        )
        disposition_event = _event(
            store.id, AuditEntityType.DISPOSITION, 401, "DISPOSITION_ACCEPTED", ActorType.HUMAN, "super1", t2,
            evidence={"batch_id": 55, "recommended_action": "RECOMMEND_MARKDOWN", "markdown_floor": 24.75},
            rationale="agreed",
        )
        session.add_all([scan_event, po_event, disposition_event])
        session.commit()

    with Session(engine) as session:
        rows = build_recent_actions(session, store.id, limit=20, offset=0)

    assert len(rows) == 3
    assert rows[0]["entity_type"] == "DISPOSITION"
    assert rows[0]["action"] == "DISPOSITION_ACCEPTED"
    assert rows[0]["rationale"] == "agreed"
    assert rows[0]["product"] is None  # disposition events don't carry a product/key_flag
    assert rows[1]["entity_type"] == "PO"
    assert rows[2]["entity_type"] == "SCAN"


def test_build_recent_actions_pagination(dash_store):
    store, supplier, product = dash_store
    with Session(engine) as session:
        events = [
            _event(store.id, AuditEntityType.SCAN, 400 + i, "SCAN_AUTO_APPROVED", ActorType.SYSTEM, "System", datetime(2031, 2, 15, 8, i))
            for i in range(5)
        ]
        session.add_all(events)
        session.commit()

    with Session(engine) as session:
        page1 = build_recent_actions(session, store.id, limit=2, offset=0)
        page2 = build_recent_actions(session, store.id, limit=2, offset=2)

    assert len(page1) == 2
    assert len(page2) == 2
    assert {r["entity_id"] for r in page1}.isdisjoint({r["entity_id"] for r in page2})


def test_build_recent_actions_is_deterministic_when_timestamps_tie(dash_store):
    # Several actions can legitimately share the exact same timestamp (e.g.
    # a multi-case pallet scan's several auto-approvals) - without an id
    # tiebreaker, ordering among ties isn't guaranteed reproducible.
    store, supplier, product = dash_store
    same_when = datetime(2031, 2, 15, 8, 0)
    with Session(engine) as session:
        events = [
            _event(store.id, AuditEntityType.SCAN, 500 + i, "SCAN_AUTO_APPROVED", ActorType.SYSTEM, "System", same_when)
            for i in range(4)
        ]
        session.add_all(events)
        session.commit()
        for e in events:
            session.refresh(e)
        expected_ids = sorted((e.entity_id for e in events), reverse=True)

    with Session(engine) as session:
        rows = build_recent_actions(session, store.id, limit=20, offset=0)

    assert [r["entity_id"] for r in rows] == expected_ids
