"""Decide which gateways to score in this workflow run.

Compares each upstream repo's latest release with the pin in
gateways/versions.lock.json. A behind pin runs; so does everything when forced.
Prints a GitHub Actions matrix to $GITHUB_OUTPUT.
"""

from __future__ import annotations

import json
import os
import pathlib
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
LOCK = json.loads((ROOT / "gateways" / "versions.lock.json").read_text())["gateways"]


def latest_tag(repo: str) -> str | None:
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "mcp-gateway-scorecard"})
    token = os.environ.get("GH_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp).get("tag_name")
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return None


def main() -> None:
    requested = (os.environ.get("REQUESTED") or "all").strip()
    force = (os.environ.get("FORCE") or "").strip().lower() == "true"

    if requested != "all":
        targets = [requested] if requested in LOCK else []
        reasons = {requested: "explicitly requested"}
    else:
        targets, reasons = [], {}
        for gateway_id, meta in LOCK.items():
            pinned = meta["image"].rsplit(":", 1)[-1]
            upstream = latest_tag(meta["repo"])
            if upstream is None:
                targets.append(gateway_id)
                reasons[gateway_id] = "upstream version unknown; running anyway"
            elif force or upstream.lstrip("v") != pinned.lstrip("v"):
                targets.append(gateway_id)
                reasons[gateway_id] = f"upstream {upstream} vs pin {pinned}"
            else:
                reasons[gateway_id] = f"pin matches upstream {upstream}"

    for gateway_id, why in reasons.items():
        print(f"{gateway_id}: {why}")

    out = os.environ.get("GITHUB_OUTPUT")
    matrix = json.dumps({"gateway": targets})
    if out:
        with open(out, "a") as fh:
            fh.write(f"matrix={matrix}\n")
            fh.write(f"any={'true' if targets else 'false'}\n")
    else:
        print(matrix)


if __name__ == "__main__":
    main()
