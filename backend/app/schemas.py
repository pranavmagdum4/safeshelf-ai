from datetime import date, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel

from app.models import (
    ComplaintType,
    DispositionAction,
    DispositionStatus,
    DocumentType,
    EmailIngestStatus,
    EntryMethod,
    POStatus,
    Role,
    ScanStatus,
)
from app.root_cause import RootCauseCategory


class ExtractedFields(BaseModel):
    expiry: Optional[date] = None
    mfg: Optional[date] = None
    batch: Optional[str] = None
    sku_text: Optional[str] = None
    barcode: Optional[str] = None
    # Names of the fields above that were blanked as unverified (low
    # per-field confidence). The review screen shows them empty and asks the
    # supervisor to type them.
    unverified: list[str] = []


class ExpectedFields(BaseModel):
    batch: Optional[str] = None
    mfg: Optional[date] = None
    expiry: Optional[date] = None
    qty: Optional[int] = None


class FlagOut(BaseModel):
    code: str
    severity: str
    detail: str


class ScanResult(BaseModel):
    id: int
    extracted: ExtractedFields
    vlm_confidence: float
    matched_product: Optional[str] = None
    matched_po_number: Optional[str] = None
    flags: list[FlagOut] = []
    status: ScanStatus
    remaining_days: Optional[int] = None
    remaining_pct: Optional[float] = None
    notes: Optional[str] = None
    # Phase 12 (multi-case scanning only): always None for an ordinary
    # single-case scan.
    scan_group_id: Optional[str] = None
    case_position: Optional[str] = None
    # Phase 13: which rung of the no-label fallback ladder produced this scan.
    entry_method: EntryMethod = EntryMethod.VLM_LABEL


class ScanDetail(ScanResult):
    # Phase 22: no server-provided image URL - the frontend fetches
    # GET /api/scans/{id}/image itself (authed), same convention as the
    # existing rejection-memo download deriving its URL from the scan id.
    expected: Optional[ExpectedFields] = None
    reviewed_by: Optional[str] = None
    review_notes: Optional[str] = None
    vlm_raw: str


class ReviewDecision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    # Phase 22: not a terminal decision - the scan stays NEEDS_REVIEW, this
    # just records who deferred it and why via an AuditEvent.
    ESCALATE = "escalate"


class ReviewRequest(BaseModel):
    decision: ReviewDecision
    corrected_expiry: Optional[date] = None
    corrected_batch: Optional[str] = None
    unit_count: int
    # reviewed_by is no longer client-supplied (Phase 9) - it's derived from
    # the authenticated supervisor in routers/scans.py's review_scan.
    review_notes: Optional[str] = None
    # Lets a reviewer supply the product/PO match by hand when the scan
    # couldn't auto-match either (picking a line fixes both at once, since
    # they're never independent - a line always belongs to one PO and one product).
    po_line_id: Optional[int] = None


class ReviewResponse(BaseModel):
    scan_id: int
    status: ScanStatus
    batch_id: Optional[int] = None


class WorklistItem(BaseModel):
    batch_id: int
    product_sku: str
    product_name: str
    supplier_name: str
    batch_code: str
    printed_expiry: date
    unit_count: int
    remaining_life_days: int
    remaining_pct: Optional[float] = None
    # Phase 19: lets the frontend scope a "flagged items" PDF export to the
    # date range spanned by whatever's currently visible in the worklist,
    # reusing the Phase 14 date-ranged inspection-pack export as-is.
    received_date: date


class WorklistResponse(BaseModel):
    pull_now: list[WorklistItem]
    watch: list[WorklistItem]
    ok: list[WorklistItem]
    counts: dict[str, int]


class ComplaintRequest(BaseModel):
    batch_id: int
    complaint_type: ComplaintType
    notes: Optional[str] = None


class RootCauseOut(BaseModel):
    # Phase 24: a structured root-cause record - either COMPLAINT-triggered
    # (complaint_id/batch_id/product present) or REJECTION_CLUSTER-triggered
    # (supplier-wide, those fields None). `summary` is always the
    # code-templated fallback; `narrative` is the same text unless LLM
    # narration is enabled and succeeded, in which case narrative_is_llm_generated is True.
    trigger: str
    supplier_id: int
    supplier_name: str
    complaint_id: Optional[int] = None
    batch_id: Optional[int] = None
    product_sku: Optional[str] = None
    product_name: Optional[str] = None
    contributing_flags: list[dict]
    supplier_rejection_rate: Optional[float] = None
    supplier_avg_remaining_pct_at_receipt: Optional[float] = None
    category: RootCauseCategory
    summary: str
    narrative: str
    narrative_is_llm_generated: bool


class ComplaintResponse(BaseModel):
    id: int
    root_cause: RootCauseOut


