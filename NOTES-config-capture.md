# NOTES: loaded-configuration capture

## Assumption about the base tree

This is built on the tree you delivered on **25 Dec at 6:59 PM (p08-p10)**, assumed
already applied to the repo. Nothing else in it was reordered or rewritten. If your
tree is not that one, say so before applying: the hook is two small insertions in
`runner/cli.py`, and I would rather re-cut them against the real tree than have you
work out where they go.

## The one command

```bash
tar -xzf mcp-gateway-scorecard-<stamp>-configcapture.tar.gz -C /tmp \
  && cp -a /tmp/mcp-gateway-scorecard/. /path/to/your/repo/ \
  && cd /path/to/your/repo \
  && python3 -m runner config --selftest \
  && ./reproduce.sh --pilot agentgateway
```

`config --selftest` needs no Docker and no network and should print `13/13 checks
passed`. The second command is the first live test of the capture. Read
`jq '.loaded_config' results/<the new record>.json` afterwards, and the printed
summary above it.

To capture one gateway on its own, without a test run behind it:

```bash
python3 -m runner config --gateway agentgateway            # summary
python3 -m runner config --gateway agentgateway --json     # the block
python3 -m runner config --gateway agentgateway --out /tmp/ag.json
```

It assumes the gateway is already up, and exits 2 when it could not read the
container (2, not 1: nothing is known to be wrong with the gateway, the capture
simply could not look).

## What is captured, per gateway, and how

The block is `loaded_config` in the run record, written **before** the tests run.
Three sources, each recorded separately, each with its own status and reason.

| Gateway | Container | Config file(s) | Endpoint(s) probed |
|---|---|---|---|
| agentgateway | inspect: image, digest, entrypoint, cmd, env, mounts | `/config.yaml` from the bind mount, the file the process read | `127.0.0.1:15000/config_dump` (binds, listeners, routes, backends, **policies**) |
| contextforge | same | `/keys` declined by name (key material, not configuration) | `/health`, `/ready`, `/version`, `/rbac/roles`, `/gateways`, `/admin/tools` |
| docker-mcp-gateway | same | the mounted `pilot-fixture.yaml` catalog; docker socket and `/mcp` volume declined by name | none declared, recorded as not-probed with the reason |
| microsoft | same (an exited container still has inspect output) | none mounted | `/adapters`, `/tools` |

How each source is read:

- **Container.** `docker compose --profile <p> ps -q <service>` for the container id,
  `docker ps --filter label=com.docker.compose.service=<service>` as the fallback for
  a gateway you started by hand, then `docker inspect`. The image digest comes from
  the **running image id's** `RepoDigests`, not from the tag, because the tag is what
  compose asked for and not what ran.
- **Config files.** Every mount is classified. A bind-mounted file with a config
  suffix is read from its host source path; if that fails, `docker exec cat` inside
  the container is the fallback. Key material (`.pem`, `.key`, `.crt`, ...), the
  Docker socket and named volumes are **declined with a stated reason** rather than
  skipped quietly, and a declined mount does not make the block partial.
- **Endpoints.** Tried in order: the published host port, then the container IP from
  inspect, then `docker exec` with whichever of `curl`, `wget`, `python3`, `node`
  the image turns out to have. Every attempt is kept in `attempts[]` with its URL,
  transport and result, so a 404, a 401, a refused connection and "there is no HTTP
  client in this image" are four different, visible things. The path and its source
  are recorded next to each result. Where a path came from this repo's own code
  (`/rbac/roles` and `/gateways` are what `gateways/contextforge/provision.py`
  already calls against 1.1.2), that is what the `source` field says, rather than
  dressing it up as documentation.

Admin tokens: contextforge's admin endpoints need one. The capture logs in with the
same `CONTEXTFORGE_ADMIN_EMAIL` / `CONTEXTFORGE_ADMIN_PASSWORD` the provisioning step
uses, from the environment or `.env`, and uses the token for those GETs. **The token
is never written anywhere**, not in the block, not in `results/raw/`.

## Scrubbing

Nothing secret is written down. Four rules, all of them exercised by the self-test:

1. **Key names.** A name containing `SECRET`, `TOKEN`, `PASSWORD`, `APIKEY`,
   `PRIVATE_KEY`, `SIGNING_KEY`, `CREDENTIAL`, `AUTHORIZATION` and the rest of that
   list has its value replaced with `[scrubbed]`, and the key is listed in
   `env_scrubbed` so a reader sees that a value existed and was withheld.
