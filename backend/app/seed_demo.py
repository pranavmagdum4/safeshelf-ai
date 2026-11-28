"""Demo-video seed script (Zepto Nova recording prep).

Run from backend/:  python -m app.seed_demo

Re-runnable: every row it creates is tagged (scans: vlm_raw == "demo_seed";
batches: batch_code LIKE 'DMO-%'; audit events: emitted_by == "demo_seed"),
and each run deletes its own previous rows first, then reseeds with dates
relative to date.today() — so re-run it on the morning of the recording and
the Dashboard "today" KPIs, Analytics ranges, and Worklist buckets all line up.

What it sets up:
1. The Amulya carton product (barcode 8901262090315) + PO-1004 whose expected
   expiry is 34 days AFTER the carton's printed 17-MAR-27 -> a live scan of
   the carton fires EXPIRY_MISMATCH. (LOW_CONFIDENCE may also fire; the VLM
   read this photo at 0.75 in testing.)
2. Background scan history (~35 scans over 14 days) so Dashboard, Analytics,
   and the Supplier Scorecard have real-looking aggregates. Britannia is
   seeded as the "bad supplier" (5 rejections, ~38% rate) so its detail page
   shows the root-cause card.
3. Active batches across all three FEFO buckets so the Worklist shows
   PULL_NOW/WATCH/OK and the disposition engine recommends WRITE_OFF (already
   present), TRANSFER, MARKDOWN (with a cost floor), and PRIORITIZE_PICKING.
4. Audit events for every seeded action, so Dashboard's Recent Staff Actions
   and the Audit Log screen look alive.
5. Cleanup: deletes stale NEEDS_REVIEW test scans of the Amulya carton
   (practice runs), renames the old "pranav-test1" PO to PO-1005.

It never touches: existing complaints, batches 1/2 (the expired write-off
pair), the FSSAI corpus, or any real reviewed scan.
"""

import os
from datetime import date, datetime, time, timedelta

from sqlmodel import Session, select

from app.db import engine, init_db
from app.memos import allocate_memo_number, build_rejection_memo_data, render_rejection_memo
from app.models import (
    ActorType,
    AuditEntityType,
    AuditEvent,
    Batch,
    BatchStatus,
    Category,
    Disposition,
    EntryMethod,
    POLine,
    POStatus,
    Product,
    PurchaseOrder,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
)

DEMO_TAG = "demo_seed"

AMULYA_SKU = "AMULYA-DW-1KG"
AMULYA_BARCODE = "8901262090315"
# Carton says EXP 17-MAR-27; PO expects 20-APR-27 -> 34 days short. Both
# dates are fixed (they're printed on the physical carton), so the "34 days"
# line in the video stays true no matter when it's recorded.
AMULYA_PO_NUMBER = "PO-1004"
AMULYA_EXPECTED_MFG = date(2026, 4, 20)
AMULYA_EXPECTED_EXPIRY = date(2027, 4, 20)
AMULYA_UNIT_COST = 420.0

MEMO_DIR = os.path.join("uploads", "memos")

# Real image files already in uploads/ (from earlier live scans) so the
# Review Queue / Recent Actions / Supplier detail thumbnails render.
IMG = {
    "milk": os.path.join("uploads", "2cb65bccd1b447a7aa74ee16e46fcefb_milk_clean_label.png"),
    "milk2": os.path.join("uploads", "161c800800b04e33a1eb5cb6867d09c8_milk_label.png"),
    "dahi": os.path.join("uploads", "a3bdc841a7f543a7a325b9d74fbf43bc_dahi_label.png"),
    "bread": os.path.join("uploads", "552a8be2f63542cb8b08e63860688fd7_bread_label.png"),
    "bread2": os.path.join("uploads", "7728620e601d49a4932f897f1a0acc8a_bread_label.png"),
    "juice": os.path.join("uploads", "17d7185ec9ab47e6ba0aa357736a677d_real_juice_label.png"),
    "barcode": os.path.join("uploads", "e696bc6cf81949909da6e00d0cbd1096_gs1_barcode_photo.jpg"),
}

