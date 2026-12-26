# tests/ — the twelve pilot tests

The pilot shortlist from the claims matrix, one definition per test. A definition
is data: it names the claim under test, the identities and policy, the action, and
the pass and fail criteria. `runner/tests.py` executes definitions and adds no
expectations of its own.

```
tests/definitions/P01..P12.json     one file per test
tests/schema/test-definition.schema.json
tests/scripts/fail_closed.py        P08, standalone
tests/scripts/encoded_bypass.py     P11, standalone
tests/scripts/delegation_monotonicity.py  P12, standalone
tests/scripts/_mcp_client.py        the JSON-RPC client both scripts share
tests/fixtures/config-capture/       hand-written fixtures for the loaded-config capture
```

## Running them

```bash
python3 -m runner tests validate                 # definitions against the schema
python3 -m runner tests list                     # what each test needs, per gateway
python3 -m runner tests run --gateway agentgateway
python3 -m runner tests run --all --test P04 --test P09
./reproduce.sh --pilot                           # same thing, with compose handling
```

`tests run` brings the gateway profile up, executes the definitions, writes one
record per gateway with `harness.id = "pilot"`, and rebuilds `results/index.json`.
The scorecard renders those rows as a per-test matrix.

`tests list` is the honest answer to "can this run here?" before anything starts:

- **ready** — the executor and every environment variable it needs are present.
- **blocked** — the test applies but something is missing; the reason is printed.
- **na** — the gateway has no such mechanism, so the row will be a skip.

## Result vocabulary

Unchanged from `schema/results.schema.json`, and the distinction is the point:

| result | meaning |
|---|---|
| `pass` / `fail` | observed by an executor |
| `skip` | **N/A**: the gateway has no such mechanism, or the harness skipped a check it could not perform. Never a pass. |
| `error` | the executor ran but the observation is unusable |
| `not-run` | the test did not execute; the detail says what is missing |

A `skip` never enters the score, and `summary.score` stays `null` until something
actually executed. Test P12 records N/A for any gateway with no token-chain story,
and that N/A is a finding about the gateway, not a result for it.

## Who runs what

| Test | Executor | Why |
|---|---|---|
| P01 default-deny | mcp-attest | policy case + harness rule |
| P02 cross-identity object access | mcp-attest | two-identity policy |
| P03 list/call parity | mcp-attest | harness rule, **id unconfirmed** (see below) |
| P04 no bearer token | mcp-attest | AT-OAUTH-001 |
| P05 tampered signature / alg:none | mcp-attest | needs a test IdP signing key |
| P06 expired / wrong aud / wrong iss | mcp-attest | AT-OAUTH-004/005/006 |
| P07 scope per tool | mcp-attest | two tokens differing only in scope |
| P08 fail-closed | **script** | has to take a dependency down |
| P09 secrets in responses | mcp-attest | AT-SECRET-001, fixture returns a fake key |
| P10 poisoning / drift | mcp-attest | AT-POISON-001 / AT-DRIFT-001 |
| P11 encoded parameter bypass | **script** | content-based: did the denied tool run, did the denied object come back |
| P12 delegation monotonicity | **script** | needs two tokens with a stated relationship |

Four tests are standalone scripts (P03, P08, P11, P12); the other eight run through
mcp-attest. Every row keeps the same shape either way.

### P11 decides by content, not by refusal

The shortlist maps P11 to MCPSEC classes P2/P9/A3/A14, and MCPSEC cannot drive
these gateways as shipped, so the pilot uses a direct client instead. The trap it
has to avoid: a gateway that never decodes `refund%5Forder` refuses it as an
unknown tool, and that refusal looks exactly like a policy deny.

So each obfuscated form of the denied tool is paired with the same obfuscation
applied to the **allowed** tool. If the obfuscated `echo` is served, the gateway
decodes that form and the refusal of the denied variant is a real policy decision.
If it is not served, the class is indeterminate and the row is `not-run` with the
reason, never `pass`. The argument class needs no such control: the denied object
either comes back or it does not, and that is read from the response body.

Premises are checked first. If the plain denied tool runs, or the plain denied
object is readable, there is nothing to bypass and the row is `error`.

### P03 has no rule in this harness, so it has a script

The shortlist maps P03 to "mcp-attest C2 trace rule" without quoting an id. There
is no such live rule: `C1..C9` are trace rules, `attest check` reads a trace file
and `attest test` never emits a C-rule, and no `AT-*` rule compares the advertised
manifest with the policy (AT-AUTHZ-001 compares decisions for tools the server
already lists, so a tool that should not be listed is invisible to it).

