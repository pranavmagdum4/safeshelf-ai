"""Demo scenario overlay (Wednesday recording prep).

Run from backend/ AFTER seed.py, seed_fssai_corpus.py and seed_demo.py:
    python -m app.seed_demo_scenario

Additive and re-runnable: it never edits seed.py's or seed_demo.py's rows,
and every row it creates is tagged (scans: vlm_raw == "demo_scenario";
batches: batch_code LIKE 'SCN-%'; POs: po_number LIKE 'PO-50%'; audit
events: emitted_by == "demo_scenario"), so each run deletes its own previous
output first. The Amulya PO-1004 / 34-day EXPIRY_MISMATCH story is left
completely untouched.

ALL DATES ARE COMPUTED IN UTC. app/dispatch.py does its day arithmetic
against `evaluated_at.date()` and the app stores naive UTC throughout, so
anchoring to local date.today() (as seed_demo.py does) puts every batch a
day out whenever local midnight has passed but UTC midnight has not - which
in IST is every night between 00:00 and 05:30.

What it adds, and why each row is here:

1. THE FSSAI BEAT - two batches with EXACTLY 40 days left, opposite verdicts:
     SCN-JUICE-22PCT   40 of 180 days = 22.2%  -> BLOCKED
     SCN-LAYS-33PCT    40 of 120 days = 33.3%  -> ELIGIBLE
   Both sit under the 45-day absolute limb, so the percentage rule alone
   decides them. Same days on the shelf, opposite answers.

2. THE COMPLAINT BEAT - SCN-PANEER-CAM, a healthy 65% batch with a
   deliberately COMPLETE chain (email-sourced PO + matching EmailIngest,
   a flagged scan that a human reviewed and approved, batch, a decided
   disposition, audit events). Its provenance timeline must contain ZERO
   NOT_RECORDED entries - it is the one that goes on camera. Quarantining it
   flips Dispatch Gate ELIGIBLE -> BLOCKED and drops it off the Worklist.

3. TWO REVIEW ROWS - a newly listed Britannia SKU whose shelf life has not
   been entered in the product master yet (default_shelf_life_days = 0).
   Unknown shelf life is exactly what REVIEW exists for; without it that
   column reads as a dead feature.

4. STORE SHAPE - enough ordinary stock that Dispatch Gate looks like an
   operating store rather than an alarm panel, plus one genuinely expired
   batch so BLOCKED-on-expiry is represented alongside BLOCKED-on-percentage.
"""

import os
from datetime import datetime, timedelta

from sqlmodel import Session, select

from app.db import engine, init_db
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
    EmailIngest,
    EmailIngestStatus,
    EntryMethod,
    POLine,
    POSource,
    POStatus,
    Product,
    PurchaseOrder,
    ScanEvent,
    ScanStatus,
    Store,
    Supplier,
)
from app.prediction import remaining_life_days

SCENARIO_TAG = "demo_scenario"
STORE_CODE = "BLR-HSR-01"

# UTC, deliberately - see the module docstring.
NOW = datetime.utcnow()
TODAY = NOW.date()

# A newly listed SKU from an existing supplier whose shelf life has not been
# entered yet. Reads as an onboarding gap, which is what it is - not a bug.
UNCATALOGUED_SKU = "BRIT-CHEESE-200"

# Real label photos already on disk, so Review Queue / Supplier / provenance
# thumbnails render instead of showing "No image".
IMG = {
    "milk": os.path.join("uploads", "2cb65bccd1b447a7aa74ee16e46fcefb_milk_clean_label.png"),
    "dahi": os.path.join("uploads", "a3bdc841a7f543a7a325b9d74fbf43bc_dahi_label.png"),
    "bread": os.path.join("uploads", "552a8be2f63542cb8b08e63860688fd7_bread_label.png"),
    "juice": os.path.join("uploads", "17d7185ec9ab47e6ba0aa357736a677d_real_juice_label.png"),
    "barcode": os.path.join("uploads", "e696bc6cf81949909da6e00d0cbd1096_gs1_barcode_photo.jpg"),
}

