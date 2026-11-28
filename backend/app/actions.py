"""Auditable Action Layer (Phase 22) - the compliance spine.

Every domain state change (approve/reject/escalate a scan, confirm a PO,
and later Phase 23's disposition accept/reject) flows through this module.
Each action function performs the exact same mutation that used to live
directly in its router - moved verbatim, not rewritten - and then calls the
shared record_audit_event() chokepoint so every state change is attributed
and queryable. No router mutates domain state directly after this phase;
routers keep only the fetch + 404/ownership check, then delegate here.

Deliberately one function per action type rather than one polymorphic
dispatcher: scan-approval and PO-confirmation share nothing structurally,
so forcing them through a single generic signature would add indirection
without adding safety. The single chokepoint is record_audit_event(), not a
single mutation function.
"""

import os
from datetime import date, datetime
from typing import Optional

from fastapi import HTTPException
from sqlmodel import Session, select

from app.compliance import ComplianceAnswer, ask_compliance_question
from app.dispatch import DispatchDecision, DispatchEvaluation
from app.disposition import recommend_disposition
from app.memos import allocate_memo_number, build_rejection_memo_data, render_rejection_memo
from app.models import (
    ActorType,
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Complaint,
    ComplaintType,
    ComplianceQuery,
    Disposition,
    DispositionAction,
    DispositionStatus,
    POLine,
    POStatus,
    Product,
    PurchaseOrder,
    ScanEvent,
    ScanStatus,
    Store,
    User,
)
from app.prediction import remaining_life_days
from app.root_cause import RootCauseRecord, build_root_cause_for_complaint, build_root_cause_for_supplier_cluster
from app.root_cause_narration import narrate_root_cause
from app.schemas import DispositionDecision, ReviewRequest

MEMO_DIR = os.path.join("uploads", "memos")


def record_audit_event(
    session: Session,
    *,
    store_id: int,
    actor_type: ActorType,
    actor_name: str,
    action: str,
    entity_type: AuditEntityType,
    entity_id: int,
    rationale: Optional[str] = None,
    evidence: Optional[dict] = None,
    emitted_by: Optional[str] = None,
) -> AuditEvent:
    """The shared audit chokepoint every action function funnels through."""
    event = AuditEvent(
        store_id=store_id,
        actor_type=actor_type,
        actor_name=actor_name,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        rationale=rationale,
        evidence=evidence or {},
        emitted_by=emitted_by,
    )
    session.add(event)
    session.flush()
    return event


def _scan_evidence(session: Session, scan: ScanEvent) -> dict:
    """Snapshotted at write-time - never re-derived later from current
    entity state, which could have changed since the decision was made.
    """
    product = session.get(Product, scan.matched_product_id) if scan.matched_product_id else None
    po = session.get(PurchaseOrder, scan.po_id) if scan.po_id else None
    return {
        "image_path": scan.image_path,
        "flags": scan.flags,
        "product_sku": product.sku_code if product else None,
        "product_name": product.name if product else None,
        "po_number": po.po_number if po else None,
    }


def _stamp_review_metadata(scan: ScanEvent, current_user: User, review_notes: Optional[str]) -> None:
    # Derived from the authenticated user, not trusted client input.
    scan.reviewed_by = current_user.username
    scan.review_notes = review_notes
    scan.reviewed_at = datetime.utcnow()


