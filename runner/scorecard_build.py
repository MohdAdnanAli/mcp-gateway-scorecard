"""Build the standalone scorecard page: data inlined, no server, no dependencies."""

from __future__ import annotations

import json
from pathlib import Path

MARKER = "const EMBEDDED_DATA = null; // __SCORECARD_DATA__"


def build(results_dir: Path, out: Path) -> Path:
    from runner import record

    index_path = record.build_index(results_dir)
    data = json.loads(index_path.read_text(encoding="utf-8"))
    template = Path(__file__).resolve().parent.parent / "scorecard" / "index.html"
    html = template.read_text(encoding="utf-8")
    if MARKER not in html:
        raise SystemExit(f"marker missing from {template}; cannot inline data")
    payload = json.dumps(data, separators=(",", ":"))
    html = html.replace(MARKER, f"const EMBEDDED_DATA = {payload}; // __SCORECARD_DATA__")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out
