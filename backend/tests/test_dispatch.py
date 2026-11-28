from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.auth import hash_password
from app.db import engine
from app.dispatch import (
    MIN_REMAINING_DAYS_ABSOLUTE,
    MIN_REMAINING_SHELF_LIFE_PCT,
    RULE_VERSION,
    DispatchDecision,
    evaluate_dispatch,
)
from app.main import app
from app.models import (
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Category,
    Product,
    Role,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
    User,
)

TODAY = date.today()
EVALUATED_AT = datetime.combine(TODAY, time(9, 0))


def _product(total_shelf_life_days: int) -> Product:
    return Product(
        id=1,
        sku_code="DSP-SKU-1",
        name="Dispatch Test Product",
        brand="TestBrand",
        category=Category.PACKAGED,
        default_shelf_life_days=total_shelf_life_days,
    )


def _batch(remaining_days: int, *, quarantined: bool = False, stored_remaining: int = None) -> Batch:
    """`stored_remaining` lets a test set batch.remaining_life_days to
    something different from the truth, to prove the gate ignores that stale
    column and works off printed_expiry.
    """
    return Batch(
        id=1,
        store_id=1,
        product_id=1,
        supplier_id=1,
        batch_code="DSP-BATCH-1",
        printed_expiry=TODAY + timedelta(days=remaining_days),
        received_date=TODAY - timedelta(days=1),
        unit_count=10,
        remaining_life_days=remaining_days if stored_remaining is None else stored_remaining,
        status=BatchStatus.ACTIVE,
        quarantined=quarantined,
        source_scan_id=1,
    )


# --------------------------------------------------------------------------
# Percentage-limb boundary: exactly 30.0% vs just under.
# Both use a total shelf life small enough that the 45-day absolute limb
# cannot rescue them, so each test isolates the percentage rule alone.
# --------------------------------------------------------------------------


def test_exactly_30_percent_remaining_is_eligible():
    # 30 of 100 days = exactly the 30% floor, and 30 < 45 so the absolute
    # limb is failing - this is the percentage limb on its boundary.
    result = evaluate_dispatch(_batch(30), _product(100), EVALUATED_AT)
    assert result.remaining_pct == MIN_REMAINING_SHELF_LIFE_PCT
    assert result.decision == DispatchDecision.ELIGIBLE
    assert result.rule_version == RULE_VERSION


def test_just_under_30_percent_remaining_is_blocked():
    # 29 of 97 days = 29.9%, and 29 < 45 - both limbs fail.
    result = evaluate_dispatch(_batch(29), _product(97), EVALUATED_AT)
    assert result.remaining_pct < MIN_REMAINING_SHELF_LIFE_PCT
    assert round(result.remaining_pct * 100, 1) == 29.9
    assert result.decision == DispatchDecision.BLOCKED
    assert "29.9%" in result.reason


# --------------------------------------------------------------------------
# Absolute-limb boundary: exactly 45 days vs 44.
# Both use a long total shelf life so the percentage limb is well under 30%,
# isolating the absolute rule.
# --------------------------------------------------------------------------


def test_exactly_45_days_remaining_is_eligible():
    result = evaluate_dispatch(_batch(MIN_REMAINING_DAYS_ABSOLUTE), _product(1000), EVALUATED_AT)
    assert result.remaining_days == MIN_REMAINING_DAYS_ABSOLUTE
    assert result.remaining_pct < MIN_REMAINING_SHELF_LIFE_PCT  # percentage limb is failing
    assert result.decision == DispatchDecision.ELIGIBLE


def test_44_days_remaining_is_blocked():
    result = evaluate_dispatch(_batch(MIN_REMAINING_DAYS_ABSOLUTE - 1), _product(1000), EVALUATED_AT)
    assert result.remaining_days == 44
    assert result.decision == DispatchDecision.BLOCKED


# --------------------------------------------------------------------------
# Unknown shelf life -> REVIEW, never ELIGIBLE.
# --------------------------------------------------------------------------


def test_unknown_shelf_life_no_product_is_review_not_eligible():
    # 200 days remaining would sail past the absolute limb - it must still
    # not be auto-passed, because half the rule is unverifiable.
    result = evaluate_dispatch(_batch(200), None, EVALUATED_AT)
    assert result.decision == DispatchDecision.REVIEW
    assert result.decision != DispatchDecision.ELIGIBLE
    assert result.remaining_pct is None
    assert result.total_shelf_life_days is None
    assert "no Product record" in result.reason