# (po_number, supplier_code, source, days_ago)
POS = [
    ("PO-5001", "PEPSICO", POSource.UPLOAD, 6),
    ("PO-5002", "MDF", POSource.EMAIL, 8),      # the camera complaint's PO
    ("PO-5003", "BRIT", POSource.UPLOAD, 5),
    ("PO-5004", "NESTLE", POSource.UPLOAD, 12),
    ("PO-5005", "AMUL", POSource.UPLOAD, 2),
]

# (batch_suffix, sku, supplier_code, po_number, days_to_expiry, units, image,
#  scan_status, confidence, flags, received_days_ago)
# days_to_expiry is measured from UTC today, so the arithmetic here is exactly
# the arithmetic evaluate_dispatch will do.
BATCHES = [
    # --- the FSSAI beat: identical 40 days, opposite verdicts ---
    ("JUICE-22PCT", "REAL-JUICE-1L", "PEPSICO", "PO-5001", 40, 90, "juice",
     ScanStatus.APPROVED, 0.91, [], 6),
    ("LAYS-33PCT", "LAYS-CLASSIC-52", "PEPSICO", "PO-5001", 40, 60, "barcode",
     ScanStatus.AUTO_APPROVED, 0.96, [], 6),

    # --- one genuinely expired batch, so BLOCKED-on-expiry is represented ---
    ("BREAD-EXPIRED", "BRIT-BREAD-400", "BRIT", "PO-5003", -4, 24, "bread",
     ScanStatus.APPROVED, 0.88, [], 9),

    # --- two REVIEW rows: shelf life not yet catalogued ---
    ("CHEESE-NEW-1", UNCATALOGUED_SKU, "BRIT", "PO-5003", 90, 36, "barcode",
     ScanStatus.AUTO_APPROVED, 0.93, [], 5),
    ("CHEESE-NEW-2", UNCATALOGUED_SKU, "BRIT", "PO-5003", 20, 18, "barcode",
     ScanStatus.AUTO_APPROVED, 0.94, [], 5),

    # --- ordinary healthy stock, so the screen reads as an operating store ---
    ("MAGGI-BULK", "MAGGI-NDL-70", "NESTLE", "PO-5004", 200, 144, "barcode",
     ScanStatus.AUTO_APPROVED, 0.97, [], 12),
    ("MILK-FRESH", "AMUL-MILK-500", "AMUL", "PO-5005", 3, 180, "milk",
     ScanStatus.AUTO_APPROVED, 0.95, [], 2),
]

# The camera batch is built separately - its chain has to be complete.
CAMERA = {
    "suffix": "PANEER-CAM",
    "sku": "MD-PANEER-200",
    "supplier": "MDF",
    "po": "PO-5002",
    "days_to_expiry": 13,   # 13 of 20 = 65%, comfortably ELIGIBLE
    "units": 48,
    "received_days_ago": 7,
}


def _cleanup(session: Session) -> None:
    """Removes everything a previous run created, in FK-safe order."""
    batches = session.exec(select(Batch).where(Batch.batch_code.like("SCN-%"))).all()
    batch_ids = {b.id for b in batches}

    removed_complaints = 0
    for complaint in session.exec(select(Complaint)).all():
        if complaint.batch_id in batch_ids:
            session.delete(complaint)
            removed_complaints += 1

    removed_disp = 0
    for disposition in session.exec(select(Disposition)).all():
        if disposition.batch_id in batch_ids:
            session.delete(disposition)
            removed_disp += 1

    removed_audit = 0
    for event in session.exec(select(AuditEvent).where(AuditEvent.emitted_by == SCENARIO_TAG)).all():
        session.delete(event)
        removed_audit += 1
    session.commit()

    for batch in batches:
        session.delete(batch)
    session.commit()

    scans = session.exec(select(ScanEvent).where(ScanEvent.vlm_raw == SCENARIO_TAG)).all()
    for scan in scans:
        session.delete(scan)
    session.commit()

    pos = session.exec(select(PurchaseOrder).where(PurchaseOrder.po_number.like("PO-50%"))).all()
    po_ids = {po.id for po in pos}
    # EmailIngest.po_id is a FK, so ingests must go before their PO.
    for ingest in session.exec(select(EmailIngest)).all():
        if ingest.po_id in po_ids:
            session.delete(ingest)
    for line in session.exec(select(POLine)).all():
        if line.po_id in po_ids:
            session.delete(line)
    session.commit()
    for po in pos:
        session.delete(po)
    session.commit()

    print(
        f"cleanup: removed {len(batches)} batches, {len(scans)} scans, {len(pos)} POs, "
        f"{removed_complaints} complaints, {removed_disp} dispositions, {removed_audit} audit events"
    )


