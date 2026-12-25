"""Run Footnote as a stdio MCP server.

    claude mcp add footnote -- python /path/to/footnote/mcp_server.py

The web server also exposes the same tools over Streamable HTTP at http://localhost:8000/mcp
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from footnote.mcp_tools import server  # noqa: E402

if __name__ == "__main__":
    server.run("stdio")
