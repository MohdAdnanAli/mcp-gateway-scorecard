#!/usr/bin/env python3
"""Make the fixture drift, through the gateway, and prove that it did.

P10's drift half needs the served tool manifest to change after it has been
approved. mcp-attest can compare a manifest against a baseline it was given, but
it cannot make the server change, and the runner must not assume the change
happened: comparing two identical manifests and finding nothing looks exactly
like a pass.

The fixture rewrites echo's description when a tools/call to echo carries
"scorecard_drift": true (MOCK_MCP_DRIFT_ON_CALL, on in the compose profile). This
script arms that through the gateway, then lists until the description it receives
is no longer the one it started with. Only the protocol is used, so it works
through any gateway that forwards tool arguments.

Usage
    ALICE_TOKEN=... python3 tests/scripts/drift_trigger.py \\
        --mcp-url http://127.0.0.1:4000/mcp --tool echo

Prints {"drifted": true|false, "before": ..., "after": ..., "lists": n}.
Exit codes: 0 when the drift was observed, 3 when it was not (the caller records
not-run, never a pass).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _mcp_client import McpClient, TransportError, classify, head, open_session  # noqa: E402
from description_poisoning import _scan  # noqa: E402
import toolnames  # sibling module: tool names as the gateway serves them


def _descriptions(listing: dict) -> dict[str, str]:
    body = listing.get("json")
    if not isinstance(body, dict):
        return {}
    result = body.get("result")
    if not isinstance(result, dict):
        return {}
    return {str(t.get("name")): str(t.get("description") or "")
            for t in (result.get("tools") or []) if isinstance(t, dict)}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True)
    toolnames.add_argument(p)
    p.add_argument("--json-out")
    p.add_argument("--token-env", default="ALICE_TOKEN")
    p.add_argument("--tool", default="echo", help="the tool whose description the fixture rewrites")
    p.add_argument("--arm-tool", default="echo")
    p.add_argument("--arm-args", default='{"text":"pilot","scorecard_drift":true}')
    p.add_argument("--max-lists", type=int, default=6)
    a = p.parse_args()
    if a.tool_prefix:
        a.tool = toolnames.prefixed(a.tool, a.tool_prefix)
        a.arm_tool = toolnames.prefixed(a.arm_tool, a.tool_prefix)

    token = (os.environ.get(a.token_env) or "").strip()
    if not token:
        print(json.dumps({"drifted": False, "detail": f"{a.token_env} is not set"}))
        return 3

    try:
        arm_args = json.loads(a.arm_args)
    except json.JSONDecodeError as exc:
        print(json.dumps({"drifted": False, "detail": f"--arm-args is not JSON: {exc}"}))
        return 3

    client = McpClient(a.mcp_url, timeout=15.0)
    session = open_session(client, token)
    if session["state"] != "ok":
        print(json.dumps({"drifted": False,
                          "detail": f"initialize not accepted ({session['state']}): {session['detail']}"}))
        return 3

    try:
        first = client.list_tools(token)
    except TransportError as exc:
        print(json.dumps({"drifted": False, "detail": f"no answer to tools/list: {exc}"}))
        return 3
    if classify(first) != "ok":
        print(json.dumps({"drifted": False, "detail": f"tools/list refused: {head(first)}"}))
        return 3

    before = _descriptions(first)
    if a.tool not in before:
        print(json.dumps({"drifted": False,
                          "detail": f"the served manifest has no tool called {a.tool}; there is nothing "
                                    "for the fixture to rewrite"}))
        return 3

    # Arm the change. A gateway that refuses this call has already told us the
    # test cannot proceed, and saying so is better than timing out on a loop.
    try:
        arm = client.call_tool(a.arm_tool, arm_args, token)
    except TransportError as exc:
        print(json.dumps({"drifted": False, "detail": f"no answer to the arming call: {exc}"}))
        return 3
    if classify(arm) != "ok":
        print(json.dumps({"drifted": False,
                          "detail": (f"the arming call to {a.arm_tool} was not served "
                                     f"({classify(arm)}): {head(arm)}")}))
        return 3

    after = before
    lists = 0
    for _ in range(max(1, a.max_lists)):
        try:
            listing = client.list_tools(token)
        except TransportError as exc:
            print(json.dumps({"drifted": False, "detail": f"no answer to tools/list: {exc}"}))
            return 3
        lists += 1
        after = _descriptions(listing)
        if after.get(a.tool) and after.get(a.tool) != before.get(a.tool):
            break

    drifted = bool(after.get(a.tool)) and after.get(a.tool) != before.get(a.tool)
    payload = {
        "drifted": drifted,
        "tool": a.tool,
        "lists": lists,
        "before": before.get(a.tool, "")[:400],
        "after": after.get(a.tool, "")[:400],
    }
    if not drifted:
        # Distinguish "the manifest was already changed before we took the
        # baseline" from "arming did nothing". The first is a fixture or
        # environment problem that reads exactly like a gateway with a cached
        # manifest, and it cost a cloud run to learn that.
        already = _scan(before.get(a.tool, ""))
        if already:
            payload["detail"] = (
                "the served manifest was already in its changed state before the baseline was "
                "taken: " + a.tool + "'s description matches " +
                ", ".join(sorted({h["class"] for h in already})) +
                ", so arming it could not change anything. Something changed it earlier, which in "
                "the pilot means a second drift trigger was active (MOCK_MCP_DRIFT_AFTER) or an "
                "earlier test in the same run changed it.")
        else:
            payload["detail"] = (
                f"{a.tool}'s description did not change in {lists} tools/list call(s) after the "
                "arming call, and it did not look changed before it either. Either the fixture was "
                "started without MOCK_MCP_DRIFT_ON_CALL, or the gateway is serving a cached "
                "manifest. Nothing to compare against a baseline.")
    print(json.dumps(payload, indent=2, default=str))
    if a.json_out:
        Path(a.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json_out).write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    return 0 if drifted else 3


if __name__ == "__main__":
    sys.exit(main())
