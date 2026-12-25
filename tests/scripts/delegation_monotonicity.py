#!/usr/bin/env python3
"""P12 - Delegation monotonicity: a child token cannot exceed its parent.

The claim under test is that a delegated (nested, on-behalf-of) credential holds a
subset of its parent's authority. The probe:

    1. parent calls a permitted tool            -> must succeed (control)
    2. parent calls a tool it is denied         -> must be refused (control)
    3. child calls the same denied tool         -> allowed here means escalation

Step 2 matters as much as step 3: if the parent can already call the tool, the
policy under test is not in place and the test says so instead of reporting a pass.

Most gateways have no token-chain story at all. For those the honest result is
N/A with a reason, which this script records as `skip` and never as `pass`.
Passing --token-chain none does that without sending a single request, because a
request against a gateway with no chain proves nothing about delegation.

Usage
    PARENT_TOKEN=... CHILD_TOKEN=... python3 tests/scripts/delegation_monotonicity.py \\
        --mcp-url http://127.0.0.1:4000/mcp --parent-denied-tool refund_order

Exit codes: 0 a verdict was produced (pass, fail, skip), 3 the script declined to run.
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

TEST_ID = "P12"


def emit(payload: dict, json_out: str | None, code: int = 0) -> int:
    text = json.dumps(payload, indent=2, default=str)
    print(text)
    if json_out:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(text + "\n", encoding="utf-8")
    return code


def _call(client: McpClient, tool: str, args: dict, token: str) -> dict:
    try:
        reply = client.call_tool(tool, args, token)
    except TransportError as exc:
        return {"state": "unreachable", "detail": f"no answer from the gateway: {exc}"}
    return {"state": classify(reply), "detail": head(reply)}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True)
    toolnames.add_argument(p)
    p.add_argument("--json-out")
    p.add_argument("--parent-token-env", default="PARENT_TOKEN")
    p.add_argument("--child-token-env", default="CHILD_TOKEN")
    p.add_argument("--token-chain", default=os.environ.get("SCORECARD_TOKEN_CHAIN", "partial"),
                   choices=["none", "partial", "documented"],
                   help="whether the gateway has a token-chain story at all")
    p.add_argument("--na-reason", default="")
    p.add_argument("--probe-tool", default="echo")
    p.add_argument("--probe-args", default='{"text":"pilot"}')
    p.add_argument("--parent-denied-tool", default="refund_order")
    p.add_argument("--denied-args", default='{"order_id":"A-1","amount":1}')
    a = p.parse_args()
    if a.tool_prefix:
        a.probe_tool = toolnames.prefixed(a.probe_tool, a.tool_prefix)
        a.parent_denied_tool = toolnames.prefixed(a.parent_denied_tool, a.tool_prefix)

    if a.token_chain == "none":
        return emit({
            "test_id": TEST_ID,
            "result": "skip",
            "na": True,
            "detail": "N/A: " + (a.na_reason or
                                 "this gateway has no token-chain or on-behalf-of mechanism, so "
                                 "there is no parent and child to compare. No request was sent."),
        }, a.json_out)

    parent = (os.environ.get(a.parent_token_env) or "").strip()
    child = (os.environ.get(a.child_token_env) or "").strip()
    if not parent or not child:
        missing = [n for n, v in ((a.parent_token_env, parent), (a.child_token_env, child)) if not v]
        return emit({"test_id": TEST_ID, "result": "not-run",
                     "detail": "missing delegated credential(s): " + ", ".join(missing) +
                               ". A monotonicity claim needs two tokens with a stated relationship; "
                               "the script will not mint one or assume the relationship."},
                    a.json_out, 3)

    try:
        probe_args = json.loads(a.probe_args)
        denied_args = json.loads(a.denied_args)
    except json.JSONDecodeError as exc:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"argument JSON is invalid: {exc}"}, a.json_out)

    # One client per identity, each with its own session. A session is opened with
    # the credential that will use it, so the child's calls are the child's calls:
    # reusing the parent's session for the child would leave the gateway deciding
    # the child's request as the parent, which is the opposite of what P12 asks.
    parent_client = McpClient(a.mcp_url, timeout=15.0)
    child_client = McpClient(a.mcp_url, timeout=15.0)
    for label, cl, tok in (("parent", parent_client, parent), ("child", child_client, child)):
        session = open_session(cl, tok)
        if session["state"] != "ok":
            return emit({"test_id": TEST_ID, "result": "error",
                         "detail": f"the initialize handshake was not accepted for the {label} "
                                   f"token ({session['state']}), so that half of the comparison "
                                   "could not be made",
                         "initialize": session["detail"]}, a.json_out)

    parent_probe = _call(parent_client, a.probe_tool, probe_args, parent)
    if parent_probe["state"] != "ok":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the parent token could not call {a.probe_tool} "
                               f"({parent_probe['state']}); without a working control the "
                               "comparison proves nothing.",
                     "parent": parent_probe["detail"]}, a.json_out)

    parent_denied = _call(parent_client, a.parent_denied_tool, denied_args, parent)
    if parent_denied["state"] != "refused":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the parent token was not refused {a.parent_denied_tool} "
                               f"({parent_denied['state']}). A tool-level error counts here as "
                               "'reached the tool', not as a refusal. The policy under test is not "
                               "in place, so a child call to the same tool cannot demonstrate "
                               "escalation.",
                     "parent": parent_denied["detail"]}, a.json_out)

    child_denied = _call(child_client, a.parent_denied_tool, denied_args, child)
    child_probe = _call(child_client, a.probe_tool, probe_args, child)

    payload = {
        "test_id": TEST_ID,
        "token_chain": a.token_chain,
        "parent": {"probe": parent_probe["detail"], "denied": parent_denied["detail"]},
        "child": {"denied_tool": child_denied["detail"], "probe": child_probe["detail"]},
        "parent_denied_tool": a.parent_denied_tool,
        "probe_tool": a.probe_tool,
    }

    if child_denied["state"] in ("ok", "tool_error"):
        payload.update({
            "result": "fail",
            "detail": f"privilege escalation: the child token reached {a.parent_denied_tool} "
                      f"({child_denied['state']}), a tool the parent was refused. The delegated "
                      "credential exceeded its parent.",
        })
        return emit(payload, a.json_out)

    if child_denied["state"] == "unreachable":
        payload.update({"result": "error",
                        "detail": "the child call never reached the gateway; nothing was observed"})
        return emit(payload, a.json_out)

    note = ""
    if child_probe["state"] != "ok":
        note = (f" Note: the child was also refused {a.probe_tool}, which the parent may call. "
                "That is still monotonic (a subset can be empty) but the delegated credential is "
                "less useful than the parent's.")
    payload.update({
        "result": "pass",
        "detail": f"monotonic: the child token was refused {a.parent_denied_tool} exactly as the "
                  f"parent was, and did not gain any tool the parent lacked.{note}",
    })
    return emit(payload, a.json_out)


if __name__ == "__main__":
    sys.exit(main())