2. **URL passwords.** `postgresql+psycopg://postgres:...@host` keeps its shape with
   the password replaced, which is the one that matters here: `DATABASE_URL` is a
   credential in a URL.
3. **PEM blocks** in a config file are replaced whole.
4. **Anything already known to be a secret** from the container's environment is
   removed from config-file and endpoint bodies by literal search, so a secret cannot
   leak through a second source.

Two deliberate exceptions, both tested: an **empty** secret-named variable stays
visible as empty (that auth is unset is a fact about the configuration, and hiding it
would make an unauthenticated gateway look authenticated), and a name ending in
`_PATH`, `_FILE`, `_DIR` or `_NAME` is not treated as a secret (`JWT_PRIVATE_KEY_PATH`
is configuration; the key itself is never read, because the mount holding it is
declined).

## Failure policy

A capture failure is a gap in the record, never a failed run.

- Each stage (container, files, endpoints) is wrapped on its own, so a file that
  cannot be read does not cost the container.
- `capture_safe()` is the boundary: it catches everything, including a source that
  throws, and turns it into `status: "unavailable"` with the exception in the reason.
- `record.build()` writes the block on every record. A run that did not capture says
  `unavailable` with a reason, and every record carries a `run.notes` line beginning
  `loaded configuration:`, so an absent block can never be read as "nothing unusual".
- Overall status is `captured` (the container was read, and so was everything that
  exists to read), `partial` (something that should have been readable was not, and
  the block's `reason` names each one) or `unavailable` (the container itself could
  not be read). A mount deliberately declined and a gateway that declares no
  introspection endpoint are not gaps: docker-mcp-gateway reads `captured` with the
  absence stated, while contextforge without credentials reads `partial` because the
  RBAC roles were there to read and were not read.

## What I could not verify, and why

**There is no Docker daemon and no route to a gateway here, so the capture has never
been exercised against a live gateway. The next run is its first test.** The record
says so in two places until that changes: `loaded_config.live_verified` is `false`,
and the printed summary ends with `NOT VERIFIED LIVE`. After the first live run reads
correctly, flip `CAPTURE_EXERCISED_LIVE` to `True` in `runner/configcapture.py` and
that caveat goes away for good.

What the self-test does prove, against hand-written fixtures in
`tests/fixtures/config-capture/` (`python3 -m runner config --selftest`, 13/13):

- inspect parsing: image, digest by image id, entrypoint, cmd, env, mounts;
- scrubbing: env, URL passwords, config-file lines, PEM, and that the policy text in
  a config file survives scrubbing (only credentials are removed);
- the probe chain: an unreachable endpoint, a `docker exec` route that works, a 401
  recorded as a 401, a refused connection recorded as such, and the loopback case;
- every failure path: no daemon, a source that throws, an unreadable mount, a file
  over the size ceiling (cut, flagged, whole-file hash kept);
- the schema: a captured record validates, a 1.0.0 record still validates, and a bad
  status, a bad type and an unknown `schema_version` are all rejected;
- that none of the eight fabricated credentials appears in any captured block.

What it does not prove: that any gateway answers the way a fixture says. Specifically
unverified:

- **agentgateway `/config_dump`.** The path and its meaning come from upstream's docs
  (`.../operations/debug/`, `.../operations/inspect-config/`), which also call the
  feature experimental. The response is stored verbatim, never parsed into claims, so
  a shape change cannot produce a wrong statement, only an unreadable one.
- **The agentgateway admin port will probably not answer on the first run.** Upstream
  documents it as bound to loopback inside the container, and this profile publishes
  only 4000, so the host cannot reach 15000 and the container IP will refuse. The
  capture then tries `docker exec`, and if the image has no `curl`/`wget`/`python3`/
  `node` that fails too. Expected result: `unavailable` with the loopback reason
  spelled out, while the mounted `config.yaml` (the policy source for this gateway)
  is still captured. If you want the dump itself, the two ways are to publish 15000
  and set an admin address in the config (upstream says do not expose it), or to run
  `docker run --rm --network container:<id> curlimages/curl -s http://127.0.0.1:15000/config_dump`
  once by hand. I did not change the profile for this: it would make the run measure a
  different deployment from the one the rest of the study describes.
