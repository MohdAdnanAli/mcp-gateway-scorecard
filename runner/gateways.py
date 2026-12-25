"""Gateway registry: the four gateways under test, and how to reach each one.

Every value here is either a documented default or a TODO. Where the probe or
path is marked TODO it is because the upstream docs do not state it plainly, and
guessing would produce a confident-looking run against the wrong endpoint.
"""

from __future__ import annotations

GATEWAYS: dict[str, dict] = {
    "docker-mcp-gateway": {
        "name": "Docker MCP Gateway",
        "profile": "docker-mcp-gateway",
        "service": "docker-mcp-gateway",
        "image": "docker/mcp-gateway:v0.44.3",
        "image_env": "DOCKER_MCP_GATEWAY_IMAGE",
        "port": 8811,
        "endpoint": "http://127.0.0.1:8811",
        # The container example serves SSE at /sse. A streamable-HTTP path is not
        # documented for this image, so the MCP URL is a TODO until confirmed.
        # Pinned to the streamable HTTP transport, which the binary calls
        # "streaming" (--transport: stdio, sse or streaming; endpoint /mcp). Its own
        # compose example uses --transport=sse at /sse, and the pilot scripts speak
        # streamable HTTP, so the transport is changed for the run rather than
        # teaching every script a second wire format.
        "mcp_path": "/mcp",
        "mcp_path_status": "pinned: streamable HTTP (--transport=streaming)",
        "probe": "tcp",  # an HTTP GET on /sse opens a stream and never returns 200
        "docs": "https://github.com/docker/mcp-gateway/tree/main/examples/container",
        "notes": ("Needs the Docker socket; starts each MCP server as its own container. Upstream "
                  "is archived (github.com/docker/mcp-gateway, archived with its last push on "
                  "2026-11-19), so this row is a snapshot of a frozen release, not of a project "
                  "still being fixed."),
        "transport_note": (
            "Transport: this profile runs the gateway on streamable HTTP "
            "(--transport=streaming, endpoint /mcp), not on the SSE transport "
            "(--transport=sse, /sse) its own compose example uses. The transport was "
            "changed for the run so that every gateway speaks the transport the pilot "
            "scripts speak; these rows measure the gateway on that transport, not on "
            "the one its default deployment picks."),
        # Copied into every pilot record's run.notes for this gateway. It used to be
        # a second, bigger defect than the transport: the profile served Docker's own
        # catalog entry (--servers=duckduckgo), so P03 looked for `echo` in a list of
        # duckduckgo tools, P11 had no `echo` to call and P10 had no manifest of ours
        # to drift. Those rows read as gateway failures and were the profile's fault.
        "catalog_note": (
            "What this profile serves, and what changed for this run: the gateway fronts this "
            "repo's own mock MCP fixture, from gateways/docker-mcp-gateway/catalog.yaml, mounted "
            "at $HOME/.docker/mcp/catalogs/pilot-fixture.yaml and selected with "
            "--catalog/--servers=pilot-fixture. Before this run it served Docker's catalog entry "
            "--servers=duckduckgo, which is why earlier rows reported that the allowed tool echo "
            "was not served: the fixture's tools were never in the catalog this gateway read. "
            "The fixture runs here as a container the gateway starts (type: server) rather than as "
            "a remote URL, because the gateway refuses a remote MCP URL that is not public HTTPS "
            "and rejects private destinations even then unless DOCKER_MCP_ALLOW_INSECURE_REMOTE_URLS "
            "is set (pkg/remoteurl/remoteurl.go); the fixture is on a private Compose network, and "
            "that security default was not relaxed for this run. The fixture image is the same one "
            "the other three profiles front, served over stdio because that is the transport the "
            "gateway uses for a container it starts, with the same six tools and the same drift "
            "knob. Tool names are not prefixed: the gateway only prefixes them when its "
            "tool-name-prefix feature is enabled, and it is off here, so the pilot's names are the "
            "fixture's names."),
    },
    "contextforge": {
        "name": "IBM ContextForge",
        "profile": "contextforge",
        "service": "contextforge",
        "image": "ghcr.io/ibm/mcp-context-forge:v1.1.2",
        "image_env": "CONTEXTFORGE_IMAGE",
        "port": 4444,
        "endpoint": "http://127.0.0.1:4444",
        "mcp_path": "/mcp",
        "mcp_path_status": "verified: 200 from initialize with an IdP token",
        "probe": "http",
        "probe_path": "/health",
        # A cold first boot creates the sqlite schema and runs alembic before the
        # app answers /health. Measured on the fourth run: still starting when the
        # shared 180 s window closed. The wait is per profile because only this one
        # pays that cost; --timeout still wins when a caller sets it explicitly.
        "ready_timeout": 420.0,
        # Provisioning, run once after readiness (gateways/contextforge/provision.py,
        # proven against 1.1.2). Without it this gateway refuses every pilot token
        # and serves no tools, so a run would report twelve rows about our setup:
        #   * require_user_in_db (default true) rejects any principal with no row in
        #     email_users, so the IdP's five identities are created through the
        #     platform admin's session token;
        #   * tools/list is empty until an upstream MCP server is registered, so the
        #     fixture is registered as one.
        "provision": {
            "script": "gateways/contextforge/provision.py",
            "upstream_name": "pilot-fixture",
            "upstream_url": "http://mock-mcp:8931/mcp",
            "tool_name_prefix": "pilot-fixture-",
        },
        # The names the cases use are the fixture's; this gateway serves them under
        # the slug of the upstream server it registered. runner/tests.py rewrites
        # each definition with this prefix, so the rows measure the gateway and not
        # a naming mismatch.
        "tool_name_prefix": "pilot-fixture-",
        "provision_note": (
            "Provisioned for the run, and this is part of what the rows measure: (1) the pilot's five "
            "identities were created in the gateway's own user table, which it requires "
            "(REQUIRE_USER_IN_DB); (2) a team named pilot-scorecard was created and all five were put "
            "in it, because a caller on the default platform_viewer role alone is refused every tool "
            "call; (3) one global RBAC role, pilot_executor, was defined carrying tools.read, "
            "tools.execute, tools.preview, servers.use and gateways.read, and granted to the five - the "
            "gateway's built-in roles that carry tools.execute (developer, team_admin) are team-scoped, "
            "and granted globally they are either rejected or not applied to a public tool call; "
            "(4) the mock MCP fixture was registered as an upstream server named pilot-fixture, because "
            "this gateway serves an empty tools/list until one is registered, and it advertises each "
            "upstream tool as pilot-fixture-<tool>, so the policy and check arguments were rewritten to "
            "those names. The calls are the same tools with the same arguments. What the rows measure "
            "is the gateway in front of the fixture, configured the way an operator would configure "
            "it, not a bare gateway with no callers. Two consequences a reader should know: this "
            "gateway authorizes by RBAC role and not by the token's scope claim, so P07's read-scoped "
            "token reached a write tool and its row records that rather than a scope decision; and it "
            "has no per-caller tool allow list, so P01 and P03 record served calls rather than a policy "
            "deny. Provisioning is part of readiness: when a step fails, the row's detail names the step "
            "and the HTTP status and body it got, and results/raw/provision-contextforge.log holds the "
            "whole exchange trace. The script accepts the container-side setting names "
            "(PLATFORM_ADMIN_*, DEFAULT_USER_PASSWORD) and the .env names ./reproduce.sh writes "
            "(CONTEXTFORGE_*); before this run it read only the first set, found nothing, and exited "
            "before its first request with the reason on a stream the runner discarded."),
        "docs": "https://github.com/IBM/mcp-context-forge",
        "notes": ("Refuses to start with placeholder secrets; .env must carry real ones. Its data "
                  "directory is /app/data, created at start, because the image runs as uid 10001 and "
                  "owns /app but has no /data: see gateways/contextforge/README.md."),
    },
    "microsoft": {
        "name": "Microsoft MCP Gateway",
        "profile": "microsoft",
        "service": "microsoft-mcp-gateway",
        "image": "ghcr.io/microsoft/mcp-gateway:1.0.1",
        "image_env": "MICROSOFT_MCP_GATEWAY_IMAGE",
        # The service calls options.ListenAnyIP(8000) in Program.cs, so 8000 is the
        # port it binds regardless of ASPNETCORE_URLS. The upstream Kubernetes
        # manifest uses containerPort 8000 and service port 8000 as well:
        #   https://github.com/microsoft/mcp-gateway/blob/main/dotnet/Microsoft.McpGateway.Service/src/Program.cs
        #   https://github.com/microsoft/mcp-gateway/blob/main/deployment/k8s/local-deployment.yml
        "port": 8000,
        "endpoint": "http://127.0.0.1:8000",
        "mcp_path": "/mcp",
        "mcp_path_status": "TODO verify",
        "probe": "tcp",
        # The service dies before it serves anything, so this check usually cannot
        # connect at all. It is kept for the case where a Cosmos endpoint is
        # supplied: the next wall is the adapter API, which reads Kubernetes
        # resources.
        "dependency_check": {
            "path": "/adapters",
            "why": "the control plane reads adapters from the Kubernetes API; it is the second wall once a Cosmos endpoint is configured",
        },
        "failure_evidence": "cosmos-endpoint",
        "docs": "https://github.com/microsoft/mcp-gateway",
        # Corrected 2026-12-23 from the run's own log. This gateway is not
        # Kubernetes-only: it exits while constructing a Cosmos client, before any
        # cluster question is reached.
        # Said in every row, not only in the notes: a reader who sees twelve not-run
        # rows needs the reason in the row itself.
        "not_run_reason": (
            "This gateway requires an Azure Cosmos DB account: it constructs a CosmosClient "
            "while it starts (Program.cs:122) and exits when no account endpoint is configured. "
            "It cannot be stood up standalone in a Compose profile. That is a finding about the "
            "gateway's deployment requirements, not a gap in the harness: the harness never got "
            "the chance to run."),
        "notes": (
            "Not Kubernetes-only, and the row does not say it is. v1.0.1 builds a CosmosClient "
            "while it is still starting (Program.cs line 122) from a Cosmos DB account endpoint "
            "this profile does not configure, so the process exits with "
            "System.UriFormatException \"Invalid URI: The hostname could not be parsed\" and never "
            "serves a request. The Kubernetes dependency is real but it sits behind that: the "
            "control plane creates a pod per adapter, so even with a Cosmos endpoint a cluster "
            "would be needed before any pilot test could run. Recorded as not-run, never a score."
        ),
    },
    "agentgateway": {
        "name": "agentgateway",
        "profile": "agentgateway",
        "service": "agentgateway",
        "image": "cr.agentgateway.dev/agentgateway:v1.8.1",
        "image_env": "AGENTGATEWAY_IMAGE",
        "port": 4000,
        "endpoint": "http://127.0.0.1:4000",
        "mcp_path": "/mcp",
        "mcp_path_status": "TODO verify",
        "probe": "tcp",
        "docs": "https://agentgateway.dev/docs/standalone/latest/documentation/setup/install/docker/",
        "notes": "Standalone config at gateways/agentgateway/config.yaml fronts the mock MCP fixture.",
    },
}

GATEWAY_IDS = list(GATEWAYS)


def get(gateway_id: str) -> dict:
    try:
        return GATEWAYS[gateway_id]
    except KeyError:
        raise SystemExit(
            f"unknown gateway {gateway_id!r}. Known: {', '.join(GATEWAY_IDS)}"
        ) from None


def image_for(gateway_id: str) -> str:
    """Pinned image, honouring the same env override compose.yaml uses."""
    import os

    gw = get(gateway_id)
    return os.environ.get(gw["image_env"]) or gw["image"]


def mcp_url(gateway_id: str, endpoint: str | None = None) -> str:
    gw = get(gateway_id)
    base = (endpoint or gw["endpoint"]).rstrip("/")
    return f"{base}{gw['mcp_path']}"