def test_unknown_shelf_life_zero_default_names_the_missing_field():
    result = evaluate_dispatch(_batch(200), _product(0), EVALUATED_AT)
    assert result.decision == DispatchDecision.REVIEW
    assert "Product.default_shelf_life_days" in result.reason


def test_unknown_shelf_life_below_absolute_limit_is_still_review_not_blocked():
    # 10 days left and no way to check the percentage: it could still be a
    # 20-day product at 50%, so blocking would be as wrong as passing.
    result = evaluate_dispatch(_batch(10), None, EVALUATED_AT)
    assert result.decision == DispatchDecision.REVIEW
    assert "fails the 45-day absolute test" in result.reason


# --------------------------------------------------------------------------
# Expiry and quarantine.
# --------------------------------------------------------------------------


def test_expired_batch_is_blocked():
    result = evaluate_dispatch(_batch(-3), _product(100), EVALUATED_AT)
    assert result.decision == DispatchDecision.BLOCKED
    assert result.remaining_days == -3
    assert "expired 3 day(s) ago" in result.reason


def test_same_day_expiry_is_blocked():
    result = evaluate_dispatch(_batch(0), _product(100), EVALUATED_AT)
    assert result.decision == DispatchDecision.BLOCKED
    assert "expires today" in result.reason


def test_expired_batch_with_unknown_shelf_life_is_blocked_not_review():
    # Expiry outranks the unknown-shelf-life path.
    result = evaluate_dispatch(_batch(-1), None, EVALUATED_AT)
    assert result.decision == DispatchDecision.BLOCKED


def test_quarantined_batch_is_blocked_despite_full_shelf_life():
    # 365 of 365 days = 100% remaining, comfortably eligible on both limbs.
    result = evaluate_dispatch(_batch(365, quarantined=True), _product(365), EVALUATED_AT)
    assert result.decision == DispatchDecision.BLOCKED
    assert "quarantined" in result.reason


def test_quarantine_outranks_expiry_in_the_reason():
    result = evaluate_dispatch(_batch(-10, quarantined=True), _product(100), EVALUATED_AT)
    assert result.decision == DispatchDecision.BLOCKED
    assert "quarantined" in result.reason


def test_gate_uses_printed_expiry_not_the_stale_stored_column():
    """batch.remaining_life_days is written once at approval and never
    recomputed (see app/dispatch.py). A batch whose stored column still says
    60 days but whose printed expiry has passed must be BLOCKED.
    """
    batch = _batch(-5, stored_remaining=60)
    assert batch.remaining_life_days == 60  # the stale value the gate must ignore
    result = evaluate_dispatch(batch, _product(100), EVALUATED_AT)
    assert result.remaining_days == -5
    assert result.decision == DispatchDecision.BLOCKED


# --------------------------------------------------------------------------
# Endpoint + AuditEvent behaviour. Disposable store per the Phase 19-22
# pattern, so audit-row counts are exact.
# --------------------------------------------------------------------------


@pytest.fixture
def dispatch_store():
    with Session(engine) as session:
        store = Store(name="Dispatch Test Store", code="TEST-DISPATCH-01")
        supplier = Supplier(name="Dispatch Test Supplier", code="DSP-SUP-1")
        product = Product(
            sku_code="DSP-SKU-DB-1", name="Dispatch DB Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=100,
        )
        session.add_all([store, supplier, product])
        session.commit()
        session.refresh(store)
        session.refresh(supplier)
        session.refresh(product)
        store_id, supplier_id, product_id = store.id, supplier.id, product.id

        scan = ScanEvent(
            store_id=store_id, matched_product_id=product_id,
            image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
            vlm_confidence=0.9, flags=[], status=ScanStatus.APPROVED,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)

        def make_batch(code, remaining_days, quarantined=False):
            b = Batch(
                store_id=store_id, product_id=product_id, supplier_id=supplier_id,
                batch_code=code, printed_expiry=TODAY + timedelta(days=remaining_days),
                received_date=TODAY, unit_count=10, remaining_life_days=remaining_days,
                status=BatchStatus.ACTIVE, quarantined=quarantined, source_scan_id=scan.id,
            )
            session.add(b)
            return b

        eligible = make_batch("DSP-OK", 90)        # 90/100 = 90% -> ELIGIBLE
        blocked = make_batch("DSP-BLOCK", 10)      # 10/100 = 10%, 10 < 45 -> BLOCKED
        quarantined = make_batch("DSP-QUAR", 90, quarantined=True)  # -> BLOCKED
        session.commit()
        ids = {
            "store_id": store_id, "eligible": eligible.id,
            "blocked": blocked.id, "quarantined": quarantined.id,
        }

        user = User(
            username="dsp_test_worker", password_hash=hash_password("demo1234"),
            role=Role.WORKER, store_id=store_id,
        )
        session.add(user)
        session.commit()
        ids["user_id"] = user.id
        scan_id = scan.id

        yield ids

    with Session(engine) as session:
        for event in session.exec(select(AuditEvent).where(AuditEvent.store_id == store_id)).all():
            session.delete(event)
        for b in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(b)
        session.commit()
        s = session.get(ScanEvent, scan_id)
        if s:
            session.delete(s)
        u = session.get(User, ids["user_id"])
        if u:
            session.delete(u)
        session.commit()
        session.delete(session.get(Product, product_id))
        session.delete(session.get(Supplier, supplier_id))
        session.delete(session.get(Store, store_id))
        session.commit()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _headers(client, username="dsp_test_worker"):
    res = client.post("/api/auth/login", json={"username": username, "password": "demo1234"})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _events_for(session, store_id, entity_id):
    return session.exec(
        select(AuditEvent).where(
            AuditEvent.store_id == store_id,
            AuditEvent.entity_type == AuditEntityType.BATCH,
            AuditEvent.entity_id == entity_id,
        )
    ).all()