# Existing Phase-1 seed PO lines that should carry a unit cost so the
# disposition markdown floor has something to compute from. (po_id,
# product_sku) -> cost. Only set when currently None.
LINE_COSTS = {
    ("PO-1001", "AMUL-MILK-500"): 24.5,
    ("PO-1001", "AMUL-DAHI-400"): 18.0,
    ("PO-1002", "BRIT-BREAD-400"): 32.0,
    ("PO-1003", "LAYS-CLASSIC-52"): 14.0,
    ("PO-1003", "REAL-JUICE-1L"): 82.0,
}


def _flag(code: str, severity: str, detail: str) -> dict:
    return {"code": code, "severity": severity, "detail": detail}


def _cleanup(session: Session) -> None:
    """Remove everything a previous run of this script created."""
    demo_scans = session.exec(select(ScanEvent).where(ScanEvent.vlm_raw == DEMO_TAG)).all()
    demo_scan_ids = {s.id for s in demo_scans}

    demo_batches = session.exec(select(Batch).where(Batch.batch_code.like("DMO-%"))).all()
    demo_batch_ids = {b.id for b in demo_batches}

    removed_disp = 0
    for disp in session.exec(select(Disposition)).all():
        if disp.batch_id in demo_batch_ids:
            session.delete(disp)
            removed_disp += 1

    removed_audit = 0
    for event in session.exec(select(AuditEvent).where(AuditEvent.emitted_by == DEMO_TAG)).all():
        session.delete(event)
        removed_audit += 1

    for batch in demo_batches:
        session.delete(batch)

    for scan in demo_scans:
        if scan.rejection_memo_path and os.path.exists(scan.rejection_memo_path):
            os.remove(scan.rejection_memo_path)
        session.delete(scan)

    # Stale practice scans of the demo carton (e.g. the pre-catalog test
    # scan): still-pending NEEDS_REVIEW rows only — a reviewed practice run
    # (approved/rejected) is real history and is left alone.
    stale = session.exec(
        select(ScanEvent).where(
            ScanEvent.extracted_barcode == AMULYA_BARCODE,
            ScanEvent.status == ScanStatus.NEEDS_REVIEW,
        )
    ).all()
    batch_source_ids = {b.source_scan_id for b in session.exec(select(Batch)).all()}
    removed_stale = 0
    for scan in stale:
        if scan.id not in batch_source_ids:
            session.delete(scan)
            removed_stale += 1

    session.commit()
    print(
        f"cleanup: removed {len(demo_scans)} demo scans, {len(demo_batches)} demo batches, "
        f"{removed_disp} dispositions, {removed_audit} audit events, {removed_stale} stale carton scans"
    )


def _rename_test_po(session: Session) -> None:
    po = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number == "pranav-test1")).first()
    if po is not None:
        taken = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-1005")).first()
        if taken is None:
            po.po_number = "PO-1005"
            session.add(po)
            session.commit()
            print('renamed PO "pranav-test1" -> "PO-1005" (it shows in the Scan page dropdown)')