def _ensure_uncatalogued_product(session: Session) -> Product:
    """A real new SKU from an existing supplier whose shelf life hasn't been
    entered yet. default_shelf_life_days = 0 is what makes evaluate_dispatch
    return REVIEW rather than guessing.
    """
    product = session.exec(select(Product).where(Product.sku_code == UNCATALOGUED_SKU)).first()
    if product is None:
        product = Product(
            sku_code=UNCATALOGUED_SKU,
            name="Cheese Slices 200g",
            brand="Britannia",
            category=Category.DAIRY,
            default_shelf_life_days=0,
        )
        session.add(product)
        session.flush()
        print(f"created uncatalogued product {UNCATALOGUED_SKU} (shelf life not yet set -> REVIEW)")
    else:
        product.default_shelf_life_days = 0
        session.add(product)
    return product


def _make_scan(store_id, po, product, image, status, confidence, flags, created_at,
               expiry, batch_code, reviewed_at=None):
    # extracted_* are populated deliberately: provenance renders them verbatim
    # ("Extracted expiry ..., batch ..."), and a scan that was approved while
    # having read nothing off the label reads as broken on screen.
    scan = ScanEvent(
        created_at=created_at,
        store_id=store_id,
        po_id=po.id if po else None,
        matched_product_id=product.id,
        image_path=image,
        vlm_raw=SCENARIO_TAG,
        extracted_sku_text=f"{product.brand} {product.name}",
        extracted_expiry=expiry,
        extracted_batch=batch_code,
        vlm_confidence=confidence,
        flags=flags,
        status=status,
        entry_method=EntryMethod.VLM_LABEL,
    )
    if status in (ScanStatus.APPROVED, ScanStatus.REJECTED):
        scan.reviewed_by = "super1"
        scan.reviewed_at = reviewed_at or (created_at + timedelta(hours=2))
        scan.review_notes = "Checked against the supplier challan and accepted."
    return scan


def _audit(session, store_id, action, entity_type, entity_id, actor, when, rationale=None, evidence=None):
    session.add(
        AuditEvent(
            store_id=store_id,
            created_at=when,
            actor_type=ActorType.SYSTEM if actor == "System" else ActorType.HUMAN,
            actor_name=actor,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            rationale=rationale,
            evidence=evidence or {},
            emitted_by=SCENARIO_TAG,
        )
    )


def _seed_pos(session: Session, store: Store, suppliers: dict) -> dict:
    pos = {}
    for po_number, supplier_code, source, days_ago in POS:
        created = NOW - timedelta(days=days_ago)
        po = PurchaseOrder(
            po_number=po_number,
            supplier_id=suppliers[supplier_code].id,
            store_id=store.id,
            expected_delivery_date=(created + timedelta(days=1)).date(),
            status=POStatus.OPEN,
            source=source,
            created_at=created,
            parse_confidence=0.95 if source != POSource.SEED else None,
            source_file_path=f"uploads/pos/{po_number.lower()}.pdf" if source == POSource.UPLOAD else None,
        )
        session.add(po)
        session.flush()
        pos[po_number] = po
    session.commit()
    print(f"created {len(pos)} POs: {', '.join(pos)}")
    return pos


