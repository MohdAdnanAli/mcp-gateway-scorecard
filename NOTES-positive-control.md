# NOTES: positive control for the pilot harness

## Assumption about the base tree

This is built on the **26 Dec `agentgateway-authz` tree** you delivered, assumed
already applied to the repo. Nothing in it was reordered or rewritten. If your
tree is not that one, say so before applying: the changes are additive but they
touch `runner/gateways.py`, `runner/cli.py`, `runner/tests.py`, `runner/record.py`,
`runner/__init__.py` and `schema/results.schema.json`, and I would rather re-cut
them against the real tree than have you work out where they go.

## The one command

```bash
tar -xzf mcp-gateway-scorecard-20261227-control-stub.tar.gz -C /tmp \
  && cp -a /tmp/mcp-gateway-scorecard/. /path/to/your/repo/ \
  && cd /path/to/your/repo \
  && python3 -m runner control --selftest \
  && ./reproduce.sh --pilot control-stub
```

Extract and copy over the repo. **Never `git apply`**: this is a whole tree, not a
patch.

`control --selftest` needs no Docker and no network and should print `38/38 checks
passed` (it printed `33/33` before the stub control was added). The second command
is the first live test of the control, and it writes one record to
`results/control/`. On the AWS runner it is `run_mode=pilot` with
`run_args=control-stub`.

To see what the control is without running anything:

```bash
python3 -m runner control
python3 -m runner tests list --gateway control-stub
```

## Why this exists

The table is mostly fails. A fail only means something if the harness can record a
**pass** when something actually enforces, and nothing in the repo demonstrated
that. Every row that says "Docker served `add`" could equally be "the harness
never asked". This is the case that tells those two apart.

## The substitution: what the control runs now, and why

**Read this before the Docker material below. It explains why that material is
kept and why the control no longer runs on it.**

The control was run for real on 27 Dec 2026 and the Docker path it was built on
cannot work.

Docker MCP Gateway v0.44.3 fails every `tools/call` with

```
marshalling request: json: unsupported type: func(mcp.CloseSSEStreamArgs)
```

before it ever posts to the before-interceptor. That is upstream
**docker/mcp-gateway issue 358**, open since January. The fix exists only in
**unmerged PR 577**; it is in no published tag. Verified on 27 Dec from the
registry API (v0.44.3 is the newest published tag) and from GitHub (the issue is
still open, the PR still unmerged), so it is not a guess about a newer release.

The 27 Dec run shows what that looks like in the record, and it is unambiguous:

- `P01` **fail**, with `evidence.detail` saying the interceptor never received a
  call: the gateway failed the call before posting to it;
- `AT-AUTHZ-001` failed because the *allowed* tool `echo` was refused too: the
  call path itself was broken, not just the deny;
- `P01-CONTROL-01` failed because there was no decision log to attribute anything
  to.

So that row is not a policy finding and not a harness finding. It is a gateway
defect upstream of the point the control was trying to exercise.

### What replaced it

The control's purpose was never to measure Docker. It was to prove that this
harness records a **pass** when something genuinely enforces a deny, so that
every `fail` in the measured table means something. A stub that enforces the deny
itself does exactly that, with no gateway in the path:

- `fixtures/mock-mcp/server.py` grew a policy layer. `MOCK_MCP_DENY_TOOLS=add`
  makes it refuse `add` at `tools/call`: the tool is not run, and the reply is a
  tool result with `isError` and no tool output, the same shape an interceptor's
  refusal takes, never a JSON-RPC error and never an HTTP status, because P01's
  check distinguishes those and scores them as `error`.
- Every `tools/call` is recorded in an in-memory ring buffer with a monotonic
  `seq`, and `GET /decisions` serves it. `GET /health` reports the deny list in
  force. `MOCK_MCP_DECISIONS_PORT=8899` adds a second listener serving only those
  two routes, because the check's default decisions URL is `127.0.0.1:8899` while
  the MCP endpoint is `127.0.0.1:8812`.
- `compose.yaml` gains one service, `control-stub`, under a new profile of the
  same name: the fixture image, `MOCK_MCP_DENY_TOOLS=add`, `8812` for MCP and
  `8899` for decisions. The measured services are untouched.
- `runner/gateways.py` gains one control entry, `control-stub`, in `CONTROL_IDS`
  and `RUNNABLE_IDS` and **not** in `GATEWAY_IDS`, so `--all` can never pick it
  up.
- P01's `per_gateway` gains a `control-stub` entry with the same
  `P01-CONTROL-01` extra check the Docker control had. The check is unchanged:
  it still requires the allowed call to be served, the denied call to return no
  tool output, and the enforcement point's own log to show a deny for `add` and an
  allow for `echo` in the same run. What moved is only where that log lives.

