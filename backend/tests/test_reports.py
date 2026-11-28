from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db import engine
from app.main import app
from app.models import EntryMethod, ScanEvent, ScanStatus, Store
from app.reports import build_inspection_data, render_inspection_pack

# Far-future windows so these tests never collide with real dev/demo data,
# and each test gets its own day so they can't collide with each other.
WINDOW_A = date(2031, 1, 10)
WINDOW_EMPTY = date(2031, 1, 20)
WINDOW_SCOPE = date(2031, 1, 30)


@pytest.fixture
def store_ids():
    with Session(engine) as session:
        store1 = session.exec(select(Store).where(Store.code == "BLR-HSR-01")).first()
        store2 = session.exec(select(Store).where(Store.code == "BLR-KOR-02")).first()
        assert store1 is not None and store2 is not None
        return store1.id, store2.id


@pytest.fixture
def cleanup():
    created = {"scan_ids": []}
    yield created
    with Session(engine) as session:
        for scan_id in created["scan_ids"]:
            scan = session.get(ScanEvent, scan_id)
            if scan:
                session.delete(scan)
        session.commit()


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def _make_scan(session, store_id, when, status, flags, reviewed_by=None, reviewed_at=None):
    scan = ScanEvent(
        store_id=store_id,
        image_path="uploads/does_not_exist_for_testing.jpg",
        vlm_raw="{}",
        vlm_confidence=0.9,
        flags=flags,
        status=status,
        created_at=when,
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
        entry_method=EntryMethod.VLM_LABEL,
    )
    session.add(scan)
    session.commit()
    session.refresh(scan)
    return scan