def _seed_batches(session: Session, store: Store, suppliers: dict, products: dict, pos: dict) -> int:
    created = 0
    for suffix, sku, supplier_code, po_number, days_to_expiry, units, image_key, status, conf, flags, recv_ago in BATCHES:
        product = products[sku]
        po = pos[po_number]
        scan_at = NOW - timedelta(days=recv_ago)
        expiry = TODAY + timedelta(days=days_to_expiry)
        batch_code = f"SCN-{suffix}"

        scan = _make_scan(
            store.id, po, product, IMG[image_key], status, conf, flags, scan_at,
            expiry=expiry, batch_code=batch_code,
        )
        session.add(scan)
        session.flush()

        _audit(
            session, store.id,
            "SCAN_AUTO_APPROVED" if status == ScanStatus.AUTO_APPROVED else "SCAN_APPROVED",
            AuditEntityType.SCAN, scan.id,
            "System" if status == ScanStatus.AUTO_APPROVED else "super1",
            scan.reviewed_at or scan_at,
            evidence={"product_name": product.name, "product_sku": product.sku_code, "flags": flags},
        )

        batch = Batch(
            store_id=store.id,
            product_id=product.id,
            supplier_id=suppliers[supplier_code].id,
            batch_code=batch_code,
            mfg_date=TODAY - timedelta(days=max(product.default_shelf_life_days - days_to_expiry, 1)),
            printed_expiry=expiry,
            received_date=(NOW - timedelta(days=recv_ago)).date(),
            unit_count=units,
            # Same figure prediction.py would compute, so the Worklist's
            # effective-remaining-life column stays internally consistent.
            remaining_life_days=remaining_life_days(expiry, product.category, TODAY),
            status=BatchStatus.ACTIVE,
            source_scan_id=scan.id,
            created_at=scan_at + timedelta(hours=3),
        )
        session.add(batch)
        created += 1
    session.commit()
    print(f"created {created} scenario batches")
    return created


