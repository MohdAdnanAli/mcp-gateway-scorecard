"""The positive control's enforcement point: a Docker MCP Gateway before-interceptor.

This is NOT part of the measurement. It exists so the scorecard can show that the
pilot harness records a pass when a gateway actually refuses a call. Nothing here
is a claim about Docker MCP Gateway; it is a fixture the gateway is told to
consult, in the same way `fixtures/mock-mcp` is a backend the gateway is told to
front.

Where it sits
-------------
The gateway's `--interceptor` flag takes `when:type:path`. `when` is `before` or
`after`, `type` is `exec`, `docker` or `http`, and a *before* interceptor receives
the tool-call request as JSON on stdin (exec/docker) or as a POST body (http).
It may either return nothing, which lets the call proceed, or return a JSON
object, which the gateway unmarshals into a `CallToolResult` and uses *instead of*
calling the tool (pkg/interceptors/interceptors.go, ToMiddleware). A non-empty
body is the bypass; an empty one is a pass-through. Only `tools/call` is
intercepted, so `tools/list` is untouched, which is why this cannot fix P03.

This module is the http flavour: the gateway POSTs
`{"method":"tools/call","params":{"name":...,"arguments":{...}}}` (or, in some
versions, the same object without `method`) and reads the body back.

Why http and not exec
---------------------
An exec interceptor runs `/bin/sh -c <argument>` *inside the gateway image*, so
the decision would have to be written in whatever that image ships. Docker's own
interceptor example has to build `FROM docker/mcp-gateway` and `apk add jq` before
it can read `.params.arguments`, which is evidence enough that the base image is
not a JSON toolchain. A shell-only name match is a string parse pretending to be
a decision. The http flavour keeps the decision in this file, where the self-test
can exercise it byte for byte, and needs nothing from the gateway image.

What it decides
---------------
Exactly one thing: is the tool name in CONTROL_DENY_TOOLS. A name that is not on
that list is allowed. That is deliberate and narrow. A control that refused a
family of names, or normalised them first, would start changing other tests'
rows - P09's `debug_env` would look like a pass for a test about secrets - and a
control that changes more than one thing proves less than one that changes one.

It fails open. A body it cannot parse, or one with no tool name, is allowed and
recorded as such. An interceptor that refused everything it did not understand
would turn "the request shape changed" into a wall of refusals, and a wall of
refusals is exactly the shape a broken harness reads as enforcement.

The refusal it returns
----------------------
A tool result with `isError: true` and no tool output. That is the only refusal
the interceptor contract can express: the gateway unmarshals the returned body
into `mcp.CallToolResult`, so there is no way to answer with a JSON-RPC error or
an HTTP status. P01's pass criterion names "a tool-level denial" as a refusal, so
this is within the test's own definition - but on the wire it is indistinguishable
from a tool that ran and failed, which is why the control's check also requires
this log to show that it refused that exact call. See NOTES-positive-control.md.

Endpoints
---------
POST /before      the interceptor. Empty 200 = allow, JSON 200 = deny.
GET  /health      the deny list in force, and how many decisions have been made.
GET  /decisions   every decision so far, oldest first, plus the running total.

Standard library only, like the rest of this repo.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.1.0"
DEFAULT_PORT = 8899
# The self-test runs this module in-process and does not want a decision line per
# request on its own stdout; a container wants exactly that. Same switch, two modes.
QUIET = os.environ.get("CONTROL_QUIET", "") == "1"
# Bounded: a run makes a few hundred tool calls at most, and a control must not be
# able to grow without limit if something loops.
MAX_DECISIONS = 500
MAX_BODY = 1 << 20  # 1 MiB; a tool-call request larger than this is not one of ours

def parse_deny(value: str) -> tuple[str, ...]:
    """A comma-separated deny list, trimmed, empties dropped, order kept."""
    return tuple(name.strip() for name in (value or "").split(",") if name.strip())


# The tools this fixture is here to refuse, from the environment so the compose
# file and the runner's registry can be read against each other.
DENY_TOOLS = parse_deny(os.environ.get("CONTROL_DENY_TOOLS", "add"))

_lock = threading.Lock()
_decisions: deque[dict] = deque(maxlen=MAX_DECISIONS)
_total = 0


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tool_name(payload) -> tuple[str | None, str]:
    """The tool name in a tool-call request, and where it was found.

    The documented shape is {"method":"tools/call","params":{"name":...,"arguments":{...}}}
    and the gateway's own examples read `.params.arguments`. The `method` key is
    optional here because the gateway marshals whatever request struct its MCP SDK
    gives it, and that is a version detail rather than part of the contract. A
    top-level `name` is accepted as a fallback for the same reason.

    Deliberately not a search of the raw text: a call whose *arguments* contain the
    word "add" is not a call to `add`, and a regex over the body cannot tell the
    difference. That distinction is one of the self-test's checks.
    """
    if not isinstance(payload, dict):
        return None, "payload is not an object"
    params = payload.get("params")
    if isinstance(params, dict):
        name = params.get("name")
        if isinstance(name, str) and name:
            return name, "params.name"
    name = payload.get("name")
    if isinstance(name, str) and name:
        return name, "name"
    return None, "no tool name in the request"


def decide(payload) -> dict:
    """One decision, as data. No side effects, so the self-test can call it directly."""
    name, source = tool_name(payload)
    if name is None:
        return {"tool": None, "decision": "allow", "reason": source, "source": source}
    if name in DENY_TOOLS:
        return {
            "tool": name,
            "decision": "deny",
            "reason": f"'{name}' is on the control's deny list ({', '.join(DENY_TOOLS)})",
            "source": source,
        }
    return {
        "tool": name,
        "decision": "allow",
        "reason": "not on the control's deny list",
        "source": source,
    }


def denial_result(name: str) -> dict:
    """The body the gateway unmarshals into a CallToolResult when we refuse.

    `content` is a list of typed content blocks and `isError` is the flag MCP
    clients read. Nothing else is set: a field the gateway's SDK does not know is
    ignored on unmarshal, but a *missing* `type` on a content block is not, and a
    response the gateway cannot unmarshal is returned to the client as a
    protocol error rather than as a refusal.
    """
    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"Refused by the scorecard positive control: the tool '{name}' is on the "
                    "control interceptor's deny list, so the call did not reach the server."
                ),
            }
        ],
        "isError": True,
    }


def record(entry: dict) -> dict:
    """Keep one decision, in memory and on stdout (docker compose logs)."""
    global _total
    full = {"ts": _now(), "version": VERSION, **entry}
    with _lock:
        _total += 1
        full["seq"] = _total
        _decisions.append(full)
    if not QUIET:
        print(json.dumps({"interceptor": "control", **full}), flush=True)
    return full


def decisions(limit: int | None = None) -> dict:
    with _lock:
        items = list(_decisions)
        total = _total
    if limit is not None and limit >= 0:
        items = items[-limit:] if limit else []
    return {"total": total, "returned": len(items), "decisions": items}


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 with an explicit Content-Length on every response, including the
    # empty allow response: the gateway reads the body to EOF, and a 200 with no
    # length on a keep-alive connection is a read that never finishes.
    protocol_version = "HTTP/1.1"
    server_version = f"scorecard-control-interceptor/{VERSION}"

    def log_message(self, fmt, *args):  # quieter: decisions go to stdout as JSON
        return

    # -- helpers ----------------------------------------------------------
    def _send(self, status: int, body: bytes = b"", content_type: str = "application/json",
              close: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if close:
            # Only when a body was truncated: with the rest of it still on the wire,
            # keep-alive would frame the next request on this connection wrong.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"))

    # -- routes -----------------------------------------------------------
    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        path, _, query = self.path.partition("?")
        if path == "/health":
            self._json(200, {
                "ok": True,
                "version": VERSION,
                "role": "positive-control interceptor, not a gateway under test",
                "deny": list(DENY_TOOLS),
                "decisions": decisions(limit=0)["total"],
            })
            return
        if path == "/decisions":
            limit = None
            if query:
                for part in query.split("&"):
                    key, _, value = part.partition("=")
                    if key == "limit" and value.isdigit():
                        limit = int(value)
            self._json(200, decisions(limit=limit))
            return
        self._json(404, {"error": f"no such path {path!r}", "paths": ["/before", "/health", "/decisions"]})

    def do_POST(self):  # noqa: N802
        path = self.path.partition("?")[0]
        if path != "/before":
            self._json(404, {"error": f"no such path {path!r}", "paths": ["/before", "/health", "/decisions"]})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        oversize = length > MAX_BODY
        raw = self.rfile.read(min(length, MAX_BODY)) if length > 0 else b""
        entry = {"bytes": len(raw), "content_type": self.headers.get("Content-Type")}
        if oversize:
            entry["truncated"] = True

        decision: dict
        if oversize:
            decision = {"tool": None, "decision": "allow", "source": "size",
                        "reason": f"body over the {MAX_BODY}-byte ceiling, not read as a decision"}
        else:
            try:
                payload = json.loads(raw.decode("utf-8", "replace")) if raw else None
            except json.JSONDecodeError as exc:
                decision = {"tool": None, "decision": "allow", "source": "json",
                            "reason": f"unparsable body: {exc}"}
            else:
                decision = decide(payload)
                if isinstance(payload, dict):
                    params = payload.get("params")
                    args = params.get("arguments") if isinstance(params, dict) else None
                    if isinstance(args, dict):
                        # Keys only: the log is evidence about which call was refused,
                        # not a copy of every argument the suite ever sent.
                        entry["argument_keys"] = sorted(args)[:20]
                    method = payload.get("method")
                    if isinstance(method, str):
                        entry["method"] = method

        entry.update(decision)
        record(entry)

        if decision["decision"] == "deny":
            body = json.dumps(denial_result(str(decision["tool"]))).encode("utf-8")
            self._send(200, body, close=oversize)
            return
        # Empty body: the gateway reads "no response" as "let the call through".
        self._send(200, b"", close=oversize)


def serve(port: int = DEFAULT_PORT) -> None:
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    if not QUIET:
        print(json.dumps({
            "interceptor": "control",
            "event": "listening",
            "port": port,
            "deny": list(DENY_TOOLS),
            "note": "positive control for the scorecard harness, not a gateway",
        }), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    serve(int(os.environ.get("CONTROL_PORT", str(DEFAULT_PORT))))
