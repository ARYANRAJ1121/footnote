"""Claude as the proposer: read a few retrieved pages, return structured JSON.

Claude only *points* at printed numbers (exact text, page, row, column, the unit
statement it saw). It never converts units or adds things up; engine.verify() does
that in code and rejects anything it can't find on the cited page.
"""
from __future__ import annotations

import math
import os
from collections import Counter
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from .document import DocIndex
from .engine import Component, Proposal, table_engine
from .query import Query, terms

MODEL = os.environ.get("FOOTNOTE_MODEL", "claude-opus-5-6")

SYSTEM = """You read Indian company annual reports and answer one numeric question using ONLY the pages provided.

Rules:
- Each page starts with a marker like "=== PDF PAGE 182 (printed page 180) ===". `page` must be that PDF PAGE number.
- `value_text` must be copied character-for-character from the page (e.g. "3,079.90", "(9,369.20)"). Never compute, round or convert a number.
- If the answer needs several printed figures added up (e.g. "more than a year" = the 1-2 years, 2-3 years and more-than-3-years ageing buckets), list each printed figure as a component and set operation to "sum". Do not add them yourself.
- `unit` is the unit the PAGE states for that table (e.g. "(Amount in Rs. Lac)" -> "lakh", "₹ in crores" -> "crore"). Copy the statement into `unit_text_on_page`. Per-share figures (EPS, dividend per share, face value) are in plain rupees -> "rupees".
- Prefer standalone statements unless the question says consolidated. Prefer the most recent year unless another is asked for.
- If the pages do not contain the figure, set answerable=false. Do not guess. Saying you are not sure is a correct answer."""


class ClaudeComponent(BaseModel):
    value_text: str = Field(description="The number exactly as printed on the page")
    row_label: str
    column_header: str


class ClaudeAnswer(BaseModel):
    answerable: bool
    page: int = Field(description="PDF page number from the page marker")
    components: list[ClaudeComponent]
    operation: Literal["single", "sum", "difference"]
    unit: Literal["rupees", "thousand", "lakh", "million", "crore", "billion"]
    unit_text_on_page: str
    explanation: str = Field(description="One or two sentences: where the figure is and why it answers the question")


def _retrieve(idx: DocIndex, q: Query, k: int = 5) -> list[int]:
    """BM25 over page text with the expanded query, plus the table engine's best pages."""
    docs = [Counter(terms(p.text)) for p in idx.pages]
    N = len(docs)
    avg = sum(sum(d.values()) for d in docs) / max(N, 1)
    qterms = set().union(*q.groups) if q.groups else set()
    df = {t: sum(1 for d in docs if t in d) for t in qterms}
    scores = []
    for i, d in enumerate(docs):
        dl = sum(d.values()) or 1
        s = 0.0
        for t in qterms:
            if t not in d:
                continue
            idf = math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5))
            tf = d[t]
            s += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * dl / avg))
        sec = idx.pages[i].section
        if sec == "consolidated" and not q.wants_consolidated:
            s *= 0.7
        scores.append((s, i + 1))
    scores.sort(reverse=True)
    pages = [p for _, p in scores[:k]]
    hint = table_engine(idx, q)
    if hint.page and hint.page not in pages:
        pages = [hint.page] + pages[: k - 1]
    for a in hint.alternatives[:2]:
        if a["page"] not in pages:
            pages.append(a["page"])
    return pages


def _render(idx: DocIndex, n: int) -> str:
    p = idx.page(n)
    units = "; ".join(u["text"] for u in p.units) or "none found on this page"
    return f"=== PDF PAGE {n} (printed page {p.label}, {p.section}) ===\nUnit statements on this page: {units}\n{p.text.strip()}\n"


def claude_engine(idx: DocIndex, q: Query) -> Proposal:
    pages = _retrieve(idx, q)
    context = "\n".join(_render(idx, n) for n in pages)
    client = anthropic.Anthropic()
    resp = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SYSTEM,
        messages=[{
            "role": "user",
            "content": f"Filing: {idx.title}\n\n{context}\n\nQuestion: {q.text}",
        }],
        output_format=ClaudeAnswer,
    )
    if resp.stop_reason != "end_turn" or resp.parsed_output is None:
        return Proposal(engine="claude", answerable=False,
                        explanation=f"Claude did not return a usable answer (stop_reason={resp.stop_reason}).")
    a: ClaudeAnswer = resp.parsed_output
    if not a.answerable or not a.components:
        return Proposal(engine="claude", answerable=False, explanation=a.explanation)
    unit_reason = None
    if a.unit == "rupees":
        unit_reason = "Claude read this as a per-share / plain-rupee figure"
    return Proposal(
        engine="claude", answerable=True, page=a.page,
        components=[Component(value_text=c.value_text, row_label=c.row_label, column=c.column_header) for c in a.components],
        operation=a.operation, unit=a.unit, unit_text=a.unit_text_on_page, unit_reason=unit_reason,
        explanation=a.explanation + f" (pages read: {', '.join(map(str, pages))})",
    )
