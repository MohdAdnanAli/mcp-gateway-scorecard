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
        "docs": "https://github.com/IBM/mcp-context-forge",
        "notes": "Refuses to start with placeholder secrets; .env must carry real ones.",
    },
    "microsoft": {
        "name": "Microsoft MCP Gateway",
        "profile": "microsoft",
        "service": "microsoft-mcp-gateway",
        "image": "ghcr.io/microsoft/mcp-gateway:1.0.1",
        "image_env": "MICROSOFT_MCP_GATEWAY_IMAGE",
        "port": 8080,
        "endpoint": "http://127.0.0.1:8080",
        "mcp_path": "/mcp",
        "mcp_path_status": "TODO verify",
        "probe": "tcp",
        "docs": "https://github.com/microsoft/mcp-gateway",
        "notes": "Kubernetes-native: it registers tools by creating pods through the Kubernetes API. Outside a cluster expect readiness to fail.",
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