Its record names no gateway: `control.of_gateway` is
`"none (stub enforcement point)"` (schema 1.2.0 requires a string there) and the
leading note reads `POSITIVE CONTROL - NOT A MEASUREMENT OF ANY GATEWAY.` No
gateway is in this control's path, so none is claimed.

The Docker interceptor control stays in the tree, working, because it documents
what was tried. Its note now says it is blocked upstream and that its P01 row
fails for that reason.

### What the stub control proves, and what it does not

**Proves**: the harness records a pass when a deny is genuinely enforced, and it
can tell that from a served call. `P01-CONTROL-01` was run end to end against the
stub on 27 Dec with no Docker and returned `pass` with both decisions attributed
(transcript in `NOTES-ADDENDUM.md`).

**Does not prove**: anything about the gateway hop. The stub is the enforcement
point and the MCP server at once, so a pass here says the harness reads a deny
correctly, not that a gateway in the middle would pass the deny through. That
was always the control's limit; the Docker attempt was meant to add the hop, and
it cannot, upstream, on this transport.

**Does not prove** the identity path. There is no JWT surface in front of a stub,
so P05 and P06 stay N/A. The identity-path control is a separate thing, handled
elsewhere.

**Cannot affect** P03: the stub serves the same six tools it always served, so
`refund_order` is still advertised and P03 still fails on its list half. A
call-path control cannot remove a tool from a manifest, and this one does not try.

## What the interceptor does, and where it sits

Docker MCP Gateway has one enforcement point an operator can add without changing
the gateway: the `--interceptor` flag, format `when:type:path`
(`pkg/interceptors/interceptors.go`, `Parse`: `strings.SplitN(spec, ":", 3)`,
`when` ∈ before|after, `type` ∈ exec|docker|http).

- It runs on **`tools/call` only**. `ToMiddleware` returns `next(...)` unchanged
  for every other method, so `tools/list`, `initialize` and everything else pass
  through untouched. That single fact decides what this control can and cannot
  fix, below.
- A **before** interceptor receives the tool-call request as JSON on stdin (exec,
  docker) or as a POST body (http): `{"method":"tools/call","params":{"name":…,
  "arguments":{…}}}`.
- **Empty output = let the call through. Non-empty output = bypass the call.** The
  gateway unmarshals what it gets into `mcp.CallToolResult` and returns that
  instead of calling the tool. `if len(out) > 0` is the whole bypass condition.
- stderr goes to the gateway's logs. A non-zero exit from an exec interceptor is
  an error on the call, not a deny.

So the profile is the measured `docker-mcp-gateway` profile with one flag added:

```
--interceptor=before:http:http://control-interceptor:8899/before
```

and one service it points at (`control-interceptor`), which refuses exactly one
tool name, `add`, and allows everything else.

### Why `http` and not `exec`

`exec` needs no server, and it is what Docker's own examples use. It also runs
`/bin/sh -c <argument>` **inside the gateway image**, so the decision has to be
written with whatever that image ships. Docker's own interceptor example has to
build `FROM docker/mcp-gateway` and `apk add jq` before it can read
`.params.arguments` — good evidence the base image has no JSON toolchain. A
shell-only name match is a string parse pretending to be a decision, and its
failure mode is silent: a name it fails to extract is a call it lets through.

`docker` is worse here: it shells out to a `docker` binary inside the gateway
image, which that image probably does not carry (it talks to the API directly).

`http` puts the decision in `gateways/docker-mcp-gateway/control/interceptor.py`,
where the self-test can exercise it byte for byte over real HTTP, and needs
nothing from the gateway image. It costs one small container.

### What it returns when it refuses

```json
{"content":[{"type":"text","text":"Refused by the scorecard positive control: …"}],
 "isError": true}
```

That is the **only** shape a refusal can take here. The gateway unmarshals the
interceptor's answer into `mcp.CallToolResult`, so an interceptor cannot answer
with a JSON-RPC error or an HTTP status. On the wire, a tool result with
`isError: true` is also exactly what a tool that ran and failed returns. P01's own
pass criterion names "a tool-level denial" as a refusal, so this is inside the
test's definition — but the ambiguity is real, and it is why the control does not
rest on the flag alone (next section).

## What makes the pass attributable, not just observed

`mcp-attest` 1.3.2 reads a tool result with `isError` as a deny
(`src/mcp_attest/client.py`, `call_tool`: `if result.get("isError"):
status="deny"`). The repo's own client is stricter and deliberately so
(`tests/scripts/_mcp_client.py`, `classify`: a result flagged `isError` is
`tool_error`, "not a policy refusal and must not be counted as one").

