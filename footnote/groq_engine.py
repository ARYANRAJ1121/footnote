"""Groq (open-weight models, default openai/gpt-oss-120b) as the proposer.

Same contract as the Claude engine: the model only points at printed numbers and returns
JSON; engine.verify() checks every figure against the cited page and does all the maths.
"""
from __future__ import annotations

import json
import os
import re
import time

from groq import Groq, RateLimitError
from pydantic import ValidationError

from .claude_engine import SYSTEM, ClaudeAnswer, _render, _retrieve
from .document import DocIndex
from .engine import Component, Proposal
from .query import Query

MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
FALLBACK_MODEL = os.environ.get("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b")
MAX_CONTEXT_CHARS = 16_000   # keeps a request inside Groq free-tier token-per-minute limits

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
        block = _render(idx, n, raw_limit=1200)
        if used + len(block) > MAX_CONTEXT_CHARS and chunks:
            break
        chunks.append(block[: MAX_CONTEXT_CHARS - used])
        used += len(chunks[-1])

    client = Groq(max_retries=2)  # reads GROQ_API_KEY
    messages = [
        {"role": "system", "content": SYSTEM + "\n\n" + SCHEMA_HINT},
        {"role": "user", "content": f"Filing: {idx.title}\n\n" + "\n".join(chunks) + f"\n\nQuestion: {q.text}"},
    ]
    waited, model = 0.0, MODEL
    while True:
        try:
            extra = {"reasoning_effort": os.environ.get("GROQ_REASONING", "low")} if "gpt-oss" in model else {}
            resp = client.chat.completions.create(model=model, temperature=0, response_format={"type": "json_object"},
                                                  messages=messages, **extra)
            break
        except RateLimitError as e:
            if "per day" in str(e) and FALLBACK_MODEL and model != FALLBACK_MODEL:
                model = FALLBACK_MODEL        # daily quota used up: switch to a model with its own quota
                continue
            # Free tier = tokens per minute. Groq says how long to wait ("try again in 12.3s"); honour it.
            m = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(e))
            delay = (int(m.group(1) or 0) * 60 + float(m.group(2)) + 0.5) if m else 15.0
            if waited + delay > float(os.environ.get("GROQ_MAX_WAIT", "180")):
                raise
            time.sleep(delay)
            waited += delay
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
        explanation=a.explanation + f" (model: {model}; pages read: {', '.join(map(str, pages[:len(chunks)]))})",
    )
