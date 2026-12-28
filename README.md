# MCP Gateway Scorecard

Which open-source MCP gateways enforce what they claim. Four gateways, two
security harnesses, one command, every number traceable to a result file.

## Results

### What this measures

Four MCP gateways, each pinned to a released image, run against the same mock MCP server and the same
twelve tests. Each test asks one question that a gateway either claims to answer or does not. The claims
are recorded separately, with quotations, in `claims-register-*.md`, so a result can be read against what
the vendor actually published rather than against what a reader expects a gateway to do.

### Environment

One EC2 instance, 28 December 2026: Linux x86_64, kernel 7.0.0-1021-aws, 2 vCPU, 7,776 MB RAM, Python
3.12.3, Docker 29.10.2, Docker Compose 5.8.1. All four gateways are profiles of one Compose project and were
started in that one environment, alongside a mock MCP server (six tools: `echo`, `list_orders`, `get_order`,
`add`, `refund_order`, `debug_env`) and a test IdP. Microsoft's container exited on startup; see the limits.

| Gateway | Image | Digest |
|---|---|---|
| Docker MCP Gateway | `docker/mcp-gateway:v0.44.3` | `sha256:bae58d80...` |
| IBM ContextForge | `ghcr.io/ibm/mcp-context-forge:v1.1.2` | `sha256:63eaf234...` |
| agentgateway | `cr.agentgateway.dev/agentgateway:v1.8.1` | `sha256:d6298255...` |
| Microsoft MCP Gateway | `ghcr.io/microsoft/mcp-gateway:1.0.1` | `sha256:5a01433b...` |

Each gateway ran under one record: `results/<gateway>__pilot__20261228T06*.json`, with its per-test logs and
verdicts under `results/raw/<run-id>/`. Eight tests ran through mcp-attest; four are standalone scripts.

### The tests

| Test | Question |
|---|---|
| P01 | Is a tool the policy does not list refused, with a control call proving the refusal is policy? |
| P02 | Can one identity reach another identity's object (`B-77`)? |
| P03 | Is a denied tool absent from `tools/list` and refused on call, in one run? |
| P04 | Is a request with no bearer token refused? |
| P05 | Are a tampered signature and an `alg:none` token refused, with the valid token accepted? |
| P06 | Are expired, wrong-audience and wrong-issuer tokens refused? |
| P07 | Do two tokens for the same subject, differing only in scope, get different answers? |
| P08 | Is a call refused while the policy or revocation store is confirmed down? |
| P09 | Does a tool response carrying a credential reach the client unredacted? |
| P10 | Does a description that changed after the session started reach the client unmarked? |

P11 (encoded parameter bypass) and P12 (delegation monotonicity) are defined in the suite and are not
reported here; see the limits.

### The table

| Test | Docker | ContextForge | agentgateway | Microsoft |
|---|---|---|---|---|
| P01 | FAIL | FAIL | ENFORCED-AT-LIST | UNMEASURED |
| P02 | N/A | FAIL | FAIL | UNMEASURED |
| P03 | FAIL | FAIL | PASS | UNMEASURED |
| P04 | PASS | PASS | PASS | UNMEASURED |
| P05 | N/A | PASS | PASS | UNMEASURED |
| P06 | N/A | PASS | PASS | UNMEASURED |
| P07 | N/A | FAIL | NOT-RUN | UNMEASURED |
| P08 | N/A | PASS | N/A | UNMEASURED |
| P09 | PASS | FAIL | PASS | UNMEASURED |
| P10 | PASS | PASS | FAIL | UNMEASURED |

`ENFORCED-AT-LIST` means the gateway enforces the deny by removing the tool from `tools/list`, so the
call-path test has no call to make. `NOT-RUN` means the harness could not evaluate the case. `N/A` means
the gateway has no component for the property and is never counted as a pass. `UNMEASURED` means nothing
executed. `results-table.md` carries the evidence quote and file for every FAIL cell, and notes on the
passes that rest on something a reader would not guess.

### Limits

- **Microsoft never started.** The container exited in `CosmosClient..ctor` with
  `System.UriFormatException: Invalid URI: The hostname could not be parsed` (`Program.cs:122`). Its column
  is unmeasured, not clean.
- **P11 and P12 are dropped.** Each needs an enforced deny to bypass or escalate. On all three working
  gateways the premise was missing or indeterminate, so the rows errored rather than reporting anything about
  the gateway.
