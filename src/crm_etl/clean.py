"""Field-level cleaners.

Every cleaner is a pure function that returns ``(value, issues)``:
``value`` is the cleaned value or ``None`` when nothing usable is left, and
``issues`` is a list of short issue codes describing what was wrong or fixed.
The callers decide whether an issue is fatal (quarantine the record) or only
worth logging (keep the record, write a row to ``dq_issues``).
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Tuple

Issues = List[str]

# ---------------------------------------------------------------- text / names

_WS = re.compile(r"\s+")


def clean_text(raw: Optional[str]) -> Tuple[Optional[str], Issues]:
    """Trim and collapse whitespace. Blank becomes None."""
    s = _WS.sub(" ", (raw or "").strip())
    return (s or None), []


def clean_name(raw: Optional[str]) -> Tuple[Optional[str], Issues]:
    """Fix ALL-CAPS / all-lower names; leave mixed case (McDonald, de Silva) alone."""
    s, _ = clean_text(raw)
    if s is None:
        return None, ["missing"]
    if s.isupper() or s.islower():
        return s.title(), ["casing_fixed"]
    return s, []


# ---------------------------------------------------------------------- email

# Pragmatic, not RFC 5322: one @, no spaces, a dot in the domain, 2+ letter TLD.
_EMAIL = re.compile(r"^[a-z0-9._%+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")


def clean_email(raw: Optional[str]) -> Tuple[Optional[str], Issues]:
    s = (raw or "").strip()
    if not s:
        return None, ["email_missing"]
    issues: Issues = []
    if s != raw:
        issues.append("email_padded")
    lowered = s.lower()
    if lowered != s:
        issues.append("email_case_fixed")
    if not _EMAIL.match(lowered):
        return None, ["email_invalid"]
    return lowered, issues


# ---------------------------------------------------------------------- phone

_NANP = re.compile(r"^\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}$")
_PLACEHOLDER_DIGITS = {"12345", "123456", "1234567890", "0000000000", "9999999999"}


def clean_phone(raw: Optional[str], country_code: Optional[str] = None) -> Tuple[Optional[str], Issues]:
    """Normalise to E.164 (+<country><number>).

    * ``+91 98...``           -> ``+9198...``
    * ``(885) 555-6147``      -> ``+18855556147`` (NANP format => +1)
    * ``12345`` / too short   -> None, ``phone_placeholder`` / ``phone_invalid``
    A +1 number on a non-US lead is kept but flagged ``phone_country_mismatch``.
    """
    s = (raw or "").strip()
    if not s:
        return None, ["phone_missing"]
    digits = re.sub(r"\D", "", s)
    if digits in _PLACEHOLDER_DIGITS:
        return None, ["phone_placeholder"]
    if s.startswith("+"):
        e164 = "+" + digits
    elif _NANP.match(s):
        e164 = "+1" + digits
    elif s.startswith("00"):
        e164 = "+" + digits[2:]
    else:
        return None, ["phone_invalid"]
    if not 10 <= len(e164) - 1 <= 15:  # E.164: '+' then 10..15 digits
        return None, ["phone_invalid"]
    issues: Issues = []
    if e164.startswith("+1") and country_code and country_code != "US":
        issues.append("phone_country_mismatch")
    if e164.startswith("+91") and country_code and country_code != "IN":
        issues.append("phone_country_mismatch")
    return e164, issues


# -------------------------------------------------------------------- country

COUNTRY_ALIASES = {
    "in": "IN", "ind": "IN", "india": "IN",
    "us": "US", "usa": "US", "u.s.": "US", "u.s.a.": "US", "united states": "US",
    "united states of america": "US", "america": "US",
    "uk": "GB", "gb": "GB", "u.k.": "GB", "united kingdom": "GB", "great britain": "GB",
    "england": "GB",
    "de": "DE", "germany": "DE", "deutschland": "DE",
    "ae": "AE", "uae": "AE", "u.a.e.": "AE", "united arab emirates": "AE",
}
COUNTRY_NAMES = {
    "IN": "India", "US": "United States", "GB": "United Kingdom",
    "DE": "Germany", "AE": "United Arab Emirates",
}


def clean_country(raw: Optional[str]) -> Tuple[Optional[str], Issues]:
    """Map the many spellings to an ISO-3166 alpha-2 code."""
    s, _ = clean_text(raw)
    if s is None:
        return None, ["country_missing"]
    code = COUNTRY_ALIASES.get(s.lower())
    if code is None:
        return None, ["country_unknown"]
    return code, ([] if s == COUNTRY_NAMES[code] else ["country_standardised"])


# ---------------------------------------------------------------------- enums

def clean_enum(raw: Optional[str], allowed: dict) -> Tuple[Optional[str], Issues]:
    """Case-insensitive lookup. ``allowed`` maps lower-case key -> canonical value."""
    s, _ = clean_text(raw)
    if s is None:
        return None, ["missing"]
    canonical = allowed.get(s.lower())
    if canonical is None:
        return None, ["invalid_value"]
    return canonical, ([] if canonical == s else ["casing_fixed"])


# --------------------------------------------------------------------- dates

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y")


def parse_date(raw: Optional[str]) -> Tuple[Optional[dt.date], Issues]:
    """Accept ISO, DD/MM/YYYY and DD-Mon-YYYY.

    Slash dates are read as DD/MM (day first). The data never has a first part
    > 12 in a second slot, so we cannot prove it from the data; the assumption
    is recorded in docs/decisions.md and flagged per value as ``date_ambiguous``
    when both parts are <= 12.
    """
    s = (raw or "").strip()
    if not s:
        return None, ["date_missing"]
    for fmt in DATE_FORMATS:
        try:
            value = dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
        issues: Issues = []
        if fmt != "%Y-%m-%d":
            issues.append("date_format_fixed")
        if fmt == "%d/%m/%Y":
            day, month = int(s[:2]), int(s[3:5])
            if day <= 12 and month <= 12 and day != month:
                issues.append("date_ambiguous")
        return value, issues
    return None, ["date_unparseable"]


# ------------------------------------------------------------------- numbers

def clean_amount(raw: Optional[str]) -> Tuple[Optional[float], Issues]:
    """'$48,000' / '48000' / ' 48,000.50 ' -> 48000.0. Must be > 0."""
    s = (raw or "").strip()
    if not s:
        return None, ["amount_missing"]
    stripped = s.replace("$", "").replace(",", "").replace(" ", "")
    try:
        value = Decimal(stripped)
    except InvalidOperation:
        return None, ["amount_invalid"]
    if value <= 0:
        return None, ["amount_non_positive"]
    return float(value), ([] if stripped == s else ["amount_format_fixed"])


def clean_int(raw: Optional[str]) -> Tuple[Optional[int], Issues]:
    s = (raw or "").strip().replace(",", "")
    if not s:
        return None, ["missing"]
    if not s.isdigit() or int(s) <= 0:
        return None, ["invalid_value"]
    return int(s), []
