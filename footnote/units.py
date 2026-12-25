"""Units and Indian-format numbers.

The whole point of this module: a table that says "Rs. in lakhs" and prints
15.05 means Rs 15,05,000, not Rs 15.05. Everything that turns printed text into
rupees goes through here, and nothing else does arithmetic on money.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# --------------------------------------------------------------------------- units

MULTIPLIERS: dict[str, int] = {
    "rupees": 1,
    "thousand": 1_000,
    "lakh": 1_00_000,
    "million": 10_00_000,
    "crore": 1_00_00_000,
    "billion": 1_00_00_00_000,
}

UNIT_LABEL = {
    "rupees": "₹",
    "thousand": "₹ thousand",
    "lakh": "₹ lakh",
    "million": "₹ million",
    "crore": "₹ crore",
    "billion": "₹ billion",
}

# PDFs often render the rupee glyph as a backtick or "Rs" / "INR".
_CUR = r"(?:₹|`|rs\.?|inr|rupees?)"
_UNIT_WORD = (
    r"(?P<u>lakhs?|lacs?|lakh|crores?|cr\b\.?|millions?|mn\b|billions?|bn\b|thousands?|'000s?|000s)"
)
_UNIT_PATTERNS = [
    # (Amount in Rs. Lac) / (Amount in ₹ crore) / All amounts in INR lakhs
    re.compile(r"amounts?\s+(?:are\s+)?in\s+" + _CUR + r"\s*" + _UNIT_WORD, re.I),
    # (₹ in lakhs) / (Rs. in Crores) / Rs in million
    re.compile(_CUR + r"\s*(?:in\s+)?" + _UNIT_WORD, re.I),
    # (in lakhs) / (in ₹ lakhs) / figures in crores
    re.compile(r"\bin\s+(?:" + _CUR + r"\s*)?" + _UNIT_WORD, re.I),
]


def _unit_key(word: str) -> str | None:
    w = word.lower().strip(". ")
    if w.startswith(("lakh", "lac")):
        return "lakh"
    if w.startswith(("crore", "cr")):
        return "crore"
    if w.startswith(("million", "mn")):
        return "million"
    if w.startswith(("billion", "bn")):
        return "billion"
    if w.startswith(("thousand", "'000", "000")):
        return "thousand"
    return None


@dataclass
class UnitStatement:
    unit: str          # key into MULTIPLIERS
    text: str          # exactly as printed, e.g. "Amount in Rs. Lac"
    start: int = 0     # char offset within the text it was found in


def find_unit_statements(text: str) -> list[UnitStatement]:
    """Every unit statement in a piece of text, in reading order."""
    found: dict[int, UnitStatement] = {}
    for pat in _UNIT_PATTERNS:
        for m in pat.finditer(text):
            key = _unit_key(m.group("u"))
            if not key:
                continue
            # skip narrative money like "Rs. 1,500 Lac" (a number between currency and unit)
            if re.search(r"\d", m.group(0)):
                continue
            # keep the widest match at a position
            if any(abs(m.start() - s) < 12 for s in found):
                continue
            found[m.start()] = UnitStatement(key, " ".join(m.group(0).split()), m.start())
    return [found[k] for k in sorted(found)]


PER_SHARE = re.compile(r"per\s+(?:equity\s+)?share|\beps\b|face\s+value|nominal\s+value|dividend\s+per", re.I)
PERCENT = re.compile(r"%|percent|ratio|\bmargin\b", re.I)


def row_unit_override(label: str, context: str = "") -> tuple[str, str] | None:
    """Rows that are NOT in the table's money unit even though the page says so.

    Earnings per share is printed in plain rupees on a page headed "Rs. in lakhs".
    Returns (unit_key, reason) or None.
    """
    blob = f"{context} {label}"
    if PER_SHARE.search(blob):
        return "rupees", "per-share figure: printed in plain ₹, the page's lakh unit does not apply"
    return None


# ------------------------------------------------------------------------ numbers

_NUM_RE = re.compile(r"\(?-?\s?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?\)?|\(?-?\s?\d+(?:\.\d+)?\)?")
_NIL = {"-", "–", "—", "nil", "—-", "--", ""}


def parse_number(text: str | None) -> Decimal | None:
    """'1,13,667.82' -> 113667.82, '(9,369.20)' -> -9369.20, '-' -> 0. None if not numeric."""
    if text is None:
        return None
    t = text.strip().replace("\u2212", "-").replace(" ", "")
    if t.lower() in _NIL:
        return Decimal(0) if t else None
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    if t.startswith("-"):
        neg, t = True, t[1:]
    t = t.replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", t):
        return None
    try:
        v = Decimal(t)
    except InvalidOperation:
        return None
    return -v if neg else v


def is_numeric_cell(text: str | None) -> bool:
    if text is None:
        return False
    t = text.strip()
    return bool(t) and parse_number(t) is not None


def numbers_in_text(text: str) -> set[Decimal]:
    """All numbers printed in some text, normalised, for the 'is it really on the page' check."""
    out: set[Decimal] = set()
    for m in _NUM_RE.finditer(text):
        v = parse_number(m.group(0))
        if v is not None:
            out.add(abs(v))
    return out


# --------------------------------------------------------------------- formatting

def group_indian(n: Decimal | int, decimals: int = 0) -> str:
    """12345678 -> '1,23,45,678' (Indian digit grouping)."""
    q = Decimal(n).quantize(Decimal(1) if decimals == 0 else Decimal(1).scaleb(-decimals))
    neg = q < 0
    s = f"{abs(q):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    out = whole + (("." + frac) if frac else "")
    return ("-" if neg else "") + out


def to_rupees(value: Decimal, unit: str) -> Decimal:
    return value * MULTIPLIERS[unit]


def humanize_rupees(rupees: Decimal) -> str:
    """Rs 6973000 -> '₹69.73 lakh'; Rs 11366782000 -> '₹1,136.68 crore'."""
    a = abs(rupees)
    sign = "-" if rupees < 0 else ""
    if a >= MULTIPLIERS["crore"]:
        return f"{sign}₹{group_indian(a / MULTIPLIERS['crore'], 2)} crore"
    if a >= MULTIPLIERS["lakh"]:
        return f"{sign}₹{group_indian(a / MULTIPLIERS['lakh'], 2)} lakh"
    if a == a.to_integral_value():
        return f"{sign}₹{group_indian(a)}"
    return f"{sign}₹{group_indian(a, 2)}"


def full_rupees(rupees: Decimal) -> str:
    dec = 0 if rupees == rupees.to_integral_value() else 2
    return ("-" if rupees < 0 else "") + "₹" + group_indian(abs(rupees), dec)
