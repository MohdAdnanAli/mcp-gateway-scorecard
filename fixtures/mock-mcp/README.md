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