def _ensure_amulya(session: Session, store: Store) -> None:
    supplier = session.exec(select(Supplier).where(Supplier.code == "AMUL")).first()

    product = session.exec(select(Product).where(Product.sku_code == AMULYA_SKU)).first()
    if product is None:
        product = Product(
            sku_code=AMULYA_SKU,
            name="Amulya Dairy White Powder 1kg",
            brand="Amulya",
            category=Category.PACKAGED,  # shelf-stable powder, no perishable haircut
            gs1_barcode=AMULYA_BARCODE,
            default_shelf_life_days=365,  # PKD 17-MAR-26 -> EXP 17-MAR-27 on the carton
        )
        session.add(product)
        session.flush()
        print(f"created product {AMULYA_SKU} (barcode {AMULYA_BARCODE})")
    else:
        product.gs1_barcode = AMULYA_BARCODE
        product.default_shelf_life_days = 365
        session.add(product)

    po = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number == AMULYA_PO_NUMBER)).first()
    if po is None:
        po = PurchaseOrder(
            po_number=AMULYA_PO_NUMBER,
            supplier_id=supplier.id,
            store_id=store.id,
            expected_delivery_date=date.today(),
            status=POStatus.OPEN,
        )
        session.add(po)
        session.flush()
        print(f"created {AMULYA_PO_NUMBER} (supplier {supplier.name})")

    line = session.exec(
        select(POLine).where(POLine.po_id == po.id, POLine.product_id == product.id)
    ).first()
    if line is None:
        line = POLine(po_id=po.id, product_id=product.id, expected_qty=12)
        session.add(line)
    line.expected_batch = "BDF0761"  # matches the carton's white sticker
    line.expected_mfg_date = AMULYA_EXPECTED_MFG
    line.expected_expiry_date = AMULYA_EXPECTED_EXPIRY
    line.unit_cost = AMULYA_UNIT_COST
    session.add(line)

    po.expected_delivery_date = date.today()
    session.add(po)
    session.commit()
    gap = (AMULYA_EXPECTED_EXPIRY - date(2027, 3, 17)).days
    print(f"{AMULYA_PO_NUMBER} line: expected expiry {AMULYA_EXPECTED_EXPIRY} vs carton 2027-03-17 -> {gap}-day mismatch")


def _ensure_line_costs(session: Session) -> None:
    for (po_number, sku), cost in LINE_COSTS.items():
        po = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number)).first()
        product = session.exec(select(Product).where(Product.sku_code == sku)).first()
        if po is None or product is None:
            continue
        line = session.exec(
            select(POLine).where(POLine.po_id == po.id, POLine.product_id == product.id)
        ).first()
        if line is not None and line.unit_cost is None:
            line.unit_cost = cost
            session.add(line)
    session.commit()


def _scan_evidence(session: Session, scan: ScanEvent) -> dict:
    product = session.get(Product, scan.matched_product_id) if scan.matched_product_id else None
    po = session.get(PurchaseOrder, scan.po_id) if scan.po_id else None
    return {
        "image_path": scan.image_path,
        "flags": scan.flags,
        "product_sku": product.sku_code if product else None,
        "product_name": product.name if product else None,
        "po_number": po.po_number if po else None,
    }


def _audit(session: Session, store_id: int, scan: ScanEvent, action: str, actor: str, when: datetime, rationale=None) -> None:
    session.add(
        AuditEvent(
            store_id=store_id,
            created_at=when,
            actor_type=ActorType.SYSTEM if actor == "System" else ActorType.HUMAN,
            actor_name=actor,
            action=action,
            entity_type=AuditEntityType.SCAN,
            entity_id=scan.id,
            rationale=rationale,
            evidence=_scan_evidence(session, scan),
            emitted_by=DEMO_TAG,
        )
    )


