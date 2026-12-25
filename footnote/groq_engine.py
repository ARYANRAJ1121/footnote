"""Groq (open-weight Llama models) as the proposer.

Same contract as the Claude engine: the model only points at printed numbers and returns
JSON; engine.verify() checks every figure against the cited page and does all the maths.
"""
from __future__ import annotations

import json
import os

from groq import Groq
from pydantic import ValidationError

from .claude_engine import SYSTEM, ClaudeAnswer, _render, _retrieve
from .document import DocIndex
from .engine import Component, Proposal
from .query import Query

MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
MAX_CONTEXT_CHARS = 18_000   # keeps a request inside Groq free-tier token-per-minute limits

SCHEMA_HINT = """Reply with ONLY a JSON object of this shape:
{"answerable": true|false,
 "page": <PDF page number>,
 "components": [{"value_text": "<number exactly as printed>", "row_label": "...", "column_header": "..."}],
 "operation": "single"|"sum"|"difference",
 "unit": "rupees"|"thousand"|"lakh"|"million"|"crore"|"billion",
 "unit_text_on_page": "<unit statement copied from the page>",
 "explanation": "<one or two sentences>"}"""


def groq_engine(idx: DocIndex, q: Query) -> Proposal:
    pages = _retrieve(idx, q, k=4)
    chunks, used = [], 0
    for n in pages:
        block = _render(idx, n)
        if used + len(block) > MAX_CONTEXT_CHARS and chunks:
            break
        chunks.append(block[: MAX_CONTEXT_CHARS - used])
        used += len(chunks[-1])

    client = Groq()  # reads GROQ_API_KEY
    resp = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": SYSTEM + "\n\n" + SCHEMA_HINT},
            {"role": "user", "content": f"Filing: {idx.title}\n\n" + "\n".join(chunks) + f"\n\nQuestion: {q.text}"},
        ],
    )
    raw = resp.choices[0].message.content or "{}"
    try:
        a = ClaudeAnswer.model_validate(json.loads(raw))
    except (json.JSONDecodeError, ValidationError) as e:
        return Proposal(engine="groq", answerable=False,
                        explanation=f"Groq returned JSON that didn't match the schema ({type(e).__name__}).")
    if not a.answerable or not a.components:
        return Proposal(engine="groq", answerable=False, explanation=a.explanation)
    return Proposal(
        engine="groq", answerable=True, page=a.page,
        components=[Component(value_text=c.value_text, row_label=c.row_label, column=c.column_header) for c in a.components],
        operation=a.operation, unit=a.unit, unit_text=a.unit_text_on_page,
        unit_reason="model read this as a per-share / plain-rupee figure" if a.unit == "rupees" else None,
        explanation=a.explanation + f" (model: {MODEL}; pages read: {', '.join(map(str, pages[:len(chunks)]))})",
    )