class StoreOut(BaseModel):
    id: int
    name: str
    code: str


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    role: Role
    store: StoreOut


class MeResponse(BaseModel):
    id: int
    username: str
    role: Role
    store: StoreOut


class POLineOut(BaseModel):
    id: int
    raw_product_text: Optional[str] = None
    matched_product: Optional[str] = None
    expected_qty: int
    expected_batch: Optional[str] = None
    expected_mfg_date: Optional[date] = None
    expected_expiry_date: Optional[date] = None
    match_confidence: Optional[float] = None
    flags: list[FlagOut] = []
    # Phase 23: per-unit buying price, present only when the source document
    # literally stated one. Used solely to compute a disposition markdown floor.
    unit_cost: Optional[float] = None


class POUploadResponse(BaseModel):
    po_id: int
    po_number: Optional[str] = None
    status: POStatus
    document_type: DocumentType
    overall_confidence: float
    lines: list[POLineOut] = []
    lines_skipped: int = 0
    notes: Optional[str] = None


class POActionResponse(BaseModel):
    id: int
    status: POStatus


class EmailIngestOut(BaseModel):
    id: int
    received_at: datetime
    from_addr: str
    subject: str
    attachment_filename: Optional[str] = None
    status: EmailIngestStatus
    po_id: Optional[int] = None
    po_number: Optional[str] = None
    error: Optional[str] = None


class EmailPollResponse(BaseModel):
    # Manual "Check inbox" result. `ingests` is store-scoped like every other
    # list in this API, so a message that routed to a different store is
    # counted in routed_elsewhere rather than leaked into this store's rows -
    # messages_found stays the honest total actually processed.
    messages_found: int
    ingests: list[EmailIngestOut]
    pos_created: int
    routed_elsewhere: int = 0
    # Set instead of raising when the mailbox can't be reached at all, so the
    # UI can report the reason rather than throwing.
    error: Optional[str] = None


class ScanMode(str, Enum):
    SINGLE = "single"
    MULTI = "multi"


class ScanGroupSummary(BaseModel):
    total: int
    auto_approved: int
    needs_review: int


class MultiScanResponse(BaseModel):
    scan_group_id: str
    results: list[ScanResult]
    summary: ScanGroupSummary


class MemoOut(BaseModel):
    id: int
    date: date
    supplier: Optional[str] = None
    product: Optional[str] = None
    link: str


class ReportsRangeSummary(BaseModel):
    total_scans: int
    auto_approved: int
    reviewed: int
    rejected: int
    expired_on_arrival: int
    insufficient_shelf_life: int
    flag_counts: dict[str, int]


class ConfidenceBucket(BaseModel):
    range_label: str
    count: int


class FailureReason(BaseModel):
    kind: str
    code: str
    label: str
    count: int


class ScanQualitySummary(BaseModel):
    total_scans: int
    confidence_distribution: list[ConfidenceBucket]
    auto_approved_pct: Optional[float] = None
    human_reviewed_pct: Optional[float] = None
    pending_pct: Optional[float] = None
    top_failure_reasons: list[FailureReason]


class RejectionReasonCount(BaseModel):
    code: str
    count: int


class SupplierScorecardRow(BaseModel):
    supplier_id: int
    supplier_name: str
    supplier_code: str
    scan_volume: int
    approved_count: int
    rejected_count: int
    rejection_rate: Optional[float] = None
    avg_remaining_life_days_at_receipt: Optional[float] = None
    avg_remaining_pct_at_receipt: Optional[float] = None
    top_rejection_reasons: list[RejectionReasonCount]


class FlaggedReceipt(BaseModel):
    scan_id: int
    status: str
    product: Optional[str] = None
    flags: list[FlagOut]
    created_at: datetime
    # Phase 22: no server-provided image URL - the frontend fetches
    # GET /api/scans/{scan_id}/image itself (authed).


class SupplierDetail(SupplierScorecardRow):
    flagged_receipts: list[FlaggedReceipt]
    # Phase 24: only present when this supplier currently has a rejection
    # cluster (see app.root_cause) - not every supplier has a story to tell.
    root_cause: Optional[RootCauseOut] = None


class DashboardSummary(BaseModel):
    cases_scanned_today: int
    compliance_flags_today: int
    compliance_flags_delta: int
    pending_human_review: int
    near_expiry_batches: int
    avg_vlm_confidence: Optional[float] = None
    auto_approved_pct: Optional[float] = None


class DispositionOut(BaseModel):
    id: int
    batch_id: int
    product_sku: str
    product_name: str
    supplier_name: str
    batch_code: str
    printed_expiry: date
    unit_count: int
    remaining_life_days: int
    remaining_pct: Optional[float] = None
    recommended_action: DispositionAction
    rationale: str
    # Never below unit_cost when known; null (not a guessed number) when
    # unit_cost is unknown - see app/disposition.py.
    markdown_floor: Optional[float] = None
    status: DispositionStatus
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None