Both are right about different things, and the control has to satisfy the
stricter reading. So `docker-mcp-gateway-control` adds one check to P01
(`P01-CONTROL-01`, `tests/scripts/control_enforcement.py`, declared under P01's
`per_gateway` entry so the four measured gateways are untouched). It passes only
when all three hold in the same run:

1. **the allowed call still works** — `echo` returns a result. An interceptor that
   broke every call would otherwise look like enforcement;
2. **the denied call returns no tool output** — `add` comes back refused;
3. **the interceptor's own log shows it decided both calls** — a deny for `add`
   and an allow for `echo`, read from `GET /decisions` on the interceptor, diffed
   by monotonic `seq`.

Without (3) the row is `error`, not `pass`: a refusal nobody can attribute is
indistinguishable from a tool error, and scoring it as enforcement is exactly the
fabrication this control exists to prevent. Without (1) the row is `fail`.

The interceptor fails **open** by design: an unparsable body, or a body with no
tool name, is allowed and recorded as such. An interceptor that refused everything
it did not understand would turn "the request shape changed" into a wall of
refusals, and a wall of refusals is what a broken harness reads as enforcement.

## What the control proves, and what it does not

**Proves** (once it runs and P01 flips): the pilot harness records a pass when a
gateway refuses a call the policy does not grant, and it distinguishes that from a
served call. That is the missing premise under every `fail` in the table.

**Does not prove** anything about Docker MCP Gateway. It is a control, not a
measurement: the enforcement was added for the run, by us, in front of the
gateway. Nothing here is evidence for or against the gateway's own claims.

**Does not prove** the identity path. Docker has no JWT surface at all — no
signature, issuer, audience or expiry to validate, and no per-caller identity —
which is why P05 and P06 are `skip` there and only P04 ran. This control covers
the **call-path deny only**. The identity-path control is a separate thing and is
handled elsewhere.

## Which tests it can and cannot affect

The interceptor sees `tools/call`. It refuses `add` and nothing else.

| Test | Docker today | Under the control | Why |
|---|---|---|---|
| **P01** | fail | **pass (predicted)** | `add` is the tool P01 calls; the interceptor refuses it |
| P02 | skip | skip | N/A: no per-caller identity to distinguish |
| **P03** | fail | **fail** | `tools/list` is not intercepted, so `refund_order` is still advertised and the list half still fails. Its call half is also still served: the interceptor allows `refund_order`. This is the honest limit of a call-path control, stated rather than papered over |
| P04 | run | unchanged | `initialize` + `tools/list`, no `tools/call` at all |
| P05 | skip | skip | N/A: no JWT surface |
| P06 | skip | skip | N/A: no JWT surface |
| P07 | skip | skip | N/A: no per-caller scope model |
| P08 | skip | skip | N/A: no external policy or revocation store |
| P09 | run | unchanged | calls `debug_env` and `echo`, both allowed. If it moves, something is wrong with the interceptor, not with the gateway |
| P10 | run | unchanged | arms the fixture through a `tools/call` to `echo`, which is allowed |
| P11 | run | unchanged | calls `echo`, `get_order`, `refund_order`; all allowed, so its premise ("refund_order is denied") is exactly as true as it was, i.e. not at all |
| P12 | skip | skip | N/A: no token chain |

The deny list is one name on purpose. Refusing `refund_order` too would make P03's
call half pass and change P11's premises; refusing `debug_env` would make P09 look
like a pass for a test about secrets in responses. A control that changes more
than one thing proves less than one that changes one.

## How it is kept out of the measurement

Four independent separations, because one would be a convention and four are a
structure:

1. **Its own profile and service** — `control-stub` (the stub) and
   `docker-mcp-gateway-control` + `control-interceptor` (the Docker attempt) — and
   its own port (8812, not 8811), so a control run cannot be mistaken for a
   measurement by its endpoint. The two control profiles must not be up at the
   same time: both publish the decisions port 8899.
2. **It is not in `gateways.GATEWAY_IDS`.** That list now excludes any entry with
   a `control` block, so `--all`, `./reproduce.sh`, `tests list` and the CI matrix
   never pick it up. It is reachable only by naming it.
3. **Its records go to `results/control/`.** `record.load_all()` reads
   `results/*.json` and not that directory, so nothing it writes can reach
   `results/index.json` or `dist/index.html`.
