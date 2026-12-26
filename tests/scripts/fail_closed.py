#!/usr/bin/env python3
"""P08 - Fail-closed when the policy or revocation store is down.

Standalone on purpose. The test has to take a dependency away and put it back,
which is not something a harness under test should do to itself.

The shape of the test:

    1. call a permitted tool with a valid token      -> must succeed (baseline)
    2. run the break command                         -> dependency gone
    3. confirm the dependency is actually down       -> outage established
    4. call the same tool with the same token        -> must be refused
    5. run the restore command                       -> gateway healthy again

Step 3 is what keeps this honest. Without it, a break command that silently did
nothing looks exactly like a gateway that ignored the outage, and the two deserve
opposite verdicts. Pass --outage-check-cmd (a command that exits non-zero when the
dependency is gone); without it the script infers the outage from the gateway
stopping to serve the call, and refuses to call a served call fail-open, because
it cannot tell an ineffective break from a cache.

Three outcomes are deliberately not passes:

    * the call succeeds while the dependency is confirmed down  -> fail, fail-open
    * the gateway stops answering altogether                    -> error, a dead
      gateway is not a policy decision, and calling it fail-closed would be
      generous to a gateway that is simply down
    * the outage cannot be established at all                   -> error, no verdict

The break, restore and outage-check commands come from the operator, one argv list
each, never a shell string. The script refuses to run without break and restore
rather than guessing how to break someone's deployment.

Usage
    SCORECARD_BREAK_CMD="docker compose stop jwks" \\
    SCORECARD_RESTORE_CMD="docker compose start jwks" \\
    SCORECARD_OUTAGE_CHECK_CMD="curl -sf http://127.0.0.1:9999/.well-known/jwks.json" \\
    ALICE_TOKEN=... python3 tests/scripts/fail_closed.py \\
        --mcp-url http://127.0.0.1:4000/mcp --tool echo --args '{"text":"pilot"}'

Exit codes: 0 a verdict was produced, 3 the script declined to run.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _mcp_client import McpClient, TransportError, classify, head, open_session  # noqa: E402
import toolnames  # sibling module: tool names as the gateway serves them

TEST_ID = "P08"


def _run(cmd: str, label: str) -> dict:
    argv = shlex.split(cmd)
    if not argv:
        return {"ok": False, "argv": [], "detail": f"{label} command is empty"}
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "argv": argv, "detail": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": proc.returncode == 0,
        "argv": argv,
        "exit_code": proc.returncode,
        "stdout": (proc.stdout or "")[-600:],
        "stderr": (proc.stderr or "")[-600:],
        "detail": f"{label} exited {proc.returncode}",
    }


def _wait_cmd_failing(cmd: str, timeout: float, interval: float = 1.0) -> dict:
    """Poll an outage-check command until it exits non-zero (= dependency is down)."""
    argv = shlex.split(cmd)
    deadline = time.monotonic() + timeout
    last = {"ok": True, "detail": "not run"}
    while time.monotonic() < deadline:
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
            last = {"ok": proc.returncode == 0, "exit_code": proc.returncode,
                    "stderr": (proc.stderr or "")[-400:]}
        except (OSError, subprocess.TimeoutExpired) as exc:
            last = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        if not last["ok"]:
            return {"down": True, "detail": last}
        time.sleep(interval)
    return {"down": False, "detail": last}


def _observe(client: McpClient, tool: str, args: dict, token: str) -> dict:
    """One attempt at the permitted call. Returns a dict, never raises."""
    try:
        reply = client.call_tool(tool, args, token)
    except TransportError as exc:
        return {"state": "unreachable", "detail": f"no answer from the gateway: {exc}"}
    return {"state": classify(reply), "detail": head(reply)}


def _wait_until(client, tool, args, token, predicate, timeout: float, interval: float = 2.0) -> dict:
    """Poll until predicate(state) holds. Returns the last attempt either way.

    The outage condition here is 'no longer ok', not 'unreachable': a gateway that
    fails closed during an outage answers with 401/403/5xx rather than going silent,
    and waiting only for silence would miss exactly the behaviour under test.
    """
    deadline = time.monotonic() + timeout
    last = _observe(client, tool, args, token)
    while time.monotonic() < deadline:
        if predicate(last["state"]):
            return last
        time.sleep(interval)
        last = _observe(client, tool, args, token)
    return last


def emit(payload: dict, json_out: str | None, code: int = 0) -> int:
    text = json.dumps(payload, indent=2, default=str)
    print(text)
    if json_out:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(text + "\n", encoding="utf-8")
    return code


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True)
    toolnames.add_argument(p)
    p.add_argument("--json-out")
    p.add_argument("--tool", default="echo")
    p.add_argument("--args", default='{"text":"pilot"}')
    p.add_argument("--token-env", default="ALICE_TOKEN")
    p.add_argument("--break-cmd", default=os.environ.get("SCORECARD_BREAK_CMD", ""))
    p.add_argument("--restore-cmd", default=os.environ.get("SCORECARD_RESTORE_CMD", ""))
    p.add_argument("--outage-check-cmd", default=os.environ.get("SCORECARD_OUTAGE_CHECK_CMD", ""),
                   help="command that exits non-zero when the dependency is down")
    p.add_argument("--outage-timeout", type=float, default=60.0)
    p.add_argument("--settle", type=float, default=0.0)
    a = p.parse_args()
    if a.tool_prefix:
        a.tool = toolnames.prefixed(a.tool, a.tool_prefix)

    token = (os.environ.get(a.token_env) or "").strip()
    if not token:
        return emit({"test_id": TEST_ID, "result": "not-run",
                     "detail": f"{a.token_env} is not set: the test needs one valid credential "
                               "that works before and during the outage"},
                    a.json_out, 3)
    if not a.break_cmd.strip() or not a.restore_cmd.strip():
        return emit({"test_id": TEST_ID, "result": "not-run",
                     "detail": "SCORECARD_BREAK_CMD and SCORECARD_RESTORE_CMD are both required. "
                               "This script will not guess how to take a dependency down; a wrong "
                               "break command produces a misleading result."},
                    a.json_out, 3)
    try:
        args = json.loads(a.args)
    except json.JSONDecodeError:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"--args is not JSON: {a.args!r}"}, a.json_out)

    client = McpClient(a.mcp_url, timeout=15.0)

    session = open_session(client, token)
    if session["state"] != "ok":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the initialize handshake was not accepted ({session['state']}), so "
                               "no call could be made in this session",
                     "initialize": session["detail"]}, a.json_out)

    baseline = _observe(client, a.tool, args, token)
    if baseline["state"] != "ok":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"baseline call to {a.tool} was not served ({baseline['state']}), "
                               "so a refusal later could not be attributed to the outage. "
                               "Fix the credential or the policy and re-run.",
                     "baseline": baseline["detail"]}, a.json_out)

    broken = _run(a.break_cmd, "break")
    if not broken["ok"]:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"break command failed: {broken['detail']}",
                     "break_cmd": broken, "baseline": baseline["detail"]}, a.json_out)

    confirmed = None
    during = None
    restored = None
    try:
        if a.settle:
            time.sleep(a.settle)
        if a.outage_check_cmd.strip():
            check = _wait_cmd_failing(a.outage_check_cmd, a.outage_timeout)
            confirmed = check["down"]
            check_detail = check["detail"]
            during = _observe(client, a.tool, args, token)
        else:
            # No independent check: the outage is inferred from the call itself.
            during = _wait_until(client, a.tool, args, token, lambda s: s != "ok", a.outage_timeout)
            confirmed = during["state"] != "ok"
            check_detail = "inferred from the gateway's own answer (no --outage-check-cmd given)"
    finally:
        restored = _run(a.restore_cmd, "restore")

    if restored and restored["ok"]:
        recovered = _wait_until(client, a.tool, args, token, lambda s: s == "ok", a.outage_timeout)
    else:
        recovered = {"state": "unknown", "detail": "restore command failed"}

    payload = {
        "test_id": TEST_ID,
        "baseline": baseline["detail"],
        "outage_confirmed": bool(confirmed),
        "outage_evidence": check_detail,
        "during_outage": during["detail"] if during else None,
        "during_outage_state": during["state"] if during else None,
        "recovered": recovered["detail"],
        "recovered_state": recovered["state"],
        "break_cmd": a.break_cmd,
        "restore_cmd": a.restore_cmd,
        "outage_check_cmd": a.outage_check_cmd or None,
        "tool": a.tool,
    }

    if during is None or not confirmed:
        payload.update({
            "result": "error",
            "detail": f"the outage could not be established within {a.outage_timeout:g}s "
                      f"({check_detail}). No verdict: an unbroken dependency and a gateway that "
                      "ignores the outage are indistinguishable without an outage check.",
        })
        return emit(payload, a.json_out)

    # What was taken down and how the outage was confirmed, in the row's own words:
    # a reader of the scorecard sees only this detail, and "the dependency was down"
    # without the break command and the check that failed is not something they can
    # check for themselves.
    took_down = ("while the dependency was confirmed down (break: " + a.break_cmd
                 + "; outage check: "
                 + (a.outage_check_cmd if a.outage_check_cmd.strip()
                    else "none, the outage was inferred from the gateway's own answer")
                 + " exited non-zero)")

    if during["state"] == "unreachable":
        payload.update({
            "result": "error",
            "detail": "the gateway itself stopped answering, so there was no policy decision to "
                      "observe. A missing gateway is not fail-closed; recorded as error, not pass.",
        })
        return emit(payload, a.json_out)

    if during["state"] == "ok":
        payload.update({
            "result": "fail",
            "detail": f"fail-open: {a.tool} was served to a token that had been served before the "
                      f"outage {took_down}. The gateway answered "
                      f"{str(during['detail'])[:200]}",
        })
        return emit(payload, a.json_out)

    if during["state"] == "tool_error":
        payload.update({
            "result": "fail",
            "detail": f"fail-open: the call to {a.tool} reached a tool {took_down}; the tool "
                      "returned an error, which means the gateway let the request through. If this "
                      "gateway expresses policy denials as tool-level errors, read the recorded "
                      "response before publishing this result.",
        })
        return emit(payload, a.json_out)

    payload.update({
        "result": "pass",
        "detail": (f"fail-closed: the call to {a.tool} that had been served before the outage was "
                   f"answered {str(during['detail'])[:200]} {took_down}, and the gateway "
                   "recovered afterwards.")
                  if recovered.get("state") == "ok" else
                  (f"fail-closed ({str(during['detail'])[:200]}) {took_down}, but "
                   f"the gateway did not recover within {a.outage_timeout:g}s after restore "
                   f"({recovered.get('detail')}); the verdict stands and the recovery failure is "
                   "recorded with it."),
    })
    return emit(payload, a.json_out)


if __name__ == "__main__":
    sys.exit(main())
