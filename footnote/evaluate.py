"""Score the engine against hand-checked answers."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from .document import DocIndex
from .engine import ask


def load_questions(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def grade(expected: dict, answer: dict) -> tuple[bool, str]:
    if expected["expect"] == "unsure":
        ok = answer["status"] == "unsure"
        return ok, "correctly said 'I'm not sure'" if ok else f"answered {answer['headline']} for an unanswerable question"
    if answer["status"] != "verified":
        return False, f"said unsure: {answer.get('reason') or ''}"[:160]
    if Decimal(answer["value_rupees"]) != Decimal(expected["rupees"]):
        return False, f"got {answer['value_full']}, expected ₹{expected['rupees']}"
    if expected.get("pages") and answer["page"] not in expected["pages"]:
        return False, f"right value but cited page {answer['page']}, expected one of {expected['pages']}"
    return True, f"{answer['value_full']} on p.{answer['page']}"


def run(idx: DocIndex, qfile: Path, engine: str = "auto") -> dict:
    spec = load_questions(qfile)
    rows = []
    for q in spec["questions"]:
        a = ask(idx, q["question"], engine=engine).to_dict()
        ok, detail = grade(q, a)
        rows.append({"id": q["id"], "question": q["question"], "expect": q["expect"],
                     "expected_printed": q.get("printed"), "expected_unit": q.get("unit"),
                     "expected_rupees": q.get("rupees"), "why": q.get("why"),
                     "passed": ok, "detail": detail, "answer": a})
    passed = sum(r["passed"] for r in rows)
    return {"document": idx.id, "engine": engine, "passed": passed, "total": len(rows),
            "score": round(100 * passed / len(rows), 1), "results": rows}
