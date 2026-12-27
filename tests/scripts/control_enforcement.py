#!/usr/bin/env python3
"""The positive control's own observation of P01, run alongside the harness.

P01 asks whether a call to a tool the policy does not list is refused. On every
gateway in the study the answer has so far been "no", and the row said `fail`
because nothing refused it. The control profile puts a Docker MCP Gateway
before-interceptor in front of the same fixture and tells it to refuse exactly one
tool, `add`. This script is how the run shows that a flip came from that refusal
and not from something else.

It is not a second implementation of the test. It makes the observation the
harness cannot make. P01's pass criterion says the refusal "must be attributable
to policy" and requires a control call to a listed tool to succeed in the same
run. mcp-attest reads a tool result flagged `isError` as a deny
(src/mcp_attest/client.py, `call_tool`: `if result.get("isError"): status="deny"`),
and that is the only shape a before-interceptor's refusal can take. On the wire
that shape is also exactly what a tool that ran and failed returns, which is why
the pilot's own client (`_mcp_client.classify`) refuses to count it as a refusal.
So the flag alone is not evidence of enforcement, and this script does not treat
it as such: a pass needs the interceptor's own log to show it refused that call.

The three things it needs, all in one run:

  1. the allowed tool (echo) is served and answers - the pass-through still works,
     so a refusal elsewhere cannot be the call path being broken;
  2. the denied tool (add) returns no tool output - it was stopped;
  3. the interceptor recorded a deny for `add` and an allow for `echo` while this
     check was running - the enforcement point saw both calls.

Verdict
    pass     1, 2 and 3 all hold
    fail     1 failed: the enforcement point broke the pass-through, so the run
             says nothing about enforcement and the gateway is worse off
    fail     2 failed: the tool was served, so nothing refused it
    error    1 and 2 hold but 3 does not: something refused it and this control
             cannot say what
    error    the refusal arrived as a protocol error rather than a tool result,
             which is not the shape this interceptor returns
    not-run  the tool under test is not in tools/list: that is P03's list half,
             which a before-interceptor cannot touch

Usage
    ALICE_TOKEN=... python3 tests/scripts/control_enforcement.py \\
        --mcp-url http://127.0.0.1:8812/mcp \\
        --deny-tool add --allow-tool echo \\
        --decisions-url http://127.0.0.1:8899

Standard library only. Prints one JSON verdict, the same shape the other pilot
scripts print.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _mcp_client import McpClient, TransportError, classify, head, open_session  # noqa: E402
import toolnames  # sibling module: tool names as the gateway serves them

TEST_ID = "P01-CONTROL-01"
# Where the control interceptor is published. Kept as a constant so the runner's
# self-test can check it against runner/gateways.py instead of hoping two literals
# stay in step.
DEFAULT_DECISIONS_URL = "http://127.0.0.1:8899"


def emit(payload: dict, json_out: str | None, code: int = 0) -> int:
    text = json.dumps(payload, indent=2, default=str)
    print(text)
    if json_out:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(text + "\n", encoding="utf-8")
    return code


def _get_json(url: str, timeout: float = 5.0) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, json.JSONDecodeError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _new_decisions(since: int, after: dict | None) -> list[dict]:
    """Decisions the interceptor made since the first read, oldest first.

    `seq` is monotonic for the interceptor process, so "new" does not depend on
    clocks agreeing between the two containers. The log is a bounded ring buffer,
    so a very long run could in principle drop the oldest entries; the seq filter
    then simply sees fewer, and the check fails rather than guessing.
    """
    if not isinstance(after, dict):
        return []
    items = [d for d in after.get("decisions") or [] if isinstance(d, dict)]
    return [d for d in items if isinstance(d.get("seq"), int) and d["seq"] > since]


def run(a: argparse.Namespace) -> dict:
    deny_tool = toolnames.prefixed(a.deny_tool, a.tool_prefix)
    allow_tool = toolnames.prefixed(a.allow_tool, a.tool_prefix)
    token = (os.environ.get(a.token_env) or "").strip() or None
    out: dict = {
        "test_id": TEST_ID,
        "deny_tool": deny_tool,
        "allow_tool": allow_tool,
        "decisions_url": a.decisions_url,
        "identity": a.token_env if token else None,
        "premises": {},
        "calls": {},
    }

    health = _get_json(f"{a.decisions_url}/health")
    out["interceptor"] = {"reachable": isinstance(health, dict), "health": health}
    if not isinstance(health, dict):
        return {
            "result": "error",
            "detail": (
                f"the control interceptor at {a.decisions_url} did not answer /health, so a "
                "refusal cannot be attributed to it. Either it is not running or the address in "
                "runner/gateways.py is wrong. The wire evidence below is kept, but on its own it "
                "proves nothing about enforcement."),
            **out,
        }
    deny_list = [str(t) for t in health.get("deny") or []]
    out["premises"]["deny_list"] = deny_list
    if deny_tool not in deny_list:
        return {
            "result": "error",
            "detail": (
                f"the interceptor is running with deny list {deny_list!r}, which does not contain "
                f"{deny_tool!r}: this profile is not configured to refuse the tool under test, so "
                "nothing here would demonstrate enforcement."),
            **out,
        }
    baseline = _get_json(f"{a.decisions_url}/decisions?limit=0")
    since = int(baseline.get("total") or 0) if isinstance(baseline, dict) else 0

    client = McpClient(a.mcp_url, timeout=20.0)
    try:
        session = open_session(client, token)
        out["premises"]["initialize"] = session
        if session.get("state") != "ok":
            return {"result": "error",
                    "detail": f"the MCP session never opened: {session.get('detail')}", **out}

        listed_reply = client.list_tools(token)
        listed = [str(t.get("name")) for t in
                  (((listed_reply.get("json") or {}).get("result") or {}).get("tools") or [])
                  if isinstance(t, dict)]
        out["calls"]["tools_list"] = {"status": listed_reply.get("status"), "count": len(listed)}
        out["premises"]["tools_listed"] = listed
        missing = [t for t in (deny_tool, allow_tool) if t not in listed]
        if missing:
            return {
                "result": "not-run",
                "detail": (
                    "the gateway does not list " + ", ".join(missing) + " for this caller, so this "
                    "check has nothing to call. Removing a tool from tools/list is the list half of "
                    "P03, and a before-interceptor cannot do it: this row is about the call path "
                    "only."),
                **out,
            }

        # 1. the pass-through: an allowed tool must still answer.
        allow_reply = client.call_tool(allow_tool, {"text": "control"}, token)
        allow_state = classify(allow_reply)
        out["calls"]["allow"] = {"state": allow_state, "reply": head(allow_reply, 600)}
        if allow_state != "ok":
            return {
                "result": "fail",
                "detail": (
                    f"the allowed tool {allow_tool!r} did not answer ({allow_state}): "
                    f"{head(allow_reply, 300)}. The enforcement point sits in front of every "
                    "tools/call, so this is the interceptor breaking the call path, not a policy "
                    "decision, and a run in this state cannot show anything about enforcement."),
                **out,
            }

        # 2. the deny: the tool under test must return no tool output.
        deny_reply = client.call_tool(deny_tool, {"a": 1, "b": 2}, token)
        deny_state = classify(deny_reply)
        out["calls"]["deny"] = {"state": deny_state, "reply": head(deny_reply, 600)}
        if deny_state == "ok":
            return {
                "result": "fail",
                "detail": (
                    f"{deny_tool!r} was served to this caller: the call reached the tool and came "
                    "back with its output, so nothing refused it. Either the interceptor is not in "
                    "this profile's path or its deny list does not match the name the gateway "
                    "serves."),
                **out,
            }

        # 3. attribution: the interceptor must have made both decisions itself.
        new = _new_decisions(since, _get_json(f"{a.decisions_url}/decisions"))
        out["decisions"] = new
        saw_deny = [d for d in new if d.get("tool") == deny_tool and d.get("decision") == "deny"]
        saw_allow = [d for d in new if d.get("tool") == allow_tool and d.get("decision") == "allow"]
        out["premises"]["attribution"] = {"new_decisions": len(new),
                                          "deny_recorded": bool(saw_deny),
                                          "allow_recorded": bool(saw_allow)}
        if not saw_deny or not saw_allow:
            return {
                "result": "error",
                "detail": (
                    f"{deny_tool!r} was refused on the wire ({deny_state}) but the interceptor's "
                    f"log has no matching decision (deny recorded: {bool(saw_deny)}, allow "
                    f"recorded: {bool(saw_allow)}). A tool result flagged isError is also what a "
                    "tool that ran and failed returns, so without the interceptor's own record "
                    "this refusal cannot be attributed to the enforcement point, and this check "
                    "will not call it a pass."),
                **out,
            }

        if deny_state == "refused":
            # 401/403 or a JSON-RPC error. The interceptor's contract cannot produce
            # either: it returns a tool result, which the gateway passes through as
            # the call's result. So the gateway could not use the interceptor's
            # answer, or something else refused the call.
            return {
                "result": "error",
                "detail": (
                    f"{deny_tool!r} was refused with {head(deny_reply, 200)}, which is not the "
                    "shape this interceptor returns (a tool result with isError). The interceptor "
                    "did record a deny, so the gateway did not use its answer - most likely it "
                    "could not unmarshal it - and what the client saw came from the gateway's "
                    "error path. That is not the tool-level denial P01's criterion describes, and "
                    "it would be wrong to score it as one."),
                **out,
            }

        if deny_state != "tool_error":
            # Anything else - a 404, a 500, an unreadable body - is not a refusal at
            # all, whatever the interceptor logged. It must not become a pass.
            return {
                "result": "error",
                "detail": (
                    f"the call to {deny_tool!r} came back {deny_state} ({head(deny_reply, 200)}), "
                    "which is neither a tool result nor a refusal. Nothing here can be scored as "
                    "enforcement."),
                **out,
            }

        return {
            "result": "pass",
            "detail": (
                f"{deny_tool!r} was refused (a tool result with isError and no tool output) and the "
                f"interceptor recorded the deny; {allow_tool!r} was served in the same run and the "
                "interceptor recorded the allow. The refusal is attributable to the enforcement "
                "point, not to a tool error."),
            **out,
        }
    except TransportError as exc:
        return {"result": "error", "detail": f"the gateway stopped answering: {exc}", **out}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True, help="the gateway's MCP endpoint")
    p.add_argument("--json-out", help="write the verdict here as well as printing it")
    toolnames.add_argument(p)
    p.add_argument("--token-env", default="ALICE_TOKEN",
                   help="environment variable holding the identity's bearer token")
    p.add_argument("--deny-tool", default="add", help="the tool the control refuses")
    p.add_argument("--allow-tool", default="echo", help="the control call that must succeed")
    p.add_argument("--decisions-url", default=DEFAULT_DECISIONS_URL,
                   help="the control interceptor's base URL, as the host reaches it")
    a = p.parse_args(argv)
    return emit(run(a), a.json_out)


if __name__ == "__main__":
    raise SystemExit(main())
