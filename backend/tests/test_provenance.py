from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.auth import hash_password
from app.db import engine
from app.dispatch import DispatchDecision, evaluate_dispatch
from app.main import app
from app.models import (
    ActorType,
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Category,
    Complaint,
    ComplaintType,
    Disposition,
    DispositionAction,
    DispositionStatus,
    EntryMethod,
    POLine,
    POSource,
    POStatus,
    Product,
    PurchaseOrder,
    Role,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
    User,
)
from app.provenance import build_complaint_provenance

TODAY = date.today()
NOW = datetime.utcnow()


@pytest.fixture
def prov_store():
    """Disposable store per the Phase 19-22 pattern, with a deliberately
    staggered set of timestamps so chronological ordering is actually
    testable rather than coincidental.
    """
    with Session(engine) as session:
        store = Store(name="Prov Test Store", code="TEST-PROV-01")
        supplier = Supplier(name="Prov Test Supplier", code="PRV-SUP-1")
        product = Product(
            sku_code="PRV-SKU-1", name="Prov Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=100,
        )
        session.add_all([store, supplier, product])
        session.commit()
        session.refresh(store)
        session.refresh(supplier)
        session.refresh(product)
        store_id, supplier_id, product_id = store.id, supplier.id, product.id

        base = NOW - timedelta(days=10)

        po = PurchaseOrder(
            po_number="PO-PROV-1", supplier_id=supplier_id, store_id=store_id,
            expected_delivery_date=TODAY - timedelta(days=9), status=POStatus.OPEN,
            source=POSource.UPLOAD, source_file_path="uploads/pos/prov.csv",
            parse_confidence=0.95, created_at=base,
        )
        session.add(po)
        session.commit()
        session.refresh(po)
        session.add(POLine(po_id=po.id, product_id=product_id, expected_qty=10))

        scan = ScanEvent(
            created_at=base + timedelta(days=1),
            store_id=store_id, po_id=po.id, matched_product_id=product_id,
            image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
            vlm_confidence=0.72,
            flags=[
                {"code": "LOW_CONFIDENCE", "severity": "critical", "detail": "0.72 below 0.85"},
                {"code": "EXPIRY_MISMATCH", "severity": "warning", "detail": "differs by 6 days"},
            ],
            status=ScanStatus.APPROVED,
            reviewed_by="prv_super", review_notes="Checked against challan.",
            reviewed_at=base + timedelta(days=1, hours=2),
            entry_method=EntryMethod.VLM_LABEL,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)

        batch = Batch(
            store_id=store_id, product_id=product_id, supplier_id=supplier_id,
            batch_code="PRV-BATCH-1", printed_expiry=TODAY + timedelta(days=60),
            received_date=TODAY - timedelta(days=9), unit_count=10, remaining_life_days=60,
            status=BatchStatus.ACTIVE, source_scan_id=scan.id,
            created_at=base + timedelta(days=2),
        )
        session.add(batch)
        session.commit()
        session.refresh(batch)

        disposition = Disposition(
            store_id=store_id, batch_id=batch.id,
            recommended_action=DispositionAction.RECOMMEND_MARKDOWN,
            rationale="Test rationale naming the numbers.",
            markdown_floor=15.40, status=DispositionStatus.ACCEPTED,
            decided_by="prv_super", decided_at=base + timedelta(days=4),
            created_at=base + timedelta(days=3),
        )
        session.add(disposition)

        session.add(
            AuditEvent(
                store_id=store_id, created_at=base + timedelta(days=1, hours=2),
                actor_type=ActorType.HUMAN, actor_name="prv_super", action="SCAN_APPROVED",
                entity_type=AuditEntityType.SCAN, entity_id=scan.id,
                rationale="Checked against challan.", evidence={},
            )
        )

        complaint = Complaint(
            store_id=store_id, batch_id=batch.id, complaint_type=ComplaintType.SPOILED,
            notes="Customer reported sour milk.", created_at=base + timedelta(days=5),
        )
        session.add(complaint)
        session.commit()
        session.refresh(complaint)

        user = User(
            username="prv_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        worker = User(
            username="prv_worker", password_hash=hash_password("demo1234"),
            role=Role.WORKER, store_id=store_id,
        )
        session.add_all([user, worker])
        session.commit()

        ids = {
            "store_id": store_id, "product_id": product_id, "supplier_id": supplier_id,
            "po_id": po.id, "scan_id": scan.id, "batch_id": batch.id,
            "complaint_id": complaint.id, "user_id": user.id, "worker_id": worker.id,
        }
        yield ids

    with Session(engine) as session:
        for model, attr in ((AuditEvent, "store_id"), (Complaint, "store_id")):
            for row in session.exec(select(model).where(getattr(model, attr) == store_id)).all():
                session.delete(row)
        session.commit()
        for row in session.exec(select(Disposition).where(Disposition.store_id == store_id)).all():
            session.delete(row)
        for row in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(row)
        session.commit()
        for row in session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all():
            session.delete(row)
        for row in session.exec(select(POLine).where(POLine.po_id == ids["po_id"])).all():
            session.delete(row)
        session.commit()
        for row in session.exec(select(PurchaseOrder).where(PurchaseOrder.store_id == store_id)).all():
            session.delete(row)
        for row in session.exec(select(User).where(User.store_id == store_id)).all():
            session.delete(row)
        session.commit()
        session.delete(session.get(Product, ids["product_id"]))
        session.delete(session.get(Supplier, ids["supplier_id"]))
        session.delete(session.get(Store, store_id))
        session.commit()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _headers(client, username="prv_super"):
    res = client.post("/api/auth/login", json={"username": username, "password": "demo1234"})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_provenance_returns_every_expected_event_type_in_chronological_order(prov_store):
    ids = prov_store
    with Session(engine) as session:
        complaint = session.get(Complaint, ids["complaint_id"])
        data = build_complaint_provenance(session, complaint, NOW)

    timeline = data["timeline"]
    types = [e["event_type"] for e in timeline]

    for expected in [
        "SUPPLIER_PO",
        "DOCUMENT_SOURCE",
        "SCAN_RECEIVED",
        "RECEIPT_VALIDATION",
        "RECONCILIATION_FLAG",
        "SCAN_REVIEWED",
        "BATCH_CREATED",
        "DISPOSITION_RECOMMENDED",
        "DISPOSITION_DECIDED",
        "COMPLAINT_LOGGED",
        "AUDIT_EVENT",
        "DISPATCH_ELIGIBILITY",
    ]:
        assert expected in types, f"{expected} missing from provenance timeline"

    # Oldest first, no exceptions.
    timestamps = [e["at"] for e in timeline]
    assert timestamps == sorted(timestamps)

    # Both reconciliation flags are surfaced individually, not just counted.
    flag_entries = [e for e in timeline if e["event_type"] == "RECONCILIATION_FLAG"]
    assert len(flag_entries) == 2
    assert any("LOW_CONFIDENCE" in e["description"] for e in flag_entries)
    assert any("EXPIRY_MISMATCH" in e["description"] for e in flag_entries)

    # The real narrative order: PO before scan before batch before complaint.
    assert types.index("SUPPLIER_PO") < types.index("SCAN_RECEIVED")
    assert types.index("SCAN_RECEIVED") < types.index("BATCH_CREATED")
    assert types.index("BATCH_CREATED") < types.index("COMPLAINT_LOGGED")
    # Current dispatch standing is not history - it always sorts last.
    assert types[-1] == "DISPATCH_ELIGIBILITY"

    # Actor attribution survives into the timeline.
    reviewed = next(e for e in timeline if e["event_type"] == "SCAN_REVIEWED")
    assert reviewed["actor"] == "prv_super"
    assert data["supplier_name"] == "Prov Test Supplier"
    assert data["quarantined"] is False