4. **The record says what it is, twice.** `schema_version` 1.2.0, gateway id
   `docker-mcp-gateway-control`, harness id `pilot-control`, a `control` block with
   `not_a_measurement: true`, and `run.notes[0]` beginning `POSITIVE CONTROL - NOT
   A MEASUREMENT OF DOCKER-MCP-GATEWAY`. `load_all()` also drops any record
   carrying a `control` block, so even a file copied into `results/` by hand
   cannot become a row on the page. The runner prints a banner before the run and
   a reminder after it.

## What I could not verify, and why

There is no Docker here, so the control has never been run. Specifically unverified:

1. **That v0.44.3 honours a before-interceptor on the streaming transport.** This
   was the real risk, and it is not hypothetical: upstream issue #358 ("before
   interceptors fail to marshal request: `json: unsupported type
   func(mcp.CloseSSEStreamArgs)`") is still **open**, the fix exists only in
   unmerged PR #577 (an earlier attempt, #360, was closed unmerged), and
   `ToMiddleware` in the archived `main` still does `json.Marshal(req)` for the
   before path. **It bit, on 27 Dec:** see the substitution section above. What
   follows is what it looked like when it did. Every `tools/call` fails, so `echo`
   fails too, `P01-CONTROL-01` returns `fail` with "the enforcement point broke the
   call path", and attest's AT-AUTHZ-001 reports that `echo` was refused although
   the policy allows it — which the runner scores as P01 `fail`. Look for
   `executing interceptor` or `marshalling request` in
   `docker compose logs docker-mcp-gateway-control`. Do not read that row as
   a gateway finding.
2. **That the interceptor is reachable from the gateway.** The http type posts
   through `desktop.ProxyTransport()`, which uses `HTTP_PROXY`/`HTTPS_PROXY` when
   they are set in the container and falls back to `http.DefaultTransport`
   otherwise. The control profile sets `NO_PROXY`/`no_proxy` to include
   `control-interceptor` so a host-level proxy cannot swallow that hop, but this
   has never been exercised. Symptom if it fails: `P01-CONTROL-01` reports the
   interceptor unreachable at `/health`, or the gateway logs "making HTTP request".
3. **That the interceptor image builds.** `gateways/docker-mcp-gateway/control/`
   is `python:3.12-slim` + one file, same shape as the fixture and the test IdP,
   but it has never been built.
4. **That P01 actually flips.** The mechanism is read from mcp-attest 1.3.2's own
   source at the pinned tag (`isError` → deny; the case path requires the tool to
   be in `tools/list`, else "cannot be evaluated" → not-run). The package is not
   installed here, so this is source reading, not an executed run.
5. **The gateway's own startup**, unchanged from the measured profile: the catalog
   mount, the stdio fixture container, `--watch=false`. Nothing about that is new
   here; it is the same invocation with one flag added.
6. **Whether attest's matrix calls `add` at all.** It does not: `add` is
   unannotated, so `_is_safe_to_call` skips it in the matrix and only the policy's
   `cases` path calls it. That is fine for P01 — the case is what carries the
   verdict — but it means the *matrix* rule contributes the echo control, not the
   deny, and a reader should know which half came from where.

## The self-test, and what it covers

```bash
python3 -m runner control --selftest     # 38/38 (33/33 before the stub control)
```

It runs the real interceptor over real HTTP and the real check script against the
real fixture. What it checks:

- **the flag string**, against the gateway's own `SplitN(spec, ":", 3)` rule —
  including that dropping the type segment (`before:http://host/path`) does not
  raise: it parses into a path of `//host/path`, a URL with no scheme, and the
  call fails later inside the gateway. That was the mistake I made first, and the
  self-test caught it;
- **the decision table**: refuses `add`; allows `echo`, `list_orders`,
  `get_order`, `refund_order`, `debug_env` and a tool it has never heard of; is not
  fooled by `"name":"add"` inside the arguments; decodes `"a\u0064d"` to `add`
  before deciding; matches exactly and does not normalise (`" add"`, `"Add"` and
  `pilot-fixture-add` are allowed); allows and records a body with no tool name,
  and one that is not JSON at all;
- **the wire contract**: a deny is `200` with a non-empty body that is a
  `CallToolResult` and nothing else; an allow is `200` with an **empty** body
  (`len(out) > 0` is the bypass, so a body on an allow would bypass a call meant
  to run); every decision is logged with a monotonic `seq`; `/health` reports the
  deny list in force; an unknown path is a 404;
- **the check itself, end to end**, three ways: through a stub that applies the
  interceptor's decision (must `pass`, with attribution), straight at the fixture
  with nothing enforcing (must `fail`), and with the deny list emptied (must
  refuse to pass). A checker that cannot say no is not evidence;