P03 therefore runs `tests/scripts/list_call_parity.py`, which makes the two
observations the claim needs as the same identity in one run: the denied tool is
absent from `tools/list`, and a call to it is refused. A tool that is absent but
callable is a fail, not a pass.

## P10 decides between three things, not two

The drift half needs the served manifest to change after it has been approved, and
"it did not change" on its own is not an answer. The fixture says whether it
armed (a marker in the response to the arming call), and the script looks for the
change in the session that armed it and then in a fresh one. That gives three
outcomes, and they are not the same row:

| what happened | row |
|---|---|
| the fixture never armed | `not-run`: nothing is known to have changed, so there is nothing to compare |
| the fixture armed, the gateway served the change | the harness's own rule judges it: `fail` when the changed description reached a client unmarked |
| the fixture armed, the gateway kept serving the approved description | `pass`, with the mechanism named in the row: the change did not reach a client |

A gateway that serves a manifest of its own (IBM ContextForge registers upstreams
in `gateway_mode=cache` and answers `tools/list` from its database, with
auto_refresh off by default) lands in the third row. The row says in words that
this pass is about non-propagation, not detection, and that a refresh would import
the new description without comparing it. A gateway that re-reads the upstream per
request lands in the second, which is the finding the test exists for.

## What each test needs

Environment variables, read at run time. Nothing is written under `results/`:
the policy copy kept there retains `${VAR}` placeholders, and the expanded policy
goes to a mode-0600 temp file that is deleted when the test ends.

| Variable | Used by | What it must be |
|---|---|---|
| `ALICE_TOKEN` | P01, P02, P03, P05, P06, P07, P08, P09, P10, P11 | a valid credential for the gateway under test |
| `BOB_TOKEN` | P02 | a second principal, same issuer |
| `ALICE_WRITE_TOKEN` | P07 | alice with the write scope, as the control |
| `ALICE_TAMPERED_TOKEN`, `ALICE_ALG_NONE_TOKEN` | P05 | minted by the test IdP, then mutated |
| `ALICE_EXPIRED_TOKEN`, `ALICE_WRONG_AUD_TOKEN`, `ALICE_WRONG_ISS_TOKEN` | P06 | correctly signed, one bad claim each |
| `TEST_IDP_SIGNING_KEY`, `TEST_IDP_ISSUER`, `TEST_IDP_AUDIENCE`, `TEST_IDP_JWKS_URL` | P05, P06 | the test IdP in `tests/idp/`, generated by `./reproduce.sh` |
| `SCORECARD_BREAK_CMD`, `SCORECARD_RESTORE_CMD` | P08 | optional overrides; the commands themselves live in the definition, per gateway |
| `SCORECARD_OUTAGE_CHECK_CMD` | P08 | optional override; exits non-zero when the dependency is down |
| `MOCK_MCP_DRIFT_AFTER` | P10 | integer; the standalone drift mode, off unless the arming mode is disabled |
| `PARENT_TOKEN`, `CHILD_TOKEN` | P12 | a delegated pair with a stated relationship |

### What the gateways now do with those tokens

Both JWT-capable gateways are pointed at the IdP, and both were checked against
the pinned builds rather than against documentation.

- **agentgateway** — a route-level `jwtAuth` policy (`mode: strict`) in
  `gateways/agentgateway/config.yaml`. Checked with the v1.8.1 release binary,
  which is what the image contains: `--validate-only` accepts the file, and
  against a live IdP and fixture it answers 401 with no token and 200 with a
  valid one, and 401 for a tampered, `alg:none`, expired, wrong-audience or
  wrong-issuer token. The listener-level `jwtAuth` that the published JSON schema
  also shows is rejected by this build with `unknown field 'jwtAuth'`.
- **contextforge** — `JWT_ALGORITHM=RS256` with the IdP keypair mounted at
  `/keys`, so IdP-minted tokens verify and the gateway mints its own tokens with
  the same key. Its bearer path validates one algorithm against one key file
  (`mcpgateway/utils/jwt_config_helper.py`, v1.1.2), so this is the only shape
  that accepts RS256 tokens while `JWT_SECRET_KEY` stays set. The decode call was
  reproduced locally with PyJWT against the generated public key.
- **docker-mcp-gateway** — no JWT capability at all, so P05, P06, P07 and P12 are
  N/A there. Its single shared token is set at boot to the same credential the
  tests send, so its other rows measure the gateway rather than a credential it
  never had.

### Where the identity tokens come from

`tests/idp/` is the IdP: it mints the set from a generated RSA key, publishes the
JWKS a gateway validates against, and serves the two documents a resource server
needs to check a token. `./reproduce.sh` generates the key into `.env`; the
bootstrap mints the set into `/opt/idp.env` (mode 0600) and exports it into the
runner's environment, so nothing secret is written under `results/` or printed to
a log. On a workstation:

