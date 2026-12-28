# mock-mcp

Backend fixture: a small MCP server speaking JSON-RPC over HTTP POST at `/mcp`
(`initialize`, `tools/list`, `tools/call`, `ping`), plus `/health`.

It exists so every gateway under test has something real to front. It is not a
spec-complete MCP implementation: no SSE stream, no resources or prompts, no
protocol negotiation beyond echoing a version, no OAuth discovery. Treat it as a
test double, not as a reference server.

Tools are deliberately mixed so an authorization policy has something to deny:
`echo`, `add` (harmless), `list_orders`, `get_order` (data), `refund_order`
(state-changing). Set `MOCK_MCP_TOKEN` to require a bearer token.

## The policy layer (positive control)

Three environment variables add the positive control's enforcement point. All are
unset in the four measured profiles, and with them unset this server behaves
exactly as it did before: same tool results, same statuses, same routes.

| Variable | Default | What it does |
|---|---|---|
| `MOCK_MCP_DENY_TOOLS` | empty | Comma-separated tool names refused at `tools/call`. A refused call is not run: the reply is `{"content":[{"type":"text","text":"Refused by the scorecard positive control: tool '<name>' is not on the allow list"}],"isError":true}`, a tool result, never a JSON-RPC error and never an HTTP status. |
| `MOCK_MCP_DECISIONS_PORT` | unset | A second listener serving `/health` and `/decisions` only (404 for anything else, including `/mcp`), in the same process. For a checker whose decisions URL is not the MCP port. |

`GET /health` returns `{"ok": true, "deny": [...]}`. `GET /decisions?limit=N`
returns `{"total": <int>, "decisions": [...]}`, newest last, where each entry is
`{"seq", "tool", "decision", "ts"}` with a `seq` that starts at 1 and only goes
up. `limit=0` returns the total with an empty list; the default is 50; an
unreadable `limit` falls back to the default rather than failing. Every
`tools/call` is recorded, allowed or refused, in a 500-entry ring buffer.

That log is the point: on the wire a refusal is the same shape as a tool that ran
and failed, so the log is what lets `tests/scripts/control_enforcement.py`
attribute the refusal to this server.

Run it on its own, with no Docker:

```bash
MOCK_MCP_PORT=8931 MOCK_MCP_DECISIONS_PORT=8899 MOCK_MCP_DENY_TOOLS=add \
  python3 fixtures/mock-mcp/server.py
```
