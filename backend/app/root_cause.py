"""Supplier Root-Cause Agent (Phase 24) - deterministic core.

Two trigger paths, both producing the same RootCauseRecord shape:
- build_root_cause_for_complaint: a single Complaint on a specific batch.
- build_root_cause_for_supplier_cluster: a per-supplier rejection-cluster
  check (no single batch - the "batch" here is the supplier's whole recent
  rejection history).

Walks the existing chain (Complaint -> Batch -> source_scan_id -> ScanEvent
-> PurchaseOrder -> Supplier) and reuses the Phase 21 Supplier Scorecard's
own stats (build_supplier_detail) rather than recomputing rejection rate /
shelf-life-at-receipt a second way - "feeds the Phase 21 scorecard" per
SPEC.md, not a parallel computation.

This module makes NO model call and has NO knowledge that LLM narration
exists - it is complete and shippable on its own. Optional narration lives
in app/root_cause_narration.py, a separate, thin layer on top.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from sqlmodel import Session

from app.config import settings
from app.models import Batch, Complaint, Product, PurchaseOrder, ScanEvent, Supplier
from app.supplier_scorecard import build_supplier_detail


class RootCauseCategory(str, Enum):
    SUPPLIER_QUALITY = "SUPPLIER_QUALITY"
    DOCUMENTATION_MISMATCH = "DOCUMENTATION_MISMATCH"
    EXTRACTION_QUALITY = "EXTRACTION_QUALITY"
    IN_STORE_HANDLING = "IN_STORE_HANDLING"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


# Priority order when a scan carries flags spanning more than one category:
# most supplier-attributable first. A scan with both EXPIRED_ON_ARRIVAL and
# LOW_CONFIDENCE, say, is categorized SUPPLIER_QUALITY - that's the more
# actionable, more supplier-attributable read of the same evidence.
_SUPPLIER_QUALITY_FLAGS = {"EXPIRED_ON_ARRIVAL", "INSUFFICIENT_SHELF_LIFE", "SUPPLIER_ANOMALY"}
_DOCUMENTATION_MISMATCH_FLAGS = {"SKU_MISMATCH", "EXPIRY_MISMATCH", "NO_PO_MATCH", "UNMATCHED_PRODUCT"}
_EXTRACTION_QUALITY_FLAGS = {"LOW_CONFIDENCE", "UNREADABLE_EXPIRY", "MANUAL_ENTRY", "SHELF_LIFE_INCONSISTENT"}
_IN_STORE_HANDLING_COMPLAINTS = {"SPOILED", "PACKAGING"}


def categorize(flag_codes: list[str], complaint_type: Optional[str] = None) -> RootCauseCategory:
    """Pure: the "likely cause category" from contributing flag codes (from
    the batch's originating scan, or the supplier's aggregate top rejection
    reasons for a cluster) plus an optional complaint_type for the no-flags
    case - a clean receipt followed by a SPOILED/PACKAGING complaint points
    at in-store handling rather than anything caught at the gate.
    """
    codes = set(flag_codes)
    if codes & _SUPPLIER_QUALITY_FLAGS:
        return RootCauseCategory.SUPPLIER_QUALITY
    if codes & _DOCUMENTATION_MISMATCH_FLAGS:
        return RootCauseCategory.DOCUMENTATION_MISMATCH
    if codes & _EXTRACTION_QUALITY_FLAGS:
        return RootCauseCategory.EXTRACTION_QUALITY
    if complaint_type in _IN_STORE_HANDLING_COMPLAINTS:
        return RootCauseCategory.IN_STORE_HANDLING
    return RootCauseCategory.INSUFFICIENT_DATA


_CATEGORY_TEXT = {
    RootCauseCategory.SUPPLIER_QUALITY: "a supplier-side quality issue at receiving",
    RootCauseCategory.DOCUMENTATION_MISMATCH: "a documentation/PO mismatch rather than a clear physical defect",
    RootCauseCategory.EXTRACTION_QUALITY: "a scan/extraction quality issue, not clearly the supplier's fault",
    RootCauseCategory.IN_STORE_HANDLING: "a likely in-store handling issue after an apparently clean receipt",
    RootCauseCategory.INSUFFICIENT_DATA: "an unclear cause - insufficient evidence to attribute",
}


def _build_summary(
    *,
    category: RootCauseCategory,
    supplier_name: str,
    contributing_flags: list[dict],
    rejection_rate: Optional[float],
    avg_remaining_pct: Optional[float],
    trigger: str,
    product_name: Optional[str] = None,
    rejected_count: Optional[int] = None,
) -> str:
    """Code-templated, plain-English, names the numbers - same discipline
    already used for disposition.py's rationale strings. This is the
    complete, always-available summary; LLM narration (if enabled) replaces
    this string for display but the record always carries this one too.
    """
    flag_text = ", ".join(f["code"] for f in contributing_flags) if contributing_flags else "no contributing flags on record"
    rate_text = f"{rejection_rate * 100:.0f}%" if rejection_rate is not None else "unknown (no decided scans yet)"
    shelf_text = f"{avg_remaining_pct * 100:.0f}%" if avg_remaining_pct is not None else "unknown"
    category_text = _CATEGORY_TEXT[category]

    if trigger == "REJECTION_CLUSTER":
        subject = f"{supplier_name} has {rejected_count} rejected receipts at this store"
    elif product_name:
        subject = f"a complaint was logged against {supplier_name}'s {product_name}"
    else:
        subject = f"a complaint was logged against {supplier_name}"

    return (
        f"{subject}, attributed to {category_text} ({flag_text}). "
        f"This supplier's recent rejection rate at this store is {rate_text}, with an average of "
        f"{shelf_text} shelf life remaining at receipt."
    )


@dataclass
class RootCauseRecord:
    trigger: str  # "COMPLAINT" | "REJECTION_CLUSTER"
    supplier_id: int
    supplier_name: str
    complaint_id: Optional[int]
    batch_id: Optional[int]
    product_sku: Optional[str]
    product_name: Optional[str]
    contributing_flags: list[dict]
    supplier_rejection_rate: Optional[float]
    supplier_avg_remaining_pct_at_receipt: Optional[float]
    category: RootCauseCategory
    summary: str
    evidence: dict
    # Populated by app.root_cause_narration.narrate_root_cause() after
    # construction - defaults to the templated summary until then, so a
    # record is always fully valid on its own (root_cause.py never calls
    # narration itself).
    narrative: str = ""
    narrative_is_llm_generated: bool = False

    def __post_init__(self):
        if not self.narrative:
            self.narrative = self.summary


def _chain_walk(session: Session, batch: Batch) -> tuple[Optional[ScanEvent], Optional[PurchaseOrder]]:
    """Batch -> source_scan_id -> ScanEvent -> PurchaseOrder. Degrades to
    (None, None) at any broken link rather than crashing - never expected in
    practice (a Batch's source_scan_id and a ScanEvent's po_id are set at
    approval time), but this module never assumes a chain can't be broken.
    """
    scan = session.get(ScanEvent, batch.source_scan_id) if batch.source_scan_id else None
    po = session.get(PurchaseOrder, scan.po_id) if scan and scan.po_id else None
    return scan, po


def build_root_cause_for_complaint(session: Session, complaint: Complaint) -> RootCauseRecord:
    batch = session.get(Batch, complaint.batch_id)
    product = session.get(Product, batch.product_id) if batch else None
    supplier = session.get(Supplier, batch.supplier_id) if batch else None
    scan, po = _chain_walk(session, batch) if batch else (None, None)

    contributing_flags = list(scan.flags) if scan else []
    flag_codes = [f["code"] for f in contributing_flags]

    detail = build_supplier_detail(session, complaint.store_id, supplier.id) if supplier else None
    rejection_rate = detail["rejection_rate"] if detail else None
    avg_remaining_pct = detail["avg_remaining_pct_at_receipt"] if detail else None

    category = categorize(flag_codes, complaint.complaint_type.value if complaint.complaint_type else None)

    summary = _build_summary(
        category=category,
        supplier_name=supplier.name if supplier else "an unknown supplier",
        product_name=product.name if product else None,
        contributing_flags=contributing_flags,
        rejection_rate=rejection_rate,
        avg_remaining_pct=avg_remaining_pct,
        trigger="COMPLAINT",
    )

    evidence = {
        "trigger": "COMPLAINT",
        "complaint_id": complaint.id,
        "batch_id": batch.id if batch else None,
        "scan_id": scan.id if scan else None,
        "po_number": po.po_number if po else None,
        "image_path": scan.image_path if scan else None,
        "entry_method": scan.entry_method.value if scan else None,
        "flags": contributing_flags,
        "category": category.value,
        "supplier_rejection_rate": rejection_rate,
        "product_name": product.name if product else None,
    }

    return RootCauseRecord(
        trigger="COMPLAINT",
        supplier_id=supplier.id if supplier else None,
        supplier_name=supplier.name if supplier else "unknown supplier",
        complaint_id=complaint.id,
        batch_id=batch.id if batch else None,
        product_sku=product.sku_code if product else None,
        product_name=product.name if product else None,
        contributing_flags=contributing_flags,
        supplier_rejection_rate=rejection_rate,
        supplier_avg_remaining_pct_at_receipt=avg_remaining_pct,
        category=category,
        summary=summary,
        evidence=evidence,
    )


def build_root_cause_for_supplier_cluster(session: Session, store_id: int, supplier_id: int) -> Optional[RootCauseRecord]:
    """Rejection-cluster trigger: returns None when the supplier currently
    has no cluster (below the minimum rejected count, or below the minimum
    rate) - not every supplier has a story to tell, and this must not
    invent one.
    """
    detail = build_supplier_detail(session, store_id, supplier_id)
    if detail is None:
        return None
    if detail["rejected_count"] < settings.ROOT_CAUSE_MIN_REJECTIONS_FOR_CLUSTER:
        return None
    if (detail["rejection_rate"] or 0.0) < settings.ROOT_CAUSE_REJECTION_RATE_THRESHOLD:
        return None

    top_reasons = detail["top_rejection_reasons"]
    flag_codes = [r["code"] for r in top_reasons]
    contributing_flags = [dict(r) for r in top_reasons]

    category = categorize(flag_codes)

    summary = _build_summary(
        category=category,
        supplier_name=detail["supplier_name"],
        contributing_flags=contributing_flags,
        rejection_rate=detail["rejection_rate"],
        avg_remaining_pct=detail["avg_remaining_pct_at_receipt"],
        trigger="REJECTION_CLUSTER",
        rejected_count=detail["rejected_count"],
    )

    evidence = {
        "trigger": "REJECTION_CLUSTER",
        "supplier_id": supplier_id,
        "rejected_count": detail["rejected_count"],
        "scan_volume": detail["scan_volume"],
        "top_rejection_reasons": top_reasons,
        "category": category.value,
        "supplier_rejection_rate": detail["rejection_rate"],
    }

    return RootCauseRecord(
        trigger="REJECTION_CLUSTER",
        supplier_id=supplier_id,
        supplier_name=detail["supplier_name"],
        complaint_id=None,
        batch_id=None,
        product_sku=None,
        product_name=None,
        contributing_flags=contributing_flags,
        supplier_rejection_rate=detail["rejection_rate"],
        supplier_avg_remaining_pct_at_receipt=detail["avg_remaining_pct_at_receipt"],
        category=category,
        summary=summary,
        evidence=evidence,
    )
