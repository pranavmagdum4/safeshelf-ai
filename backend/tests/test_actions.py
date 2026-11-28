import os
from datetime import date

import pytest
from sqlmodel import Session, select

from app.actions import (
    approve_scan,
    confirm_po,
    discard_po,
    escalate_scan,
    reject_scan,
    record_auto_approval,
    record_audit_event,
)
from app.auth import hash_password
from app.db import engine
from app.models import (
    ActorType,
    AuditEntityType,
    AuditEvent,
    Batch,
    Category,
    POLine,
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
from app.schemas import ReviewRequest, ReviewDecision

# Isolated, disposable test store per the Phase 19-21 pattern - these
# assertions are about AuditEvent rows written by app.actions, not about
# any date-scoped aggregate, so a throwaway store keeps them exact.


@pytest.fixture
def actions_store():
    with Session(engine) as session:
        store = Store(name="Actions Test Store", code="TEST-ACTIONS-01")
        supplier = Supplier(name="Actions Test Supplier", code="ACT-SUP-1")
        product = Product(
            sku_code="ACT-SKU-1", name="Actions Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=30,
        )
        session.add_all([store, supplier, product])
        session.commit()
        session.refresh(store)
        session.refresh(supplier)
        session.refresh(product)
        store_id, supplier_id, product_id = store.id, supplier.id, product.id

        po = PurchaseOrder(supplier_id=supplier_id, store_id=store_id, po_number="PO-ACT-1", status=POStatus.OPEN)
        draft_po = PurchaseOrder(supplier_id=supplier_id, store_id=store_id, po_number="PO-ACT-DRAFT", status=POStatus.DRAFT)
        session.add_all([po, draft_po])
        session.commit()
        po_id, draft_po_id = po.id, draft_po.id

        user = User(
            username="act_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

        yield {
            "store_id": store_id, "supplier_id": supplier_id, "product_id": product_id,
            "po_id": po_id, "draft_po_id": draft_po_id, "user_id": user_id,
        }

    with Session(engine) as session:
        for event in session.exec(select(AuditEvent).where(AuditEvent.store_id == store_id)).all():
            session.delete(event)
        for batch in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(batch)
        for scan in session.exec(select(ScanEvent).where(ScanEvent.store_id == store_id)).all():
            session.delete(scan)
        for po_row in session.exec(select(PurchaseOrder).where(PurchaseOrder.store_id == store_id)).all():
            session.delete(po_row)
        user_row = session.get(User, user_id)
        if user_row:
            session.delete(user_row)
        session.commit()
        session.delete(session.get(Product, product_id))
        session.delete(session.get(Supplier, supplier_id))
        session.delete(session.get(Store, store_id))
        session.commit()


def _scan(store_id, po_id=None, product_id=None, status=ScanStatus.NEEDS_REVIEW, expiry=None, flags=None):
    return ScanEvent(
        store_id=store_id, po_id=po_id, matched_product_id=product_id,
        image_path="uploads/does_not_exist_for_testing.jpg", vlm_raw="{}",
        vlm_confidence=0.5, flags=flags or [], status=status,
        extracted_expiry=expiry, extracted_batch="ACTBATCH1",
    )


def _review_body(decision, unit_count=10, review_notes=None, corrected_expiry=None, corrected_batch=None, po_line_id=None):
    return ReviewRequest(
        decision=decision, unit_count=unit_count, review_notes=review_notes,
        corrected_expiry=corrected_expiry, corrected_batch=corrected_batch, po_line_id=po_line_id,
    )


def test_approve_scan_creates_batch_and_writes_scan_approved_audit_event(actions_store):
    ids = actions_store
    with Session(engine) as session:
        scan = _scan(ids["store_id"], po_id=ids["po_id"], product_id=ids["product_id"], expiry=date(2031, 6, 1))
        session.add(scan)
        session.commit()
        session.refresh(scan)
        scan_id = scan.id

        user = session.get(User, ids["user_id"])
        body = _review_body(ReviewDecision.APPROVE, unit_count=12, review_notes="looks fine")

        result_scan, batch_id = approve_scan(session, scan, user, body)

        assert result_scan.status == ScanStatus.APPROVED
        assert batch_id is not None
        batch = session.get(Batch, batch_id)
        assert batch.unit_count == 12
        assert batch.product_id == ids["product_id"]

        events = session.exec(select(AuditEvent).where(AuditEvent.entity_id == scan_id, AuditEvent.entity_type == AuditEntityType.SCAN)).all()
        assert len(events) == 1
        event = events[0]
        assert event.action == "SCAN_APPROVED"
        assert event.actor_type == ActorType.HUMAN
        assert event.actor_name == "act_test_super"
        assert event.rationale == "looks fine"
        assert event.evidence["product_sku"] == "ACT-SKU-1"
        assert event.evidence["po_number"] == "PO-ACT-1"


def test_reject_scan_generates_memo_and_writes_scan_rejected_audit_event(actions_store):
    ids = actions_store
    with Session(engine) as session:
        scan = _scan(
            ids["store_id"], po_id=ids["po_id"], product_id=ids["product_id"], expiry=date(2020, 1, 1),
            flags=[{"code": "EXPIRED_ON_ARRIVAL", "severity": "critical", "detail": "expired"}],
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)
        scan_id = scan.id

        user = session.get(User, ids["user_id"])
        body = _review_body(ReviewDecision.REJECT, unit_count=5, review_notes="spoiled stock")

        result_scan = reject_scan(session, scan, user, body)

        assert result_scan.status == ScanStatus.REJECTED
        assert result_scan.rejection_memo_path is not None
        memo_path = result_scan.rejection_memo_path

        events = session.exec(select(AuditEvent).where(AuditEvent.entity_id == scan_id, AuditEvent.entity_type == AuditEntityType.SCAN)).all()
        assert len(events) == 1
        assert events[0].action == "SCAN_REJECTED"
        assert events[0].actor_name == "act_test_super"
        assert events[0].evidence["flags"][0]["code"] == "EXPIRED_ON_ARRIVAL"

    if os.path.exists(memo_path):
        os.remove(memo_path)


def test_escalate_scan_stays_needs_review_and_writes_scan_escalated_audit_event(actions_store):
    ids = actions_store
    with Session(engine) as session:
        scan = _scan(ids["store_id"], status=ScanStatus.NEEDS_REVIEW)
        session.add(scan)
        session.commit()
        session.refresh(scan)
        scan_id = scan.id

        user = session.get(User, ids["user_id"])
        body = _review_body(ReviewDecision.ESCALATE, unit_count=10, review_notes="need a second opinion")

        result_scan = escalate_scan(session, scan, user, body)

        # Escalating is not a terminal decision - status is unchanged.
        assert result_scan.status == ScanStatus.NEEDS_REVIEW
        assert result_scan.reviewed_by == "act_test_super"

        events = session.exec(select(AuditEvent).where(AuditEvent.entity_id == scan_id, AuditEvent.entity_type == AuditEntityType.SCAN)).all()
        assert len(events) == 1
        assert events[0].action == "SCAN_ESCALATED"
        assert events[0].rationale == "need a second opinion"


def test_record_auto_approval_writes_system_attributed_audit_event(actions_store):
    ids = actions_store
    with Session(engine) as session:
        scan = _scan(ids["store_id"], product_id=ids["product_id"], status=ScanStatus.AUTO_APPROVED)
        session.add(scan)
        session.commit()
        session.refresh(scan)
        scan_id = scan.id

        record_audit_event_result = record_auto_approval(session, scan, ids["store_id"])
        session.commit()

        assert record_audit_event_result.action == "SCAN_AUTO_APPROVED"
        assert record_audit_event_result.actor_type == ActorType.SYSTEM
        assert record_audit_event_result.actor_name == "System"
        assert record_audit_event_result.emitted_by == "reconciliation_engine"

        events = session.exec(select(AuditEvent).where(AuditEvent.entity_id == scan_id, AuditEvent.entity_type == AuditEntityType.SCAN)).all()
        assert len(events) == 1


def test_confirm_po_transitions_draft_to_open_and_writes_po_confirmed_audit_event(actions_store):
    ids = actions_store
    with Session(engine) as session:
        po = session.get(PurchaseOrder, ids["draft_po_id"])
        user = session.get(User, ids["user_id"])

        result_po = confirm_po(session, po, user)

        assert result_po.status == POStatus.OPEN

        events = session.exec(select(AuditEvent).where(AuditEvent.entity_id == ids["draft_po_id"], AuditEvent.entity_type == AuditEntityType.PO)).all()
        assert len(events) == 1
        assert events[0].action == "PO_CONFIRMED"
        assert events[0].evidence["po_number"] == "PO-ACT-DRAFT"


def test_discard_po_deletes_po_and_lines_and_writes_po_discarded_audit_event(actions_store):
    """Stabilization pass: DELETE /api/pos/{id} used to mutate domain state
    directly in the router with no AuditEvent - the one bypass of the Phase 22
    action layer. The audit row must survive the PO it describes, since after
    the delete it is the only remaining record the PO ever existed.
    """
    ids = actions_store
    with Session(engine) as session:
        draft_po_id = ids["draft_po_id"]
        line = POLine(po_id=draft_po_id, product_id=ids["product_id"], expected_qty=6)
        session.add(line)
        session.commit()

        po = session.get(PurchaseOrder, draft_po_id)
        user = session.get(User, ids["user_id"])

        previous_status = discard_po(session, po, user)

        # Behaviour unchanged: returns the pre-delete status, PO and its lines gone.
        assert previous_status == POStatus.DRAFT
        assert session.get(PurchaseOrder, draft_po_id) is None
        assert session.exec(select(POLine).where(POLine.po_id == draft_po_id)).all() == []

        events = session.exec(
            select(AuditEvent).where(AuditEvent.entity_id == draft_po_id, AuditEvent.entity_type == AuditEntityType.PO)
        ).all()
        assert len(events) == 1
        event = events[0]
        assert event.action == "PO_DISCARDED"
        assert event.actor_type == ActorType.HUMAN
        assert event.actor_name == "act_test_super"
        # Snapshotted at write-time - none of this is re-derivable afterwards.
        assert event.evidence["po_number"] == "PO-ACT-DRAFT"
        assert event.evidence["previous_status"] == "DRAFT"
        assert event.evidence["line_count"] == 1


def test_confirm_po_rejects_non_draft_po_without_writing_audit_event(actions_store):
    ids = actions_store
    with Session(engine) as session:
        po = session.get(PurchaseOrder, ids["po_id"])  # already OPEN, not DRAFT
        user = session.get(User, ids["user_id"])

        with pytest.raises(Exception):
            confirm_po(session, po, user)

        events = session.exec(select(AuditEvent).where(AuditEvent.entity_id == ids["po_id"], AuditEvent.entity_type == AuditEntityType.PO)).all()
        assert len(events) == 0
