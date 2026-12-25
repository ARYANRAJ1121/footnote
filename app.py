"""Entry point that Vercel (and any ASGI host) auto-detects: exposes the FastAPI `app`."""
from footnote.api import app  # noqa: F401
