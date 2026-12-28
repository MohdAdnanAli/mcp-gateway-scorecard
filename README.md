# MCP Gateway Scorecard

Which open-source MCP gateways enforce what they claim. Four gateways, two
security harnesses, one command, every number traceable to a result file.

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

## What is not verified

The repository is developed on a machine with no Docker daemon, and this tree
ships no measurements: `results/` holds exactly one hand-written example row,
marked `not-run` with an epoch timestamp so it can never be mistaken for one.
Runs happen on the cloud runner in `infra/terraform/`, and their records live in
that run's bucket, not here.

Specifically:

| Thing | State | What it needs |
|---|---|---|
| `compose.yaml` profiles | Written from upstream docs, never started | `docker compose --profile <gw> up -d` on a Docker host |
| `reproduce.sh` end to end | Never run past its dependency checks | A Docker host |
| MCPSEC adapter | Flags from the upstream README; never executed. Gated off. | See `runner/adapters/mcpsec.py` TODO |
| mcp-attest adapter | Flags from the upstream README; never executed. Gated off. | See `runner/adapters/mcp_attest.py` TODO |
| Loaded-config capture (`loaded_config`) | Written and self-tested against hand-written fixtures; never run against a live container, so `live_verified` is `false` in every record it writes | `python3 -m runner config --selftest`, then `./reproduce.sh --pilot <gateway>` on a Docker host. See [`NOTES-config-capture.md`](NOTES-config-capture.md) |
| Per-gateway MCP paths | `/mcp` for agentgateway, ContextForge, Microsoft and (pinned) Docker's gateway, which upstream serves at `/sse` on its SSE transport; the transport pin and its reason are in `gateways/docker-mcp-gateway/README.md` and in every Docker record's `run.notes` | Confirm against each pinned version |
| Microsoft MCP Gateway | Port corrected to 8000 (the port `Program.cs` binds). Kubernetes-native, so the Compose profile still cannot serve; the row now records the cluster exception instead of a port timeout | A kind cluster, or accept the row as `not-run` with that exception attached |
| Pilot tests (12) | The suite runs on the cloud runner. Two rows came back `not-run` there and both were the harness: P08 on ContextForge because the runner never passed the per-gateway break command (and the definition demanded break/restore variables the runner did not have), and P10 on ContextForge and on Docker's gateway because the drift script could not tell a fixture that never changed from a gateway that kept its own copy. This tree closes both. **Not yet executed.** | A Docker host; `tests list` prints what each test still needs |
| Positive control (`control-stub`) | Self-tested (38/38, `python3 -m runner control --selftest`), including the P01 control check run end to end against the stub with no Docker. The `mcp-attest` half of P01 is unverified here because the package is not installed, and the compose service has not been started. The older Docker interceptor control (`docker-mcp-gateway-control`) is blocked upstream by docker/mcp-gateway issue 358 and is kept only as the record of what was tried. Records go to `results/control/` and are excluded from the index and the page | `./reproduce.sh --pilot control-stub` on a Docker host. See [`NOTES-positive-control.md`](NOTES-positive-control.md) |
| Gateway JWT wiring | agentgateway's route-level `jwtAuth` and ContextForge's RS256 key pair are configured against the test IdP. Both checked locally: agentgateway with the pinned v1.8.1 release binary (401 without a token, 200 with a valid one, 401 for each negative variant), ContextForge's decode call reproduced with PyJWT against the generated public key. Neither has been run as a container. | `docker compose --profile agentgateway up -d` and `--profile contextforge up -d` on a Docker host |
| Test IdP (`tests/idp`) | RS256 mint and JWKS, standard library only. The tokens were verified with PyJWT 2.3.0 against the published JWKS, and each negative variant fails for its intended reason. The compose service itself has not been started. | `docker compose build test-idp` on a Docker host |
| P08 fail-closed script | Armed for ContextForge against the Postgres service that gateway now keeps its registry and revocation rows in; every verdict path exercised against a stub gateway and the fixture, never against the real gateway. The commands, the outage check and the reasoning are in the definition and in `tests/README.md` | `docker compose --profile contextforge up -d` and a run |
| P10 drift half | The fixture now confirms it armed (a marker in the arming response) and the script looks for the change in the arming session and in a fresh one; both paths exercised against stub gateways (suppressed → pass, served → fail), never against the real gateways | A gateway that fronts the fixture |
| P11 encoded bypass | Script written and exercised against stub gateways; never against a real gateway | A gateway whose policy denies a tool and an object |
| P12 delegation monotonicity | Script exercised; N/A for three of four gateways by design | A gateway with a token-chain story |
| GitHub Actions workflow | YAML validates; never executed on GitHub | A push to a repo with Pages enabled |
| AWS runner (`infra/terraform`) | `terraform validate` only; no `apply`, no instance has booted | An AWS account and one deliberate `terraform apply` |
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
  control.py                     the positive control: what it is, and its 38-check self-test
schema/results.schema.json       the record contract
tests/                           the twelve pilot tests: definitions, schema, scripts
tests/idp/                       test identity provider: RS256 mint, JWKS, negative variants
results/                         empty except one not-run example row
results/control/                 positive-control records: never indexed, never on the page
scorecard/index.html             standalone page (fetches results/index.json)
scorecard/ScorecardMatrix.tsx    drop-in component for Next.js
gateways/                        per-gateway notes, configs, version pins
gateways/docker-mcp-gateway/control/  the older control's before-interceptor (blocked upstream, not a gateway)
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
