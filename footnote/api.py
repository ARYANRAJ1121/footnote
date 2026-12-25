"""HTTP API + MCP endpoint + the web app, in one process.

    uvicorn footnote.api:app --port 8000

Public deployments: set FOOTNOTE_PUBLIC=1. The benchmark then runs on the offline table engine
(one click would otherwise spend ~60k LLM tokens), and each visitor gets FOOTNOTE_LLM_PER_HOUR
LLM answers per hour (default 20) before falling back to the table engine.
"""
from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

import pymupdf
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.routing import Mount

from .engine import ask, claude_available, default_engine, groq_available
from .evaluate import run as run_eval
from .mcp_tools import server as mcp_server, use_library
from .store import ROOT, SERVERLESS, Library

WEB = ROOT / "web"
QUESTIONS = ROOT / "eval" / "questions.json"
# Vercel rejects request bodies over 4.5 MB before they reach the app
MAX_UPLOAD = int(4.4 * 1024 * 1024) if SERVERLESS else 60 * 1024 * 1024
PUBLIC = SERVERLESS or os.environ.get("FOOTNOTE_PUBLIC", "").lower() in ("1", "true", "yes")
if PUBLIC:
    os.environ.setdefault("GROQ_MAX_WAIT", "20")   # visitors shouldn't wait minutes on a rate limit
LLM_PER_HOUR = int(os.environ.get("FOOTNOTE_LLM_PER_HOUR", "20"))
_llm_calls: dict[str, deque] = defaultdict(deque)
_llm_lock = threading.Lock()


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")


def _llm_allowed(ip: str) -> bool:
    """Sliding one-hour window per visitor, so a public demo can't drain a free LLM quota."""
    now = time.time()
    with _llm_lock:
        q = _llm_calls[ip]
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= LLM_PER_HOUR:
            return False
        q.append(now)
        return True

library = Library()
use_library(library)
mcp_app = mcp_server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with mcp_server.session_manager.run():
        yield


app = FastAPI(title="Footnote", version="1.0", lifespan=lifespan,
              description="Answers one question about an annual report, with the page, the unit and the proof.")


class AskBody(BaseModel):
    question: str = Field(min_length=3, max_length=400)
    document_id: str | None = None
    engine: str = Field(default="auto", pattern="^(auto|table|claude|groq)$")


@app.get("/api/health")
def health() -> dict:
    eng = default_engine()
    model = {"claude": os.environ.get("FOOTNOTE_MODEL", "claude-opus-5-6"),
             "groq": os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")}.get(eng)
    return {"ok": True, "claude": claude_available(), "groq": groq_available(),
            "default_engine": eng, "model": model, "documents": len(library.docs),
            "public": PUBLIC, "max_upload_mb": round(MAX_UPLOAD / 1024 / 1024, 1)}


@app.get("/api/documents")
def documents() -> list[dict]:
    return library.listing()


@app.post("/api/documents")
async def upload(file: UploadFile = File(...)) -> dict:
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        mb = round(MAX_UPLOAD / 1024 / 1024, 1)
        raise HTTPException(413, f"PDF is larger than {mb} MB, the limit on this server."
                            + (" Run Footnote locally for full-size annual reports." if SERVERLESS else ""))
    if not data.startswith(b"%PDF"):
        raise HTTPException(415, "That file is not a PDF.")
    did = library.add_upload(file.filename or "filing.pdf", data)
    return {"id": did, **library.jobs.get(did, {})}


@app.get("/api/documents/{doc_id}")
def document(doc_id: str) -> dict:
    for d in library.listing():
        if d["id"] == doc_id:
            return d
    raise HTTPException(404, "Unknown document")


@lru_cache(maxsize=64)
def _render(doc_id: str, n: int, scale: float) -> bytes:
    path = library.paths[doc_id]
    with pymupdf.open(path) as doc:
        if not 1 <= n <= doc.page_count:
            raise HTTPException(404, "No such page")
        pix = doc[n - 1].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return pix.tobytes("png")


@app.get("/api/documents/{doc_id}/pages/{n}.png")
def page_png(doc_id: str, n: int, scale: float = 2.0) -> Response:
    if doc_id not in library.paths:
        raise HTTPException(404, "Unknown document")
    scale = max(0.5, min(scale, 3.0))
    return Response(_render(doc_id, n, round(scale, 1)), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/documents/{doc_id}/pages/{n}")
def page_meta(doc_id: str, n: int) -> dict:
    idx = library.get(doc_id)
    if idx is None or not 1 <= n <= idx.page_count:
        raise HTTPException(404, "No such page")
    p = idx.page(n)
    return {"n": n, "label": p.label, "section": p.section, "width": p.width, "height": p.height,
            "units": p.units, "text": p.text}


@app.post("/api/ask")
def ask_endpoint(body: AskBody, request: Request) -> dict:
    idx = library.get(body.document_id)
    if idx is None:
        job = library.jobs.get(body.document_id or "", {})
        if job.get("status") == "indexing":
            raise HTTPException(409, f"Still indexing this filing ({int(job['progress'] * 100)}%).")
        raise HTTPException(404, "Unknown document")
    engine, note = body.engine, None
    if PUBLIC and (engine if engine != "auto" else default_engine()) != "table" and not _llm_allowed(_client_ip(request)):
        engine, note = "table", (f"This public demo allows {LLM_PER_HOUR} LLM answers per visitor per hour; "
                                 "this one came from the offline table engine (same verifier).")
    out = ask(idx, body.question, engine=engine).to_dict()
    if note:
        out["notes"] = [note] + list(out.get("notes") or [])
    return out


@app.get("/api/eval")
def eval_endpoint(engine: str = "table") -> dict:
    idx = library.get(None)
    if idx is None:
        raise HTTPException(503, "Sample filing not indexed yet")
    t0 = time.time()
    engine = engine if engine in ("auto", "table", "claude", "groq") else "table"
    note = None
    if PUBLIC and engine != "table":
        engine, note = "table", "public demo: benchmark runs on the offline engine; LLM scores are in the README"
    report = run_eval(idx, QUESTIONS, engine=engine)
    report["seconds"] = round(time.time() - t0, 2)
    report["note"] = note
    return report


@app.get("/api/examples")
def examples() -> list[str]:
    return [
        "How much is owed to suppliers for more than a year?",
        "What was basic earnings per share for 2023-24?",
        "What are total assets as at March 31, 2024?",
        "What were employee benefit expenses in 2022-23?",
        "What are current borrowings?",
        "What was the company's revenue from its Dubai operations?",
    ]


@app.exception_handler(Exception)
async def crash(_, exc: Exception):  # never leak a stack trace to the page
    return JSONResponse({"detail": f"{type(exc).__name__}: {str(exc)[:200]}"}, status_code=500)


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")


# MCP over Streamable HTTP at /mcp (same tools as mcp_server.py). Mounted last so it only
# sees requests no other route claimed.
app.router.routes.append(Mount("/", app=mcp_app))