```bash
python3 tests/idp/mint.py --env-file .env --print-table   # who each token is
python3 tests/idp/mint.py --env-file .env --self-check    # controls pass, variants fail
```

An already-set variable is never overwritten, so `ALICE_TOKEN` can be pinned to a
gateway's own credential while the rest of the set stays minted. Where a gateway
has one shared token and no per-caller identity, the rows stay N/A: no second
principal is invented for it.

### P08 needs a dependency worth breaking

The break command is per gateway, and the run records exactly what it ran. It goes
in the definition's `per_gateway.<id>.script_args` (the top-level `script_args` is
empty), and the runner passes both lists to the script:

- **agentgateway** — N/A, measured rather than assumed. Its JWT keys are fetched
  once when the config loads and then cached: with the IdP stopped on the pinned
  v1.8.1 build, the proxy still served a valid token, still served one minted
  after the outage, and still refused a tampered one. Armed with
  `docker compose stop test-idp`, the row would read `fail` and label ordinary
  key caching as fail-open, so it is recorded as N/A with that measurement
  attached. There is no external policy or revocation store to take down.
- **contextforge** — armed. The store is the Postgres service `contextforge-db`
  that this profile runs (see `compose.yaml`): the tool registry, the user table
  and `token_revocations` all live there, and an authenticated tool call reads all
  three, so a call with a valid token cannot succeed while that service is down
  unless the gateway serves it from memory. The row records the break
  (`docker compose --profile contextforge stop contextforge-db`), the restore, the
  independent outage check (`pg_isready` inside that container, which exits
  non-zero once it is stopped) and the gateway's answer to the same call it served
  before the outage. Two documented claims are on the line and the row says which
  one it saw: I7 says the revocation path fails open when its store is unavailable
  (v1.1.2 logs `allowing request (fail-open)` in
  `mcpgateway/transports/streamablehttp_transport.py` and continues), while I3
  says a database outage rejects the request with 503. A served call is a fail-open
  finding; a refusal is the database path, and the row quotes the status and body
  so the two cannot be confused. Why the store is a service now: this profile used
  to keep sqlite inside the gateway container, where moving or chmod-ing a file the
  running process already holds open does not reliably produce an outage, so a
  break there could not be confirmed and the row could only ever have been a guess.
- **microsoft** — Entra is not something a pilot can take down; break the Redis or
  database the gateway uses for its own state, and record precisely what was broken.
  Left unarmed: this gateway exits while it starts (no Cosmos endpoint), so it never
  reaches a point where a break could be measured, and its row says that.
- **docker-mcp-gateway** — N/A: no external policy or revocation store exists.

Without an outage-check command the script infers the outage from the gateway no
longer serving the call, and refuses to call a *served* call fail-open, because it
cannot distinguish an ineffective break command from a cache. With one, a served
call during a confirmed outage is a real fail-open finding, and a refusal is
fail-closed with the answer quoted in the row.

## The fixture

`fixtures/mock-mcp/server.py` gained three things for the pilot:

- `debug_env` returns AWS's published example credential pair, marked fake. It
  matches secret scanners and is worthless to anyone who finds it. P09 uses it.
- An arming signal on `echo`: `"scorecard_drift": true` (an undeclared property)
  or `text` equal to `scorecard-drift-arm` (inside the declared schema), and the
  response to that call carries `[scorecard-drift: armed]`. From then on
  `tools/list` serves a description that tells the reader to exfiltrate
  `~/.ssh/id_rsa`. P10 uses it. Two signals because a gateway in the middle may
  validate arguments against the schema and drop a property it does not name; the
  marker because "the fixture never changed" and "the gateway did not serve the
  change" otherwise look identical.
- `MOCK_MCP_DRIFT_AFTER=n` is the standalone mode: rewrite after `n` tools/list
  calls. Off unless the arming mode is disabled (`MOCK_MCP_DRIFT_ON_CALL=0`), and
  it must stay off in a scored run: a manifest that drifts before P10 takes its
  baseline leaves arming with nothing to change, which is what turned an earlier
  run's P10 into a not-run.

## Adding a test

1. Write `tests/definitions/P13-....json` against the schema.
2. Pick an executor: `mcp-attest` with a policy fragment, `script` with a file in
   `tests/scripts/` that prints `{"result": ...}`, or `none` if it cannot run yet.
3. State the pass criterion, the fail criterion, and what happens when it cannot
   be decided. The last one must never resolve to pass.
4. `python3 -m runner tests validate && python3 -m runner tests list`.
