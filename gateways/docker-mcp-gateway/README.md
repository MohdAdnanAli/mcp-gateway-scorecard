# Docker MCP Gateway

- Image: `docker/mcp-gateway:v0.44.3` (pinned in `gateways/versions.lock.json`)
- Source: https://github.com/docker/mcp-gateway
- Container example: https://github.com/docker/mcp-gateway/tree/main/examples/container
- Endpoint: `http://127.0.0.1:8811`, SSE transport at `/sse`

The compose service follows the documented container invocation: `--transport=sse
--port=8811`, the Docker socket mounted so the gateway can start each MCP server
as its own container, and `--servers` from `DOCKER_MCP_GATEWAY_SERVERS`
(default `duckduckgo`, the value Docker's own compose example uses).

Two things a human still has to settle:

1. **MCP path.** `/sse` is the documented SSE endpoint. There is no documented
   streamable-HTTP path for this image, so `runner/gateways.py` marks it
   "documented (SSE)" and probes the port rather than an HTTP path.
2. **Catalog.** Docker Desktop ships a catalog at `~/.docker/mcp`. Running the
   CLI without Desktop means the gateway fetches the online catalog itself. If
   the container exits asking for a catalog, mount one at `/mcp` (the compose
   service already declares a volume there).