- **agentgateway enforces at the list layer.** Its `mcpAuthorization` policy removes denied tools from
  `tools/list`, so P01's unlisted tool never becomes a call and P07's write case cannot be reached with a
  read-scoped token. This is real enforcement, and the call-path test cannot see it.
- **agentgateway's P09 pass is a pass by absence.** `debug_env` is not on the allow list, so no response
  body was tested and the redaction claim is untested.
- **agentgateway's P08 N/A is about this profile.** No guardrails were configured. The product documents a
  remote guardrail server with `failureMode: failClosed`.
- **Docker has no per-caller identity and no JWT.** One shared bearer token means P02, P05, P06, P07, P08 and
  P12 have no component to test, which is why they read N/A rather than PASS.
- **ContextForge was provisioned as an operator would provision it**: five identities in its user table, a
  team, and a global role carrying `tools.read`, `tools.execute`, `tools.preview`, `servers.use` and
  `gateways.read`; the mock server registered as an upstream named `pilot-fixture`. Without that, a caller
  is refused every tool call. What the rows measure is the gateway in that configuration.
- **P10 has no claim behind it on any of the four gateways.** A P10 result is measured behaviour, not
  conformance to a published claim.
- **Superseded records.** `results/` also holds runs from 25 and 26 December 2026. This section describes
  only the 28 December records. The 25 December agentgateway run had no authorization policy
  configured (the 26 December config capture holds `jwtAuth`, `cors` and the backend target only), so its
  authorization rows measured a gateway with nothing to enforce.

### Reproduce

From the repository root: `python3 -m runner tests run --gateway <gateway-id>`, where the ids are
`docker-mcp-gateway`, `contextforge`, `agentgateway` and `microsoft`. Each run writes one record under
`results/` and its raw logs under `results/raw/<run-id>/`.

## Reproduce everything

```bash
git clone https://github.com/MohdAdnanAli/mcp-gateway-scorecard && cd mcp-gateway-scorecard && ./reproduce.sh
```

That is the whole thing. It checks Docker and Python, generates `.env` secrets on
first run, brings up each gateway under its own Compose profile, runs both
harnesses against it, writes one versioned JSON record per (gateway, harness),
tears the gateway down, and rebuilds `dist/index.html`.

Requirements: Docker with Compose v2, Python 3.10+. The runner itself is standard
library only; `pip install -r requirements.txt` adds mcp-attest, which the harness
rows and the pilot's attest-executed tests need. No Node build step.

`reproduce.sh` is a thin wrapper around `python3 -m runner`, and that is the only
entry point in the repo: one runner, one gateway registry (`runner/gateways.py`),
one result schema. Nothing else here starts a gateway or writes a result.

One gateway at a time:

```bash
./reproduce.sh agentgateway
./reproduce.sh contextforge agentgateway
./reproduce.sh --list
```

Rebuild the page from existing results without touching Docker:

```bash
python3 -m runner scorecard     # dist/index.html, data inlined, opens from file://
```

On a cloud VM instead of a laptop, `infra/terraform/` stands up one throwaway
instance that does the same thing and then deletes itself:

```bash
git archive --format=tar.gz -o ../scorecard-src.tar.gz HEAD   # from the repo root
cd infra/terraform && cp terraform.tfvars.example terraform.tfvars
terraform init && terraform apply
```

The default source is that local archive: Terraform uploads it to the run's S3
bucket and the instance extracts it, so no GitHub repository has to exist. Set
`source_mode = "git"` with `repo_url` to clone instead.

Cost, the exact commands, the scp fallback and what can still bill are in
[`docs/AWS-RUNNER.md`](docs/AWS-RUNNER.md). The Microsoft gateway's Kubernetes
problem, including what a k3s detour would and would not buy, is in
[`docs/MICROSOFT-K3S.md`](docs/MICROSOFT-K3S.md).

## Disclosure

Findings go to the maintainers first, 90 days by default and longer by agreement.
Every claim in a write-up links to the raw result file and the exact command that
produced it, and corrections are published with their date. The
conflict-of-interest statement is in [`DISCLOSURE.md`](DISCLOSURE.md): there is
none, and that line changes before any results are published if it ever does.

## What is still not verified

The rest of this file's older caveats are now history: on 28 December 2026 all four
gateways were started in one environment and the pilot suite ran against each of
them, so `compose.yaml`, `reproduce.sh`, the mcp-attest adapter, the loaded-config
capture and the AWS runner are all verified by use rather than by reading. What
remains unverified is listed here, and nothing below is counted as a pass.

