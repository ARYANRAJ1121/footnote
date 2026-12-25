"""MCP tools, so any AI assistant can ask a filing a question and get proof back."""
from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .engine import ask
from .store import Library

_library: Library | None = None


def library() -> Library:
    global _library
    if _library is None:
        _library = Library()
    return _library


def use_library(lib: Library) -> None:
    global _library
    _library = lib


server = MCPServer(
    "footnote",
    title="Footnote — filing reader with proof",
    instructions=(
        "Answers numeric questions about Indian company annual reports. Every answer carries the PDF page, "
        "the unit statement printed on that page, and the conversion to rupees. If status is 'unsure', do not "
        "substitute your own number: tell the user the filing did not let Footnote verify one."
    ),
)


@server.tool(
    title="Ask a filing",
    description=(
        "Ask one numeric question about an annual report, e.g. 'How much is owed to suppliers for more than a year?'. "
        "Returns the figure in rupees, the page it came from, the unit printed on that page (₹ in lakhs, crores...), "
        "the conversion, and the checks that were run. status='unsure' means the answer could not be verified."
    ),
)
def ask_filing(question: str, document_id: str | None = None, engine: str = "auto") -> dict:
    lib = library()
    idx = lib.get(document_id)
    if idx is None:
        return {"status": "error", "message": f"No ready document '{document_id}'. Call list_filings first."}
    a = ask(idx, question, engine=engine).to_dict()
    keep = ["status", "headline", "value_full", "value_rupees", "printed_value", "unit", "unit_text",
            "multiplier", "page", "page_label", "section", "operation", "conversion", "reason", "explanation",
            "engine", "document_id"]
    out = {k: a[k] for k in keep if a.get(k) is not None}
    out["components"] = [{k: c[k] for k in ("value_text", "row_label", "column")} for c in a["components"]]
    out["checks"] = a["checks"]
    out["document_title"] = idx.title
    return out


@server.tool(title="List filings", description="List the annual reports Footnote has indexed, with their ids.")
def list_filings() -> list[dict]:
    return [{k: d.get(k) for k in ("id", "title", "page_count", "status", "sample")} for d in library().listing()]
