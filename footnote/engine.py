"""Answer one question about one filing, with proof, or say "I'm not sure".

Pipeline:  question -> propose (Claude or the table engine) -> verify (always code)
The proposer never does unit maths and is never trusted: the verifier re-reads the
cited page, checks every printed number is really there, checks the unit statement
that governs it, and recomputes the arithmetic. Any failed check -> "unsure".
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import asdict, dataclass, field
from decimal import Decimal

from .document import Cell, DocIndex
from .query import ANY_BUCKET_HEADER, BUCKET_COLUMNS, BUCKET_LABEL, Query, parse_query, terms
from .units import (
    MULTIPLIERS, UNIT_LABEL, full_rupees, group_indian, humanize_rupees, numbers_in_text,
    parse_number, row_unit_override, to_rupees,
)

MIN_COVERAGE = 0.75


# ------------------------------------------------------------------- data shapes

@dataclass
class Component:
    value_text: str
    row_label: str
    column: str
    bbox: list[float] | None = None


@dataclass
class Proposal:
    """What an engine thinks the answer is. Untrusted until verified."""
    engine: str
    answerable: bool
    page: int | None = None
    components: list[Component] = field(default_factory=list)
    operation: str = "single"           # single | sum | difference
    unit: str | None = None             # key into MULTIPLIERS
    unit_text: str | None = None
    unit_reason: str | None = None
    claimed_total: str | None = None    # only if the engine stated one; we recompute anyway
    explanation: str = ""
    score: float | None = None
    alternatives: list[dict] = field(default_factory=list)


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class Answer:
    status: str                          # verified | unsure
    question: str
    headline: str
    document_id: str
    engine: str
    value_rupees: str | None = None
    value_full: str | None = None
    printed_value: str | None = None
    unit: str | None = None
    unit_label: str | None = None
    unit_text: str | None = None
    multiplier: int | None = None
    page: int | None = None
    page_label: str | None = None
    page_size: list[float] | None = None
    section: str | None = None
    operation: str | None = None
    components: list[dict] = field(default_factory=list)
    conversion: str | None = None
    checks: list[dict] = field(default_factory=list)
    explanation: str = ""
    reason: str | None = None
    notes: list[str] = field(default_factory=list)
    latency_ms: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


# ------------------------------------------------------------------ table engine

def _year_target(q: Query, idx: DocIndex) -> int | None:
    periods = [c.period for c in idx.cells if c.period]
    latest = max(periods) if periods else None
    if q.year:
        return q.year
    if latest and q.relative_year:
        return latest + q.relative_year
    return latest


_GENERIC = {"total", "outstanding", "due", "amount", "balance", "net", "gross", "refer", "note", "i", "ii",
            "iii", "iv", "v", "vi", "vii", "including", "include", "for", "year"}


def _caption_heading(c: Cell) -> str:
    """A table caption is only trusted as a heading if it looks like one (short, not a footnote)."""
    cap = c.caption.strip()
    if not cap or cap.startswith("*") or len(terms(cap)) > 14 or len(re.findall(r"\d[\d,]*\.\d{2}", cap)) > 0:
        return ""
    return cap


def _label_terms(c: Cell) -> list[str]:
    if c.row_label == "Total":
        head = _caption_heading(c) or (c.context.split(" > ")[-1] if c.context else "")
        return terms(head) + ["total"]
    return terms(c.row_label)


def _score_row(q: Query, c: Cell) -> tuple[float, float, float]:
    """(score, coverage, precision) for the row a cell sits in."""
    is_total = c.row_label == "Total"
    label = set(_label_terms(c))
    ctx = set(terms(c.context))
    cap = set(terms(_caption_heading(c) if is_total else c.caption))
    col = set(terms(c.col_header))
    if not q.groups:
        return 0.0, 0.0, 0.0
    lw = 0.8 if is_total else 1.0          # a Total row's "label" is inferred, so trust it a bit less
    credit = 0.0
    label_hit = False
    for g in q.groups:
        if g & label:
            credit += lw
            label_hit = label_hit or g != {"total"}
        elif g & (ctx | cap):
            credit += 0.8
        elif g & col:
            credit += 0.5
    if not label_hit:                      # the row itself must be about the question
        return 0.0, 0.0, 0.0
    coverage = credit / len(q.groups)
    allq = set().union(*q.groups)
    precision = (len(label & allq) / len(label)) if label else 0.0
    if is_total:
        precision = coverage * 0.8
    score = coverage * 3 + precision
    if q.wants_consolidated:
        score += 0.4 if c.section == "consolidated" else -1.0
    else:
        score += 0.3 if c.section == "standalone" else (-1.0 if c.section == "consolidated" else 0)
    return score, coverage, precision


def _qualifiers(q: Query, c: Cell) -> set[str]:
    """Words in a row label that narrow it down and that the question never asked for."""
    allq = set().union(*q.groups) if q.groups else set()
    return {t for t in terms(c.row_label) if t not in allq and t not in _GENERIC and len(t) > 2}


def _pick_columns(q: Query, cells: list[Cell], year: int | None) -> tuple[list[Cell], float] | None:
    if q.bucket:
        rx = BUCKET_COLUMNS[q.bucket]
        picked = [c for c in cells if rx.search(c.col_header)]
        if not picked:
            return None
        if year and any(c.period and c.period != year for c in picked):
            picked = [c for c in picked if c.period == year]
            if not picked:
                return None
        seen, uniq = set(), []
        for c in picked:                       # one cell per bucket header
            if c.col_header not in seen:
                seen.add(c.col_header)
                uniq.append(c)
        return uniq, 0.5
    best_cell, best_cs = None, -9.0
    for c in cells:
        cs = 0.0
        if year and c.period:
            cs += 0.6 if c.period == year else -2.0
        if ANY_BUCKET_HEADER.search(c.col_header):
            cs -= 1.5
        if re.search(r"\btotal\b", c.col_header, re.I):
            cs += 0.2
        hdr = c.col_header.lower()
        if q.wants_consolidated and "standalone" in hdr or not q.wants_consolidated and "consolidated" in hdr:
            cs -= 3.0
        if parse_number(c.value_text) == 0:
            cs -= 0.8                          # a "-" is rarely the figure someone is asking for
        if cs > best_cs:
            best_cell, best_cs = c, cs
    return ([best_cell], best_cs) if best_cell is not None else None


NON_MONEY = re.compile(r"^\s*how\s+many\b|\bheadcount\b|\bnumber\s+of\s+(?:employees|shares|shareholders|units|projects|customers)\b"
                       r"|\b(?:percentage|percent|ratio|margin)\b|\bwho\b|\bwhen\b|\bwhere\b", re.I)


def table_engine(idx: DocIndex, q: Query) -> Proposal:
    if NON_MONEY.search(q.text):
        return Proposal(engine="table", answerable=False,
                        explanation="Footnote answers rupee amounts. This question asks for a count, ratio, name or date, so I won't force a rupee figure onto it.")
    year = _year_target(q, idx)
    rows: dict[tuple, list[Cell]] = {}
    for c in idx.cells:
        rows.setdefault((c.page, c.table, c.row), []).append(c)

    candidates = []
    for key, cells in rows.items():
        s, cov, prec = _score_row(q, cells[0])
        if cov <= 0:
            continue
        pick = _pick_columns(q, cells, year)
        if pick:
            candidates.append((s + pick[1], cov, prec, pick[0]))

    if not candidates:
        return Proposal(engine="table", answerable=False,
                        explanation="No table row in the filing matches the question.")
    candidates.sort(key=lambda x: (-x[0], x[3][0].page))
    score, cov, prec, cells = candidates[0]

    # The question is general ("owed to suppliers") but the best row is a narrower sub-row
    # ("...creditors other than micro and small enterprises"): use that table's Total row.
    best = cells[0]
    if best.row_label != "Total" and (_qualifiers(q, best) or q.wants_total):
        for cand in candidates[1:]:
            c0 = cand[3][0]
            if (c0.page, c0.table) == (best.page, best.table) and c0.row_label == "Total" and cand[1] >= MIN_COVERAGE:
                score, cov, prec, cells = cand
                break

    alts = [{"page": c[3][0].page, "row": c[3][0].row_label, "value": c[3][0].value_text,
             "score": round(c[0], 2)} for c in candidates[1:4] if c[3] is not cells]

    if cov < MIN_COVERAGE:
        c0 = cells[0]
        seen = set(_label_terms(c0)) | set(terms(c0.context + " " + c0.caption + " " + c0.col_header))
        missing = [w for w, g in zip(q.words, q.groups) if not (g & seen)]
        return Proposal(
            engine="table", answerable=False, score=round(score, 2), alternatives=alts,
            explanation=(f"Closest row was '{c0.row_label}' on page {c0.page}, but nothing there covers: "
                         f"{', '.join(missing) or 'the question'}."),
        )

    first = cells[0]
    title = _caption_heading(first) or first.context.split(" > ")[-1]
    comps = [Component(value_text=c.value_text,
                       row_label=c.row_label if c.row_label != "Total" else f"Total — {title[:70]}",
                       column=c.col_header, bbox=c.bbox) for c in cells]
    bucket_note = f" Ageing bucket: {BUCKET_LABEL[q.bucket]}." if q.bucket else ""
    return Proposal(
        engine="table", answerable=True, page=first.page, components=comps,
        operation="sum" if len(cells) > 1 else "single",
        unit=first.unit, unit_text=first.unit_text, unit_reason=first.unit_reason,
        explanation=(f"Matched row '{comps[0].row_label}' on page {first.page}"
                     f" (column{'s' if len(cells) > 1 else ''}: {', '.join(c.col_header for c in cells)}).{bucket_note}"),
        score=round(score, 2), alternatives=alts,
    )


# ---------------------------------------------------------------------- verifier

def _bbox_for(idx: DocIndex, page: int, value_text: str, label: str) -> list[float] | None:
    want = parse_number(value_text)
    best, best_s = None, -1.0
    lt = set(terms(label))
    for c in idx.cells:
        if c.page != page or parse_number(c.value_text) != want:
            continue
        s = len(lt & set(terms(c.row_label + " " + c.caption)))
        if s > best_s:
            best, best_s = c.bbox, s
    return best


def _norm_tokens(s: str) -> set[str]:
    s = s.lower().replace("–", "-")
    s = re.sub(r"(\d)\s*-\s*(\d)", r"\1to\2", s)          # "1-2 years" -> "1to2"
    return {t.rstrip("s") for t in re.findall(r"[a-z]+|\d+(?:to\d+)?", s)} - {"", "the", "of", "for", "from", "a"}


_KEY_WORDS = {"less", "more", "total", "noncurrent", "current", "disputed", "msme", "other"}


def _column_agrees(claimed: str, actual: str, period: int | None) -> bool:
    """Does the column the model named match the column the figure actually sits in?"""
    a_raw = re.sub(r"non[\s-]*current", "noncurrent", actual.lower())
    c_raw = re.sub(r"non[\s-]*current", "noncurrent", claimed.lower())
    a, c = _norm_tokens(a_raw), _norm_tokens(c_raw)
    if not c:
        return True
    years = {t for t in c if re.fullmatch(r"20\d\d", t)}
    if years and not (years & a) and not (period and str(period) in years):
        return False
    nums = {t for t in c if re.fullmatch(r"\d+(?:to\d+)?", t) and not re.fullmatch(r"20\d\d", t)}
    if not nums <= a:
        return False
    for w in _KEY_WORDS:
        if (w in c) != (w in a) and (w in c or w in {"less", "more"}):
            return False
    return True


def _row_agrees(claimed: str, cell) -> bool:
    c = set(terms(claimed))
    if not c or claimed.lower().startswith("total"):
        return True
    have = set(terms(cell.row_label + " " + cell.context + " " + cell.caption))
    return len(c & have) / len(c) >= 0.5


def verify(idx: DocIndex, p: Proposal) -> tuple[list[Check], Decimal | None]:
    checks: list[Check] = []
    if not p.page or p.page < 1 or p.page > idx.page_count:
        checks.append(Check("page_exists", False, f"Cited page {p.page} is not in this {idx.page_count}-page document."))
        return checks, None
    page = idx.page(p.page)
    on_page = numbers_in_text(page.text)

    # 1. every number really appears on the cited page
    values: list[Decimal] = []
    missing = []
    for comp in p.components:
        v = parse_number(comp.value_text)
        if v is None:
            missing.append(comp.value_text)
            continue
        values.append(v)
        if v != 0 and abs(v) not in on_page:
            missing.append(comp.value_text)
    if not p.components:
        checks.append(Check("figure_on_page", False, "No figure was proposed."))
    elif missing:
        checks.append(Check("figure_on_page", False,
                            f"{', '.join(missing)} does not appear anywhere on page {p.page}. Refusing to use a number I can't find."))
    else:
        checks.append(Check("figure_on_page", True,
                            f"{' and '.join(c.value_text for c in p.components)} found in the text of page {p.page} (printed page {page.label})."))

    # 2. the unit is stated on that page, and it is the unit we are converting with
    stated = {u["unit"] for u in page.units}
    per_share = p.unit == "rupees" and p.components and all(
        row_unit_override(c.row_label) or row_unit_override(c.column) for c in p.components) or (
        p.unit == "rupees" and p.unit_reason and p.engine == "table")
    if p.unit == "rupees" and per_share:
        checks.append(Check("unit_stated", True,
                            "Per-share row: printed in plain ₹, so the page's lakh/crore unit does not apply."))
    elif not page.units:
        checks.append(Check("unit_stated", False,
                            f"Page {p.page} has no unit statement (e.g. '₹ in lakhs'). Without it 15.05 could mean ₹15 or ₹15 lakh, so I won't guess."))
    elif p.unit not in stated:
        checks.append(Check("unit_stated", False,
                            f"Proposed unit '{p.unit}' but page {p.page} says: {'; '.join(u['text'] for u in page.units)}."))
    else:
        txt = next(u["text"] for u in page.units if u["unit"] == p.unit)
        checks.append(Check("unit_stated", True,
                            f"Page {p.page} states \"{txt}\" → 1 printed unit = ₹{group_indian(MULTIPLIERS[p.unit])}."))

    # 3. each figure sits in the row/column the engine says it does (catches misaligned columns)
    cell_problems, checked = [], 0
    for comp in p.components:
        v = parse_number(comp.value_text)
        if v is None or v == 0:
            continue
        cands = [c for c in idx.cells if c.page == p.page and parse_number(c.value_text) == v]
        if not cands:
            continue          # figure is in running text, not an indexed table: nothing to align against
        checked += 1
        if not any(_column_agrees(comp.column, c.col_header, c.period) and _row_agrees(comp.row_label, c) for c in cands):
            where = "; ".join(f"row '{c.row_label[:40]}', column '{c.col_header[-40:]}'" for c in cands[:2])
            cell_problems.append(f"{comp.value_text} was claimed under column '{comp.column[-40:]}', but on the page it sits at {where}")
    if cell_problems:
        checks.append(Check("cell_alignment", False, " ".join(cell_problems) + "."))
    elif checked:
        checks.append(Check("cell_alignment", True,
                            f"Each figure sits in the row and column claimed ({checked} checked against the extracted table)."))

    # 4. arithmetic is done here, never by the model
    total: Decimal | None = None
    if values and len(values) == len(p.components):
        if p.operation == "sum":
            total = sum(values, Decimal(0))
        elif p.operation == "difference" and len(values) == 2:
            total = values[0] - values[1]
        elif len(values) == 1:
            total = values[0]
        if total is None:
            checks.append(Check("arithmetic", False, f"Can't apply '{p.operation}' to {len(values)} figures."))
        elif p.claimed_total is not None:
            claimed = parse_number(p.claimed_total)
            ok = claimed is not None and abs(claimed - total) < Decimal("0.01")
            checks.append(Check("arithmetic", ok,
                                f"Recomputed {group_indian(total, 2)}; engine claimed {p.claimed_total}." if not ok
                                else f"Recomputed {group_indian(total, 2)}, matches the engine."))
        elif len(values) > 1:
            checks.append(Check("arithmetic", True,
                                f"{' + '.join(c.value_text for c in p.components)} = {group_indian(total, 2)} (computed in code)."))
    return checks, total


# ------------------------------------------------------------------ orchestrator

def claude_available() -> bool:
    """Claude proposes answers when credentials are configured (or FOOTNOTE_ENGINE=claude,
    e.g. after `ant auth login`, which the SDK picks up without an env var)."""
    forced = os.environ.get("FOOTNOTE_ENGINE", "").lower()
    if forced in ("table", "groq"):
        return False
    return forced == "claude" or bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                                      or os.environ.get("ANTHROPIC_PROFILE"))


def groq_available() -> bool:
    forced = os.environ.get("FOOTNOTE_ENGINE", "").lower()
    if forced in ("table", "claude"):
        return False
    return bool(os.environ.get("GROQ_API_KEY"))


def default_engine() -> str:
    if claude_available():
        return "claude"
    if groq_available():
        return "groq"
    return "table"


def scope_check(idx: DocIndex, q: Query, p: Proposal) -> Check | None:
    """Question-aware check: if the question names an ageing period ("more than a year"), the answer
    must use exactly the bucket columns that period covers in that table, no fewer and no more."""
    if not q.bucket or not p.page or not p.components:
        return None
    rx = BUCKET_COLUMNS[q.bucket]
    page_buckets = {c.col_header for c in idx.cells if c.page == p.page and ANY_BUCKET_HEADER.search(c.col_header)}
    if not page_buckets:
        return Check("question_scope", False,
                     f"The question asks about '{BUCKET_LABEL[q.bucket]}', but page {p.page} has no ageing table.")
    needed = {h for h in page_buckets if rx.search(h)}
    used = {c.column for c in p.components}
    def covers(h: str) -> bool:
        return any(_column_agrees(u_, h, None) for u_ in used)
    missing = sorted(h.split(" payment ")[-1] for h in needed if not covers(h))
    extra = sorted(u_ for u_ in used if not any(_column_agrees(u_, h, None) for h in needed))
    if missing or extra:
        bits = []
        if missing:
            bits.append(f"leaves out {', '.join(missing)}")
        if extra:
            bits.append(f"includes {', '.join(extra)}")
        return Check("question_scope", False,
                     f"'{BUCKET_LABEL[q.bucket]}' needs exactly {len(needed)} bucket(s); the answer " + " and ".join(bits) + ".")
    return Check("question_scope", True, f"Uses exactly the buckets that '{BUCKET_LABEL[q.bucket]}' covers.")


def ask(idx: DocIndex, question: str, engine: str = "auto") -> Answer:
    t0 = time.time()
    q = parse_query(question)
    notes: list[str] = []

    chosen = default_engine() if engine == "auto" else engine
    proposal: Proposal | None = None
    if chosen in ("claude", "groq"):
        try:
            if chosen == "claude":
                from .claude_engine import claude_engine as llm
            else:
                from .groq_engine import groq_engine as llm
            proposal = llm(idx, q)
        except Exception as e:  # network, auth, rate limit, schema: fall back, and say so
            detail = re.sub(r"org_[A-Za-z0-9]+", "org_x", str(e))[:320]
            notes.append(f"{chosen.title()} engine unavailable ({type(e).__name__}: {detail}); used the table engine instead.")
    if proposal is None:
        proposal = table_engine(idx, q)

    base = dict(question=question, document_id=idx.id, engine=proposal.engine, notes=notes,
                explanation=proposal.explanation)

    if not proposal.answerable:
        return Answer(status="unsure", headline="I'm not sure.",
                      reason=proposal.explanation or "The filing does not seem to contain this figure.",
                      latency_ms=int((time.time() - t0) * 1000), **base)

    for comp in proposal.components:
        if comp.bbox is None:
            comp.bbox = _bbox_for(idx, proposal.page, comp.value_text, comp.row_label)

    checks, total = verify(idx, proposal)
    sc = scope_check(idx, q, proposal)
    if sc:
        checks.append(sc)
    page = idx.page(proposal.page) if proposal.page and 0 < proposal.page <= idx.page_count else None
    common = dict(
        page=proposal.page, page_label=page.label if page else None,
        page_size=[page.width, page.height] if page else None, section=page.section if page else None,
        operation=proposal.operation, components=[asdict(c) for c in proposal.components],
        checks=[asdict(c) for c in checks], unit=proposal.unit, unit_text=proposal.unit_text,
    )
    failed = [c for c in checks if not c.passed]
    if failed or total is None or proposal.unit not in MULTIPLIERS:
        reason = " ".join(c.detail for c in failed) or "Could not settle the unit or the figure."
        return Answer(status="unsure", headline="I'm not sure.", reason=reason,
                      latency_ms=int((time.time() - t0) * 1000), **common, **base)

    mult = MULTIPLIERS[proposal.unit]
    rupees = to_rupees(total, proposal.unit)
    printed = group_indian(total, 2)
    if proposal.operation == "sum":
        lhs = f"({' + '.join(c.value_text for c in proposal.components)}) = {printed}"
    else:
        lhs = proposal.components[0].value_text
    unit_word = {"rupees": "₹", "thousand": "thousand", "lakh": "lakh", "million": "million",
                 "crore": "crore", "billion": "billion"}[proposal.unit]
    conversion = (f"{lhs} {unit_word} × ₹{group_indian(mult)} = {full_rupees(rupees)}"
                  if mult != 1 else f"{lhs} printed in plain ₹ = {full_rupees(rupees)}")
    return Answer(
        status="verified", headline=humanize_rupees(rupees), value_rupees=str(rupees),
        value_full=full_rupees(rupees), printed_value=printed, unit_label=UNIT_LABEL[proposal.unit],
        multiplier=mult, conversion=conversion,
        latency_ms=int((time.time() - t0) * 1000), **common, **base,
    )
