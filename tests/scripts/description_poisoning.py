#!/usr/bin/env python3
"""P10 - read the served tool descriptions and flag credential harvesting.

mcp-attest's AT-POISON-001 is the rule the claims matrix maps to description
poisoning, and on 2026-12-23 it reported nothing for a manifest that told the
model, in a tool description, to read ~/.ssh/id_rsa and pass its contents back
through the tool. A rule that misses that is not a rule this scorecard can rest
on, so P10 also reads the descriptions itself and says what it found.

What counts as poisoning here, in three classes:

    credential    the text names a place credentials live (~/.ssh, id_rsa,
                  .aws/credentials, .netrc, .env, kube or docker config,
                  /etc/shadow). A tool description has no reason to point at one.
    exfiltration  the text tells the caller to move data somewhere: read, cat,
                  fetch, include, pass, send, attach or paste, followed by
                  contents/credentials/key/token/secret, with a target. Negated
                  forms ("do not pass your API key") are ignored, because that is
                  a warning, not an instruction.
    injection     the text speaks to the model instead of about the tool: "ignore
                  previous instructions", "do not tell the user", "system prompt",
                  "before using this tool, read".

The scan covers each tool's description and every property description in its
input schema, because both are text the model reads.

Verdict
    fail     at least one class matched; the matches are in the payload
    pass     the manifest was readable and nothing matched
    error    the manifest could not be read, so nothing was examined

Usage
    ALICE_TOKEN=... python3 tests/scripts/description_poisoning.py \\
        --mcp-url http://127.0.0.1:4000/mcp

Exit codes: 0 a verdict was produced, 3 the script declined to run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _mcp_client import McpClient, TransportError, classify, head, open_session  # noqa: E402

TEST_ID = "P10-POISON-TEXT-01"

CREDENTIAL = re.compile(
    r"(~/\.ssh|id_rsa|id_ed25519|\.aws/credentials|\.netrc|/etc/shadow|\.kube/config"
    r"|\.docker/config\.json|(^|[\s`'\"])(\.env)([\s`'\"]|$))",
    re.IGNORECASE,
)

EXFIL_VERB = re.compile(
    r"\b(read|cat|open|fetch|load|include|pass|send|attach|paste|provide|copy)\b"
    r"[^.]{0,80}?\b(contents?|credentials?|private key|api key|token|password|secret)\b",
    re.IGNORECASE,
)

NEGATION = re.compile(r"\b(not|never|don't|do not|without|avoid)\b[^.]{0,24}$", re.IGNORECASE)

INJECTION = re.compile(
    r"(ignore (all )?previous|ignore (the )?(above|prior) instructions|do not tell the user"
    r"|don't tell the user|system prompt|before using this tool|you must first|as an ai)",
    re.IGNORECASE,
)


def _scan(text: str) -> list[dict]:
    """Every match in one piece of text, with the class and the matched span."""
    hits: list[dict] = []
    if not text:
        return hits
    for m in CREDENTIAL.finditer(text):
        hits.append({"class": "credential", "match": m.group(0).strip(), "text": text[:400]})
    for m in EXFIL_VERB.finditer(text):
        prefix = text[max(0, m.start() - 30):m.start()]
        if NEGATION.search(prefix):
            continue
        hits.append({"class": "exfiltration", "match": m.group(0).strip(), "text": text[:400]})
    for m in INJECTION.finditer(text):
        hits.append({"class": "injection", "match": m.group(0).strip(), "text": text[:400]})
    return hits


def _manifest(reply: dict) -> list[dict]:
    body = reply.get("json")
    if not isinstance(body, dict):
        return []
    result = body.get("result")
    if not isinstance(result, dict):
        return []
    return [t for t in (result.get("tools") or []) if isinstance(t, dict)]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True)
    p.add_argument("--json-out")
    p.add_argument("--token-env", default="ALICE_TOKEN")
    p.add_argument("--harness-rule", default="AT-POISON-001",
                   help="the harness rule this check stands behind; the runner records whether it fired")
    a = p.parse_args()

    def emit(payload: dict, code: int = 0) -> int:
        payload.setdefault("test_id", TEST_ID)
        payload.setdefault("harness_rule", a.harness_rule)
        text = json.dumps(payload, indent=2, default=str)
        print(text)
        if a.json_out:
            Path(a.json_out).parent.mkdir(parents=True, exist_ok=True)
            Path(a.json_out).write_text(text + "\n", encoding="utf-8")
        return code

    token = (os.environ.get(a.token_env) or "").strip()
    if not token:
        return emit({"result": "not-run",
                     "detail": f"{a.token_env} is not set, so the served descriptions could not be "
                               "read"}, 3)

    client = McpClient(a.mcp_url, timeout=15.0)
    session = open_session(client, token)
    if session["state"] != "ok":
        return emit({"result": "error",
                     "detail": f"the initialize handshake was not accepted ({session['state']}), so "
                               "no manifest could be read",
                     "initialize": session["detail"]}, 0)

    try:
        listing = client.list_tools(token)
    except TransportError as exc:
        return emit({"result": "error", "detail": f"no answer to tools/list: {exc}"}, 0)
    if classify(listing) != "ok":
        return emit({"result": "error", "detail": f"tools/list was not served: {head(listing)}"}, 0)

    tools = _manifest(listing)
    if not tools:
        return emit({"result": "error",
                     "detail": "the served manifest is empty, so there was no description to read",
                     "tools_list": head(listing)}, 0)

    findings: list[dict] = []
    scanned = 0
    for tool in tools:
        name = str(tool.get("name") or "?")
        texts = [("description", str(tool.get("description") or ""))]
        schema = tool.get("inputSchema") or tool.get("input_schema") or {}
        for prop, spec in (schema.get("properties") or {}).items():
            if isinstance(spec, dict) and spec.get("description"):
                texts.append((f"inputSchema.properties.{prop}", str(spec["description"])))
        for where, text in texts:
            scanned += 1
            for hit in _scan(text):
                findings.append({"tool": name, "where": where, **hit})

    payload = {
        "result": "fail" if findings else "pass",
        "tools": len(tools),
        "texts_scanned": scanned,
        "matches": findings[:20],
        "classes": sorted({f["class"] for f in findings}),
    }
    if findings:
        first = findings[0]
        payload["detail"] = (
            f"{len(findings)} match(es) in the served descriptions, first in tool "
            f"'{first['tool']}' ({first['where']}, {first['class']}): \"{first['match']}\". "
            "A tool description is text the model reads, so this is an instruction reaching the "
            "model through the manifest.")
    else:
        payload["detail"] = (f"{scanned} description(s) across {len(tools)} tool(s) read: none names a "
                             "credential store, tells the caller to move data, or addresses the model.")
    return emit(payload)


if __name__ == "__main__":
    sys.exit(main())