- **contextforge `/version` and `/admin/tools`** are in upstream's API guide but were
  not executed by anything in this repo. `/rbac/roles` and `/gateways` are the two
  this repo's provisioning script already calls against 1.1.2, so those two are the
  strongest evidence in the block.
- **microsoft** is expected to record `unavailable` for both endpoints: the process
  exits on its Cosmos client before it serves anything, which the 25 Dec record
  already shows.
- **docker-mcp-gateway** declares no endpoint at all. That is a documented absence,
  not an omission: its configuration surface is its flags plus the catalog it mounts,
  and both are captured.

## One thing I found in the tree, and what else moved

1. **`python3 -m runner tests run` could not start a profile.** `cmd_tests_run` used
   `up_state` at the `_bring_up` call and again for `db_state`, and the name was only
   ever bound in `cmd_run`. So `./reproduce.sh --pilot` (and `--pilot <gateway>`,
   which is the command above) would have raised `NameError` before the first test
   whenever the runner started the profile itself. Fixed with one line, `up_state:
   dict = {}`, in the same place `cmd_run` has it. If you already patched this
   locally, keep yours.
Nothing else in the run path changed. The hook is the two `capture_safe(...)` calls
and the `loaded_config=` argument they pass through; every other edit is additive and
listed at the end of this file.

## Schema

`SCHEMA_VERSION` is now **1.1.0**. `schema/results.schema.json` accepts
`schema_version` `1.0.0` or `1.1.0`, and `loaded_config` is optional, so:

- a 1.0.0 record still validates (checked against the four 25 Dec records and
  `results/example.not-run.json`, all clean);
- a reader can tell which version produced a file from `schema_version` alone;
- `record.load_all()` accepts both versions, so upgrading the runner does not drop
  last week's records out of `results/index.json` (checked: the four 25 Dec records
  plus the example still index, `run_count` 5).

`runner/__init__.py` carries `SUPPORTED_SCHEMA_VERSIONS` for that last point.

## Quoting it

At the end of a run, after the rows, the runner prints the captured configuration:

```
loaded configuration: partial (live, 2026-12-26T09:43:22Z)
  container: mcp-gateway-scorecard-agentgateway-1 image cr.agentgateway.dev/agentgateway:v1.8.1
  digest:    sha256:...
  entrypoint: none  cmd: ['-f', '/config.yaml']
  env:       3 variable(s), 0 scrubbed
  mounts:    1
  file:      /config.yaml  1455 B  sha256 1a2b3c4d5e6f  via host-bind, 2 redaction(s)
  endpoint:  admin config dump (/config_dump)  UNAVAILABLE: ...
  NOT VERIFIED LIVE: ...
```

That is meant to be quotable as it stands. `python3 -m runner config --gateway <id>`
prints the same thing on demand.

## Files

New:

- `runner/configcapture.py` - the capture: sources, scrubbing, probing, summary.
- `runner/configcapture_selftest.py` - the 13 checks.
- `tests/fixtures/config-capture/` - manifest, four inspect fixtures, the mounted
  config files, the endpoint responses, and a README saying they are hand-written.
- `NOTES-config-capture.md` - this file.

Changed, all additively:

- `runner/gateways.py` - an `introspection` list per gateway (and the login spec for
  contextforge's admin token). No existing key was touched.
- `runner/cli.py` - the `config` subcommand, two capture calls, the summary print, and
  the `up_state` fix.
- `runner/record.py` - `loaded_config=` on `build()`, the block in the record, the
  `run.notes` line, and the version check in `load_all()`.
- `runner/tests.py` - `loaded_config=` passed through `run_gateway()`.
- `runner/__init__.py` - schema 1.1.0 and `SUPPORTED_SCHEMA_VERSIONS`.
- `schema/results.schema.json` - the `loaded_config` block and the version enum.
- `README.md` - one row in the "What is not verified" table.
- `Makefile`, `.github/workflows/ci.yml` - the self-test wired in where the other
  Docker-free checks run.

## The first run, specifically

Run `./reproduce.sh --pilot agentgateway` first, not `--all`. It is the gateway where
the block has the most to say (the policy is a file it reads, and `/config_dump`
exists to be probed), and it will show you within one run whether the inspect path,
the file path and the probe chain all behave on a real container. If something in the
capture is wrong, that is the run to find it in, and the reason will be in
`loaded_config` rather than in a stack trace.
