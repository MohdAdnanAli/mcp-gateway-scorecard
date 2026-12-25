# Docker MCP Gateway

- Image: `docker/mcp-gateway:v0.44.3` (pinned in `gateways/versions.lock.json`)
- Source: https://github.com/docker/mcp-gateway
- Container example: https://github.com/docker/mcp-gateway/tree/main/examples/container
- Endpoint: `http://127.0.0.1:8811`, streamable HTTP at `/mcp`
- Status upstream: **archived**. GitHub reports the repository archived, last push
  2026-11-19. These rows are a snapshot of a frozen release; nothing in them will
  be fixed upstream.

The compose service follows the documented container invocation except for the
transport (`--transport=streaming --port=8811`) and the catalog (ours, below).
The Docker socket is mounted so the gateway can start each MCP server as its own
container.

## It serves our fixture, not Docker's catalog

This profile used to run `--servers=duckduckgo`, the value Docker's own compose
example uses. That made every pilot row measure duckduckgo instead of the
fixture: P03 reported that the allowed tool `echo` was not in the served list,
P11 reported that the allowed `echo` was not served so it had nothing to call,
and P10 reported that the served manifest had no tool call to drift. Those rows
looked like gateway failures. They were this profile's fault.

What the profile does now:

- `gateways/docker-mcp-gateway/catalog.yaml` defines one server, `pilot-fixture`,
  as `type: server` with `image: mcp-gateway-scorecard/mock-mcp:0.1.0` - the image
  `compose.yaml` builds for the `mock-mcp` service, so it exists on the host before
  this profile starts.
- The file is bind-mounted at `$HOME/.docker/mcp/catalogs/pilot-fixture.yaml` and
  selected with `--catalog=... --servers=pilot-fixture`. A catalog path has to
  resolve under `~/.docker/mcp/catalogs` (`pkg/catalog/catalog.go`,
  `ResolveLocalCatalogPath` refuses anything else), so it is mounted there and not
  at `/mcp`. `HOME` is pinned to `/root` so that path cannot move with the image.
- `DOCKER_MCP_GATEWAY_SERVERS` still overrides the server name, and its default is
  now `pilot-fixture`. An `.env` written before this change keeps
  `duckduckgo` and will serve Docker's catalog again - the line has to be changed
  or deleted.
- The fixture runs over **stdio** there, not HTTP: `MOCK_MCP_TRANSPORT=stdio` makes
  `fixtures/mock-mcp/server.py` serve the same JSON-RPC dispatch on stdin/stdout.
  Same six tools, same drift knob, same fake credential. Tool names are not
  prefixed, because the gateway only prefixes them when its tool-name-prefix
  feature is on.

### Why not a remote URL to the HTTP fixture

The obvious shape - the fixture registered as an upstream `type: remote` at
`http://mock-mcp:8931/mcp`, the way ContextForge registers it - does not work, and
not because of anything in our config. `pkg/remoteurl/remoteurl.go` in v0.44.3:

- requires `https` for a remote MCP URL, and
- rejects private, loopback and link-local destinations (resolved or literal),

unless `DOCKER_MCP_ALLOW_INSECURE_REMOTE_URLS` is set, which the code describes as
enabling local/dev endpoints against a production default of "public HTTPS only".
Our fixture is plain HTTP on a private Compose network, so reaching it that way
would mean relaxing that guard. That is a security default, and this scorecard does
not relax one to make a row pass: the profile uses the gateway's own container mode
instead, which needs no relaxation. If a future run needs the remote shape, the
thing to record is the refusal, not a flipped environment variable.

Still unsettled:

1. **Verification.** None of this has been started on a Docker host. The catalog
   schema, the `--catalog` path rule, the stdio client and the container launch
   were read from v0.44.3's source; the fixture's stdio mode was exercised locally
   against a hand-written client. A first real run should check three things: the
   gateway logs a line naming `pilot-fixture`, `tools/list` returns the fixture's
   six names, and `docker ps` shows a container labelled `docker-mcp-name=pilot-fixture`.
2. **`--watch=false`.** Kept from the earlier profile: the gateway otherwise
   watches its config files and reloads mid-run.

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