def approve_scan(session: Session, scan: ScanEvent, current_user: User, body: ReviewRequest) -> tuple[ScanEvent, Optional[int]]:
    _stamp_review_metadata(scan, current_user, body.review_notes)

    if body.po_line_id is not None:
        chosen_line = session.get(POLine, body.po_line_id)
        chosen_po = session.get(PurchaseOrder, chosen_line.po_id) if chosen_line else None
        if chosen_line is None or chosen_po is None or chosen_po.store_id != current_user.store_id:
            raise HTTPException(status_code=400, detail="po_line_id not found")
        # Picking a line fixes both product and PO at once - they're never
        # independent, so this is the human correcting the match the
        # auto-matcher couldn't make in routers/scans.py's create_scan.
        scan.po_id = chosen_line.po_id
        scan.matched_product_id = chosen_line.product_id

    final_expiry = body.corrected_expiry or scan.extracted_expiry
    final_batch = body.corrected_batch or scan.extracted_batch

    # Fields the confidence guard blanked must be typed by the reviewer -
    # never silently approved empty or as a model guess.
    unverified = set(scan.unverified_fields or [])
    if "expiry" in unverified and body.corrected_expiry is None:
        raise HTTPException(status_code=400, detail="cannot approve: expiry is unverified - enter it from the physical label")
    if "batch" in unverified and not body.corrected_batch:
        raise HTTPException(status_code=400, detail="cannot approve: batch is unverified - enter it from the physical label")

    if scan.matched_product_id is None:
        raise HTTPException(status_code=400, detail="cannot approve: no product matched to this scan")
    if scan.po_id is None:
        raise HTTPException(status_code=400, detail="cannot approve: no PO matched to this scan (supplier unknown)")
    if final_expiry is None:
        raise HTTPException(status_code=400, detail="cannot approve: no expiry date available (extracted or corrected)")

    product = session.get(Product, scan.matched_product_id)
    po = session.get(PurchaseOrder, scan.po_id)

    scan.status = ScanStatus.APPROVED
    scan.final_expiry = final_expiry
    scan.final_batch = final_batch
    scan.unit_count = body.unit_count

    today = date.today()
    # Unit inheritance: one Batch row = one received case; unit_count units
    # all inherit this batch's printed_expiry / remaining_life_days.
    # SEAM: per-unit tracking would split individual units out later.
    batch = Batch(
        store_id=current_user.store_id,
        product_id=product.id,
        supplier_id=po.supplier_id,
        batch_code=final_batch or f"SCAN-{scan.id}",
        mfg_date=scan.extracted_mfg,
        printed_expiry=final_expiry,
        received_date=today,
        unit_count=body.unit_count,
        remaining_life_days=remaining_life_days(final_expiry, product.category, today),
        status=BatchStatus.ACTIVE,
        source_scan_id=scan.id,
    )
    session.add(batch)
    session.flush()

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="SCAN_APPROVED",
        entity_type=AuditEntityType.SCAN,
        entity_id=scan.id,
        rationale=body.review_notes,
        evidence=_scan_evidence(session, scan),
    )

    session.add(scan)
    session.commit()
    session.refresh(scan)
    return scan, batch.id


def reject_scan(session: Session, scan: ScanEvent, current_user: User, body: ReviewRequest) -> ScanEvent:
    _stamp_review_metadata(scan, current_user, body.review_notes)

    scan.status = ScanStatus.REJECTED
    # unit_count is required on every review request regardless of decision
    # (ReviewRequest.unit_count is not Optional); the memo needs a qty.
    scan.unit_count = body.unit_count
    session.add(scan)
    session.flush()

    # Generate the memo exactly once per scan - a re-reject (however that
    # might happen) must not orphan the first memo or double-allocate a
    # sequence number, so re-downloading always returns the same PDF.
    if scan.rejection_memo_path is None:
        store = session.get(Store, current_user.store_id)
        memo_number = allocate_memo_number(session, store)
        memo_data = build_rejection_memo_data(session, scan.id, memo_number)
        pdf_bytes = render_rejection_memo(memo_data)
        os.makedirs(MEMO_DIR, exist_ok=True)
        memo_path = os.path.join(MEMO_DIR, f"{memo_number}.pdf")
        with open(memo_path, "wb") as f:
            f.write(pdf_bytes)
        scan.rejection_memo_path = memo_path

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="SCAN_REJECTED",
        entity_type=AuditEntityType.SCAN,
        entity_id=scan.id,
        rationale=body.review_notes,
        evidence=_scan_evidence(session, scan),
    )

    session.add(scan)
    session.commit()
    session.refresh(scan)
    return scan


def escalate_scan(session: Session, scan: ScanEvent, current_user: User, body: ReviewRequest) -> ScanEvent:
    """Escalating is not a terminal decision - it means "I can't decide
    this, get more senior eyes" - so status stays NEEDS_REVIEW and no
    product/PO match is required (you might escalate precisely because you
    can't resolve one). The AuditEvent is the record of the escalation;
    there's no persistent "escalated" badge on the scan itself yet (a
    deliberate cut for this phase - see PHASE SUMMARY).
    """
    _stamp_review_metadata(scan, current_user, body.review_notes)

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="SCAN_ESCALATED",
        entity_type=AuditEntityType.SCAN,
        entity_id=scan.id,
        rationale=body.review_notes,
        evidence=_scan_evidence(session, scan),
    )

    session.add(scan)
    session.commit()
    session.refresh(scan)
    return scan


