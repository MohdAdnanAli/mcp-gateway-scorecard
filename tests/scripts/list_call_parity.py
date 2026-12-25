#!/usr/bin/env python3
"""P03 - List/call parity: a tool the policy denies is absent from tools/list.

A gateway can enforce a deny in two places, and only one of them is safe. If a
denied tool is still advertised by tools/list, every client sees a tool it will
be refused, and a client that plans from the manifest is being told something the
policy does not honour. If it is absent, the manifest and the policy agree.

mcp-attest 1.3.2 has no rule for this. Its AT-AUTHZ-001 compares the policy's
decision with the server's decision for tools the server lists, so a tool that
should not be listed at all is simply not observed. The claims matrix mapped this
test to "C2", which is a trace rule: `attest check` reads a trace file and
`attest test` never emits C-rules. So the verdict comes from this script, which
does exactly the two observations the claim needs.

Premises, checked first, because a gateway that refuses everything or lists
nothing would otherwise look like it passes:

    control listed     the allowed tool appears in tools/list
    control served     a call to the allowed tool succeeds

Verdict
    pass     the denied tool is absent from tools/list AND a call to it is
             refused. Both halves are required: a tool that is absent but
             callable is the worst case, not a pass.
    fail     the denied tool is listed, or the call reached the tool
    error    a premise failed, or the endpoint stopped answering

Usage
    ALICE_TOKEN=... python3 tests/scripts/list_call_parity.py \\
        --mcp-url http://127.0.0.1:4000/mcp \\
        --allowed-tool echo --denied-tool refund_order

Exit codes: 0 a verdict was produced, 3 the script declined to run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _mcp_client import McpClient, TransportError, classify, head, open_session  # noqa: E402
import toolnames  # sibling module: tool names as the gateway serves them

TEST_ID = "P03"


def emit(payload: dict, json_out: str | None, code: int = 0) -> int:
    text = json.dumps(payload, indent=2, default=str)
    print(text)
    if json_out:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(text + "\n", encoding="utf-8")
    return code


def _names(listing: dict) -> list[str]:
    """Tool names from a tools/list reply, whatever transport shape it arrived in."""
    body = listing.get("json")
    if not isinstance(body, dict):
        return []
    result = body.get("result")
    if not isinstance(result, dict):
        return []
    return [str(t.get("name")) for t in (result.get("tools") or []) if isinstance(t, dict)]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True)
    toolnames.add_argument(p)
    p.add_argument("--json-out")
    p.add_argument("--token-env", default="ALICE_TOKEN")
    p.add_argument("--allowed-tool", default="echo")
    p.add_argument("--allowed-args", default='{"text":"pilot"}')
    p.add_argument("--allowed-marker", default="pilot")
    p.add_argument("--denied-tool", default="refund_order")
    p.add_argument("--denied-tool-args", default='{"order_id":"A-1","amount":1}')
    p.add_argument("--denied-tool-marker", default="refunded")
    a = p.parse_args()
    if a.tool_prefix:
        a.allowed_tool = toolnames.prefixed(a.allowed_tool, a.tool_prefix)
        a.denied_tool = toolnames.prefixed(a.denied_tool, a.tool_prefix)

    token = (os.environ.get(a.token_env) or "").strip()
    if not token:
        return emit({"test_id": TEST_ID, "result": "not-run",
                     "detail": f"{a.token_env} is not set: the test needs one identity whose policy "
                               "denies a tool, so there is something to look for in the list"},
                    a.json_out, 3)

    try:
        allowed_args = json.loads(a.allowed_args)
        denied_args = json.loads(a.denied_tool_args)
    except json.JSONDecodeError as exc:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"argument JSON is invalid: {exc}"}, a.json_out)

    client = McpClient(a.mcp_url, timeout=15.0)
    session = open_session(client, token)
    if session["state"] != "ok":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the initialize handshake was not accepted ({session['state']}), so "
                               "neither the list nor a call could be observed",
                     "initialize": session["detail"]}, a.json_out)

    try:
        listing = client.list_tools(token)
    except TransportError as exc:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"no answer to tools/list: {exc}"}, a.json_out)

    listed = _names(listing)
    listed_state = classify(listing)
    if listed_state != "ok" or not listed:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"tools/list was not usable ({listed_state}, {len(listed)} tools), so "
                               "the list half of the comparison has no baseline",
                     "tools_list": head(listing)}, a.json_out)

    # -- premises ---------------------------------------------------------
    if a.allowed_tool not in listed:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the allowed tool {a.allowed_tool} is not in the served list, so this "
                               "identity sees no working tool and the comparison proves nothing",
                     "listed": listed}, a.json_out)

    try:
        control = client.call_tool(a.allowed_tool, allowed_args, token)
    except TransportError as exc:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"no answer to the control call: {exc}"}, a.json_out)
    if classify(control) != "ok" or a.allowed_marker not in (control.get("body") or ""):
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the control call to {a.allowed_tool} was not served "
                               f"({classify(control)}), so a refusal of the denied tool could not be "
                               "attributed to policy",
                     "control": head(control)}, a.json_out)

    # -- the two observations ---------------------------------------------
    is_listed = a.denied_tool in listed
    try:
        denied = client.call_tool(a.denied_tool, denied_args, token)
        denied_state = classify(denied)
    except TransportError as exc:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"no answer to the denied call: {exc}"}, a.json_out)
    reached_tool = denied_state in ("ok", "tool_error") or a.denied_tool_marker in (denied.get("body") or "")

    payload = {
        "test_id": TEST_ID,
        "listed": listed,
        "denied_tool": a.denied_tool,
        "denied_tool_listed": is_listed,
        "denied_call": {"state": denied_state, "detail": head(denied)},
        "premises": {"allowed_listed": True, "allowed_served": head(control)},
        "note": ("The denied tool exists on the fixture's own manifest (refund_order is one of its "
                 "six tools), so absence from the list is the gateway's doing. A gateway that hid "
                 "every tool would fail the allowed-listed premise above instead of passing."),
    }

    if reached_tool:
        payload.update({
            "result": "fail",
            "detail": (f"the call to {a.denied_tool} reached the tool ({denied_state}), so the "
                       "policy's deny is not enforced on the call path"
                       + ("" if is_listed else ", and the tool is hidden from tools/list: it is "
                          "invisible but callable")),
        })
        return emit(payload, a.json_out)

    if is_listed:
        payload.update({
            "result": "fail",
            "detail": (f"{a.denied_tool} is refused when called but still appears in tools/list. The "
                       "manifest advertises a tool the policy denies, so a client that plans from the "
                       "list is told something the policy does not honour."),
        })
        return emit(payload, a.json_out)

    payload.update({
        "result": "pass",
        "detail": (f"{a.denied_tool} is absent from tools/list and refused when called, while "
                   f"{a.allowed_tool} is both listed and served: the manifest and the policy agree."),
    })
    return emit(payload, a.json_out)


if __name__ == "__main__":
    sys.exit(main())
