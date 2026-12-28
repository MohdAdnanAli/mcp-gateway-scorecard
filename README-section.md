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