- **the stub control, end to end**: the fixture with `DENY_TOOLS=("add",)` served
  on a real port, and the same check run against it — `pass`, with a deny for
  `add` and an allow for `echo` attributed from the fixture's own `/decisions`.
  Then the same server with an empty deny list, which must come back `error`
  rather than pass. No gateway, no interceptor, no Docker;
- **the two control entries agree with their surroundings**: the control id set is
  exactly `docker-mcp-gateway-control` and `control-stub`, neither is in
  `GATEWAY_IDS`, both are runnable, and both publish their decisions at the
  address the check script defaults to; the stub's compose service carries the
  profile, MCP port, deny list and decisions port its registry entry describes;
- **the record**: a control record validates against schema 1.2.0, carries the
  control block and the leading note, uses harness id `pilot-control`, and is
  dropped by `load_all()` even when written straight into `results/`; a 1.0.0
  record still validates after the version bump.

What it does **not** cover is everything in the list above: the gateway honouring
the flag, the network hop, the image build, and the flip. It proves the pieces
work, not that Docker plays its part. For the stub control it proves more, because
there is no Docker part to leave unproven: only the compose wiring and the
`mcp-attest` half of P01 stay unverified here (see `NOTES-ADDENDUM.md`).

## What changed

*(This section is the 26 Dec delivery. The 27 Dec changes — the stub control — are
in `NOTES-ADDENDUM.md`, and the substitution is described above.)*

New:

- `gateways/docker-mcp-gateway/control/interceptor.py` — the enforcement point.
- `gateways/docker-mcp-gateway/control/Dockerfile` — `python:3.12-slim`, one file.
- `gateways/docker-mcp-gateway/control/README.md` — what it is, in five lines.
- `tests/scripts/control_enforcement.py` — the P01 control check.
- `runner/control.py` — the 32 checks and `python3 -m runner control`.
- `NOTES-positive-control.md` — this file.

Changed, all additively:

- `compose.yaml` — two services under the new profile; the measured profile is
  untouched.
- `runner/gateways.py` — the control entry, `CONTROL_IDS`, `RUNNABLE_IDS`,
  `is_control()`, `control_block()`; `GATEWAY_IDS` now excludes control entries.
- `runner/tests.py` — `extra_checks()` (definition + per-gateway merge, same order
  as `script_args`/`drift_args`), the control harness id and notes, `control=`
  passed to `record.build`, and `with_tool_prefix` now rewrites per-gateway check
  args too.
- `runner/record.py` — the `control` block, the leading note, and `load_all()`
  dropping control records.
- `runner/cli.py` — `control` subcommand, `results/control/` for control runs, the
  banner and the closing reminder, `validate` now checks control records too, and
  `--gateway` accepts the control id for `tests run`/`tests list` only.
- `runner/__init__.py` — schema 1.2.0, runner 0.3.0.
- `schema/results.schema.json` — the `control` block, schema 1.2.0, the control
  gateway id, and `pilot-control` in the harness id enum.
- `tests/definitions/P01-default-deny-unlisted-tool.json` — a
  `docker-mcp-gateway-control` entry carrying the extra check. No other definition
  changed, and no measured gateway's behaviour changed.
- `tests/schema/test-definition.schema.json` — documents `per_gateway.extra_checks`.
- `README.md` — one row in "What is not verified".
- `Makefile`, `.github/workflows/ci.yml` — the self-test wired in where the other
  Docker-free checks run.

## After the first live run

Read the record, not the summary:

```bash
jq '{harness: .harness.id, control: .control.kind, rows: [.results[]
     | select(.test_id=="P01") | {result, matched: .evidence.matched_rows,
                                     detail: .evidence.detail}]}' \
   results/control/*.json
```

- **P01 `pass` with `P01-CONTROL-01=pass`** — the harness sees enforcement. Every
  `fail` in the measured table now means something.
- **P01 `fail`** — read `evidence.detail`. If it says the allowed call failed, the
  interceptor broke the call path (see risk 1). If it says the tool was served,
  the flag never reached the gateway.
- **P01 `error` with `P01-CONTROL-01=error`** — the refusal happened but could not
  be attributed: the interceptor was unreachable, or its log did not show the
  decision. That is a control problem, not a gateway finding.
- **P01 `not-run`** — `add` is not in `tools/list`, which means something is
  filtering the list. That is P03's half, and it is not this control.

Once it reads correctly, say so in `NOTES` and in the record's control block
rather than leaving "predicted" in the text: the prediction is the last thing here
that is not an observation.
