from datetime import date, timedelta

from app.models import Category, POLine, Product
from app.reconciliation import FlagCode, ReconciliationStatus, SupplierStats, reconcile
from app.vlm import VLMExtraction

TODAY = date(2026, 7, 2)


def make_product(shelf_life_days: int, product_id: int = 1) -> Product:
    return Product(
        id=product_id,
        sku_code=f"SKU-{product_id}",
        name="Test Product",
        brand="Test Brand",
        category=Category.PACKAGED,
        default_shelf_life_days=shelf_life_days,
    )


def make_po_line(product_id: int, expected_expiry_date, po_id: int = 1, line_id: int = 1) -> POLine:
    return POLine(
        id=line_id,
        po_id=po_id,
        product_id=product_id,
        expected_qty=100,
        expected_expiry_date=expected_expiry_date,
    )


def flag_codes(flags) -> set[FlagCode]:
    return {f.code for f in flags}


def test_clean_pass_auto_approves():
    shelf_life = 32
    mfg = TODAY - timedelta(days=2)
    expiry = mfg + timedelta(days=shelf_life)
    product = make_product(shelf_life)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=expiry)
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=expiry)

    flags, status = reconcile(extraction, po_line, product, None, TODAY)

    assert flags == []
    assert status == ReconciliationStatus.AUTO_APPROVED


def test_expired_on_arrival():
    shelf_life = 30
    mfg = TODAY - timedelta(days=35)
    expiry = mfg + timedelta(days=shelf_life)  # TODAY - 5, already expired
    product = make_product(shelf_life)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=expiry)
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=expiry)

    flags, status = reconcile(extraction, po_line, product, None, TODAY)

    assert FlagCode.EXPIRED_ON_ARRIVAL in flag_codes(flags)
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_near_expiry_insufficient_shelf_life():
    shelf_life = 30
    mfg = TODAY - timedelta(days=25)
    expiry = mfg + timedelta(days=shelf_life)  # TODAY + 5 -> remaining_pct = 5/30 = 16.7%, not expired
    product = make_product(shelf_life)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=expiry)
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=expiry)

    flags, status = reconcile(extraction, po_line, product, None, TODAY)

    codes = flag_codes(flags)
    assert FlagCode.INSUFFICIENT_SHELF_LIFE in codes
    assert FlagCode.EXPIRED_ON_ARRIVAL not in codes
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_sku_mismatch():
    shelf_life = 30
    mfg = TODAY - timedelta(days=2)
    expiry = mfg + timedelta(days=shelf_life)
    product = make_product(shelf_life, product_id=1)
    po_line = make_po_line(product_id=2, expected_expiry_date=expiry)  # different product than the scan
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=expiry)

    flags, status = reconcile(extraction, po_line, product, None, TODAY)

    assert flag_codes(flags) == {FlagCode.SKU_MISMATCH}
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_expiry_mismatch_vs_po():
    po_expected_expiry = TODAY + timedelta(days=30)
    extracted_expiry = TODAY + timedelta(days=40)  # 10 days off, beyond the 2-day tolerance
    po_line = make_po_line(product_id=1, expected_expiry_date=po_expected_expiry)
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=None, expiry_or_use_by_date=extracted_expiry)

    # product=None so SHELF_LIFE_INCONSISTENT / SKU_MISMATCH can't fire here, isolating EXPIRY_MISMATCH
    flags, status = reconcile(extraction, po_line, None, None, TODAY)

    assert flag_codes(flags) == {FlagCode.EXPIRY_MISMATCH}
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_shelf_life_inconsistent():
    shelf_life = 30
    mfg = TODAY - timedelta(days=20)
    implied_expiry = mfg + timedelta(days=shelf_life)  # TODAY + 10
    extracted_expiry = TODAY + timedelta(days=25)  # 15 days off implied, beyond 10% tolerance (3 days)
    product = make_product(shelf_life)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=extracted_expiry)  # matches extraction, no EXPIRY_MISMATCH
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=extracted_expiry)

    flags, status = reconcile(extraction, po_line, product, None, TODAY)

    assert flag_codes(flags) == {FlagCode.SHELF_LIFE_INCONSISTENT}
    assert status == ReconciliationStatus.NEEDS_REVIEW
    assert implied_expiry != extracted_expiry  # sanity check the fixture is actually inconsistent


def test_unreadable_expiry():
    product = make_product(30)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=TODAY + timedelta(days=30))
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=None, expiry_or_use_by_date=None)

    flags, status = reconcile(extraction, po_line, product, None, TODAY)

    assert flag_codes(flags) == {FlagCode.UNREADABLE_EXPIRY}
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_low_confidence():
    shelf_life = 30
    mfg = TODAY - timedelta(days=2)
    expiry = mfg + timedelta(days=shelf_life)
    product = make_product(shelf_life)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=expiry)
    extraction = VLMExtraction(overall_confidence=0.50, manufacturing_date=mfg, expiry_or_use_by_date=expiry)

    flags, status = reconcile(extraction, po_line, product, None, TODAY)

    assert flag_codes(flags) == {FlagCode.LOW_CONFIDENCE}
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_no_po_match():
    shelf_life = 30
    mfg = TODAY - timedelta(days=2)
    expiry = mfg + timedelta(days=shelf_life)
    product = make_product(shelf_life)
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=expiry)

    flags, status = reconcile(extraction, None, product, None, TODAY)

    assert flag_codes(flags) == {FlagCode.NO_PO_MATCH}
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_supplier_anomaly():
    shelf_life = 100
    mfg = TODAY - timedelta(days=60)
    expiry = mfg + timedelta(days=shelf_life)  # remaining_days = 40 -> remaining_pct = 0.40
    product = make_product(shelf_life)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=expiry)
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=expiry)
    supplier_stats = SupplierStats(prior_scan_count=15, mean_remaining_pct=0.80)  # gap = 0.40 > 0.25 default

    flags, status = reconcile(extraction, po_line, product, supplier_stats, TODAY)

    assert flag_codes(flags) == {FlagCode.SUPPLIER_ANOMALY}
    assert status == ReconciliationStatus.NEEDS_REVIEW


def test_supplier_anomaly_skipped_below_ten_prior_scans():
    """Same gap as test_supplier_anomaly, but too little history to trust it."""
    shelf_life = 100
    mfg = TODAY - timedelta(days=60)
    expiry = mfg + timedelta(days=shelf_life)
    product = make_product(shelf_life)
    po_line = make_po_line(product_id=product.id, expected_expiry_date=expiry)
    extraction = VLMExtraction(overall_confidence=0.95, manufacturing_date=mfg, expiry_or_use_by_date=expiry)
    supplier_stats = SupplierStats(prior_scan_count=9, mean_remaining_pct=0.80)

    flags, status = reconcile(extraction, po_line, product, supplier_stats, TODAY)

    assert flag_codes(flags) == set()
    assert status == ReconciliationStatus.AUTO_APPROVED
