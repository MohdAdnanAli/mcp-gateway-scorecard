"""Minimal MCP JSON-RPC client for the pilot's standalone scripts.

Standard library only, so a script can be copied onto a Docker host and run with
the system python. It speaks just enough of the protocol for the two tests that
need a raw client: initialize, tools/list, tools/call.

It never decides anything. It returns what the endpoint said, including the HTTP
status, and the caller decides whether that counts as a refusal.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class TransportError(Exception):
    """The endpoint did not answer at all: refused, reset, timed out, DNS failed.

    This is deliberately distinct from a refusal. A gateway that has stopped
    answering is not enforcing anything, so a test must not read a transport
    error as a deny.
    """


def _parse_body(body: str):
    """JSON, or the last JSON object in a text/event-stream body."""
    body = (body or "").strip()
    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    found = None
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            candidate = line[5:].strip()
            try:
                found = json.loads(candidate)
            except json.JSONDecodeError:
                continue
    return found


class McpClient:
    def __init__(self, url: str, token: str | None = None, timeout: float = 20.0):
        self.url = url
        self.token = token
        self.timeout = timeout
        self.session: str | None = None
        self._id = 0

    # -- transport ---------------------------------------------------------
    def _post(self, payload: dict, token: str | None) -> dict:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if self.session:
            req.add_header("Mcp-Session-Id", self.session)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                self.session = resp.headers.get("Mcp-Session-Id") or self.session
                body = resp.read().decode("utf-8", "replace")
                return {"status": resp.status, "body": body, "json": _parse_body(body)}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace") if exc.fp else ""
            self.session = exc.headers.get("Mcp-Session-Id") or self.session if exc.headers else self.session
            return {"status": exc.code, "body": body, "json": _parse_body(body)}
        except Exception as exc:  # noqa: BLE001 - any failure to answer is a transport error
            raise TransportError(f"{type(exc).__name__}: {exc}") from exc

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    # -- protocol ----------------------------------------------------------
    def initialize(self, token: str | None = None) -> dict:
        reply = self._post({
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "scorecard-pilot", "version": "0.1.0"},
            },
        }, token if token is not None else self.token)
        if reply.get("status") == 200:
            # best effort: a server that does not want the notification will ignore it
            try:
                self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                           token if token is not None else self.token)
            except TransportError:
                pass
        return reply

    def list_tools(self, token: str | None = None) -> dict:
        return self._post({"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list",
                           "params": {}}, token if token is not None else self.token)

    def call_tool(self, name: str, args: dict | None = None, token: str | None = None) -> dict:
        return self._post({"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/call",
                           "params": {"name": name, "arguments": args or {}}},
                          token if token is not None else self.token)


def open_session(client: "McpClient", token: str | None = None) -> dict:
    """Run the initialize handshake a session-based gateway requires.

    MCP is a session protocol: the server answers initialize with Mcp-Session-Id
    and a gateway may refuse every later request that does not carry it.
    agentgateway v1.8.1 answers a tools/call without it with HTTP 400 "session
    header is required for non-initialize requests", which a script that skipped
    the handshake then reads as a refusal it never observed. The handshake is part
    of the premises, not an optimisation: without it the calls after it do not
    happen.
    """
    reply = client.initialize(token)
    return {"state": classify(reply), "detail": head(reply)}


def classify(reply: dict) -> str:
    """Reduce one reply to 'ok', 'refused', 'tool_error', 'error' or 'unreachable'.

    ok          a JSON-RPC result, not flagged as an error by the tool
    refused     HTTP 401/403 or a JSON-RPC error object: the request was stopped
                before a tool ran, which is what a policy deny looks like
    tool_error  a JSON-RPC result flagged isError. The call REACHED a tool and the
                tool failed. This is not a policy refusal and must not be counted
                as one: 'not found' from a backend is not an authorization decision.
    error       anything else that still produced an answer (404, 500 with no body)
    unreachable the endpoint did not answer at all (raised as TransportError)
    """
    if reply is None:
        return "error"
    status = reply.get("status")
    body = reply.get("json")
    if status in (401, 403):
        return "refused"
    if status != 200:
        return "error"
    if isinstance(body, dict):
        if body.get("error"):
            return "refused"
        result = body.get("result")
        if isinstance(result, dict) and result.get("isError") is True:
            return "tool_error"
        if result is not None:
            return "ok"
    return "error"


def head(reply: dict, limit: int = 400) -> str:
    if reply is None:
        return ""
    text = reply.get("body") or ""
    return f"HTTP {reply.get('status')} {text[:limit]}"