def test_blocked_writes_an_audit_event(client, dispatch_store):
    ids = dispatch_store
    res = client.post(
        "/api/dispatch/check", headers=_headers(client), json={"batch_ids": [ids["blocked"]]}
    )
    assert res.status_code == 200
    body = res.json()
    assert body["results"][0]["decision"] == "BLOCKED"

    with Session(engine) as session:
        events = _events_for(session, ids["store_id"], ids["blocked"])
        assert len(events) == 1
        assert events[0].action == "DISPATCH_BLOCKED"
        assert events[0].emitted_by == "dispatch_gate"
        assert events[0].evidence["batch_code"] == "DSP-BLOCK"
        assert events[0].evidence["rule_version"] == RULE_VERSION


def test_eligible_writes_no_audit_event(client, dispatch_store):
    ids = dispatch_store
    res = client.post(
        "/api/dispatch/check", headers=_headers(client), json={"batch_ids": [ids["eligible"]]}
    )
    assert res.status_code == 200
    assert res.json()["results"][0]["decision"] == "ELIGIBLE"

    with Session(engine) as session:
        assert _events_for(session, ids["store_id"], ids["eligible"]) == []


def test_review_writes_an_audit_event(client, dispatch_store, monkeypatch):
    """Forces the unknown-shelf-life path by zeroing the product's shelf life
    for the duration of this test only.
    """
    ids = dispatch_store
    with Session(engine) as session:
        batch = session.get(Batch, ids["eligible"])
        product = session.get(Product, batch.product_id)
        original = product.default_shelf_life_days
        product.default_shelf_life_days = 0
        session.add(product)
        session.commit()

    try:
        res = client.post(
            "/api/dispatch/check", headers=_headers(client), json={"batch_ids": [ids["eligible"]]}
        )
        assert res.status_code == 200
        assert res.json()["results"][0]["decision"] == "REVIEW"

        with Session(engine) as session:
            events = _events_for(session, ids["store_id"], ids["eligible"])
            assert len(events) == 1
            assert events[0].action == "DISPATCH_REVIEW"
    finally:
        with Session(engine) as session:
            product = session.get(Product, ids and session.get(Batch, ids["eligible"]).product_id)
            product.default_shelf_life_days = original
            session.add(product)
            session.commit()


def test_check_is_store_scoped_and_reports_unknown_ids(client, dispatch_store):
    ids = dispatch_store
    res = client.post(
        "/api/dispatch/check", headers=_headers(client), json={"batch_ids": [ids["eligible"], 99999999]}
    )
    assert res.status_code == 200
    body = res.json()
    assert len(body["results"]) == 1
    assert body["not_found"] == [99999999]


def test_quarantined_batch_blocked_through_the_endpoint(client, dispatch_store):
    ids = dispatch_store
    res = client.post(
        "/api/dispatch/check", headers=_headers(client), json={"batch_ids": [ids["quarantined"]]}
    )
    assert res.status_code == 200
    row = res.json()["results"][0]
    assert row["decision"] == "BLOCKED"
    assert row["quarantined"] is True


def test_check_requires_authentication(client):
    res = client.post("/api/dispatch/check", json={"batch_ids": [1]})
    assert res.status_code == 401
