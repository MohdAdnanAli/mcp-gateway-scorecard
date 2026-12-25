# Docker MCP Gateway

- Image: `docker/mcp-gateway:v0.44.3` (pinned in `gateways/versions.lock.json`)
- Source: https://github.com/docker/mcp-gateway
- Container example: https://github.com/docker/mcp-gateway/tree/main/examples/container
- Endpoint: `http://127.0.0.1:8811`, streamable HTTP at `/mcp`

The compose service follows the documented container invocation except for the
transport: `--transport=streaming --port=8811`, the Docker socket mounted so the
gateway can start each MCP server as its own container, and `--servers` from
`DOCKER_MCP_GATEWAY_SERVERS` (default `duckduckgo`, the value Docker's own compose
example uses).

## The transport is pinned, and the record says so

Upstream's example runs `--transport=sse` and serves `/sse`. The pilot scripts
speak streamable HTTP (`initialize` then `tools/call` over POST), so on SSE they
would need a second wire format for one gateway out of four: an SSE stream plus a
separate message endpoint. The profile therefore runs `--transport=streaming`,
which the binary's own flag help lists alongside `stdio` and `sse`
(`cmd/docker-mcp/commands/gateway.go`), and `pkg/gateway/transport.go` mounts that
server at `/mcp`.

This is a deliberate departure from the default deployment, so it is recorded
rather than implied: `runner/gateways.py` carries the reason as `transport_note`
and every pilot record for this gateway repeats it in `run.notes`, next to a
`gateway.mcp_url` that ends in `/mcp`. A reader comparing this row with Docker's
own docs can see which transport was measured.

Still unsettled:

1. **Catalog.** Docker Desktop ships a catalog at `~/.docker/mcp`. Running the
   CLI without Desktop means the gateway fetches the online catalog itself. If
   the container exits asking for a catalog, mount one at `/mcp` (the compose
   service already declares a volume there).
