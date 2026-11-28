"""Supplier Scorecard aggregation (Phase 21).

Builds on the same local-mean philosophy already documented for
SUPPLIER_ANOMALY in reconciliation.py (a store's own history, no
cross-operator benchmarking) - this phase is that computation made real and
exposed, not a new approach. Pure aggregation over ScanEvent + Batch +
Supplier (+ PurchaseOrder to attribute a scan to a supplier); no new tables,
no writes. None (not 0) is returned for any rate with no data to compute it
from, same discipline as Phases 18/20.
"""

from typing import Optional

from sqlmodel import Session, select

from app.models import Batch, Product, PurchaseOrder, ScanEvent, ScanStatus, Supplier
from app.prediction import remaining_pct_for_batch


def _rejection_reason_counts(scans: list[ScanEvent]) -> list[dict]:
    counts: dict[str, int] = {}
    for scan in scans:
        for flag in scan.flags:
            counts[flag["code"]] = counts.get(flag["code"], 0) + 1
    return [
        {"code": code, "count": count}
        for code, count in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    ]


def _supplier_stats(session: Session, scans: list[ScanEvent], batches: list[Batch]) -> dict:
    scan_volume = len(scans)
    approved_count = sum(1 for s in scans if s.status == ScanStatus.APPROVED)
    rejected_count = sum(1 for s in scans if s.status == ScanStatus.REJECTED)
    decided = approved_count + rejected_count
    rejection_rate = (rejected_count / decided) if decided else None

    remaining_days = [b.remaining_life_days for b in batches]
    avg_remaining_life_days_at_receipt = sum(remaining_days) / len(remaining_days) if remaining_days else None

    remaining_pcts = []
    for batch in batches:
        product = session.get(Product, batch.product_id)
        total_shelf_life = product.default_shelf_life_days if product else None
        pct = remaining_pct_for_batch(batch.remaining_life_days, total_shelf_life)
        if pct is not None:
            remaining_pcts.append(pct)
    avg_remaining_pct_at_receipt = sum(remaining_pcts) / len(remaining_pcts) if remaining_pcts else None

    rejected_scans = [s for s in scans if s.status == ScanStatus.REJECTED]

    return {
        "scan_volume": scan_volume,
        "approved_count": approved_count,
        "rejected_count": rejected_count,
        "rejection_rate": rejection_rate,
        "avg_remaining_life_days_at_receipt": avg_remaining_life_days_at_receipt,
        "avg_remaining_pct_at_receipt": avg_remaining_pct_at_receipt,
        "top_rejection_reasons": _rejection_reason_counts(rejected_scans),
    }


def build_supplier_scorecard(session: Session, store_id: int) -> list[dict]:
    """One row per supplier this store has actually dealt with (has at least
    one PO-attributed scan or batch here) - worst rejection rate first, then
    highest volume. Suppliers this store has never dealt with don't appear.
    """
    pos = session.exec(select(PurchaseOrder).where(PurchaseOrder.store_id == store_id)).all()
    po_to_supplier = {po.id: po.supplier_id for po in pos}

    scans = session.exec(
        select(ScanEvent).where(ScanEvent.store_id == store_id, ScanEvent.po_id.is_not(None))
    ).all()
    batches = session.exec(select(Batch).where(Batch.store_id == store_id)).all()

    scans_by_supplier: dict[int, list[ScanEvent]] = {}
    for scan in scans:
        supplier_id = po_to_supplier.get(scan.po_id)
        if supplier_id is None:
            continue
        scans_by_supplier.setdefault(supplier_id, []).append(scan)

    batches_by_supplier: dict[int, list[Batch]] = {}
    for batch in batches:
        batches_by_supplier.setdefault(batch.supplier_id, []).append(batch)

    rows = []
    for supplier_id in set(scans_by_supplier) | set(batches_by_supplier):
        supplier = session.get(Supplier, supplier_id)
        if supplier is None:
            continue
        stats = _supplier_stats(session, scans_by_supplier.get(supplier_id, []), batches_by_supplier.get(supplier_id, []))
        rows.append(
            {"supplier_id": supplier_id, "supplier_name": supplier.name, "supplier_code": supplier.code, **stats}
        )

    rows.sort(key=lambda r: (r["rejection_rate"] is None, -(r["rejection_rate"] or 0.0), -r["scan_volume"]))
    return rows


def build_supplier_detail(session: Session, store_id: int, supplier_id: int) -> Optional[dict]:
    supplier = session.get(Supplier, supplier_id)
    if supplier is None:
        return None

    po_ids = {
        po.id
        for po in session.exec(
            select(PurchaseOrder).where(PurchaseOrder.store_id == store_id, PurchaseOrder.supplier_id == supplier_id)
        ).all()
    }
    scans = (
        session.exec(
            select(ScanEvent).where(ScanEvent.store_id == store_id, ScanEvent.po_id.in_(po_ids))
        ).all()
        if po_ids
        else []
    )
    batches = session.exec(
        select(Batch).where(Batch.store_id == store_id, Batch.supplier_id == supplier_id)
    ).all()

    if not scans and not batches:
        # This store has never dealt with this (otherwise real, possibly
        # other-store) supplier - treat like any other store-scoped 404.
        return None

    stats = _supplier_stats(session, scans, batches)

    flagged_scans = sorted(
        (s for s in scans if s.status != ScanStatus.AUTO_APPROVED and s.flags),
        key=lambda s: s.created_at,
        reverse=True,
    )
    flagged_receipts = []
    for scan in flagged_scans:
        product = session.get(Product, scan.matched_product_id) if scan.matched_product_id else None
        flagged_receipts.append(
            {
                "scan_id": scan.id,
                "status": scan.status.value,
                "product": product.name if product else None,
                "flags": scan.flags,
                "created_at": scan.created_at,
            }
        )

    return {
        "supplier_id": supplier_id,
        "supplier_name": supplier.name,
        "supplier_code": supplier.code,
        **stats,
        "flagged_receipts": flagged_receipts,
    }
