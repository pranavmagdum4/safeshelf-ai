"""Complaint provenance timeline (Phase D2a).

FSSAI's notices to a competitor cited closing customer complaints with an
automated refund instead of investigating root cause. This module is the
structural answer: opening a complaint assembles the entire history of the
implicated batch - supplier, purchase order, how the document arrived, what
the receipt check found, who reviewed it and what they decided, what the
disposition engine recommended and what a human did about it, every audit
event, and the batch's dispatch eligibility right now - into one ordered
timeline. There is no way to look at a complaint without seeing the chain.

Read-only. Builds no state and writes nothing; the caller decides what to do
with what it shows.

Reuses app.root_cause._chain_walk for the Batch -> ScanEvent ->
PurchaseOrder traversal rather than writing a second one, so provenance and
the Phase 24 root-cause agent can never disagree about what chain a batch
sits on. Everything beyond that hop (dispositions, audit events, email
ingest, dispatch) is fetched here, since root_cause.py has no need of it.

Missing links are surfaced, never hidden: a batch with no scan or no PO
produces an explicit NOT_RECORDED entry at the point in the timeline where
the evidence should have been. A gap in the chain is itself a finding - the
one thing this must never do is quietly omit a step and look complete.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from app.dispatch import evaluate_dispatch
from app.models import (
    AuditEntityType,
    AuditEvent,
    Batch,
    Complaint,
    Disposition,
    EmailIngest,
    POSource,
    Product,
    ScanEvent,
    ScanStatus,
    Supplier,
)
from app.root_cause import _chain_walk

# Tiebreak for entries sharing a timestamp (a seeded batch can have its PO,
# scan and batch rows written in the same transaction). Without this the
# order of same-instant rows would be arbitrary between runs.
_TYPE_RANK = {
    "SUPPLIER_PO": 0,
    "DOCUMENT_SOURCE": 1,
    "SCAN_RECEIVED": 2,
    "RECEIPT_VALIDATION": 3,
    "RECONCILIATION_FLAG": 4,
    "SCAN_REVIEWED": 5,
    "BATCH_CREATED": 6,
    "DISPOSITION_RECOMMENDED": 7,
    "DISPOSITION_DECIDED": 8,
    "COMPLAINT_LOGGED": 9,
    "AUDIT_EVENT": 10,
    "DISPATCH_ELIGIBILITY": 11,
    "NOT_RECORDED": 12,
}


@dataclass
class ProvenanceEntry:
    at: datetime
    event_type: str
    description: str
    actor: Optional[str] = None


def _not_recorded(at: datetime, description: str) -> ProvenanceEntry:
    return ProvenanceEntry(at=at, event_type="NOT_RECORDED", description=description)


def _supplier_and_po_entries(
    session: Session, batch: Batch, po, supplier: Optional[Supplier], anchor: datetime
) -> list[ProvenanceEntry]:
    supplier_name = supplier.name if supplier else "an unrecorded supplier"

    if po is None:
        return [
            _not_recorded(
                anchor,
                f"No purchase order is linked to this batch. Supplier attribution rests only on the "
                f"batch's own supplier reference ({supplier_name}), with no ordering document behind it.",
            ),
            _not_recorded(
                anchor,
                "No inbound document source recorded - without a PO there is no email, upload or "
                "manual entry to trace this receipt back to.",
            ),
        ]

    entries = [
        ProvenanceEntry(
            at=po.created_at,
            event_type="SUPPLIER_PO",
            description=(
                f"Purchase order {po.po_number or '(no PO number)'} raised against {supplier_name}"
                + (
                    f", expected delivery {po.expected_delivery_date.isoformat()}"
                    if po.expected_delivery_date
                    else ", no expected delivery date stated"
                )
                + f". Document type {po.document_type.value}, status {po.status.value}."
            ),
        )
    ]

    # How the document physically reached the system - the audit question
    # "where did this order come from" needs the channel, not just the row.
    if po.source == POSource.EMAIL:
        ingest = session.exec(select(EmailIngest).where(EmailIngest.po_id == po.id)).first()
        if ingest is not None:
            entries.append(
                ProvenanceEntry(
                    at=ingest.received_at,
                    event_type="DOCUMENT_SOURCE",
                    description=(
                        f"Arrived by email from {ingest.from_addr} (subject: {ingest.subject!r}), "
                        f"attachment {ingest.attachment_filename or 'none'}, ingest status "
                        f"{ingest.status.value}."
                    ),
                )
            )
        else:
            entries.append(
                _not_recorded(
                    po.created_at,
                    "PO is marked as email-sourced but no matching email ingest record was found.",
                )
            )
    elif po.source == POSource.UPLOAD:
        entries.append(
            ProvenanceEntry(
                at=po.created_at,
                event_type="DOCUMENT_SOURCE",
                description=(
                    f"Uploaded manually as a document"
                    + (f" ({po.source_file_path})" if po.source_file_path else "")
                    + (
                        f", parse confidence {po.parse_confidence:.0%}."
                        if po.parse_confidence is not None
                        else "."
                    )
                ),
            )
        )
    else:
        entries.append(
            ProvenanceEntry(
                at=po.created_at,
                event_type="DOCUMENT_SOURCE",
                description="Created directly in the system (seeded / entered by hand), not from an inbound document.",
            )
        )

    return entries


def _scan_entries(scan: Optional[ScanEvent], anchor: datetime) -> list[ProvenanceEntry]:
    if scan is None:
        return [
            _not_recorded(
                anchor,
                "No scan event is linked to this batch - there is no receipt-validation evidence, "
                "no label photograph and no reconciliation result for the goods that were accepted.",
            )
        ]

    entries = [
        ProvenanceEntry(
            at=scan.created_at,
            event_type="SCAN_RECEIVED",
            description=(
                f"Case scanned at receiving via {scan.entry_method.value}, extraction confidence "
                f"{scan.vlm_confidence:.0%}. Extracted expiry "
                f"{scan.extracted_expiry.isoformat() if scan.extracted_expiry else 'none'}, batch "
                f"{scan.extracted_batch or 'none'}."
            ),
        ),
        ProvenanceEntry(
            at=scan.created_at,
            event_type="RECEIPT_VALIDATION",
            description=(
                f"Receipt validation returned {scan.status.value} with "
                f"{len(scan.flags)} flag(s) raised."
            ),
        ),
    ]

    # Every flag individually - the aggregate count above is not enough for
    # an inspector asking which specific check failed.
    for flag in scan.flags:
        entries.append(
            ProvenanceEntry(
                at=scan.created_at,
                event_type="RECONCILIATION_FLAG",
                description=f"{flag.get('code')} ({flag.get('severity')}): {flag.get('detail')}",
            )
        )

    if scan.reviewed_at is not None:
        entries.append(
            ProvenanceEntry(
                at=scan.reviewed_at,
                event_type="SCAN_REVIEWED",
                description=(
                    f"Reviewed and marked {scan.status.value}."
                    + (f" Note: {scan.review_notes}" if scan.review_notes else " No reviewer note recorded.")
                ),
                actor=scan.reviewed_by,
            )
        )
    elif scan.status == ScanStatus.AUTO_APPROVED:
        entries.append(
            ProvenanceEntry(
                at=scan.created_at,
                event_type="SCAN_REVIEWED",
                description="Auto-approved by the reconciliation engine - no human reviewed this receipt.",
                actor="System",
            )
        )
    else:
        entries.append(
            _not_recorded(
                scan.created_at,
                f"Scan is {scan.status.value} but carries no review decision - no reviewer or "
                "decision timestamp was recorded.",
            )
        )

    return entries


def _disposition_entries(session: Session, batch: Batch) -> list[ProvenanceEntry]:
    dispositions = session.exec(select(Disposition).where(Disposition.batch_id == batch.id)).all()
    if not dispositions:
        return [
            _not_recorded(
                batch.created_at,
                "No disposition has been recommended for this batch - the recommendation engine has "
                "not run on it, or it was never at risk.",
            )
        ]

    entries: list[ProvenanceEntry] = []
    for disposition in dispositions:
        entries.append(
            ProvenanceEntry(
                at=disposition.created_at,
                event_type="DISPOSITION_RECOMMENDED",
                description=f"{disposition.recommended_action.value} recommended. {disposition.rationale}",
                actor="System",
            )
        )
        if disposition.decided_at is not None:
            entries.append(
                ProvenanceEntry(
                    at=disposition.decided_at,
                    event_type="DISPOSITION_DECIDED",
                    description=(
                        f"Recommendation {disposition.recommended_action.value} was "
                        f"{disposition.status.value.lower()} by a supervisor."
                    ),
                    actor=disposition.decided_by,
                )
            )
        else:
            entries.append(
                _not_recorded(
                    disposition.created_at,
                    f"Recommendation {disposition.recommended_action.value} is still "
                    f"{disposition.status.value} - no human has accepted or rejected it.",
                )
            )
    return entries


def _audit_entries(session: Session, batch: Batch, scan: Optional[ScanEvent]) -> list[ProvenanceEntry]:
    """Every AuditEvent attached to this batch, its originating scan, or any
    disposition raised against it. Deliberately includes events that overlap
    the domain-derived entries above: one is what the records say happened,
    the other is what the audit trail independently recorded, and a
    discrepancy between them is exactly what an investigator wants to see.
    """
    disposition_ids = [
        d.id for d in session.exec(select(Disposition).where(Disposition.batch_id == batch.id)).all()
    ]

    events: list[AuditEvent] = list(
        session.exec(
            select(AuditEvent).where(
                AuditEvent.entity_type == AuditEntityType.BATCH, AuditEvent.entity_id == batch.id
            )
        ).all()
    )
    if scan is not None:
        events += list(
            session.exec(
                select(AuditEvent).where(
                    AuditEvent.entity_type == AuditEntityType.SCAN, AuditEvent.entity_id == scan.id
                )
            ).all()
        )
    if disposition_ids:
        events += list(
            session.exec(
                select(AuditEvent).where(
                    AuditEvent.entity_type == AuditEntityType.DISPOSITION,
                    AuditEvent.entity_id.in_(disposition_ids),
                )
            ).all()
        )

    if not events:
        return [
            _not_recorded(
                batch.created_at,
                "No audit events are recorded against this batch, its originating scan, or any "
                "disposition raised on it.",
            )
        ]

    return [
        ProvenanceEntry(
            at=event.created_at,
            event_type="AUDIT_EVENT",
            description=(
                f"{event.action} on {event.entity_type.value} #{event.entity_id}"
                + (f" - {event.rationale}" if event.rationale else "")
                + (f" [emitted by {event.emitted_by}]" if event.emitted_by else "")
            ),
            actor=event.actor_name,
        )
        for event in events
    ]


def build_complaint_provenance(session: Session, complaint: Complaint, evaluated_at: datetime) -> dict:
    """Assembles the full chain for a complaint's batch as one ordered
    timeline, oldest first. Never raises on a broken link.
    """
    batch = session.get(Batch, complaint.batch_id)
    if batch is None:
        # The FK makes this practically impossible, but provenance is the one
        # place that must not assume the data is intact.
        return {
            "complaint_id": complaint.id,
            "complaint_type": complaint.complaint_type.value,
            "batch_id": complaint.batch_id,
            "batch_code": "(batch not found)",
            "product_sku": None,
            "product_name": None,
            "supplier_name": None,
            "quarantined": False,
            "dispatch_decision": "REVIEW",
            "dispatch_reason": "The batch this complaint refers to no longer exists; nothing can be evaluated.",
            "timeline": [
                ProvenanceEntry(
                    at=complaint.created_at,
                    event_type="NOT_RECORDED",
                    description=f"Batch #{complaint.batch_id} referenced by this complaint no longer exists.",
                ).__dict__
            ],
        }

    # Reused from app.root_cause - one traversal, shared with the Phase 24
    # root-cause agent.
    scan, po = _chain_walk(session, batch)
    product = session.get(Product, batch.product_id) if batch.product_id else None
    supplier = session.get(Supplier, batch.supplier_id) if batch.supplier_id else None

    # Fallback timestamp for entries describing something that was never
    # recorded and so has no timestamp of its own.
    anchor = batch.created_at

    entries: list[ProvenanceEntry] = []
    entries += _supplier_and_po_entries(session, batch, po, supplier, anchor)
    entries += _scan_entries(scan, anchor)
    entries.append(
        ProvenanceEntry(
            at=batch.created_at,
            event_type="BATCH_CREATED",
            description=(
                f"Batch {batch.batch_code} accepted into stock: {batch.unit_count} units, printed expiry "
                f"{batch.printed_expiry.isoformat()}, received {batch.received_date.isoformat()}."
            ),
        )
    )
    entries += _disposition_entries(session, batch)
    entries.append(
        ProvenanceEntry(
            at=complaint.created_at,
            event_type="COMPLAINT_LOGGED",
            description=(
                f"Customer complaint logged: {complaint.complaint_type.value}."
                + (f" Note: {complaint.notes}" if complaint.notes else "")
            ),
        )
    )
    entries += _audit_entries(session, batch, scan)

    # Current dispatch standing, from D1's rule - not history, so it carries
    # the evaluation time and always sorts last.
    dispatch = evaluate_dispatch(batch, product, evaluated_at)
    entries.append(
        ProvenanceEntry(
            at=evaluated_at,
            event_type="DISPATCH_ELIGIBILITY",
            description=f"Dispatch gate ({dispatch.rule_version}): {dispatch.decision.value}. {dispatch.reason}",
        )
    )

    entries.sort(key=lambda e: (e.at, _TYPE_RANK.get(e.event_type, 99)))

    return {
        "complaint_id": complaint.id,
        "complaint_type": complaint.complaint_type.value,
        "batch_id": batch.id,
        "batch_code": batch.batch_code,
        "product_sku": product.sku_code if product else None,
        "product_name": product.name if product else None,
        "supplier_name": supplier.name if supplier else None,
        "quarantined": batch.quarantined,
        "dispatch_decision": dispatch.decision.value,
        "dispatch_reason": dispatch.reason,
        "timeline": [entry.__dict__ for entry in entries],
    }