def test_provenance_degrades_explicitly_when_batch_has_no_scan_or_po(prov_store):
    """A batch with a broken chain must produce NOT_RECORDED entries, not a
    crash and not a silently short timeline.
    """
    ids = prov_store
    with Session(engine) as session:
        orphan_scan = ScanEvent(
            store_id=ids["store_id"], po_id=None, matched_product_id=ids["product_id"],
            image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
            vlm_confidence=0.9, flags=[], status=ScanStatus.NEEDS_REVIEW,
        )
        session.add(orphan_scan)
        session.commit()
        session.refresh(orphan_scan)

        orphan_batch = Batch(
            store_id=ids["store_id"], product_id=ids["product_id"], supplier_id=ids["supplier_id"],
            batch_code="PRV-ORPHAN", printed_expiry=TODAY + timedelta(days=70),
            received_date=TODAY, unit_count=5, remaining_life_days=70,
            status=BatchStatus.ACTIVE, source_scan_id=orphan_scan.id,
        )
        session.add(orphan_batch)
        session.commit()
        session.refresh(orphan_batch)

        orphan_complaint = Complaint(
            store_id=ids["store_id"], batch_id=orphan_batch.id,
            complaint_type=ComplaintType.PACKAGING, notes=None,
        )
        session.add(orphan_complaint)
        session.commit()
        session.refresh(orphan_complaint)

        data = build_complaint_provenance(session, orphan_complaint, NOW)

    types = [e["event_type"] for e in data["timeline"]]
    not_recorded = [e for e in data["timeline"] if e["event_type"] == "NOT_RECORDED"]

    assert len(not_recorded) > 0
    assert any("No purchase order" in e["description"] for e in not_recorded)
    assert any("no inbound document source" in e["description"].lower() for e in not_recorded)
    # The rest of the chain still renders.
    assert "SCAN_RECEIVED" in types
    assert "BATCH_CREATED" in types
    assert "DISPATCH_ELIGIBILITY" in types
    # Every entry still carries a timestamp, so ordering still holds.
    assert [e["at"] for e in data["timeline"]] == sorted(e["at"] for e in data["timeline"])