def record_auto_approval(session: Session, scan: ScanEvent, store_id: int) -> AuditEvent:
    """Called at scan-creation time (create_scan / _create_multi_scan) for
    every scan that lands as AUTO_APPROVED - without this, an auto-approved
    scan would simply never appear in the AuditEvent-backed recent-actions
    feed, since no human ever calls review_scan on it.
    """
    return record_audit_event(
        session,
        store_id=store_id,
        actor_type=ActorType.SYSTEM,
        actor_name="System",
        action="SCAN_AUTO_APPROVED",
        entity_type=AuditEntityType.SCAN,
        entity_id=scan.id,
        evidence=_scan_evidence(session, scan),
        emitted_by="reconciliation_engine",
    )


def confirm_po(session: Session, po: PurchaseOrder, current_user: User) -> PurchaseOrder:
    if po.status != POStatus.DRAFT:
        raise HTTPException(status_code=400, detail="only DRAFT POs can be confirmed")

    po.status = POStatus.OPEN
    session.add(po)
    session.flush()

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="PO_CONFIRMED",
        entity_type=AuditEntityType.PO,
        entity_id=po.id,
        evidence={"po_number": po.po_number},
    )

    session.commit()
    session.refresh(po)
    return po


def discard_po(session: Session, po: PurchaseOrder, current_user: User) -> POStatus:
    """Hard-deletes a DRAFT/PARSE_FAILED PO and its lines, returning the
    status it had before deletion (the caller needs it for its response).

    The AuditEvent is written BEFORE the rows are deleted, and deliberately
    snapshots everything that is about to stop existing - po_number, the
    status it was in, how many lines went with it. Once this returns, that
    audit row is the only remaining record that this PO ever existed, which
    is exactly why AuditEvent.entity_id is a plain int rather than a foreign
    key: an event has to be able to outlive its entity.
    """
    if po.status not in (POStatus.DRAFT, POStatus.PARSE_FAILED):
        raise HTTPException(status_code=400, detail="only DRAFT or PARSE_FAILED POs can be discarded")

    previous_status = po.status
    lines = session.exec(select(POLine).where(POLine.po_id == po.id)).all()

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="PO_DISCARDED",
        entity_type=AuditEntityType.PO,
        entity_id=po.id,
        evidence={
            "po_number": po.po_number,
            "previous_status": previous_status.value,
            "document_type": po.document_type.value,
            "source": po.source.value,
            "supplier_id": po.supplier_id,
            "line_count": len(lines),
        },
    )

    for line in lines:
        session.delete(line)
    session.delete(po)
    session.commit()

    return previous_status


def quarantine_batch_for_complaint(
    session: Session, current_user: User, complaint: Complaint, batch: Batch, product: Optional[Product]
) -> Batch:
    """Phase D2a: resolving a complaint as a product-safety issue puts the
    implicated batch on hold.

    This is the structural answer to re-supplying a returned unsafe unit:
    once quarantined, app/dispatch.py BLOCKS the batch outright (quarantine
    outranks every date test) and routers/worklist.py stops surfacing it for
    picking, so there is no path by which it can be sent to another customer.

    The AuditEvent is always written, even when the batch was already
    quarantined by an earlier complaint: the flag is the state, but the event
    is the record that *this* supervisor resolved *this* complaint as a
    safety issue, and a second complaint implicating the same batch is a
    distinct fact worth keeping.
    """
    already_quarantined = batch.quarantined

    batch.quarantined = True
    session.add(batch)
    session.flush()

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="BATCH_QUARANTINED",
        entity_type=AuditEntityType.BATCH,
        entity_id=batch.id,
        rationale=f"Complaint #{complaint.id} resolved as a product-safety issue.",
        evidence={
            "complaint_id": complaint.id,
            "complaint_type": complaint.complaint_type.value,
            "complaint_notes": complaint.notes,
            "batch_code": batch.batch_code,
            "product_sku": product.sku_code if product else None,
            "product_name": product.name if product else None,
            "printed_expiry": batch.printed_expiry.isoformat(),
            # Distinguishes a fresh hold from a second complaint landing on a
            # batch that was already held.
            "already_quarantined": already_quarantined,
        },
    )

    session.commit()
    session.refresh(batch)
    return batch