def _seed_history(session: Session, store: Store) -> dict:
    """~35 scans over the last 14 days. Every AUTO_APPROVED scan is flagless
    with confidence >= 0.85 (matching what the reconciliation engine would
    really do); every APPROVED/REJECTED scan carries the flag that put it in
    review, plus reviewer attribution and an AuditEvent."""
    today = date.today()
    products = {
        p.sku_code: p
        for p in session.exec(select(Product)).all()
    }
    pos = {po.po_number: po for po in session.exec(select(PurchaseOrder)).all()}
    milk, dahi = products["AMUL-MILK-500"], products["AMUL-DAHI-400"]
    bread, lays = products["BRIT-BREAD-400"], products["LAYS-CLASSIC-52"]
    juice, maggi = products["REAL-JUICE-1L"], products["MAGGI-NDL-70"]
    po1, po2, po3 = pos["PO-1001"], pos["PO-1002"], pos["PO-1003"]

    # (day_offset, hh, mm, product, po, status, confidence, image, flags,
    #  expiry_offset_from_scan_day, units, review_note)
    A, N, AP, RJ = ScanStatus.AUTO_APPROVED, ScanStatus.NEEDS_REVIEW, ScanStatus.APPROVED, ScanStatus.REJECTED
    low = lambda c: [_flag("LOW_CONFIDENCE", "critical", f"overall_confidence {c} is below threshold 0.85")]
    expired = lambda d: [_flag("EXPIRED_ON_ARRIVAL", "critical", f"printed expiry {d} is on/before receipt date")]
    shortlife = [_flag("INSUFFICIENT_SHELF_LIFE", "critical", "remaining shelf life 22% is below the 30% FSSAI floor")]
    mismatch = lambda days: [_flag("EXPIRY_MISMATCH", "critical", f"extracted expiry differs from PO expected expiry by {days} days (tolerance 2)")]

    rows = [
        # ---- today: the morning shift before the recording ----
        (0, 8, 5, milk, po1, A, 0.96, IMG["milk"], [], 3, 24, None),
        (0, 8, 12, milk, po1, A, 0.94, IMG["milk2"], [], 3, 24, None),
        (0, 8, 20, dahi, po1, A, 0.92, IMG["dahi"], [], 12, 20, None),
        (0, 8, 31, juice, po3, A, 0.95, IMG["juice"], [], 150, 60, None),
        (0, 8, 40, lays, po3, A, 0.95, IMG["barcode"], [], 100, 30, None),
        (0, 9, 2, bread, po2, AP, 0.78, IMG["bread"], low(0.78), 5, 36, "Label glare; verified against invoice and approved."),
        (0, 9, 15, dahi, po1, N, 0.79, IMG["dahi"], low(0.79), 11, None, None),
        (0, 9, 30, bread, po2, N, 0.9, IMG["bread2"], mismatch(3), 5, None, None),
        # ---- yesterday ----
        (1, 10, 4, milk, po1, A, 0.95, IMG["milk"], [], 3, 24, None),
        (1, 10, 22, juice, po3, A, 0.9, IMG["juice"], [], 145, 60, None),
        (1, 11, 6, bread, po2, AP, 0.8, IMG["bread"], low(0.8), 4, 36, "Confirmed with supplier challan."),
        (1, 15, 40, lays, po3, RJ, 0.92, IMG["barcode"], expired(today - timedelta(days=2)), -1, 30, "Expired on arrival — rejected, memo issued."),
        (1, 16, 10, maggi, None, A, 0.93, IMG["barcode"], [], 200, 48, None),
    ]

    # ---- past two weeks: Britannia is the problem supplier ----
    brit_pattern = [
        (2, RJ, 0.9, expired(today - timedelta(days=3)), -1, "Expired stock in case — rejected."),
        (3, AP, 0.82, low(0.82), 4, "Verified manually, label smudged."),
        (4, RJ, 0.88, shortlife, 1, "Only 1 day life left on 6-day bread — rejected."),
        (5, AP, 0.91, mismatch(3), 5, "Supplier confirmed reprint error; accepted with note."),
        (6, RJ, 0.9, expired(today - timedelta(days=7)), -1, "Second expired case this week — rejected."),
        (7, AP, 0.86, mismatch(4), 5, "Date legible on inner units; approved."),
        (8, RJ, 0.87, shortlife, 1, "Short-dated again — rejected."),
        (9, AP, 0.79, low(0.79), 4, "OK on manual check."),
        (10, AP, 0.83, low(0.83), 4, "OK on manual check."),
        (11, RJ, 0.9, mismatch(9), -1, "Label expiry 9 days off PO — rejected."),
        (12, AP, 0.92, mismatch(3), 5, "Minor gap, accepted after supplier call."),
        (13, A, 0.9, [], 5, None),
        (13, A, 0.94, [], 5, None),
    ]
    for day, status, conf, flags, exp_off, note in brit_pattern:
        rows.append((day, 11, (day * 7) % 55, bread, po2, status, conf, IMG["bread"] if day % 2 else IMG["bread2"], flags, exp_off, 36, note))

    amul_pattern = [(2, A, 0.96), (3, A, 0.93), (5, A, 0.95), (6, A, 0.91), (8, A, 0.97), (10, A, 0.92), (4, AP, 0.81), (9, AP, 0.84)]
    for day, status, conf in amul_pattern:
        flags = [] if status == A else low(conf)
        note = None if status == A else "Verified and approved."
        rows.append((day, 9, (day * 11) % 55, milk if day % 2 else dahi, po1, status, conf, IMG["milk"] if day % 2 else IMG["dahi"], flags, 3 if day % 2 else 12, 24, note))

    pepsi_pattern = [(2, A, 0.95), (4, A, 0.9), (7, A, 0.93), (12, A, 0.96), (5, AP, 0.8), (9, AP, 0.86), (11, RJ, 0.9)]
    for day, status, conf in pepsi_pattern:
        if status == RJ:
            flags, note, exp_off = mismatch(21), "Expiry 3 weeks off the PO — rejected.", 40
        elif status == AP:
            flags, note, exp_off = (low(conf) if conf < 0.85 else mismatch(3)), "Checked and approved.", 100
        else:
            flags, note, exp_off = [], None, 120
        rows.append((day, 14, (day * 13) % 55, juice if day % 2 else lays, po3, status, conf, IMG["juice"] if day % 2 else IMG["barcode"], flags, exp_off, 30, note))

    scans_by_key: dict[str, ScanEvent] = {}
    counts = {A: 0, N: 0, AP: 0, RJ: 0}
    for day_off, hh, mm, product, po, status, conf, image, flags, exp_off, units, note in rows:
        day = today - timedelta(days=day_off)
        created = datetime.combine(day, time(hh, mm))
        exp = day + timedelta(days=exp_off)
        scan = ScanEvent(
            created_at=created,
            store_id=store.id,
            po_id=po.id if po else None,
            matched_product_id=product.id,
            image_path=image,
            vlm_raw=DEMO_TAG,
            extracted_expiry=exp,
            extracted_mfg=day - timedelta(days=2),
            extracted_batch=f"{product.sku_code.split('-')[0]}{day.strftime('%y%m%d')}",
            extracted_sku_text=product.name,
            vlm_confidence=conf,
            flags=flags,
            status=status,
            unit_count=units,
            entry_method=EntryMethod.VLM_LABEL,
        )
        if status in (AP, RJ):
            scan.reviewed_by = "super1"
            scan.review_notes = note
            scan.reviewed_at = created + timedelta(hours=2)
            scan.final_expiry = exp
            scan.final_batch = scan.extracted_batch
        session.add(scan)
        session.flush()
        counts[status] += 1

        if status == A:
            _audit(session, store.id, scan, "SCAN_AUTO_APPROVED", "System", created)
        elif status == AP:
            _audit(session, store.id, scan, "SCAN_APPROVED", "super1", scan.reviewed_at, note)
        elif status == RJ:
            # Real memo pipeline, so the Memos screen and per-scan memo
            # download work for these too.
            memo_number = allocate_memo_number(session, store)
            memo_data = build_rejection_memo_data(session, scan.id, memo_number)
            os.makedirs(MEMO_DIR, exist_ok=True)
            memo_path = os.path.join(MEMO_DIR, f"{memo_number}.pdf")
            with open(memo_path, "wb") as f:
                f.write(render_rejection_memo(memo_data))
            scan.rejection_memo_path = memo_path
            session.add(scan)
            _audit(session, store.id, scan, "SCAN_REJECTED", "super1", scan.reviewed_at, note)

        # Remember one approved scan per product for batch source linkage.
        if status in (A, AP) and po is not None and product.sku_code not in scans_by_key:
            scans_by_key[product.sku_code] = scan
    # Maggi has no PO (walk-in stock) — grab its auto scan for the transfer batch.
    # .first() returns None if that scan wasn't seeded (e.g. the Maggi row was
    # edited out of `rows` above). Storing None here used to surface much later
    # as an AttributeError on `source.id` in _seed_batches, killing the whole
    # seed; skip it instead and let _seed_batches drop just that one batch.
    maggi_scan = session.exec(
        select(ScanEvent).where(ScanEvent.vlm_raw == DEMO_TAG, ScanEvent.matched_product_id == maggi.id)
    ).first()
    if maggi_scan is None:
        print(f"WARNING: no seeded scan found for {maggi.sku_code} — its batch will be skipped")
    else:
        scans_by_key[maggi.sku_code] = maggi_scan

    session.commit()
    print(f"seeded scans: {counts[A]} auto-approved, {counts[AP]} approved, {counts[RJ]} rejected, {counts[N]} pending review")
    return scans_by_key