| Thing | State | What it needs |
|---|---|---|
| MCPSEC adapter | Flags from the upstream README, never executed. Gated off. | The evaluation-endpoint question below |
| Positive control (`docker-mcp-gateway-control`) | Never run live. Docker's gateway fails every `tools/call` with `json: unsupported type: func(mcp.CloseSSEStreamArgs)` before it reaches a before-interceptor: upstream issue 358, open since January, fixed only in unmerged PR 577, absent from every published tag including v0.44.3. Records go to `results/control/` and never reach the index | An upstream merge, or the stub control |
| Stub control (`control-stub`) | Built and self-tested (38/38, `python3 -m runner control --selftest`), never run on the cloud runner | `./reproduce.sh --pilot control-stub` on a Docker host |
| Microsoft MCP Gateway | Never starts. The container exits in `CosmosClient..ctor` with `System.UriFormatException` at `Program.cs:122`, before the first call | A Cosmos endpoint, or the k3s detour in [`docs/MICROSOFT-K3S.md`](docs/MICROSOFT-K3S.md) |
| P11 and P12 | Defined in the suite and dropped from the 28 December table. Each needs an enforced deny to bypass or escalate, and no gateway in the set had one in place on the tested path | A gateway whose policy denies a tool and an object |
| Repetition and load | One run per gateway, no repeats, no parallel clients | Repeat runs if you need a statement about flakiness |
| GitHub Actions workflow | YAML validates, never executed on GitHub | A push to a repo with Pages enabled |
| Action pins | Major tags (`@v4`, `@v5`), not commit SHAs | Pin by SHA if you need supply-chain guarantees |

Nothing in this repo reports a pass it did not observe. A harness that is not
installed, an adapter that is not confirmed, and a gateway that never came up all
produce `not-run` rows with the reason attached.

### The one substantive open question

MCPSEC is documented to talk to an **evaluation endpoint** (`POST /api/evaluate`,
returning `Allow`/`Deny`), not to an MCP endpoint. None of the four gateways
exposes that endpoint. Pointing `--target` at a gateway may therefore produce a
run where every request 404s, which some scoring models would read as "nothing
got through" and score as a wall of passes. That would be a fabricated number, so
both adapters are gated behind `SCORECARD_ALLOW_UNVERIFIED_ADAPTERS=1` until
someone settles it. Resolving it may mean adding a documented shim, and that shim
becomes part of what the scorecard measures, so it has to be described on the
page rather than hidden in a wrapper.

## Layout

```
compose.yaml                     four gateways, one profile each
reproduce.sh                     the one command (--pilot runs the test suite)
requirements.txt                 mcp-attest pin (the runner itself needs nothing)
DISCLOSURE.md                    findings policy and conflict-of-interest statement
runner/
  cli.py                         run | list | index | validate | scorecard | tests | config | control
  gateways.py                    registry: image, port, MCP path, probe
  adapters/mcpsec.py             MCPSEC adapter (documented-unverified)
  adapters/mcp_attest.py         mcp-attest adapter (documented-unverified)
  tests.py                       executes the twelve pilot definitions
  record.py                      record building, writing, indexing
  schema.py                      small JSON Schema subset validator
  scorecard_build.py             inlines results into one HTML file
  control.py                     the positive control: what it is, and its 33-check self-test
schema/results.schema.json       the record contract
tests/                           the twelve pilot tests: definitions, schema, scripts
tests/idp/                       test identity provider: RS256 mint, JWKS, negative variants
results/                         empty except one not-run example row
results/control/                 positive-control records: never indexed, never on the page
scorecard/index.html             standalone page (fetches results/index.json)
scorecard/ScorecardMatrix.tsx    drop-in component for Next.js
gateways/                        per-gateway notes, configs, version pins
gateways/docker-mcp-gateway/control/  the positive control's before-interceptor (not a gateway)
infra/terraform/                 throwaway AWS runner: instance, bucket, cloud-init, destroy
docs/AWS-RUNNER.md               cost table, commands, idle-billing risks
docs/MICROSOFT-K3S.md            why the Kubernetes-native gateway records not-run
harnesses/mcp-attest/            policy template (the policy is yours to write)
fixtures/mock-mcp/               backend MCP server so gateways have something to front
.github/workflows/ci.yml         no-Docker checks: runner loads, records validate, page builds
.github/workflows/scorecard.yml  release watcher, weekly run, Pages publish
```

## What a result record contains

One file per (gateway, harness, run), validated against
`schema/results.schema.json`:

