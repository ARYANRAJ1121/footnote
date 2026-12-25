"""The library of filings: bundled sample + anything uploaded. Indexing runs in a thread.

On Vercel (env VERCEL=1) the project folder is read-only and work stops once a response is sent,
so uploads and their indexes go to the temp dir and are indexed inside the upload request."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

from .document import DocIndex, build_index, doc_id_for

ROOT = Path(__file__).resolve().parents[1]
PDF_DIR = ROOT / "data" / "pdfs"
INDEX_DIR = ROOT / "data" / "index"
SAMPLE_PDF = PDF_DIR / "arvind-smartspaces-ar-2023-24.pdf"
SERVERLESS = os.environ.get("VERCEL") == "1"
WRITE_ROOT = Path(tempfile.gettempdir()) / "footnote" if SERVERLESS else ROOT / "data"
UPLOAD_DIR = WRITE_ROOT / "pdfs"
CACHE_DIR = WRITE_ROOT / "index"
TITLES = {SAMPLE_PDF.name: "Arvind SmartSpaces Limited — Annual Report 2023-24"}


class Library:
    def __init__(self) -> None:
        self.docs: dict[str, DocIndex] = {}
        self.paths: dict[str, Path] = {}
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        pdfs = sorted(PDF_DIR.glob("*.pdf")) if PDF_DIR.exists() else []
        if UPLOAD_DIR != PDF_DIR:
            pdfs += sorted(UPLOAD_DIR.glob("*.pdf"))
        for pdf in pdfs:
            self._register(pdf)

    # ------------------------------------------------------------------ indexing
    def _register(self, pdf: Path, title: str | None = None) -> str:
        did = doc_id_for(pdf)
        self.paths[did] = pdf
        cache = next((d / f"{did}.json" for d in (INDEX_DIR, CACHE_DIR) if (d / f"{did}.json").exists()), None)
        if cache:
            self.docs[did] = DocIndex.from_json(json.loads(cache.read_text(encoding="utf-8")))
            self.jobs[did] = {"status": "ready", "progress": 1.0}
        elif did not in self.jobs or self.jobs[did]["status"] == "error":
            self.jobs[did] = {"status": "indexing", "progress": 0.0, "filename": pdf.name}
            if SERVERLESS:
                self._build(did, pdf, title)      # no background work after the response on serverless
            else:
                threading.Thread(target=self._build, args=(did, pdf, title), daemon=True).start()
        return did

    def _build(self, did: str, pdf: Path, title: str | None) -> None:
        def progress(done: int, total: int) -> None:
            self.jobs[did]["progress"] = round(done / total, 3)
        try:
            idx = build_index(pdf, title=title or TITLES.get(pdf.name), progress=progress)
            (CACHE_DIR / f"{did}.json").write_text(json.dumps(idx.to_json(), ensure_ascii=False), encoding="utf-8")
            with self.lock:
                self.docs[did] = idx
            self.jobs[did] = {"status": "ready", "progress": 1.0}
        except Exception as e:
            self.jobs[did] = {"status": "error", "progress": 0.0, "error": str(e)[:300]}

    def add_upload(self, filename: str, data: bytes) -> str:
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(filename).stem)[:60] or "filing"
        path = UPLOAD_DIR / f"{stem}.pdf"
        i = 1
        while path.exists() and path.read_bytes() != data:
            path = UPLOAD_DIR / f"{stem}-{i}.pdf"
            i += 1
        path.write_bytes(data)
        return self._register(path, title=Path(filename).stem.replace("-", " ").replace("_", " "))

    # -------------------------------------------------------------------- lookup
    def default_id(self) -> str | None:
        sample = doc_id_for(SAMPLE_PDF) if SAMPLE_PDF.exists() else None
        if sample and sample in self.docs:
            return sample
        return next(iter(self.docs), None)

    def get(self, did: str | None) -> DocIndex | None:
        return self.docs.get(did or self.default_id() or "")

    def listing(self) -> list[dict]:
        out = []
        sample = doc_id_for(SAMPLE_PDF) if SAMPLE_PDF.exists() else None
        for did, path in self.paths.items():
            job = self.jobs.get(did, {})
            entry = {"id": did, "filename": path.name, "status": job.get("status", "ready"),
                     "progress": job.get("progress", 1.0), "error": job.get("error"),
                     "sample": did == sample}
            if did in self.docs:
                entry.update(self.docs[did].summary())
            else:
                entry["title"] = TITLES.get(path.name, path.stem)
            out.append(entry)
        out.sort(key=lambda e: (not e["sample"], e["title"]))
        return out
