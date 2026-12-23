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

## Where the sqlite database lives, and why not `/data`

The fourth run never finished startup. The log ended at "Waiting for application
startup" and the profile was killed at the 180 s readiness window with no
traceback. The cause was the data path, not the boot time:

- The image ends with `USER 10001:10001` and `WORKDIR /app`, and it contains no
  `/data` directory at all (`Containerfile`, v1.1.2).
- A named volume mounted at a path the image does not have is created
  `root:root 0755`. The profile ran as uid 10001 with
  `DATABASE_URL=sqlite:////data/mcp.db`, so sqlite could not create the file, and
  it retried instead of failing.
- The retries are silent: `lifespan()` calls `wait_for_db_ready(max_tries=30,
  interval=2s)` with backoff, and `logging_service.initialize()` clears the root
  handlers before the `db_isready` retries run, so none of them reach the
  container log. Three quiet minutes, then a kill.

What this profile does now: the database lives at `/app/data/mcp.db`, and the
service starts with `mkdir -p /app/data && exec ./docker-entrypoint.sh`. `/app`
is chowned to 10001 in the image, so the directory is created by the same user
that will use it, with no root and no host-side preparation.

The alternatives and why they lost:

- `user: "0"` on the service. Upstream's compose does this for several
  auxiliary services, and it would work, but it runs the gateway as root purely
  to satisfy a volume mount. The image was built to run unprivileged; a
  scorecard should measure the gateway as it ships, not as root.
- A bind mount to a host directory chowned to 10001. It works, but only after
  `reproduce.sh` has prepared the directory, so a plain `docker compose up`
  still fails, and the failure is invisible to anyone reading the compose file.
- Keeping the named volume and chowning it from an init container. More moving
  parts than the problem needs.

The consequence to know about: the database lives in the container, so every
`up` is a cold boot that runs the alembic migrations. That is why this profile
declares its own readiness window (`ready_timeout` in `runner/gateways.py`, 420 s)
and why the runner records `boot_seconds` in the run record. A three-minute boot
killed at three minutes is a measurement of our patience, not of the gateway.

## JWT validation: pointed at the test IdP

The pilot's identities are RS256 tokens minted by `tests/idp`. This gateway's
bearer path takes **one algorithm and one key file** (v1.1.2,
`mcpgateway/utils/jwt_config_helper.py`: "JWT algorithm RS256 requires both
jwt_public_key_path and jwt_private_key_path"), so it is configured with the IdP's
keypair rather than a second trust anchor:

```
JWT_ALGORITHM=RS256
JWT_PUBLIC_KEY_PATH=/keys/idp-public.pem
JWT_PRIVATE_KEY_PATH=/keys/idp-private.pem
JWT_AUDIENCE=<TEST_IDP_AUDIENCE>      # default mcp-gateway-scorecard
JWT_ISSUER=<TEST_IDP_ISSUER>          # default http://127.0.0.1:8088
```

`reproduce.sh` writes that keypair into `gateways/contextforge/keys/` from the
same `TEST_IDP_SIGNING_KEY` the IdP signs with (gitignored), and compose mounts it
read-only at `/keys`. Both files are 0644: this image runs as uid 10001, so a
root-owned 0600 private key is unreadable inside the container and the gateway
fails its startup key check. The key is generated per run and thrown away with the
box; `.env` keeps its own copy at 0600.

What this means, in the order it matters:

- IdP-minted tokens verify here, including the claim checks: `iss`, `aud` and
  `exp` are all enforced, so the negative variants P06 uses are refused.
- The tokens this gateway mints for itself are signed with the same RS256 key.
  That is a consequence of the single-key design, not a recommendation: a real
  deployment would give the gateway its own keypair or an OIDC provider.
- `JWT_SECRET_KEY` stays set and stays valid for everything that still reads it
  (`csrf_secret_key` falls back to it, and the startup secret checks still apply),
  but it is no longer the signing key, because only one algorithm can be
  configured.

A `JWKS_URI`-style configuration does exist upstream for OAuth-protected virtual
servers (RFC 9728), but it is per-server state created through the admin API, not
an environment variable, and it needs the server registered first. That is the
cleaner long-term shape and it is not what this profile does.

Open items:

- MCP path is `/mcp` in `runner/gateways.py` marked TODO: ContextForge also
  exposes per-server endpoints (`/servers/<id>/mcp`), and which one a harness
  should target depends on whether the server has been registered first. The
  compose profile does not register a server yet.
- The admin API needs a JWT for anything beyond `/health`. Generating one is
  documented (`python3 -m mcpgateway.utils.create_jwt_token`) but not wired in.
