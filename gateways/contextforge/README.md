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

## The database: a service of its own, and why

The profile runs this gateway against `contextforge-db`, a Postgres service in the
same Compose profile, and points `DATABASE_URL` at it. Upstream's own compose does
the same (`postgres:5432`), and the image installs the driver
(`Containerfile`: `.[redis,postgres,observability,plugins,llmchat]`).

Two reasons, both from the pilot rather than from taste:

- **P08 has to take the store down and confirm it is down.** The gateway's tool
  registry, its user table and its `token_revocations` rows all live in this
  database, and an authenticated tool call reads all three. A service can be
  stopped and checked (`pg_isready` exits non-zero inside the stopped container);
  a file inside the gateway container cannot be broken that way. Moving or
  `chmod`-ing a file the running process already holds open leaves its open
  handles working, so the break would half-work, the row would be a guess, and a
  break that half-works poisons the tests that run after it.
- **"The gateway is up and its store is down" has to be a state this profile can
  be put in.** With the database inside the gateway container, it is not.

No volume: the data lives in the container, so a cold boot runs the alembic
migrations exactly as it did before, and `docker compose stop` keeps the data for
the restore half of P08. `down -v` throws it away, which is what the runner does
between gateways.

`CONTEXTFORGE_DB_PASSWORD` is generated as `token_urlsafe` on purpose: it is
interpolated into `DATABASE_URL`, and an `@` or `:` from the general password
alphabet would end the userinfo part of that URL.

### What was here before: sqlite inside the container

The profile used to keep sqlite at `/app/data/mcp.db`. That path, and not `/data`,
was itself a fix: the image ends with `USER 10001:10001` and `WORKDIR /app`, and it
contains no `/data` directory at all (`Containerfile`, v1.1.2), so a named volume
mounted at a path the image does not have is created `root:root 0755`, sqlite as
uid 10001 cannot create its file, and `lifespan()` retries silently for three
minutes before the readiness window kills it. `/app` is owned by 10001, so
`mkdir -p /app/data` at start worked.

The alternatives considered then, and why they lost: running the service as
`user: "0"` (upstream does this for auxiliary services, but it runs the gateway as
root purely to satisfy a mount); a host bind mount chowned to 10001 (works, but
only after `reproduce.sh` prepares it, so a plain `docker compose up` still fails);
an init container chowning the volume (more moving parts than the problem needs).
Postgres was not on that list because the pilot did not yet need a store it could
break. Now it does.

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

## Provisioning failed silently, and why

The 204f70a run ended this way:

```
[contextforge] gateway never became ready after 35.3s
  (provisioning failed (gateways/contextforge/provision.py): provisioning failed)
```

The container was healthy: readiness took 35.3 s of the 420 s window, and the only
log lines were the `SECURITY: UAID cross-gateway routing is DISABLED` startup
warnings. The failure was in `provision.py`, on the host, and it had three links.

1. **The script asked for the wrong names.** It read `PLATFORM_ADMIN_PASSWORD` and
   `DEFAULT_USER_PASSWORD` from the environment or `.env`. `./reproduce.sh` writes
   `CONTEXTFORGE_ADMIN_PASSWORD` and `CONTEXTFORGE_DEFAULT_USER_PASSWORD`, and
   `compose.yaml` maps those onto the container's names. The host-side script never
   saw a `PLATFORM_ADMIN_PASSWORD`, so `setting()` raised `SystemExit` before its
   first HTTP call. The same applied to the default user password; the admin email
   was fine, because the script already defaulted it to `admin@example.com`.
2. **The reason went to a stream nobody read.** `SystemExit` wrote
   `provision: PLATFORM_ADMIN_PASSWORD is not set` to stderr and left stdout empty.
3. **The runner threw that away.** `runner/cli.py` did
   `json.loads(proc.stdout or "{}")`. An empty stdout is valid JSON - it parses as
   `{}` - so the `except JSONDecodeError` branch that would have kept stderr never
   ran, `payload.get("error")` was `None`, and the message collapsed to the literal
   string `provisioning failed`.

Reproduced without Docker, from this tree, with the `.env` that `./reproduce.sh`
writes on a fresh box:

```console
$ python3 gateways/contextforge/provision.py --base-url http://127.0.0.1:4444 --env-file .env
provision: PLATFORM_ADMIN_PASSWORD is not set (environment or .env)   # stderr, exit 1, empty stdout
$ python3 -c 'from runner import cli; print(cli._provision("contextforge", "http://127.0.0.1:4444"))'
(False, 'provisioning failed (gateways/contextforge/provision.py): provisioning failed')
```

That is the log line, character for character. The failure was never the gateway.

What changed:

- `provision.py` resolves each setting under every name it can arrive as
  (`SETTING_ALIASES`: the container name first, then the `.env` name), and the
  report records which name was used, never the value.
- Every step names itself, and every failed step carries the HTTP method, path,
  status and response body it got. A request body is never traced (the login body
  holds the password) and a successful login response is traced by size only (it
  holds the session token).
- The trace goes to stderr as it happens and to `--log-file`, which the runner
  points at `results/raw/provision-contextforge.log`, so a failed run leaves it next
to its records.
- `runner/cli.py` forwards the script's stderr into its own output - which the AWS
  bootstrap tees into `scorecard-run.log` - and builds the failure detail from the
  script's error, its structured `http_failure`, or its streams, in that order. It
  can no longer report a bare `provisioning failed`.

### The email domain, checked rather than assumed

The other candidate was the admin address: ContextForge validates `LoginRequest.email`
with pydantic's `EmailStr` (`routers/auth.py`, v1.1.2), and pydantic's validator
refuses special-use domains. Tested with the pins ContextForge declares
(`pydantic[email]>=2.13.4`; pydantic 2.14.4, email-validator 2.4.0):

| address | result |
|---|---|
| `admin@example.com` (this profile's default) | accepted |
| `alice@pilot-scorecard.com` (the pilot identities) | accepted |
| `admin@scorecard.invalid` | **rejected**: "special-use or reserved name" |
| `admin@scorecard.test` | **rejected**, same message |
| `admin@localhost` | **rejected**: no period after the @ |

So the domain was not this run's cause: `.env.example` ships
`CONTEXTFORGE_ADMIN_EMAIL=admin@example.com`, which is accepted. It is a real trap
for anyone who sets `CONTEXTFORGE_ADMIN_EMAIL` to a `.test` or `.invalid` address:
the container creates the admin user anyway (`create_platform_admin` takes a plain
string), and then every login is refused with HTTP 422. With the fix that case now
says so - `step login: ... HTTP 422 {"detail": [{"type": "value_error", ...}]}` -
instead of vanishing.

## Open items

- MCP path is `/mcp` in `runner/gateways.py` marked TODO: ContextForge also
  exposes per-server endpoints (`/servers/<id>/mcp`), and which one a harness
  should target depends on whether the server has been registered first. The
  compose profile does not register a server yet.
- The admin API needs a JWT for anything beyond `/health`. Generating one is
  documented (`python3 -m mcpgateway.utils.create_jwt_token`) but not wired in.
