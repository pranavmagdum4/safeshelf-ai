from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.analytics import build_scan_quality_summary
from app.auth import hash_password
from app.db import engine
from app.main import app
from app.models import EntryMethod, Role, ScanEvent, ScanStatus, Store, User

WINDOW = date(2031, 3, 10)
OUT_OF_RANGE = date(2031, 3, 20)


@pytest.fixture
def analytics_store():
    with Session(engine) as session:
        store = Store(name="Analytics Test Store", code="TEST-ANALYTICS-01")
        session.add(store)
        session.commit()
        session.refresh(store)
        store_id = store.id

        user = User(
            username="an_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()

        yield store_id

    with Session(engine) as session:
        for scan in session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all():
            session.delete(scan)
        user_row = session.exec(select(User).where(User.username == "an_test_super")).first()
        if user_row:
            session.delete(user_row)
        session.commit()
        session.delete(session.get(Store, store_id))
        session.commit()


def _scan(store_id, when, status, flags, confidence, entry_method=EntryMethod.VLM_LABEL):
    return ScanEvent(
        store_id=store_id,
        image_path="uploads/does_not_exist_for_testing.jpg",
        vlm_raw="{}",
        vlm_confidence=confidence,
        flags=flags,
        status=status,
        created_at=when,
        entry_method=entry_method,
    )


def test_build_scan_quality_summary_computes_correct_distribution_and_rates(analytics_store):
    store_id = analytics_store
    when = datetime.combine(WINDOW, datetime.min.time())

    with Session(engine) as session:
        scans = [
            _scan(store_id, when, ScanStatus.AUTO_APPROVED, [], confidence=0.95),
            _scan(store_id, when, ScanStatus.APPROVED, [{"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "x"}], confidence=0.4),
            _scan(store_id, when, ScanStatus.REJECTED, [{"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "y"}], confidence=0.72),
            _scan(store_id, when, ScanStatus.NEEDS_REVIEW, [{"code": "UNREADABLE_EXPIRY", "severity": "critical", "detail": "z"}], confidence=0.05, entry_method=EntryMethod.MANUAL),
            # Confidence exactly 1.0 must land in the last bucket, not overflow.
            _scan(store_id, when, ScanStatus.AUTO_APPROVED, [], confidence=1.0),
        ]
        session.add_all(scans)
        session.commit()

    with Session(engine) as session:
        summary = build_scan_quality_summary(session, store_id, WINDOW, WINDOW)

    assert summary["total_scans"] == 5
    assert summary["auto_approved_pct"] == pytest.approx(2 / 5)
    assert summary["human_reviewed_pct"] == pytest.approx(2 / 5)
    assert summary["pending_pct"] == pytest.approx(1 / 5)

    dist = {b["range_label"]: b["count"] for b in summary["confidence_distribution"]}
    assert dist["0-10%"] == 1  # 0.05
    assert dist["40-50%"] == 1  # 0.4
    assert dist["70-80%"] == 1  # 0.72
    assert dist["90-100%"] == 2  # 0.95 and 1.0
    assert sum(dist.values()) == 5

    reasons = {(r["kind"], r["code"]): r["count"] for r in summary["top_failure_reasons"]}
    assert reasons[("flag", "EXPIRY_MISMATCH")] == 2
    assert reasons[("flag", "UNREADABLE_EXPIRY")] == 1
    assert reasons[("entry_method", "MANUAL")] == 1
    # VLM_LABEL (the default/normal path) must never appear as a "failure".
    assert ("entry_method", "VLM_LABEL") not in reasons
    # Sorted descending by count.
    counts = [r["count"] for r in summary["top_failure_reasons"]]
    assert counts == sorted(counts, reverse=True)


def test_build_scan_quality_summary_zero_data_returns_none_not_zero(analytics_store):
    store_id = analytics_store
    with Session(engine) as session:
        summary = build_scan_quality_summary(session, store_id, WINDOW, WINDOW)

    assert summary["total_scans"] == 0
    assert summary["auto_approved_pct"] is None
    assert summary["human_reviewed_pct"] is None
    assert summary["pending_pct"] is None
    assert summary["top_failure_reasons"] == []
    assert sum(b["count"] for b in summary["confidence_distribution"]) == 0
    assert len(summary["confidence_distribution"]) == 10


def test_build_scan_quality_summary_respects_date_range(analytics_store):
    store_id = analytics_store
    in_range = datetime.combine(WINDOW, datetime.min.time())
    out_range = datetime.combine(OUT_OF_RANGE, datetime.min.time())

    with Session(engine) as session:
        session.add_all([
            _scan(store_id, in_range, ScanStatus.AUTO_APPROVED, [], confidence=0.9),
            _scan(store_id, out_range, ScanStatus.AUTO_APPROVED, [], confidence=0.9),
        ])
        session.commit()

    with Session(engine) as session:
        summary = build_scan_quality_summary(session, store_id, WINDOW, WINDOW)
    assert summary["total_scans"] == 1

    with Session(engine) as session:
        summary_all = build_scan_quality_summary(session, store_id, None, None)
    assert summary_all["total_scans"] == 2


def test_scan_quality_endpoint_supervisor_ok_worker_403(analytics_store):
    with TestClient(app) as client:
        super_login = client.post("/api/auth/login", json={"username": "an_test_super", "password": "demo1234"})
        super_token = super_login.json()["access_token"]
        res = client.get(
            "/api/analytics/scan-quality",
            params={"date_from": WINDOW.isoformat(), "date_to": WINDOW.isoformat()},
            headers={"Authorization": f"Bearer {super_token}"},
        )
        assert res.status_code == 200
        assert res.json()["total_scans"] == 0

        worker_login = client.post("/api/auth/login", json={"username": "worker1", "password": "demo1234"})
        worker_token = worker_login.json()["access_token"]
        worker_res = client.get(
            "/api/analytics/scan-quality",
            headers={"Authorization": f"Bearer {worker_token}"},
        )
        assert worker_res.status_code == 403
