# Footnote¹

**Ask an annual report one question. Get the figure, the page it came from and the unit, with proof, or an honest "I'm not sure".**

![Footnote answering "How much is owed to suppliers for more than a year?"](docs/answer.jpg)

```
Q: How much is owed to suppliers for more than a year?

✓ VERIFIED   ₹69.73 lakh  (₹69,73,000)
  page       PDF page 182 · printed page 180 · standalone
  printed    45.87 + 7.70 + 16.16          (ageing buckets 1-2 yrs, 2-3 yrs, >3 yrs)
  unit       "Amount in Rs. Lac"           → 1 printed unit = ₹1,00,000
  conversion (45.87 + 7.70 + 16.16) = 69.73 lakh × ₹1,00,000 = ₹69,73,000
  checks     figure_on_page ✓   unit_stated ✓   arithmetic ✓
```

The number 69.73 is not printed anywhere in the 300-page report. It has to be built from three printed
figures, in the right unit. That is the whole problem in one question.

---

## Why this exists

AI gets financial filings wrong in three ways. Footnote has a check for each one.

| Failure | What it looks like | What Footnote does |
|---|---|---|
| **Misread units** | Table header says "₹ in lakhs", model reports 15.05 as ₹15.05 | Reads the unit statement that governs the table, converts **in code** (lakh, crore, million, thousand). Knows per-share rows (EPS) are plain ₹ even on a lakhs page. |
| **Made-up numbers** | A plausible figure that is in no table | Every figure must appear in the text of the page it cites. If it doesn't, the answer is rejected, whichever engine proposed it. |
| **No proof** | An answer with no source | Returns the PDF page, printed page label, row, column, unit statement and every check, plus the page image with the figure highlighted. |

If any check fails, the answer is **"I'm not sure"** and the reason, never a guess.

## How it works

```
 PDF ──► Extract ──────────► Locate (propose) ──────────► Verify (code) ──────► Answer / I'm not sure
         PyMuPDF:            Claude or Groq reads the top   figure on cited page?
         page text,          pages (tables as row::col=val) unit stated on that page?
         unit statements,    and returns structured JSON    figure in the row/column claimed?
         table cells + bbox  {page, printed figures,        all the buckets the question needs?
                             operation, unit}               arithmetic recomputed?
                             — or, with no key, a           per-share override justified?
                             deterministic table engine
```

- **The proposer never does arithmetic or unit conversion.** It only points at printed numbers. All maths happens in [`footnote/units.py`](footnote/units.py) and [`footnote/engine.py`](footnote/engine.py) with `Decimal`.
- **Three proposers, one verifier.**
  - `claude`: [`claude_engine.py`](footnote/claude_engine.py) retrieves pages (BM25 + table hits), asks Claude (`claude-opus-5-6`) for a structured answer via `messages.parse` and a Pydantic schema. Server-side refusal fallbacks are enabled.
  - `table`: [`engine.py`](footnote/engine.py) matches question concepts against every extracted table row (label, section heading, caption, column, year, ageing bucket). It runs offline in milliseconds, and it's what the site uses when no key is set.
  - `groq`: [`groq_engine.py`](footnote/groq_engine.py) does the same with an open-weight model on Groq (default `openai/gpt-oss-120b`) (JSON mode, schema-validated with Pydantic).
  - All of them go through the same `verify()`.
- **Pages are given to the model as tables, not jumbled text.** Each extracted table row is rendered as
  `row :: column = value`, so a model can't silently shift a figure into the next column.
- **Indian number formats** are handled throughout: `1,13,667.82`, `(9,369.20)` for negatives, `-` for nil, output in lakh/crore grouping (`₹11,36,67,82,000` = `₹1,136.68 crore`).

## Test set and score

