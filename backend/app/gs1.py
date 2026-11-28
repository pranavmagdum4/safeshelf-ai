"""GS1-128 Application Identifier parsing (Phase 13, no-label fallback ladder).

Pure and DB/IO-free: turns the raw element string a barcode scanner (or a
VLM reading one) would decode into a plain dict of gtin / expiry_date /
batch. Deliberately narrow to the three AIs SafeShelf cares about - full
GS1 DataMatrix / pharma serialization is an explicit v1 non-goal.
"""

from datetime import date, timedelta
from typing import Optional

GTIN_AI = "01"
EXPIRY_AI = "17"
BATCH_AI = "10"

# Fixed value lengths per the GS1 General Specifications for the AIs we
# support. AI 10 (batch/lot) is deliberately absent here - it's variable
# length and terminated by FNC1 or end-of-string instead.
_FIXED_LENGTH = {GTIN_AI: 14, EXPIRY_AI: 6}

# A barcode scanner decodes the encoded FNC1 character (used to terminate a
# variable-length field when it isn't the last element) to the ASCII Group
# Separator, 0x1D. That's the same character we expect here.
FNC1 = "\x1d"


def _parse_ai17_date(yymmdd: str) -> Optional[date]:
    if len(yymmdd) != 6 or not yymmdd.isdigit():
        return None
    year = 2000 + int(yymmdd[0:2])
    month = int(yymmdd[2:4])
    day = int(yymmdd[4:6])
    if not (1 <= month <= 12):
        return None
    if day == 0:
        # AI 17 rule: day "00" means "last day of this month".
        first_of_next_month = date(year + (month // 12), (month % 12) + 1, 1)
        return first_of_next_month - timedelta(days=1)
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_gs1(digits: str) -> dict:
    """Parses AI 01 (GTIN-14), AI 17 (expiry, YYMMDD), AI 10 (batch/lot) out
    of a raw GS1 element string, e.g. "0100614141007349172612311 0ABC123"
    (batch last, no separator needed) or "10ABC123<FNC1>17261231" (batch
    followed by another AI, FNC1-terminated).

    Never raises. Any unrecognized AI, truncated fixed-length value, or
    otherwise malformed input simply stops parsing at that point and returns
    whatever was already found - possibly an empty dict. A garbled barcode
    read must degrade gracefully, not crash the scan endpoint.
    """
    result: dict = {}
    i, n = 0, len(digits)

    while i + 2 <= n:
        ai = digits[i : i + 2]
        if not ai.isdigit():
            break
        i += 2

        if ai in _FIXED_LENGTH:
            length = _FIXED_LENGTH[ai]
            value = digits[i : i + length]
            if len(value) < length:
                break
            i += length
            if ai == GTIN_AI:
                if value.isdigit():
                    result["gtin"] = value
            elif ai == EXPIRY_AI:
                parsed = _parse_ai17_date(value)
                if parsed is not None:
                    result["expiry_date"] = parsed
        elif ai == BATCH_AI:
            end = digits.find(FNC1, i)
            if end == -1:
                value, i = digits[i:], n
            else:
                value, i = digits[i:end], end + 1
            if value:
                result["batch"] = value
        else:
            # Unknown AI - its length isn't known, so parsing further isn't safe.
            break

    return result