def test_provenance_survives_a_batch_with_no_scan_at_all(prov_store, monkeypatch):
    """Batch.source_scan_id is a NOT NULL foreign key, so a batch pointing at
    a missing scan cannot actually be created - the database refuses it. The
    degradation branch is therefore defensive only, and the honest way to
    cover it is to force the chain-walk to come back empty, exactly as it
    would if that FK were ever relaxed or a scan vanished.
    """
    ids = prov_store
    from app import provenance as provenance_module

    monkeypatch.setattr(provenance_module, "_chain_walk", lambda session, batch: (None, None))

    with Session(engine) as session:
        complaint = session.get(Complaint, ids["complaint_id"])
        data = build_complaint_provenance(session, complaint, NOW)

    not_recorded = [e for e in data["timeline"] if e["event_type"] == "NOT_RECORDED"]
    assert any("No scan event is linked" in e["description"] for e in not_recorded)
    assert any("No purchase order" in e["description"] for e in not_recorded)
    # The timeline still renders the rest of the chain rather than truncating.
    types = [e["event_type"] for e in data["timeline"]]
    assert "BATCH_CREATED" in types
    assert "COMPLAINT_LOGGED" in types
    assert "DISPATCH_ELIGIBILITY" in types


def test_provenance_endpoint_is_supervisor_gated(client, prov_store):
    ids = prov_store
    res = client.get(
        f"/api/complaints/{ids['complaint_id']}/provenance", headers=_headers(client, "prv_worker")
    )
    assert res.status_code == 403

    res = client.get(f"/api/complaints/{ids['complaint_id']}/provenance", headers=_headers(client))
    assert res.status_code == 200
    assert res.json()["batch_code"] == "PRV-BATCH-1"


def test_provenance_endpoint_requires_authentication(client, prov_store):
    ids = prov_store
    res = client.get(f"/api/complaints/{ids['complaint_id']}/provenance")
    assert res.status_code == 401


