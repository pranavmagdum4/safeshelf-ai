from datetime import date

from app.models import Category, DocumentType, Product
from app.po_ingest import (
    StructuredExtraction,
    StructuredLine,
    match_line_to_product,
    parse_csv_to_lines,
    structured_to_parsed_po,
)

PRODUCTS = [
    Product(id=1, sku_code="AMUL-MILK-500", name="Taaza Toned Milk 500ml", brand="Amul", category=Category.DAIRY, default_shelf_life_days=4),
    Product(id=2, sku_code="AMUL-DAHI-400", name="Masti Dahi 400g", brand="Amul", category=Category.DAIRY, default_shelf_life_days=15),
    Product(id=4, sku_code="BRIT-BREAD-400", name="Whole Wheat Bread 400g", brand="Britannia", category=Category.BAKERY, default_shelf_life_days=6),
]


# --- parse_csv_to_lines ---

def test_csv_parses_clean_rows():
    csv_text = (
        "product,qty,batch,mfg_date,expiry_date\n"
        "Taaza Toned Milk 500ml,200,AMLK001,30/06/2026,04/07/2026\n"
        "Whole Wheat Bread 400g,150,BRD002,,\n"
    )
    lines, skipped = parse_csv_to_lines(csv_text)

    assert skipped == 0
    assert len(lines) == 2
    assert lines[0].product_text == "Taaza Toned Milk 500ml"
    assert lines[0].qty == 200
    assert lines[0].expected_mfg_date == date(2026, 6, 30)
    assert lines[0].expected_expiry_date == date(2026, 7, 4)
    assert lines[1].expected_mfg_date is None


def test_csv_skips_malformed_rows_without_crashing():
    csv_text = (
        "product,qty\n"
        "Taaza Toned Milk 500ml,200\n"
        ",100\n"  # missing product
        "Whole Wheat Bread 400g,not-a-number\n"  # unparseable qty
        "Whole Wheat Bread 400g,\n"  # missing qty entirely
    )
    lines, skipped = parse_csv_to_lines(csv_text)

    assert len(lines) == 1
    assert skipped == 3


def test_csv_empty_file_yields_no_lines_no_crash():
    lines, skipped = parse_csv_to_lines("")
    assert lines == []
    assert skipped == 0


def test_csv_parses_unit_cost_when_present():
    csv_text = (
        "product,qty,unit_cost\n"
        "Taaza Toned Milk 500ml,200,24.50\n"
        "Whole Wheat Bread 400g,150,\n"  # absent - normal, not a failure
    )
    lines, skipped = parse_csv_to_lines(csv_text)

    assert skipped == 0
    assert lines[0].unit_cost == 24.50
    assert lines[1].unit_cost is None


def test_csv_unparseable_unit_cost_yields_none_not_a_crash():
    csv_text = "product,qty,unit_cost\nTaaza Toned Milk 500ml,200,not-a-number\n"
    lines, skipped = parse_csv_to_lines(csv_text)

    assert skipped == 0
    assert lines[0].unit_cost is None


def test_csv_handles_tab_delimited_export():
    # Real-world "CSV" exports are frequently tab-delimited (e.g. copy-pasted
    # from Excel/Sheets) despite the .csv extension/name.
    csv_text = "product\tqty\nTaaza Toned Milk 500ml\t150\nWhole Wheat Bread 400g\t80\n"
    lines, skipped = parse_csv_to_lines(csv_text)

    assert skipped == 0
    assert len(lines) == 2
    assert lines[0].product_text == "Taaza Toned Milk 500ml"
    assert lines[0].qty == 150


# --- structured_to_parsed_po ---

def test_structured_output_maps_valid_lines():
    structured = StructuredExtraction(
        document_type=DocumentType.PO,
        po_number="PO-9001",
        supplier_name="Amul Distribution",
        expected_delivery_date=date(2026, 7, 10),
        lines=[
            StructuredLine(product_text="Taaza Toned Milk 500ml", qty=200, unit_cost=22.75, confidence=0.9),
        ],
        overall_confidence=0.9,
    )

    parsed = structured_to_parsed_po(structured, raw_response="{}")

    assert parsed.parse_failed is False
    assert parsed.po_number == "PO-9001"
    assert len(parsed.lines) == 1
    assert parsed.lines[0].qty == 200
    assert parsed.lines[0].unit_cost == 22.75
    assert parsed.lines_skipped == 0


def test_structured_output_maps_lines_with_no_stated_unit_cost():
    # POs almost never state a unit_cost - absence is normal, not a failure.
    structured = StructuredExtraction(
        document_type=DocumentType.PO,
        po_number="PO-9003",
        lines=[StructuredLine(product_text="Taaza Toned Milk 500ml", qty=200)],
        overall_confidence=0.9,
    )

    parsed = structured_to_parsed_po(structured)

    assert parsed.lines[0].unit_cost is None


def test_structured_output_skips_lines_missing_product_or_qty():
    structured = StructuredExtraction(
        document_type=DocumentType.PO,
        po_number="PO-9002",
        lines=[
            StructuredLine(product_text="Taaza Toned Milk 500ml", qty=200),
            StructuredLine(product_text="", qty=50),  # missing product text
            StructuredLine(product_text="Whole Wheat Bread 400g", qty=None),  # missing qty
        ],
        overall_confidence=0.7,
    )

    parsed = structured_to_parsed_po(structured)

    assert len(parsed.lines) == 1
    assert parsed.lines_skipped == 2
    assert parsed.parse_failed is False


# --- match_line_to_product ---

def test_match_exact():
    product_id, score = match_line_to_product("Taaza Toned Milk 500ml", PRODUCTS)
    assert product_id == 1
    assert score > 0.9


def test_match_fuzzy_typo_and_spacing():
    # SPEC.md's own example: a typo'd, reformatted product description
    product_id, score = match_line_to_product("Amul Tazza Milk 500 ML", PRODUCTS)
    assert product_id == 1
    assert score >= 0.6


def test_match_no_match_below_threshold():
    product_id, score = match_line_to_product("Completely Unrelated Item XYZ", PRODUCTS)
    assert product_id is None
    assert score < 0.6


def test_match_empty_text():
    product_id, score = match_line_to_product("", PRODUCTS)
    assert product_id is None
    assert score == 0.0