def test_build_inspection_data_counts_correctly(store_ids, cleanup):
    store1_id, _ = store_ids
    when = datetime.combine(WINDOW_A, datetime.min.time())

    with Session(engine) as session:
        s1 = _make_scan(session, store1_id, when, ScanStatus.AUTO_APPROVED, [])
        s2 = _make_scan(
            session,
            store1_id,
            when,
            ScanStatus.APPROVED,
            [{"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "x"}],
            reviewed_by="super1",
            reviewed_at=when,
        )
        s3 = _make_scan(session, store1_id, when, ScanStatus.REJECTED, [], reviewed_by="super1", reviewed_at=when)
        s4 = _make_scan(
            session,
            store1_id,
            when,
            ScanStatus.NEEDS_REVIEW,
            [
                {"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "x"},
                {"code": "INSUFFICIENT_SHELF_LIFE", "severity": "critical", "detail": "y"},
            ],
        )
        cleanup["scan_ids"].extend([s1.id, s2.id, s3.id, s4.id])

    with Session(engine) as session:
        data = build_inspection_data(session, store1_id, WINDOW_A, WINDOW_A)

    summary = data["summary"]
    assert summary["total_scans"] == 4
    assert summary["auto_approved"] == 1
    assert summary["reviewed"] == 1
    assert summary["rejected"] == 1
    assert summary["expired_on_arrival"] == 1
    assert summary["insufficient_shelf_life"] == 1
    assert summary["flag_counts"] == {
        "EXPIRY_MISMATCH": 1,
        "EXPIRED_ON_ARRIVAL": 1,
        "INSUFFICIENT_SHELF_LIFE": 1,
    }
    assert len(data["scans"]) == 4
    # Chronological order.
    assert [row["id"] for row in data["scans"]] == [s1.id, s2.id, s3.id, s4.id]


def test_inspection_pack_summary_endpoint_returns_same_counts_without_rendering_pdf(store_ids, cleanup):
    store1_id, _ = store_ids
    when = datetime.combine(WINDOW_A, datetime.min.time())

    with Session(engine) as session:
        s1 = _make_scan(session, store1_id, when, ScanStatus.AUTO_APPROVED, [])
        s2 = _make_scan(
            session, store1_id, when, ScanStatus.NEEDS_REVIEW,
            [{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "x"}],
        )
        cleanup["scan_ids"].extend([s1.id, s2.id])

    with TestClient(app) as client:
        token = _login(client, "super1")
        res = client.get(
            "/api/reports/inspection-pack/summary",
            params={"date_from": WINDOW_A.isoformat(), "date_to": WINDOW_A.isoformat()},
            headers={"Authorization": f"Bearer {token}"},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["total_scans"] == 2
    assert body["auto_approved"] == 1
    assert body["flag_counts"] == {"EXPIRED_ON_ARRIVAL": 1}

    # Worker cannot reach it (403), matching the PDF-export endpoint's gating.
    with TestClient(app) as client:
        worker_token = _login(client, "worker1")
        worker_res = client.get(
            "/api/reports/inspection-pack/summary",
            params={"date_from": WINDOW_A.isoformat(), "date_to": WINDOW_A.isoformat()},
            headers={"Authorization": f"Bearer {worker_token}"},
        )
    assert worker_res.status_code == 403


def test_build_inspection_data_empty_range_returns_zero_counts(store_ids):
    store1_id, _ = store_ids
    data = build_inspection_data(session=Session(engine), store_id=store1_id, date_from=WINDOW_EMPTY, date_to=WINDOW_EMPTY)
    assert data["summary"]["total_scans"] == 0
    assert data["summary"]["auto_approved"] == 0
    assert data["summary"]["reviewed"] == 0
    assert data["summary"]["rejected"] == 0
    assert data["summary"]["expired_on_arrival"] == 0
    assert data["summary"]["insufficient_shelf_life"] == 0
    assert data["summary"]["flag_counts"] == {}
    assert data["scans"] == []


def test_build_inspection_data_is_store_scoped(store_ids, cleanup):
    store1_id, store2_id = store_ids
    when = datetime.combine(WINDOW_SCOPE, datetime.min.time())

    with Session(engine) as session:
        other_store_scan = _make_scan(session, store2_id, when, ScanStatus.AUTO_APPROVED, [])
        cleanup["scan_ids"].append(other_store_scan.id)

    with Session(engine) as session:
        data = build_inspection_data(session, store1_id, WINDOW_SCOPE, WINDOW_SCOPE)

    assert data["summary"]["total_scans"] == 0
    assert data["scans"] == []


def test_render_inspection_pack_handles_empty_range_and_missing_photo(store_ids):
    store1_id, _ = store_ids
    empty_data = build_inspection_data(Session(engine), store1_id, WINDOW_EMPTY, WINDOW_EMPTY)
    pdf_bytes = render_inspection_pack(empty_data)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 0


def test_render_inspection_pack_with_scans_and_unreadable_photo_does_not_crash(store_ids, cleanup):
    store1_id, _ = store_ids
    when = datetime.combine(WINDOW_A, datetime.min.time())
    with Session(engine) as session:
        # image_path deliberately points at a nonexistent file - the renderer
        # must degrade to a placeholder, never raise.
        scan = _make_scan(session, store1_id, when, ScanStatus.NEEDS_REVIEW, [{"code": "LOW_CONFIDENCE", "severity": "critical", "detail": "x"}])
        cleanup["scan_ids"].append(scan.id)

    with Session(engine) as session:
        data = build_inspection_data(session, store1_id, WINDOW_A, WINDOW_A)

    pdf_bytes = render_inspection_pack(data)
    assert pdf_bytes.startswith(b"%PDF")


def test_render_inspection_pack_handles_corrupt_but_present_photo(store_ids, cleanup, tmp_path):
    # A file that EXISTS but isn't a valid image - reportlab's Image
    # flowable decodes lazily during doc.build(), so this must be caught
    # eagerly (see reports.photo_flowable) rather than only at construction.
    store1_id, _ = store_ids
    when = datetime.combine(WINDOW_A, datetime.min.time())
    corrupt_image = tmp_path / "corrupt.jpg"
    corrupt_image.write_bytes(b"not a real image")

    with Session(engine) as session:
        scan = ScanEvent(
            store_id=store1_id,
            image_path=str(corrupt_image),
            vlm_raw="{}",
            vlm_confidence=0.9,
            flags=[],
            status=ScanStatus.NEEDS_REVIEW,
            created_at=when,
            entry_method=EntryMethod.VLM_LABEL,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)
        cleanup["scan_ids"].append(scan.id)

    with Session(engine) as session:
        data = build_inspection_data(session, store1_id, WINDOW_A, WINDOW_A)

    pdf_bytes = render_inspection_pack(data)
    assert pdf_bytes.startswith(b"%PDF")
