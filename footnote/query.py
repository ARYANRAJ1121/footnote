"""Read a plain-English question: which concepts, which year, which ageing bucket."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

STOP = {
    "what", "whats", "how", "much", "many", "is", "are", "was", "were", "be", "been", "the", "a", "an",
    "of", "to", "for", "in", "on", "at", "as", "by", "and", "or", "with", "from", "has", "have", "had",
    "does", "did", "do", "company", "companys", "its", "it", "there", "value", "amount", "figure",
    "reported", "report", "year", "years", "end", "ended", "ending", "during", "fy", "me", "tell",
    "give", "show", "please", "than", "more", "this", "that", "which", "s", "as", "date", "balance",
    "sheet", "statement", "standalone", "consolidated", "march", "31", "31st", "rs", "inr", "rupee",
    "rupees", "lakh", "lakhs", "crore", "crores", "being", "currently", "still", "any",
    "money", "number", "about", "approximately", "exact", "exactly", "stand", "stood", "close",
    "hold", "held", "keep", "kept", "carry", "carried", "record", "recorded", "book", "booked", "post",
    "posted", "see", "i", "ii", "iii", "iv", "v", "vi", "get", "got", "list", "listed", "mention", "mentioned", "disclosed", "disclose", "they",
    "their", "our", "we", "firm", "business", "entity", "group", "can", "you", "find", "look", "up",
}

_PAYABLE = {"payable", "creditor", "supplier", "vendor"}
_OWED = {"payable", "due", "outstanding", "unpaid", "creditor"}
SYNONYMS: dict[str, set[str]] = {
    "supplier": _PAYABLE, "vendor": _PAYABLE, "creditor": _PAYABLE,
    "owe": _OWED, "owed": _OWED, "owing": _OWED, "due": _OWED, "outstanding": _OWED, "unpaid": _OWED,
    "payable": _OWED,
    "revenue": {"revenue", "sale", "turnover"}, "sale": {"revenue", "sale", "turnover"},
    "turnover": {"revenue", "sale", "turnover"}, "topline": {"revenue", "sale", "turnover"},
    "employee": {"employee", "staff", "salary", "wage", "personnel"},
    "staff": {"employee", "staff", "salary", "wage", "personnel"},
    "salary": {"employee", "staff", "salary", "wage", "personnel"},
    "msme": {"micro", "small", "msme"}, "micro": {"micro", "msme"}, "small": {"small", "msme"},
    "eps": {"earning", "per", "share"}, "debt": {"borrowing", "debt"},
    "borrowing": {"borrowing", "debt"}, "loan": {"borrowing", "loan"},
    "client": {"customer", "client"}, "customer": {"customer", "client"},
    "pat": {"profit"}, "earning": {"earning", "profit"},
    "inventory": {"inventory", "inventorie", "stock"}, "stock": {"inventory", "inventorie", "stock"},
    "receivable": {"receivable", "debtor"}, "debtor": {"receivable", "debtor"},
    "expense": {"expense", "expenditure", "cost"}, "cost": {"cost", "expense"},
}

PHRASES = [  # multi-word phrases rewritten before tokenising
    (r"\bnon[\s-]*current\b", " noncurrent "),
    (r"earnings?\s+per\s+(?:equity\s+)?share", " earning per share "),
    (r"cash\s+(?:and|&)\s+cash\s+equivalents?", " cash equivalent "),
    (r"\bnet\s+income\b", " net profit "),
    (r"\bprofit\s+after\s+tax\b", " net profit "),
]

BUCKETS = {
    "over_1y": re.compile(r"\b(?:more|longer|older|over|greater)\s+(?:than\s+)?(?:a|one|1)\s+years?\b|\bbeyond\s+(?:a|one|1)\s+years?\b|\b(?:1|one)\s*\+\s*years?\b", re.I),
    "under_1y": re.compile(r"\b(?:less|shorter)\s+than\s+(?:a|one|1)\s+years?\b|\bwithin\s+(?:a|one|1)\s+years?\b|\bunder\s+(?:a|one|1)\s+years?\b", re.I),
    "over_3y": re.compile(r"\b(?:more|longer|older|over|greater)\s+(?:than\s+)?(?:three|3)\s+years?\b", re.I),
    "1_2y": re.compile(r"\b1\s*(?:-|–|to)\s*2\s+years?\b", re.I),
    "2_3y": re.compile(r"\b2\s*(?:-|–|to)\s*3\s+years?\b", re.I),
}

# which column headers each bucket covers
BUCKET_COLUMNS = {
    "over_1y": re.compile(r"1\s*-\s*2|2\s*-\s*3|more than\s*3|>\s*3|above\s*3", re.I),
    "under_1y": re.compile(r"less than\s*1|<\s*1|0\s*-\s*1|up\s*to\s*1|upto\s*1|not due", re.I),
    "over_3y": re.compile(r"more than\s*3|>\s*3|above\s*3", re.I),
    "1_2y": re.compile(r"1\s*-\s*2", re.I),
    "2_3y": re.compile(r"2\s*-\s*3", re.I),
}
ANY_BUCKET_HEADER = re.compile(r"(?:less|more) than\s*\d|\d\s*-\s*\d\s*years?|not due", re.I)

BUCKET_LABEL = {
    "over_1y": "more than 1 year (1-2 yrs + 2-3 yrs + >3 yrs)",
    "under_1y": "less than 1 year",
    "over_3y": "more than 3 years",
    "1_2y": "1-2 years",
    "2_3y": "2-3 years",
}


def stem(w: str) -> str:
    w = w.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def terms(text: str) -> list[str]:
    t = text.lower().replace("’", "'").replace("'s", "")
    for pat, rep in PHRASES:
        t = re.sub(pat, rep, t)
    out = []
    for w in re.findall(r"[a-z]+", t):
        s = stem(w)
        if s in STOP or w in STOP or len(s) < 2:
            continue
        out.append(s)
    return out


@dataclass
class Query:
    text: str
    groups: list[set[str]] = field(default_factory=list)   # one set per concept
    words: list[str] = field(default_factory=list)
    year: int | None = None
    relative_year: int = 0          # -1 for "previous year"
    bucket: str | None = None
    wants_consolidated: bool = False
    wants_total: bool = False


def parse_query(q: str) -> Query:
    text = q.strip()
    low = text.lower()
    bucket = None
    for name in ("over_3y", "1_2y", "2_3y", "over_1y", "under_1y"):
        if BUCKETS[name].search(low):
            bucket = name
            break
    stripped = low
    for pat in BUCKETS.values():
        stripped = pat.sub(" ", stripped)

    year = None
    m = re.search(r"(20\d{2})\s*[-–/]\s*(\d{2,4})", stripped)
    if m:
        year = int(m.group(1)) + 1
    else:
        m = re.search(r"\bfy\s*'?(\d{2,4})\b", stripped)
        if m:
            y = int(m.group(1))
            year = y if y > 1000 else 2000 + y
        else:
            m = re.search(r"(20\d{2})", stripped)
            if m:
                year = int(m.group(1))
    rel = -1 if re.search(r"\b(previous|prior|last|preceding)\s+(financial\s+)?year\b", stripped) else 0
    stripped = re.sub(r"20\d{2}\s*[-–/]\s*\d{2,4}|\bfy\s*'?\d{2,4}\b|20\d{2}", " ", stripped)
    stripped = re.sub(r"\b(previous|prior|last|preceding|current|this)\s+(financial\s+)?year\b", " ", stripped)

    words = list(dict.fromkeys(terms(stripped)))
    groups = [SYNONYMS.get(w, set()) | {w} for w in words]
    return Query(
        text=text, groups=groups, words=words, year=year, relative_year=rel, bucket=bucket,
        wants_consolidated="consolidated" in low, wants_total="total" in words,
    )