def _seed_batches(session: Session, store: Store, scans_by_key: dict) -> None:
    """Active batches across all FEFO buckets. remaining_life_days is set to
    what prediction.remaining_life_days() would compute today from
    printed_expiry (incl. the 0.9 perishable haircut for DAIRY/BAKERY), so
    the numbers stay internally consistent."""
    today = date.today()
    suppliers = {s.code: s for s in session.exec(select(Supplier)).all()}
    products = {p.sku_code: p for p in session.exec(select(Product)).all()}

    # (code_suffix, sku, supplier, expiry_in_days, remaining_life, units)
    plan = [
        ("DAHI", "AMUL-DAHI-400", "AMUL", 7, 6, 40),      # WATCH  -> PRIORITIZE_PICKING
        ("BRD", "BRIT-BREAD-400", "BRIT", 3, 2, 30),      # WATCH  -> PRIORITIZE_PICKING
        ("MAGGI", "MAGGI-NDL-70", "NESTLE", 60, 60, 48),  # PULL_NOW, >=20 units -> RECOMMEND_TRANSFER
        ("LAYS", "LAYS-CLASSIC-52", "PEPSICO", 25, 25, 12),  # PULL_NOW, <20 units + unit_cost -> RECOMMEND_MARKDOWN w/ floor
        ("JUICE", "REAL-JUICE-1L", "PEPSICO", 150, 150, 120),  # OK -> no disposition
    ]
    seeded = 0
    for suffix, sku, sup_code, exp_days, remaining, units in plan:
        product = products[sku]
        source = scans_by_key.get(sku)
        # source_scan_id is a non-nullable FK, so a missing source scan means
        # this batch simply cannot be created. Skip it with a warning rather
        # than crashing the whole seed on `source.id` - one absent batch costs
        # the demo one Worklist row; a crash costs the entire dataset.
        if source is None:
            print(f"WARNING: skipping batch DMO-{suffix} — no source scan for {sku}")
            continue
        seeded += 1
        session.add(
            Batch(
                store_id=store.id,
                product_id=product.id,
                supplier_id=suppliers[sup_code].id,
                batch_code=f"DMO-{suffix}-{today.strftime('%m%d')}",
                mfg_date=today - timedelta(days=max(product.default_shelf_life_days - exp_days, 1)),
                printed_expiry=today + timedelta(days=exp_days),
                received_date=today - timedelta(days=1),
                unit_count=units,
                remaining_life_days=remaining,
                status=BatchStatus.ACTIVE,
                source_scan_id=source.id,
            )
        )
    session.commit()
    print(f"seeded {seeded}/{len(plan)} active batches — dispositions will be recommended on first Worklist load")


def seed_demo() -> None:
    init_db()
    with Session(engine) as session:
        store = session.exec(select(Store).where(Store.code == "BLR-HSR-01")).first()
        if store is None:
            raise SystemExit("Base seed missing — run `python -m app.seed` first.")

        _cleanup(session)
        _rename_test_po(session)
        _ensure_line_costs(session)
        _ensure_amulya(session, store)
        scans_by_key = _seed_history(session, store)
        _seed_batches(session, store, scans_by_key)

        print("\nDemo data ready. Re-run this script on the morning of the recording")
        print("so 'today' KPIs line up. Then restart uvicorn and log in as super1/demo1234.")


if __name__ == "__main__":
    seed_demo()
