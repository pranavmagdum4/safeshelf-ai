from datetime import date

from app.gs1 import FNC1, parse_gs1


def test_parse_gs1_full_string_all_three_ais():
    # (01) GTIN-14, (17) expiry 2026-12-31, (10) batch "ABC123" - batch last,
    # so no FNC1 separator is needed.
    digits = "01" + "00614141007349" + "17" + "261231" + "10" + "ABC123"
    result = parse_gs1(digits)
    assert result == {
        "gtin": "00614141007349",
        "expiry_date": date(2026, 12, 31),
        "batch": "ABC123",
    }


def test_parse_gs1_expiry_only():
    digits = "17" + "261231"
    result = parse_gs1(digits)
    assert result == {"expiry_date": date(2026, 12, 31)}


def test_parse_gs1_day_00_expiry_means_last_day_of_month():
    # 2026 is not a leap year, so Feb's last day is the 28th.
    digits = "17" + "260200"
    result = parse_gs1(digits)
    assert result == {"expiry_date": date(2026, 2, 28)}


def test_parse_gs1_day_00_expiry_handles_december_rollover():
    digits = "17" + "261200"
    result = parse_gs1(digits)
    assert result == {"expiry_date": date(2026, 12, 31)}


def test_parse_gs1_batch_with_fnc1_separator_before_another_ai():
    # Batch is NOT last here, so it must be FNC1-terminated for the next
    # AI (17) to parse correctly instead of being swallowed into the batch.
    digits = "10" + "ABC123" + FNC1 + "17" + "261231"
    result = parse_gs1(digits)
    assert result == {"batch": "ABC123", "expiry_date": date(2026, 12, 31)}


def test_parse_gs1_garbage_input_returns_empty_result():
    assert parse_gs1("not a barcode at all") == {}
    assert parse_gs1("") == {}
    assert parse_gs1("99999999") == {}  # unrecognized AI "99"


def test_parse_gs1_truncated_fixed_length_value_stops_without_crashing():
    # AI 01 promises 14 digits but only 5 are present.
    assert parse_gs1("0112345") == {}


def test_parse_gs1_non_digit_gtin_value_is_not_stored():
    digits = "01" + "0061414100734X" + "17" + "261231"
    result = parse_gs1(digits)
    assert "gtin" not in result
    assert result["expiry_date"] == date(2026, 12, 31)


def test_parse_gs1_invalid_month_is_ignored():
    digits = "17" + "261331"  # month 13 doesn't exist
    assert parse_gs1(digits) == {}
