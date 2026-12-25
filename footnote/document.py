"""Turn an annual-report PDF into an index: page text, unit statements, and table cells.

Every cell remembers the page it came from, its row label, its column header, the
unit statement that governs it, and its bounding box, so any answer can point back
at the exact spot on the exact page.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import pymupdf

from .units import (
    find_unit_statements,
    is_numeric_cell,
    numbers_in_text,
    parse_number,
    row_unit_override,
)


@dataclass
class Cell:
    page: int                # 1-based PDF page number
    table: int
    row: int
    col: int
    row_label: str
    context: str             # section headings above the row, e.g. "Current liabilities > Financial liabilities"
    col_header: str
    caption: str             # text just above the table, e.g. "Note 1 : Trade payables Ageing Schedule"
    value_text: str          # exactly as printed
    value: str               # Decimal as string
    period: int | None       # fiscal-year end the column refers to, e.g. 2024
    unit: str | None
    unit_text: str | None
    unit_reason: str | None
    bbox: list[float]
    section: str             # standalone | consolidated | other


@dataclass
class PageInfo:
    n: int
    label: str
    section: str
    width: float
    height: float
    text: str
    units: list[dict] = field(default_factory=list)   # {y, unit, text}


@dataclass
class DocIndex:
    id: str
    title: str
    filename: str
    page_count: int
    pages: list[PageInfo]
    cells: list[Cell]
    built_at: float
    build_seconds: float

    # ----------------------------------------------------------------- persistence
    def to_json(self) -> dict:
        return {
            "id": self.id, "title": self.title, "filename": self.filename,
            "page_count": self.page_count, "built_at": self.built_at,
            "build_seconds": self.build_seconds,
            "pages": [asdict(p) for p in self.pages],
            "cells": [asdict(c) for c in self.cells],
        }

    @classmethod
    def from_json(cls, d: dict) -> "DocIndex":
        return cls(
            id=d["id"], title=d["title"], filename=d["filename"], page_count=d["page_count"],
            pages=[PageInfo(**p) for p in d["pages"]], cells=[Cell(**c) for c in d["cells"]],
            built_at=d["built_at"], build_seconds=d.get("build_seconds", 0.0),
        )

    def page(self, n: int) -> PageInfo:
        return self.pages[n - 1]

    def summary(self) -> dict:
        return {
            "id": self.id, "title": self.title, "filename": self.filename,
            "page_count": self.page_count, "tables": len({(c.page, c.table) for c in self.cells}),
            "cells": len(self.cells),
            "unit_pages": sum(1 for p in self.pages if p.units),
        }


# ----------------------------------------------------------------------- helpers

def _clean(s: str | None) -> str:
    if not s:
        return ""
    s = s.replace("\n", " ").replace("\t", " ")
    s = s.replace("efef ct", "effect")  # common ligature glitch in these PDFs
    return " ".join(s.split())


_SECTION_RE = re.compile(r"\b(standalone|consolidated)\b", re.I)


def _section_of(text: str) -> str:
    head = text[:600]
    m = _SECTION_RE.search(head) or _SECTION_RE.search(text)
    return m.group(1).lower() if m else "other"


def period_of(header: str) -> int | None:
    h = header.lower()
    m = re.search(r"(20\d{2})\s*[-–/]\s*(\d{2,4})", h)
    if m:
        start = int(m.group(1))
        return start + 1
    m = re.search(r"(?:march|mar)\.?\s*31(?:st)?,?\s*(20\d{2})", h) or re.search(
        r"31(?:st)?\s*(?:march|mar)\.?,?\s*(20\d{2})", h)
    if m:
        return int(m.group(1))
    m = re.search(r"\bfy\s*'?(\d{2})\b", h)
    if m:
        return 2000 + int(m.group(1))
    yrs = re.findall(r"20\d{2}", h)
    return int(yrs[-1]) if yrs else None


def doc_id_for(path: Path) -> str:
    h = hashlib.sha1(path.read_bytes()).hexdigest()[:10]
    stem = re.sub(r"[^a-z0-9]+", "-", path.stem.lower()).strip("-")[:40]
    return f"{stem}-{h}"


# ------------------------------------------------------------------------- build

def build_index(pdf_path: Path, title: str | None = None,
                progress: Callable[[int, int], None] | None = None) -> DocIndex:
    t0 = time.time()
    doc = pymupdf.open(pdf_path)
    pages: list[PageInfo] = []
    cells: list[Cell] = []

    for i in range(doc.page_count):
        pg = doc[i]
        n = i + 1
        text = pg.get_text()
        section = _section_of(text)

        unit_marks: list[dict] = []
        for b in pg.get_text("blocks"):
            for st in find_unit_statements(_clean(b[4])):
                unit_marks.append({"y": round(b[1], 1), "unit": st.unit, "text": st.text})
        unit_marks.sort(key=lambda u: u["y"])

        info = PageInfo(n=n, label=pg.get_label() or str(n), section=section,
                        width=pg.rect.width, height=pg.rect.height, text=text, units=unit_marks)
        pages.append(info)

        # Only financial-looking pages are worth the table finder's time.
        if len(numbers_in_text(text)) >= 12:
            try:
                tables = pg.find_tables().tables
            except Exception:
                tables = []
            blocks = pg.get_text("blocks")
            for ti, t in enumerate(tables):
                cells.extend(_cells_from_table(t, ti, info, blocks))

        if progress:
            progress(n, doc.page_count)

    return DocIndex(
        id=doc_id_for(pdf_path), title=title or (doc.metadata or {}).get("title") or pdf_path.stem,
        filename=pdf_path.name, page_count=doc.page_count, pages=pages, cells=cells,
        built_at=time.time(), build_seconds=round(time.time() - t0, 1),
    )


_NOTE_HEADING = re.compile(r"^\s*(?:note\s*)?\d{1,2}(?:\.\d{1,2})?\s*[:.)]?\s+[A-Za-z][^\n]{2,70}$", re.I)


def _caption_for(t, blocks) -> str:
    """Heading of a table: the nearest note heading above it ("15 Trade payables"),
    else the last two text blocks just above it."""
    x0, y0, x1, _ = t.bbox
    near = [b for b in blocks if b[3] <= y0 + 2 and b[3] >= y0 - 160]
    near.sort(key=lambda b: b[3])
    for b in reversed(near):
        first_line = _clean(b[4].split("\n")[0])
        if _NOTE_HEADING.match(first_line) and not re.search(r"\d[\d,]*\.\d{2}", first_line):
            sub = [x for x in near if x[1] >= b[1] - 1 and x is not b and x[2] > x0 - 5 and x[0] < x1 + 5]
            extra = _clean(" ".join(x[4] for x in sub[-1:])) if sub else ""
            cap = first_line + (" " + extra if extra and len(extra) < 80 else "")
            return cap
    above = [b for b in near if b[3] >= y0 - 70 and b[2] > x0 - 5 and b[0] < x1 + 5]
    return _clean(" ".join(b[4] for b in above[-2:]))


def _unit_for_table(t, info: PageInfo, header_text: str) -> tuple[str | None, str | None]:
    inside = find_unit_statements(header_text)
    if inside:
        return inside[0].unit, inside[0].text
    y0 = t.bbox[1]
    before = [u for u in info.units if u["y"] < y0 + 1]
    if before:
        return before[-1]["unit"], before[-1]["text"]
    if info.units:
        return info.units[0]["unit"], info.units[0]["text"]
    return None, None


def _cells_from_table(t, ti: int, info: PageInfo, blocks) -> list[Cell]:
    rows = t.extract()
    if not rows or len(rows[0]) < 2:
        return []
    ncol = max(len(r) for r in rows)
    rows = [list(r) + [None] * (ncol - len(r)) for r in rows]

    # header rows: leading rows with no numeric cell outside the label column
    raw_headers: list[list] = []
    first_data = 0
    for ri, r in enumerate(rows):
        if any(is_numeric_cell(c) for c in r[1:]):
            first_data = ri
            break
        raw_headers.append(r)
    else:
        return []
    header_rows: list[list[str]] = []
    for hi, r in enumerate(raw_headers):
        # forward-fill horizontally merged group headers ("Outstanding for ... | None | None"),
        # but never in the last header row, where None means a vertical merge from above.
        filled, last = [], ""
        for c in r:
            if c is None and hi < len(raw_headers) - 1:
                filled.append(last)
            else:
                filled.append(_clean(c))
                last = _clean(c) if c is not None else last
        header_rows.append(filled)

    col_headers = []
    for ci in range(ncol):
        parts = [h[ci] for h in header_rows if ci > 0 and h[ci]]
        col_headers.append(" ".join(dict.fromkeys(parts)))
    note_cols = {ci for ci, h in enumerate(col_headers) if re.fullmatch(r"notes?( no\.?)?", h.lower() or "-")}

    caption = _caption_for(t, blocks)
    header_text = caption + " " + " ".join(" ".join(h) for h in header_rows)
    unit, unit_text = _unit_for_table(t, info, header_text)
    table_period = period_of(caption) if caption else None

    out: list[Cell] = []
    headings: list[str] = [h[0] for h in header_rows if h and h[0] and h[0].lower() != "particulars"]
    seen_data = False
    for ri in range(first_data, len(rows)):
        r = rows[ri]
        label = _clean(r[0])
        value_cols = [ci for ci in range(1, ncol) if ci not in note_cols and is_numeric_cell(r[ci])]
        if not value_cols:
            if label:
                if label.isupper() or len(headings) >= 3:
                    headings = headings[-1:] if not label.isupper() else []
                headings.append(label)
            continue
        if not label:
            label = "Total" if seen_data else (headings[-1] if headings else "")
        seen_data = True
        context = " > ".join(headings[-3:])
        override = row_unit_override(label, context)
        try:
            row_cells = t.rows[ri].cells
        except Exception:
            row_cells = [None] * ncol
        for ci in value_cols:
            vt = _clean(r[ci])
            v = parse_number(vt)
            if v is None:
                continue
            bb = row_cells[ci] if ci < len(row_cells) and row_cells[ci] else t.bbox
            out.append(Cell(
                page=info.n, table=ti, row=ri, col=ci, row_label=label, context=context,
                col_header=col_headers[ci], caption=caption, value_text=vt, value=str(v),
                period=(period_of(col_headers[ci]) if col_headers[ci] else None) or table_period,
                unit=override[0] if override else unit, unit_text=unit_text,
                unit_reason=override[1] if override else None,
                bbox=[round(x, 1) for x in bb], section=info.section,
            ))
    return out


# ------------------------------------------------------------------------- cache

def load_or_build(pdf_path: Path, index_dir: Path, title: str | None = None,
                  progress: Callable[[int, int], None] | None = None) -> DocIndex:
    index_dir.mkdir(parents=True, exist_ok=True)
    did = doc_id_for(pdf_path)
    cache = index_dir / f"{did}.json"
    if cache.exists():
        return DocIndex.from_json(json.loads(cache.read_text(encoding="utf-8")))
    idx = build_index(pdf_path, title=title, progress=progress)
    cache.write_text(json.dumps(idx.to_json(), ensure_ascii=False), encoding="utf-8")
    return idx