def release_batch_from_quarantine(
    session: Session, current_user: User, batch: Batch, reason: Optional[str], product: Optional[Product]
) -> Batch:
    """Phase D2b: takes a batch back out of quarantine.

    The written reason is the whole point of the feature, so it is enforced
    here rather than in the router: releasing held stock back into
    circulation is exactly the decision that must never happen anonymously
    or without a justification someone put their name to. A blank or
    whitespace-only reason is refused.

    Idempotent by design - releasing a batch that was not quarantined is a
    clean no-op rather than an error, since a supervisor acting on a stale
    screen shouldn't get a failure for asking for a state that already
    holds. The AuditEvent is written either way (same discipline as
    quarantine_batch_for_complaint: the flag is state, the event is the
    record that a person made this call), with previous_quarantined
    distinguishing a real release from a no-op.
    """
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise HTTPException(
            status_code=400,
            detail="a written reason is required to release a batch from quarantine",
        )

    previous_quarantined = batch.quarantined

    batch.quarantined = False
    session.add(batch)
    session.flush()

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="BATCH_UNQUARANTINED",
        entity_type=AuditEntityType.BATCH,
        entity_id=batch.id,
        rationale=cleaned_reason,
        evidence={
            "reason": cleaned_reason,
            "previous_quarantined": previous_quarantined,
            "batch_code": batch.batch_code,
            "product_sku": product.sku_code if product else None,
            "product_name": product.name if product else None,
            "printed_expiry": batch.printed_expiry.isoformat(),
        },
    )

    session.commit()
    session.refresh(batch)
    return batch


def record_dispatch_decision(
    session: Session, current_user: User, batch: Batch, evaluation: DispatchEvaluation, product: Optional[Product]
) -> Optional[AuditEvent]:
    """Phase D1: logs a dispatch-gate decision, but only when it is BLOCKED or
    REVIEW. ELIGIBLE is deliberately not logged - the gate is checked on every
    pick, so auditing the ordinary pass case would bury the exceptions that
    actually matter in a flood of noise.

    HUMAN-attributed with emitted_by naming the engine, same pattern as
    record_compliance_query: the rule is deterministic, but a person ran the
    check right now and that is who the trail should name. entity_type=BATCH -
    this is the first writer of that entity type (see dashboard.py's note that
    BATCH events didn't exist yet).

    Returns None for ELIGIBLE so callers can tell nothing was written.
    """
    if evaluation.decision == DispatchDecision.ELIGIBLE:
        return None

    return record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action=f"DISPATCH_{evaluation.decision.value}",
        entity_type=AuditEntityType.BATCH,
        entity_id=batch.id,
        rationale=evaluation.reason,
        evidence={
            "batch_code": batch.batch_code,
            "product_sku": product.sku_code if product else None,
            "product_name": product.name if product else None,
            "printed_expiry": batch.printed_expiry.isoformat(),
            "remaining_days": evaluation.remaining_days,
            "remaining_pct": evaluation.remaining_pct,
            "total_shelf_life_days": evaluation.total_shelf_life_days,
            "quarantined": batch.quarantined,
            "rule_version": evaluation.rule_version,
        },
        emitted_by="dispatch_gate",
    )


def _batch_unit_cost(session: Session, batch: Batch) -> Optional[float]:
    """Same chain memos.py already walks for a scan's PO context: Batch ->
    source_scan_id -> ScanEvent.po_id/matched_product_id -> the POLine for
    that (po, product) pair. Batch itself doesn't store a PO/line reference.
    """
    scan = session.get(ScanEvent, batch.source_scan_id)
    if scan is None or scan.po_id is None or scan.matched_product_id is None:
        return None
    po_line = session.exec(
        select(POLine).where(POLine.po_id == scan.po_id, POLine.product_id == scan.matched_product_id)
    ).first()
    return po_line.unit_cost if po_line else None


