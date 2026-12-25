"""Footnote: answers from annual reports, with proof."""
import os
from pathlib import Path


def _load_dotenv() -> None:
    """Read KEY=VALUE lines from a local, gitignored .env next to the project. Never logs values."""
    env = Path(__file__).resolve().parents[1] / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()