Ten questions about the **Arvind SmartSpaces Ltd Annual Report 2023-24** (public, 300 pages,
[source PDF](https://www.arvindsmartspaces.com/wp-content/uploads/2024/06/ASL-Annual-Report-2023-24.pdf)).
Every expected answer was read off the PDF by hand. The set includes a **unit trap** (EPS is in plain ₹ on a
page headed "Amount in Rs. Lac") and a question the report **can't answer**. See [`eval/questions.json`](eval/questions.json).

```
$ python eval/run_eval.py --engine table

  PASS  Q1   How much is owed to suppliers for more than a year?        -> ₹69.73 lakh       ₹69,73,000 on p.182
  PASS  Q2   How much is owed to micro and small enterprises (MSME)?    -> ₹45.09 lakh       ₹45,09,000 on p.182
  PASS  Q3   What was revenue from contracts with customers in 2023-24? -> ₹150.78 crore     ₹1,50,77,87,000 on p.155
  PASS  Q4   What was the net profit for the year 2023-24?              -> ₹55.13 crore      ₹55,13,34,000 on p.155
  PASS  Q5   What are total assets as at March 31, 2024?                -> ₹1,136.68 crore   ₹11,36,67,82,000 on p.154
  PASS  Q6   What were cash and cash equivalents as at March 31, 2024?  -> ₹38.92 crore      ₹38,92,16,000 on p.154
  PASS  Q7   What were employee benefit expenses in 2022-23?            -> ₹18.76 crore      ₹18,75,54,000 on p.155
  PASS  Q8   How much did the company hold as advances from customers…  -> ₹406.56 crore     ₹4,06,55,63,000 on p.184
  PASS  Q9   What was basic earnings per share for 2023-24?             -> ₹12.17            ₹12.17 on p.191
  PASS  Q10  What was the company's revenue from its Dubai operations?  -> I'm not sure      correctly said 'I'm not sure'

  Score: 10/10  (100.0%)
```

A pass needs the exact rupee value **and** a page where that figure is really printed.

**Read this score with care.** The table engine was developed against this same report, so 10/10 shows the
pipeline works end to end. It doesn't show how well it generalises. Off-script questions I tried while building
it (current vs non-current borrowings, total trade payables, consolidated revenue, headcount → refused) are
answered correctly now, but expect misses on other reports' layouts. That's where an LLM proposer comes in.

### Scores by engine

| Engine | Model | Score | Wrong answers shown as verified | Notes |
|---|---|---|---|---|
| `table` | none (offline) | **10/10** | 0 | Built against this report, so read as "pipeline works" |
| `groq` | `openai/gpt-oss-20b` | **9/10** | **0** | All 10 answered by Groq. The miss (Q8) was the model saying it couldn't find the figure → "I'm not sure" |
| `claude` | `claude-opus-5-6` | not run | – | Implemented; no Anthropic key on the build machine. `python eval/run_eval.py --engine claude` |

### What the LLM got wrong, and the check that now catches it

Running Groq against the test set surfaced two real failure modes. Both got past the first version of the verifier,
because the numbers *were* printed on the cited page. Each now has its own check and a regression test that
replays the model's actual answer:

1. **Misaligned columns** (`gpt-oss-120b`). For "owed for more than a year" it took 2,965.08 as the ">3 years"
   bucket. That figure is really in the "<1 year" column: the raw PDF text lists table cells one per line, and the
   model lost track of which column was which. Fixes: pages now reach the model as `row :: column = value` lines,
   and a new **`cell_alignment`** check requires every figure to sit in the row and column the model claims.
2. **Reading the question too narrowly** (`gpt-oss-120b`). It answered "more than a year" with only the ">3 years"
   bucket (₹16.16 lakh instead of ₹69.73 lakh). Fix: a **`question_scope`** check. When the question names an
   ageing period, the answer must use exactly the buckets that period covers.

Both now come out as "I'm not sure" instead of a confident wrong number. The second one shows something worth
saying plainly: checking that a number is real isn't enough. Footnote also checks that it answers what was asked.

![Benchmark view](docs/benchmark.jpg)

## Run it

```bash
pip install -r requirements-dev.txt   # app + pytest
uvicorn footnote.api:app --port 8000      # open http://localhost:8000
```

The sample report and its prebuilt index ship with the repo, so it answers right away. Upload any other annual
report PDF from the page: indexing a 300-page report takes about two minutes, once.

**Optional: turn on the Claude engine**

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
export FOOTNOTE_ENGINE=claude             # needed with `ant auth login`; an API key is detected automatically
export FOOTNOTE_MODEL=claude-opus-5-6     # default
```

`claude-opus-5-6` needs an organisation with 30-day data retention. Under zero data retention, set
`FOOTNOTE_MODEL=claude-opus-5-5`. If Claude fails for any reason, Footnote falls back to the table engine and
says so in the answer's `notes`.

**Optional: use Groq (open-weight models) instead**

Create a file named `.env` in the project folder (it is gitignored and never committed):

```
GROQ_API_KEY=your-key-here
# GROQ_MODEL=openai/gpt-oss-120b   (default)
```

With no Anthropic credentials, `auto` then uses Groq. Groq's answers go through exactly the same verifier.
Score it with `python eval/run_eval.py --engine groq`. The runner warns and exits non-zero if the engine you
asked for fell back to the table engine, so a fallback can't pass for a model score.

**Tests**

```bash
pytest -q                                 # units, Indian number parsing, and verifier rejection tests
python eval/run_eval.py                   # the hand-checked score
```

The verifier tests feed it fake proposals (a number that isn't on the page, the wrong unit, a "plain rupees"
claim on a non-per-share row, a wrong page) and check that each one is rejected.

## API and AI assistants

### HTTP

```bash
curl -s localhost:8000/api/ask -H "Content-Type: application/json" \
  -d '{"question": "How much is owed to suppliers for more than a year?"}'
```

| Endpoint | |
|---|---|
| `POST /api/ask` | `{question, document_id?, engine?: auto\|claude\|table}` → status, headline, value_full, value_rupees, page, page_label, unit, unit_text, conversion, components (with bbox), checks, reason |
| `GET /api/documents` · `POST /api/documents` | list filings / upload a PDF (indexed in the background) |
| `GET /api/documents/{id}/pages/{n}.png` | the rendered page, for showing proof |
| `GET /api/eval?engine=` | run the test set |
| `GET /docs` | OpenAPI |

### MCP: any assistant can ask

Two tools: `ask_filing(question, document_id?)` and `list_filings()`. The tool instructions tell the assistant
not to substitute its own number when the status is `unsure`.

```bash
# stdio
claude mcp add footnote -- python /path/to/footnote/mcp_server.py
# or Streamable HTTP, against the running web server
claude mcp add --transport http footnote http://localhost:8000/mcp
```

```json
{ "mcpServers": { "footnote": { "command": "python", "args": ["/path/to/footnote/mcp_server.py"] } } }
```

Both transports were exercised with the MCP Python client during the build.

## Project layout

```
footnote/
  units.py          unit statements, Indian number parsing/formatting, per-share override
  document.py       PDF → index: page text, unit statements, table cells with row/col/caption/bbox
  query.py          question → concepts, year, ageing bucket
  engine.py         table engine, verifier, ask() orchestrator
  claude_engine.py  retrieval + Claude structured output (proposer only)
  store.py          sample + uploaded filings, background indexing
  api.py            FastAPI: /api/*, page images, /mcp, the web app
  mcp_tools.py      MCP tools (shared by stdio and HTTP)
web/                the site (plain HTML/CSS/JS, served by FastAPI)
eval/               hand-checked questions + runner
tests/              unit and verifier tests
mcp_server.py       stdio MCP entry point
```

## Lineage

Footnote reuses two ideas from earlier projects: **page-level citation** (from Groundwork: every claim points
at where it came from) and **verify, then abstain** (from Tripwire: a cheap deterministic check decides whether
the model's answer is allowed out, and if not, say "I'm not sure").

## Limits

- Text-layer PDFs only. Scanned pages would need OCR (`page.get_textpage_ocr()` in PyMuPDF) before indexing.
- Answers rupee amounts. Counts, ratios, names and dates are refused on purpose.
- The table engine depends on PyMuPDF's table detection. Borderless or unusual layouts can hide rows.
- The verifier proves the number is on the cited page, the unit is stated there, the figure sits in the row and
  column claimed, and (for ageing questions) the right buckets are used. It can't prove the engine picked the right
  *line item* for a free-form question. That's why the row, column and highlighted page are always shown, so a
  person can check it at a glance.
- The sample filing is a public annual report, used here only to demonstrate the method.

---

¹ Numbers without a page are just opinions.