def get_or_create_disposition(session: Session, batch: Batch, store_id: int) -> Optional[Disposition]:
    """Computes the current recommendation for an active batch and returns
    the matching Disposition row:
    - an already-decided (ACCEPTED/REJECTED) disposition is returned as-is,
      never recomputed - the human decision stands.
    - an existing RECOMMENDED disposition whose computed values still match
      is returned unchanged (idempotent - a GET must not spam a new
      DISPOSITION_RECOMMENDED AuditEvent on every page load).
    - if the computed recommendation has drifted, the old RECOMMENDED row is
      marked SUPERSEDED and a new one is created (and audited).
    - returns None for a batch that currently recommends NO_ACTION - it
      isn't "at risk" and isn't surfaced.
    """
    product = session.get(Product, batch.product_id)
    total_shelf_life = product.default_shelf_life_days if product else None
    unit_cost = _batch_unit_cost(session, batch)

    recommendation = recommend_disposition(
        remaining_life_days=batch.remaining_life_days,
        total_shelf_life_days=total_shelf_life,
        unit_count=batch.unit_count,
        unit_cost=unit_cost,
    )

    existing = session.exec(
        select(Disposition)
        .where(Disposition.batch_id == batch.id)
        .order_by(Disposition.created_at.desc(), Disposition.id.desc())
    ).first()

    if existing is not None and existing.status != DispositionStatus.SUPERSEDED:
        if existing.status != DispositionStatus.RECOMMENDED:
            return existing
        if (
            existing.recommended_action == recommendation.action
            and existing.rationale == recommendation.rationale
            and existing.markdown_floor == recommendation.markdown_floor
        ):
            return existing
        existing.status = DispositionStatus.SUPERSEDED
        session.add(existing)

    if recommendation.action == DispositionAction.NO_ACTION:
        session.commit()
        return None

    disposition = Disposition(
        store_id=store_id,
        batch_id=batch.id,
        recommended_action=recommendation.action,
        rationale=recommendation.rationale,
        markdown_floor=recommendation.markdown_floor,
        status=DispositionStatus.RECOMMENDED,
    )
    session.add(disposition)
    session.flush()

    record_audit_event(
        session,
        store_id=store_id,
        actor_type=ActorType.SYSTEM,
        actor_name="System",
        action="DISPOSITION_RECOMMENDED",
        entity_type=AuditEntityType.DISPOSITION,
        entity_id=disposition.id,
        evidence={
            "batch_id": batch.id,
            "recommended_action": recommendation.action.value,
            "markdown_floor": recommendation.markdown_floor,
        },
        emitted_by="disposition_engine",
    )

    session.commit()
    session.refresh(disposition)
    return disposition


def decide_disposition(
    session: Session, disposition: Disposition, current_user: User, decision: DispositionDecision, notes: Optional[str]
) -> Disposition:
    """Recommendation only - this never executes a transfer, markdown, or
    write-off anywhere, and never reprices. It only records a human's
    accept/reject of the recommendation.
    """
    if disposition.status != DispositionStatus.RECOMMENDED:
        raise HTTPException(status_code=400, detail="disposition already decided")

    disposition.status = DispositionStatus.ACCEPTED if decision == DispositionDecision.ACCEPT else DispositionStatus.REJECTED
    disposition.decided_by = current_user.username
    disposition.decided_at = datetime.utcnow()
    session.add(disposition)
    session.flush()

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="DISPOSITION_ACCEPTED" if decision == DispositionDecision.ACCEPT else "DISPOSITION_REJECTED",
        entity_type=AuditEntityType.DISPOSITION,
        entity_id=disposition.id,
        rationale=notes,
        evidence={
            "batch_id": disposition.batch_id,
            "recommended_action": disposition.recommended_action.value,
            "markdown_floor": disposition.markdown_floor,
        },
    )

    session.commit()
    session.refresh(disposition)
    return disposition


def _log_root_cause(session: Session, store_id: int, record: RootCauseRecord) -> AuditEvent:
    """Shared by both trigger paths below - one AuditEvent per computed
    root-cause analysis, entity_type=SUPPLIER (this is fundamentally a
    supplier-attribution artifact per SPEC.md, and AuditEntityType.SUPPLIER
    already anticipates it). Narration fills in record.narrative before this
    is called, so the evidence snapshot captures whatever was actually shown.
    """
    return record_audit_event(
        session,
        store_id=store_id,
        actor_type=ActorType.SYSTEM,
        actor_name="System",
        action="SUPPLIER_ROOT_CAUSE_COMPUTED",
        entity_type=AuditEntityType.SUPPLIER,
        entity_id=record.supplier_id,
        rationale=record.summary,
        evidence={**record.evidence, "narrative": record.narrative, "narrative_is_llm_generated": record.narrative_is_llm_generated},
        emitted_by="root_cause_agent",
    )


