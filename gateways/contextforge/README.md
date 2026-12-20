# IBM ContextForge

- Image: `ghcr.io/ibm/mcp-context-forge:v1.1.2`
- Source: https://github.com/IBM/mcp-context-forge
- Container docs: https://github.com/IBM/mcp-context-forge/blob/main/docs/docs/deployment/container.md
- Endpoint: `http://127.0.0.1:4444`, health at `/health`

Environment follows the documented single-container form: `HOST`, `PORT`,
`MCPGATEWAY_UI_ENABLED`, `MCPGATEWAY_ADMIN_API_ENABLED`, `AUTH_REQUIRED`,
`JWT_SECRET_KEY`, `AUTH_ENCRYPTION_SECRET`, `PLATFORM_ADMIN_*`, `DATABASE_URL`.

The gateway **refuses to start with placeholder secrets**, which is why
`reproduce.sh` generates real ones into `.env` on first run. If you see the
container exit immediately, that is the reason.

Open items:

- MCP path is `/mcp` in `runner/gateways.py` marked TODO: ContextForge also
  exposes per-server endpoints (`/servers/<id>/mcp`), and which one a harness
  should target depends on whether the server has been registered first. The
  compose profile does not register a server yet.
- The admin API needs a JWT for anything beyond `/health`. Generating one is
  documented (`python3 -m mcpgateway.utils.create_jwt_token`) but not wired in.