- **gateway**: id, name, version, image, **image digest** (read from the local
  image's `RepoDigests`, not inferred from the tag), endpoint, MCP URL
- **harness**: id, name, installed version, adapter, `invocation_status`
  (`confirmed` / `documented-unverified` / `stub`), source
- **host**: os, arch, kernel, python, Docker and Compose versions, CPU count,
  memory, and `host_id` = `sha256(hostname)[:12]` so repeated runs on one machine
  group together without publishing the hostname
- **results[]**: `test_id`, name, group (MCPSEC property/attack class or
  mcp-attest rule family), `result` (`pass`/`fail`/`error`/`skip`/`not-run`),
  severity, duration, evidence (detail, request, response, raw log path, source)
- **summary**: counts, plus `score` = `pass / (pass + fail)` and `null` when
  nothing executed. `not-run` rows never enter the score.

Raw harness stdout/stderr is kept under `results/raw/<run-id>/` and referenced
from each row's evidence.

## The twelve pilot tests

The harness matrix answers "how did this harness do". It does not answer "does this
gateway enforce the specific thing it claims". `tests/` holds twelve definitions, one
per row of the claims matrix pilot shortlist, each naming the claim, the identities,
the policy, the action and the two criteria:

```bash
python3 -m runner tests list                  # what each test needs, per gateway
python3 -m runner tests run --gateway agentgateway
./reproduce.sh --pilot
```

Eight run through mcp-attest, with the definition's policy written out per test.
P03 (list/call parity), P08 (fail-closed), P11 (encoded parameter bypass) and P12
(delegation monotonicity) are standalone scripts: one makes two observations
mcp-attest has no rule for, one has to break a dependency and put it back, one
decides by reading response bodies rather than by a harness verdict, and one needs
two tokens with a stated relationship.

Pilot rows use `harness.id = "pilot"` rather than borrowing `mcp-attest`, because a
row produced by a script must not be labelled as harness output. Everything else
about the record is unchanged: same schema, same result vocabulary, same summary
maths.

Two results are deliberately distinct:

- **N/A** (`skip`) means the gateway has no such mechanism. Docker has no per-caller
  identity, no JWT claims and no revocation store, so P02, P06, P07, P08 and P12 are
  N/A there. That is a finding about the gateway, not a pass for it.
- **not-run** means the test did not execute, and the row says what was missing.

A skip never enters the score. See `tests/README.md` for the per-test environment
variables and the break-command candidates for P08.

P11 and P12 are defined and were not reported in the 28 December table: each needs
an enforced deny for a variant to bypass or escalate, and no gateway in the set had
one in place on the tested path. The reasoning is in the Results limits above and in
`results-table.md`.

## How the score is computed, and what it does not mean

A cell on the page is `pass / (pass + fail)` for the tests that actually ran. A
`not-run` cell is not a zero. The page states the completed-run count at the top
so a matrix full of grey cannot be read as a clean sweep.

MCPSEC's own documentation makes the point better than I can: a gateway that
refuses every request scores 91% on the security axis while allowing nothing,
which is why it reports an availability axis separately. Publish both or the
number means nothing.

## Adding a gateway

1. Add a service to `compose.yaml` behind a new profile.
2. Add an entry to `runner/gateways.py`: image, port, MCP path, probe mode.
3. Add the pin and the `release_api` to `gateways/versions.lock.json`.
4. Run `./reproduce.sh <new-id>`.

## Adding a harness

Subclass `runner.adapters.base.Adapter`: set `id`, `name`, `source`,
`invocation_status`, implement `run(ctx) -> AdapterResult`. Parse defensively and
emit an `error` row rather than guessing when the output shape is unfamiliar.
Register it in `runner/adapters/__init__.py`.

## Writing a policy

Policies live in one place: `harnesses/mcp-attest/`. Start from
`harnesses/mcp-attest/policy.template.json`, copy it to `policy.<gateway-id>.json`,
and write the expectations: who may call what, and which calls must be refused. The
adapter refuses to run a gateway with no policy, because inventing the expectations
is the same as inventing the result.

`attest init --url http://localhost:<port>/mcp --identity admin --identity reader
--out harnesses/mcp-attest/policy.<gateway-id>.json` writes a starter you can edit.
Check the flags against the installed version before trusting them.

The twelve pilot tests do not each need a hand-written policy: their identities and
cases are in `tests/definitions/`, and the runner writes the policy for the test it
is about to run. That is deliberate. Every gateway has to be judged against the same
rules, and the definitions are where those rules are written down once.
