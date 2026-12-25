"""Run the hand-checked test set and print a score.

    python eval/run_eval.py               # auto: Claude if credentials are set, else table engine
    python eval/run_eval.py --engine table
    python eval/run_eval.py --engine claude
    python eval/run_eval.py --engine groq
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from footnote.document import load_or_build  # noqa: E402
from footnote.evaluate import load_questions, run  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default="auto", choices=["auto", "table", "claude", "groq"])
    ap.add_argument("--questions", default=str(ROOT / "eval" / "questions.json"))
    args = ap.parse_args()

    spec = load_questions(Path(args.questions))
    idx = load_or_build(ROOT / spec["document"], ROOT / "data" / "index", title=spec.get("title"))
    report = run(idx, Path(args.questions), engine=args.engine)

    print(f"\nFootnote eval — {spec['title']}  (engine: {args.engine})\n")
    for r in report["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        a = r["answer"]
        got = a["headline"] if a["status"] == "verified" else "I'm not sure"
        tag = f"[{a['engine']}]" if a["engine"] != args.engine and args.engine != "auto" else ""
        print(f"  {mark}  {r['id']:<4} {r['question'][:62]:<62}  -> {got:<18} {r['detail']} {tag}")
    used = sorted({r["answer"]["engine"] for r in report["results"]})
    print(f"\n  Score: {report['passed']}/{report['total']}  ({report['score']}%)   engine(s) that answered: {', '.join(used)}\n")
    if args.engine in ("claude", "groq") and args.engine not in used:
        note = next((n for r in report["results"] for n in r["answer"]["notes"]), "no credentials found")
        print(f"  WARNING: '{args.engine}' did not run; every answer came from the fallback. {note}\n")
        return 2
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