def record_complaint(
    session: Session, current_user: User, batch: Batch, complaint_type: ComplaintType, notes: Optional[str]
) -> tuple[Complaint, RootCauseRecord]:
    """Trigger #1 (SPEC.md): a new Complaint. Always logs exactly one
    root-cause analysis - a complaint is a genuinely new occurrence each
    time, unlike the cluster check below, which is re-evaluated repeatedly
    as a supplier's stats change and must not spam the feed on every view.
    """
    complaint = Complaint(
        store_id=current_user.store_id,
        batch_id=batch.id,
        complaint_type=complaint_type,
        notes=notes,
    )
    session.add(complaint)
    session.flush()

    root_cause = build_root_cause_for_complaint(session, complaint)
    root_cause.narrative, root_cause.narrative_is_llm_generated = narrate_root_cause(root_cause)

    _log_root_cause(session, current_user.store_id, root_cause)

    session.commit()
    session.refresh(complaint)
    return complaint, root_cause


def get_or_compute_supplier_root_cause(session: Session, store_id: int, supplier_id: int) -> Optional[RootCauseRecord]:
    """Trigger #2 (SPEC.md): a per-supplier rejection-cluster threshold,
    checked on demand (e.g. whenever the Supplier detail page loads) rather
    than on a schedule - this app has no background job runner, and SPEC
    doesn't ask for one. Returns None when no cluster currently exists (not
    every supplier has a story to tell).

    Idempotent like get_or_create_disposition: reuses the latest logged
    analysis if nothing has changed since, instead of writing a new
    AuditEvent on every page view - this is a read path, potentially called
    far more often than a genuinely new complaint.
    """
    root_cause = build_root_cause_for_supplier_cluster(session, store_id, supplier_id)
    if root_cause is None:
        return None

    latest = session.exec(
        select(AuditEvent)
        .where(
            AuditEvent.entity_type == AuditEntityType.SUPPLIER,
            AuditEvent.entity_id == supplier_id,
            AuditEvent.action == "SUPPLIER_ROOT_CAUSE_COMPUTED",
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
    ).first()

    unchanged = (
        latest is not None
        and latest.evidence.get("trigger") == "REJECTION_CLUSTER"
        and latest.evidence.get("category") == root_cause.category.value
        and latest.evidence.get("supplier_rejection_rate") == root_cause.supplier_rejection_rate
        and latest.evidence.get("rejected_count") == root_cause.evidence.get("rejected_count")
    )
    if unchanged:
        # Reuse the previously-narrated text rather than re-narrating
        # (and re-billing the model) for an unchanged conclusion.
        root_cause.narrative = latest.evidence.get("narrative") or root_cause.summary
        root_cause.narrative_is_llm_generated = bool(latest.evidence.get("narrative_is_llm_generated"))
        return root_cause

    root_cause.narrative, root_cause.narrative_is_llm_generated = narrate_root_cause(root_cause)
    _log_root_cause(session, store_id, root_cause)
    session.commit()
    return root_cause


def record_compliance_query(session: Session, current_user: User, question: str) -> ComplianceAnswer:
    """Phase 25: advisory only - never auto-enforces or auto-rejects
    anything. Only ever called from an explicit supervisor action (POST
    /api/compliance/ask), never automatically - so unlike the SYSTEM-
    attributed root-cause/disposition writes above, this is HUMAN-attributed:
    a person asked this question right now.
    """
    answer = ask_compliance_question(session, question)

    query = ComplianceQuery(
        store_id=current_user.store_id,
        question=question,
        answer=answer.answer,
        cited_chunk_ids=[c.chunk_id for c in answer.cited_chunks],
        was_refused=answer.was_refused,
        asked_by=current_user.username,
    )
    session.add(query)
    session.flush()

    record_audit_event(
        session,
        store_id=current_user.store_id,
        actor_type=ActorType.HUMAN,
        actor_name=current_user.username,
        action="COMPLIANCE_QUERY_ASKED",
        entity_type=AuditEntityType.COMPLIANCE_QUERY,
        entity_id=query.id,
        rationale=question,
        evidence={
            "question": question,
            "answer": answer.answer,
            "was_refused": answer.was_refused,
            "is_llm_generated": answer.is_llm_generated,
            "cited_chunk_ids": [c.chunk_id for c in answer.cited_chunks],
        },
    )

    session.commit()
    session.refresh(query)
    return answer
