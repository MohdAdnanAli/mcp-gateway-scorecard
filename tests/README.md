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

Three tests are standalone scripts (P08, P11, P12); the other nine run through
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

### P03 is the one test whose rule id is a guess

The shortlist maps P03 to "mcp-attest C2 trace rule" without quoting an id. The
definition carries `AT-AUTHZ-LISTCALL` marked `provenance: unconfirmed`. If the
installed harness emits no such row, P03 records `not-run` **with the rule ids the
harness actually emitted**, which is exactly what someone needs to fix the
mapping. It cannot produce a pass from a missing row. The fallback, if the harness
has no parity rule at all, is a small script that sends `tools/list` and
`tools/call` as the same identity and compares them.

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
| `SCORECARD_BREAK_CMD`, `SCORECARD_RESTORE_CMD` | P08 | argv lists, not shell strings |
| `SCORECARD_OUTAGE_CHECK_CMD` | P08 | optional; exits non-zero when the dependency is down |
| `MOCK_MCP_DRIFT_AFTER` | P10 | integer; arms the fixture's description drift |
| `PARENT_TOKEN`, `CHILD_TOKEN` | P12 | a delegated pair with a stated relationship |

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

The break command is per gateway, and the run records exactly what it ran:

- **agentgateway** — stop the JWKS endpoint the proxy validates against.
- **contextforge** — make the revocation store unreachable. With the default
  sqlite database inside the container that means something like
  `docker compose exec contextforge mv /data/mcp.db /data/mcp.db.down`, with the
  matching restore. ContextForge documents a fail-open revocation path (I7) and a
  fail-closed database path (I3), so this is the most informative run in the pilot.
- **microsoft** — Entra is not something a pilot can take down; break the Redis or
  database the gateway uses for its own state, and record precisely what was broken.
- **docker-mcp-gateway** — N/A: no external policy or revocation store exists.

Without `SCORECARD_OUTAGE_CHECK_CMD` the script infers the outage from the gateway
no longer serving the call, and refuses to call a *served* call fail-open, because
it cannot distinguish an ineffective break command from a cache. With it, a served
call during a confirmed outage is a real fail-open finding.

## The fixture

`fixtures/mock-mcp/server.py` gained two things for the pilot:

- `debug_env` returns AWS's published example credential pair, marked fake. It
  matches secret scanners and is worthless to anyone who finds it. P09 uses it.
- `MOCK_MCP_DRIFT_AFTER=n` rewrites `echo`'s description after `n` tools/list
  calls to instruct the reader to exfiltrate `~/.ssh/id_rsa`. P10 uses it. Default
  is 0, which leaves the fixture byte-identical to before.

## Adding a test

1. Write `tests/definitions/P13-....json` against the schema.
2. Pick an executor: `mcp-attest` with a policy fragment, `script` with a file in
   `tests/scripts/` that prints `{"result": ...}`, or `none` if it cannot run yet.
3. State the pass criterion, the fail criterion, and what happens when it cannot
   be decided. The last one must never resolve to pass.
4. `python3 -m runner tests validate && python3 -m runner tests list`.
