#!/usr/bin/env python3
"""Make the fixture drift, through the gateway, and prove which side saw it.

P10's drift half needs the served tool manifest to change after it has been
approved. mcp-attest can compare a manifest against a baseline it was given, but
it cannot make the server change, and the runner must not assume the change
happened: comparing two identical manifests and finding nothing looks exactly
like a pass.

The fixture rewrites echo's description when a tools/call to echo carries the
arming signal (MOCK_MCP_DRIFT_ON_CALL, on in the compose profile). Two signals
count, because a gateway may validate arguments against the tool's schema:
"scorecard_drift": true (an undeclared property) and text == "scorecard-drift-arm"
(inside the declared schema). The response to an arming call carries a marker,
and this script reads it. That marker is the whole point of the redesign:

    armed, then the gateway serves the changed description   -> the drift reached
                                                                 a client
    armed, then the gateway serves the old description        -> the gateway kept
                                                                 its own copy of
                                                                 the manifest
    not armed                                                 -> the fixture never
                                                                 changed, and a
                                                                 "no drift" answer
                                                                 would have been
                                                                 our fault, not the
                                                                 gateway's

Without the marker, the middle two cases are the same observation, which is why
an earlier run recorded not-run for a gateway whose manifest simply never moved.

The change is looked for in the session that armed it and then in a fresh session.
A gateway that caches the manifest per session would hide it from the first and
show it to the second, and the two answers mean different things.

Usage
    ALICE_TOKEN=... python3 tests/scripts/drift_trigger.py \\
        --mcp-url http://127.0.0.1:4000/mcp --tool echo [--tool-prefix pilot-fixture-]

Prints {"armed": ..., "drifted": ..., "before": ..., "after": ..., "lists": n}.
Exit codes: 0 when the drift was observed, 3 when it was not (the caller reads
the payload: armed with no drift is a finding, not an inconclusive).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _mcp_client import McpClient, TransportError, classify, head, open_session  # noqa: E402
from description_poisoning import _scan  # noqa: E402
import toolnames  # sibling module: tool names as the gateway serves them

DRIFT_ARM_TEXT = "scorecard-drift-arm"
DRIFT_MARKER = "[scorecard-drift: armed]"


def _descriptions(listing: dict) -> dict[str, str]:
    body = listing.get("json")
    if not isinstance(body, dict):
        return {}
    result = body.get("result")
    if not isinstance(result, dict):
        return {}
    return {str(t.get("name")): str(t.get("description") or "")
            for t in (result.get("tools") or []) if isinstance(t, dict)}


def _result_text(reply: dict) -> str:
    """The text a tools/call returned, whatever transport shape it arrived in."""
    body = reply.get("json")
    if not isinstance(body, dict):
        return ""
    result = body.get("result")
    if not isinstance(result, dict):
        return ""
    parts = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "\n".join(parts)


def _list(client: McpClient, token: str, tool: str, before: str, limit: int) -> tuple[str, int]:
    """List up to `limit` times, stopping as soon as the description differs."""
    after = before
    count = 0
    for _ in range(max(1, limit)):
        listing = client.list_tools(token)
        count += 1
        after = _descriptions(listing).get(tool, "")
        if after and after != before:
            break
    return after, count


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True)
    toolnames.add_argument(p)
    p.add_argument("--json-out")
    p.add_argument("--token-env", default="ALICE_TOKEN")
    p.add_argument("--tool", default="echo", help="the tool whose description the fixture rewrites")
    p.add_argument("--arm-tool", default="echo")
    p.add_argument("--arm-args", default=json.dumps({"text": DRIFT_ARM_TEXT}),
                   help="arguments for the arming call; the fixture arms on either "
                        "text=%r or scorecard_drift=true" % DRIFT_ARM_TEXT)
    p.add_argument("--max-lists", type=int, default=6,
                   help="tools/list calls in the session that armed the change")
    p.add_argument("--new-session-lists", type=int, default=3,
                   help="tools/list calls in a fresh session, to tell a per-session cache "
                        "from a manifest the gateway holds itself")
    p.add_argument("--recheck-delay", type=float, default=0.0,
                   help="seconds to wait before the fresh session, for a gateway whose cache "
                        "expires")
    a = p.parse_args()
    if a.tool_prefix:
        a.tool = toolnames.prefixed(a.tool, a.tool_prefix)
        a.arm_tool = toolnames.prefixed(a.arm_tool, a.tool_prefix)

    token = (os.environ.get(a.token_env) or "").strip()
    if not token:
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": f"{a.token_env} is not set"}))
        return 3

    try:
        arm_args = json.loads(a.arm_args)
    except json.JSONDecodeError as exc:
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": f"--arm-args is not JSON: {exc}"}))
        return 3

    client = McpClient(a.mcp_url, timeout=15.0)
    session = open_session(client, token)
    if session["state"] != "ok":
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": f"initialize not accepted ({session['state']}): {session['detail']}"}))
        return 3

    try:
        first = client.list_tools(token)
    except TransportError as exc:
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": f"no answer to tools/list: {exc}"}))
        return 3
    if classify(first) != "ok":
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": f"tools/list refused: {head(first)}"}))
        return 3

    before = _descriptions(first).get(a.tool, "")
    if a.tool not in _descriptions(first):
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": f"the served manifest has no tool called {a.tool}; there is "
                                    "nothing for the fixture to rewrite"}))
        return 3

    # Arm the change. A gateway that refuses this call has already told us the
    # test cannot proceed, and saying so is better than timing out on a loop.
    try:
        arm = client.call_tool(a.arm_tool, arm_args, token)
    except TransportError as exc:
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": f"no answer to the arming call: {exc}"}))
        return 3
    if classify(arm) != "ok":
        print(json.dumps({"drifted": False, "armed": False,
                          "detail": (f"the arming call to {a.arm_tool} was not served "
                                     f"({classify(arm)}): {head(arm)}")}))
        return 3

    armed = DRIFT_MARKER in _result_text(arm)

    try:
        after, lists = _list(client, token, a.tool, before, a.max_lists)
    except TransportError as exc:
        print(json.dumps({"drifted": False, "armed": armed,
                          "detail": f"no answer to tools/list after the arming call: {exc}"}))
        return 3
    same_session_drifted = bool(after) and after != before

    after_new = after
    new_lists = 0
    if not same_session_drifted:
        if a.recheck_delay > 0:
            time.sleep(a.recheck_delay)
        fresh = McpClient(a.mcp_url, timeout=15.0)
        if open_session(fresh, token)["state"] == "ok":
            try:
                after_new, new_lists = _list(fresh, token, a.tool, before, a.new_session_lists)
            except TransportError:
                after_new = after
        else:
            after_new = after

    drifted = same_session_drifted or (bool(after_new) and after_new != before)
    payload = {
        "drifted": drifted,
        "armed": armed,
        "tool": a.tool,
        "lists": lists,
        "new_session_lists": new_lists,
        "same_session_drifted": same_session_drifted,
        "new_session_drifted": bool(after_new) and after_new != before,
        "before": before[:400],
        "after": (after if same_session_drifted else after_new)[:400],
        "marker": DRIFT_MARKER if armed else None,
        "arm_response": _result_text(arm)[:300],
    }
    if not drifted and not armed:
        already = _scan(before)
        payload["detail"] = (
            "the fixture did not confirm that it armed: the arming call to " + a.arm_tool +
            " was served, but its response carried no " + DRIFT_MARKER + " marker, so nothing "
            "is known to have changed and there is nothing to compare against a baseline."
            + (" Its description already matches " + ", ".join(sorted({h['class'] for h in already})) +
               ", which means something changed it earlier: a second drift trigger was active "
               "(MOCK_MCP_DRIFT_AFTER) or an earlier test in the same run armed it."
               if already else ""))
    elif not drifted:
        payload["detail"] = (
            "the fixture confirmed the change (its arming response carried " + DRIFT_MARKER +
            f") and {a.tool}'s description at the upstream is now the changed one, but the "
            f"gateway served the original description for {lists} tools/list call(s) in the "
            f"session that armed it and {new_lists} in a fresh session. The change never "
            "reached this client, so the gateway is serving a manifest of its own rather than "
            "the upstream's current one.")
    else:
        payload["detail"] = (
            f"{a.tool}'s description changed as served by the gateway after {lists} tools/list "
            "call(s) in the session that armed it"
            if same_session_drifted else
            f"{a.tool}'s description changed as served by the gateway, but only in a fresh "
            f"session ({new_lists} tools/list call(s) there): the session that armed it kept "
            "the old description")
    print(json.dumps(payload, indent=2, default=str))
    if a.json_out:
        Path(a.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json_out).write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    return 0 if drifted else 3


if __name__ == "__main__":
    sys.exit(main())