def _seed_camera_complaint(session: Session, store: Store, suppliers: dict, products: dict, pos: dict) -> int:
    """The on-camera chain. Every link is populated deliberately so the
    provenance timeline has ZERO NOT_RECORDED entries:
      PO (email-sourced)  -> SUPPLIER_PO
      EmailIngest         -> DOCUMENT_SOURCE   (without it, NOT_RECORDED)
      scan + one flag     -> SCAN_RECEIVED / RECEIPT_VALIDATION / RECONCILIATION_FLAG
      reviewed_by/_at     -> SCAN_REVIEWED     (without them, NOT_RECORDED)
      batch               -> BATCH_CREATED
      decided disposition -> DISPOSITION_RECOMMENDED + DISPOSITION_DECIDED
                             (an undecided one would be NOT_RECORDED)
      audit events        -> AUDIT_EVENT       (none at all would be NOT_RECORDED)
      complaint           -> COMPLAINT_LOGGED
    """
    product = products[CAMERA["sku"]]
    po = pos[CAMERA["po"]]
    supplier = suppliers[CAMERA["supplier"]]
    recv_at = NOW - timedelta(days=CAMERA["received_days_ago"])

    session.add(
        POLine(
            po_id=po.id, product_id=product.id, expected_qty=CAMERA["units"],
            expected_batch="MDP-CAM-01", unit_cost=68.0,
        )
    )

    # The PO is EMAIL-sourced, so provenance looks for a matching ingest row.
    session.add(
        EmailIngest(
            received_at=po.created_at,
            from_addr="orders@motherdairyfoods.example.in",
            subject=f"Purchase order {po.po_number} for {STORE_CODE}",
            attachment_filename="mdf_po_5002.pdf",
            attachment_path="uploads/email/mdf_po_5002.pdf",
            status=EmailIngestStatus.PARSED,
            po_id=po.id,
            store_id=store.id,
        )
    )

    # Flagged at the gate, then checked and accepted by a human - so the
    # timeline shows the loop actually working before the complaint lands.
    flags = [{
        "code": "LOW_CONFIDENCE",
        "severity": "critical",
        "detail": "overall_confidence 0.82 is below threshold 0.85",
    }]
    expiry = TODAY + timedelta(days=CAMERA["days_to_expiry"])
    scan = _make_scan(
        store.id, po, product, IMG["dahi"], ScanStatus.APPROVED, 0.82, flags, recv_at,
        expiry=expiry, batch_code="MDP-CAM-01",
        reviewed_at=recv_at + timedelta(hours=1, minutes=40),
    )
    scan.review_notes = "Label partly smudged; expiry cross-checked against the challan and accepted."
    session.add(scan)
    session.flush()

    _audit(
        session, store.id, "SCAN_APPROVED", AuditEntityType.SCAN, scan.id, "super1",
        scan.reviewed_at, rationale=scan.review_notes,
        evidence={"product_name": product.name, "product_sku": product.sku_code, "flags": flags},
    )

    batch = Batch(
        store_id=store.id, product_id=product.id, supplier_id=supplier.id,
        batch_code=f"SCN-{CAMERA['suffix']}",
        mfg_date=TODAY - timedelta(days=product.default_shelf_life_days - CAMERA["days_to_expiry"]),
        printed_expiry=expiry,
        received_date=recv_at.date(),
        unit_count=CAMERA["units"],
        remaining_life_days=remaining_life_days(expiry, product.category, TODAY),
        status=BatchStatus.ACTIVE,
        source_scan_id=scan.id,
        created_at=recv_at + timedelta(hours=2),
    )
    session.add(batch)
    session.flush()

    # A decided disposition. Prioritising picking on a fast-moving dairy line
    # is an ordinary supervisor call and does not claim any FEFO bucket.
    disp_at = recv_at + timedelta(days=1)
    disposition = Disposition(
        store_id=store.id, batch_id=batch.id,
        recommended_action=DispositionAction.PRIORITIZE_PICKING,
        rationale=(
            f"{CAMERA['units']} units of a short-cycle dairy line received "
            f"{CAMERA['received_days_ago']} days ago - prioritise picking this batch first under FEFO."
        ),
        markdown_floor=None,
        status=DispositionStatus.ACCEPTED,
        decided_by="super1",
        decided_at=disp_at + timedelta(hours=4),
        created_at=disp_at,
    )
    session.add(disposition)
    session.flush()

    _audit(
        session, store.id, "DISPOSITION_RECOMMENDED", AuditEntityType.DISPOSITION, disposition.id,
        "System", disp_at,
        evidence={"batch_id": batch.id, "recommended_action": disposition.recommended_action.value},
    )
    _audit(
        session, store.id, "DISPOSITION_ACCEPTED", AuditEntityType.DISPOSITION, disposition.id,
        "super1", disposition.decided_at, rationale="Agreed - move it to the front of the pick face.",
        evidence={"batch_id": batch.id, "recommended_action": disposition.recommended_action.value},
    )

    session.add(
        Complaint(
            store_id=store.id, batch_id=batch.id,
            complaint_type=ComplaintType.SPOILED,
            notes="Customer reported the paneer was sour on opening, two days after delivery.",
            created_at=NOW - timedelta(hours=6),
        )
    )
    session.commit()
    print(f"created camera complaint chain on SCN-{CAMERA['suffix']} ({CAMERA['days_to_expiry']} days left)")
    return 1


def seed_demo_scenario() -> None:
    init_db()
    with Session(engine) as session:
        store = session.exec(select(Store).where(Store.code == STORE_CODE)).first()
        if store is None:
            raise SystemExit("Base seed missing - run `python -m app.seed` first.")

        _cleanup(session)

        suppliers = {s.code: s for s in session.exec(select(Supplier)).all()}
        for code in {"AMUL", "MDF", "BRIT", "NESTLE", "PEPSICO"}:
            if code not in suppliers:
                raise SystemExit(f"Supplier {code} missing - run `python -m app.seed` first.")

        _ensure_uncatalogued_product(session)
        session.commit()
        products = {p.sku_code: p for p in session.exec(select(Product)).all()}

        pos = _seed_pos(session, store, suppliers)
        n = _seed_batches(session, store, suppliers, products, pos)
        n += _seed_camera_complaint(session, store, suppliers, products, pos)

        print(f"\nScenario overlay ready: {n} batches added on top of seed_demo.py's 5.")
        print(f"UTC anchor for this run: {NOW.isoformat(timespec='seconds')} (date {TODAY})")


if __name__ == "__main__":
    seed_demo_scenario()
