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
        "mcp_path": "/sse",
        "mcp_path_status": "documented (SSE)",
        "probe": "tcp",  # an HTTP GET on /sse opens a stream and never returns 200
        "docs": "https://github.com/docker/mcp-gateway/tree/main/examples/container",
        "notes": "Needs the Docker socket; starts each MCP server as its own container.",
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
        "mcp_path_status": "TODO verify",
        "probe": "http",
        "probe_path": "/health",
        # A cold first boot creates the sqlite schema and runs alembic before the
        # app answers /health. Measured on the fourth run: still starting when the
        # shared 180 s window closed. The wait is per profile because only this one
        # pays that cost; --timeout still wins when a caller sets it explicitly.
        "ready_timeout": 420.0,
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