def test_quarantine_sets_flag_and_writes_audit_event_carrying_the_complaint_id(client, prov_store):
    ids = prov_store
    res = client.post(f"/api/complaints/{ids['complaint_id']}/quarantine", headers=_headers(client))
    assert res.status_code == 200
    body = res.json()
    assert body["quarantined"] is True
    assert body["complaint_id"] == ids["complaint_id"]

    with Session(engine) as session:
        batch = session.get(Batch, ids["batch_id"])
        assert batch.quarantined is True

        events = session.exec(
            select(AuditEvent).where(
                AuditEvent.entity_type == AuditEntityType.BATCH,
                AuditEvent.entity_id == ids["batch_id"],
                AuditEvent.action == "BATCH_QUARANTINED",
            )
        ).all()
        assert len(events) == 1
        assert events[0].evidence["complaint_id"] == ids["complaint_id"]
        assert events[0].evidence["complaint_type"] == "SPOILED"
        assert events[0].actor_name == "prv_super"
        assert events[0].actor_type == ActorType.HUMAN


def test_quarantine_is_supervisor_gated(client, prov_store):
    ids = prov_store
    res = client.post(
        f"/api/complaints/{ids['complaint_id']}/quarantine", headers=_headers(client, "prv_worker")
    )
    assert res.status_code == 403


def test_quarantined_batch_disappears_from_the_fefo_worklist(client, prov_store):
    ids = prov_store
    headers = _headers(client, "prv_worker")

    before = client.get("/api/worklist", headers=headers).json()
    all_before = before["pull_now"] + before["watch"] + before["ok"]
    assert ids["batch_id"] in [b["batch_id"] for b in all_before]

    assert (
        client.post(f"/api/complaints/{ids['complaint_id']}/quarantine", headers=_headers(client)).status_code
        == 200
    )

    after = client.get("/api/worklist", headers=headers).json()
    all_after = after["pull_now"] + after["watch"] + after["ok"]
    assert ids["batch_id"] not in [b["batch_id"] for b in all_after]


def test_quarantine_via_complaint_makes_the_batch_blocked_at_dispatch(client, prov_store):
    """The D1 gate already blocks quarantined batches; this proves the hold
    set through the D2a complaint path reaches it.
    """
    ids = prov_store
    with Session(engine) as session:
        batch = session.get(Batch, ids["batch_id"])
        product = session.get(Product, ids["product_id"])
        # 60 days on a 100-day product = 60%, comfortably eligible beforehand.
        assert evaluate_dispatch(batch, product, NOW).decision == DispatchDecision.ELIGIBLE

    assert (
        client.post(f"/api/complaints/{ids['complaint_id']}/quarantine", headers=_headers(client)).status_code
        == 200
    )

    with Session(engine) as session:
        batch = session.get(Batch, ids["batch_id"])
        product = session.get(Product, ids["product_id"])
        result = evaluate_dispatch(batch, product, NOW)
        assert result.decision == DispatchDecision.BLOCKED
        assert "quarantined" in result.reason

    # And through the HTTP gate, end to end.
    res = client.post(
        "/api/dispatch/check", headers=_headers(client, "prv_worker"), json={"batch_ids": [ids["batch_id"]]}
    )
    assert res.status_code == 200
    assert res.json()["results"][0]["decision"] == "BLOCKED"


def test_provenance_reflects_quarantine_after_it_is_applied(client, prov_store):
    ids = prov_store
    client.post(f"/api/complaints/{ids['complaint_id']}/quarantine", headers=_headers(client))

    res = client.get(f"/api/complaints/{ids['complaint_id']}/provenance", headers=_headers(client))
    assert res.status_code == 200
    body = res.json()
    assert body["quarantined"] is True
    assert body["dispatch_decision"] == "BLOCKED"
    assert any(
        e["event_type"] == "AUDIT_EVENT" and "BATCH_QUARANTINED" in e["description"]
        for e in body["timeline"]
    )


def test_complaint_list_is_supervisor_gated_and_store_scoped(client, prov_store):
    ids = prov_store
    assert client.get("/api/complaints", headers=_headers(client, "prv_worker")).status_code == 403

    res = client.get("/api/complaints", headers=_headers(client))
    assert res.status_code == 200
    rows = res.json()
    assert [r["id"] for r in rows] == [ids["complaint_id"]]
    assert rows[0]["batch_code"] == "PRV-BATCH-1"