class DispositionDecision(str, Enum):
    ACCEPT = "accept"
    REJECT = "reject"


class DispositionDecideRequest(BaseModel):
    decision: DispositionDecision
    notes: Optional[str] = None


class DispositionDecideResponse(BaseModel):
    id: int
    status: DispositionStatus


class RecentActionItem(BaseModel):
    # Phase 22: reads from AuditEvent, so it's entity-agnostic - a SCAN
    # event has product/key_flag (from its evidence snapshot); a PO event
    # doesn't and leaves them None. The frontend derives an evidence-image
    # URL itself from entity_id when entity_type == "SCAN" (same convention
    # as the existing rejection-memo download, not a server-provided link).
    entity_type: str
    entity_id: int
    action: str
    actor_type: str
    actor_name: str
    when: datetime
    rationale: Optional[str] = None
    product: Optional[str] = None
    key_flag: Optional[str] = None


class ComplianceAskRequest(BaseModel):
    question: str


class ComplianceCitationOut(BaseModel):
    chunk_id: int
    title: str
    source_ref: str
    similarity: float


class ComplianceAskResponse(BaseModel):
    # Phase 25: advisory only. was_refused=True means the corpus didn't
    # support an answer (no citations, nothing fabricated) - the frontend
    # should render that distinctly from a normal grounded answer.
    question: str
    answer: str
    was_refused: bool
    is_llm_generated: bool
    citations: list[ComplianceCitationOut]


class ComplaintListItem(BaseModel):
    # Phase D2a: the Root Cause screen's complaint selector.
    id: int
    created_at: datetime
    complaint_type: ComplaintType
    notes: Optional[str] = None
    batch_id: int
    batch_code: str
    product_name: Optional[str] = None
    quarantined: bool


class ProvenanceEntryOut(BaseModel):
    at: datetime
    event_type: str
    description: str
    # None for machine-derived events that no person performed.
    actor: Optional[str] = None


class ComplaintProvenanceResponse(BaseModel):
    # Phase D2a: the full chain behind a complaint, oldest first. A missing
    # link appears as a NOT_RECORDED entry rather than being omitted.
    complaint_id: int
    complaint_type: str
    batch_id: int
    batch_code: str
    product_sku: Optional[str] = None
    product_name: Optional[str] = None
    supplier_name: Optional[str] = None
    quarantined: bool
    dispatch_decision: str
    dispatch_reason: str
    timeline: list[ProvenanceEntryOut]


class UnquarantineRequest(BaseModel):
    # Optional at the schema level purely so that a missing reason and a
    # blank one both come back as the same clear 400 from the action layer,
    # rather than a missing field producing FastAPI's 422 instead.
    reason: Optional[str] = None


class UnquarantineResponse(BaseModel):
    batch_id: int
    batch_code: str
    quarantined: bool
    reason: str
    # False when the batch was not quarantined to begin with - the call still
    # succeeds, it just changed nothing.
    was_quarantined: bool


class QuarantineResponse(BaseModel):
    batch_id: int
    batch_code: str
    quarantined: bool
    complaint_id: int


class DispatchCheckRequest(BaseModel):
    batch_ids: list[int]


class DispatchResultOut(BaseModel):
    # Phase D1. `reason` always names the actual numbers, so the UI never has
    # to re-derive why a batch was blocked, and rule_version records which
    # version of the rule produced this answer.
    batch_id: int
    batch_code: str
    product_sku: Optional[str] = None
    product_name: Optional[str] = None
    printed_expiry: date
    quarantined: bool
    decision: str
    reason: str
    rule_version: str
    remaining_days: int
    remaining_pct: Optional[float] = None
    total_shelf_life_days: Optional[int] = None


class DispatchCheckResponse(BaseModel):
    results: list[DispatchResultOut]
    # Ids that aren't a batch in the caller's own store. Reported rather than
    # 404-ing the whole request, so one bad id can't sink a whole pick list -
    # and without revealing whether the id exists in some other store.
    not_found: list[int] = []


class AuditLogItem(BaseModel):
    # The full audit trail (ad-hoc follow-up after Phase 25) - unlike
    # RecentActionItem's curated dashboard-feed subset, this covers every
    # AuditEntityType, including COMPLIANCE_QUERY.
    id: int
    entity_type: str
    entity_id: int
    action: str
    actor_type: str
    actor_name: str
    when: datetime
    rationale: Optional[str] = None
    product: Optional[str] = None
    key_flag: Optional[str] = None
    emitted_by: Optional[str] = None


class AuditLogResponse(BaseModel):
    items: list[AuditLogItem]
    total: int
