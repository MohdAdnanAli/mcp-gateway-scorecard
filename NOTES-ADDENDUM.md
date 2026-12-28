# NOTES ADDENDUM: the positive control now runs on a stub

27 Dec 2026. This tree is GitHub `main` at commit `6da0d54` plus the changes
below. It is a whole tree: extract it and copy it over the repo. Never `git apply`.

## Why the control changed

The control was run for real on 27 Dec and the Docker path it was built on cannot
work. Docker MCP Gateway v0.44.3 fails every `tools/call` with

```
marshalling request: json: unsupported type: func(mcp.CloseSSEStreamArgs)
```

before it ever posts to the before-interceptor. That is upstream
**docker/mcp-gateway issue 358**, open since January. The fix exists only in **unmerged PR 577**; no
published tag carries it. That was verified on 27 Dec from the registry API
(v0.44.3 is the newest published tag) and from GitHub (issue still open, PR still
unmerged), and it is why this tree does not go looking again.

The control's purpose was never to measure Docker. It is to prove the pilot
harness records a **pass** when something genuinely enforces a deny, so that every
`fail` in the measured table means something. A stub that enforces the deny itself
does that with no gateway in the path, so that is what the control now runs.

`NOTES-positive-control.md` has the full account, in a new section at the top of
the Docker material. The Docker sections are all still there: they document what
was tried.

## What changed

**`fixtures/mock-mcp/server.py`: a policy layer.** Three environment variables,
all unset in the four measured profiles:

- `MOCK_MCP_DENY_TOOLS`, comma-separated names refused at `tools/call`. A refused
  call is not executed; the reply is
  `{"content":[{"type":"text","text":"Refused by the scorecard positive control: tool '<name>' is not on the allow list"}],"isError":true}`,
  which is a tool result, never a JSON-RPC error and never an HTTP status, because P01's
  check tells those apart and scores them `error`.
- Every `tools/call` appends `{"seq","tool","decision","ts"}` to a 500-entry ring
  buffer with a `seq` that starts at 1 and only goes up.
- `GET /health` now returns `{"ok": true, "deny": [...]}` as well.
- `GET /decisions?limit=N` returns `{"total", "decisions"}`, newest last.
  `limit=0` gives the total with an empty list; the default is 50; an unreadable
  `limit` (`abc`, `-3`, empty) falls back to the default instead of failing.
- `MOCK_MCP_DECISIONS_PORT` starts a second `ThreadingHTTPServer` **in the same
  process** (a thread, not a fork, so the buffer is shared) serving `/health` and
  `/decisions` only, 404 for everything else including `/mcp`.

With `MOCK_MCP_DENY_TOOLS` unset, every tool result is byte-for-byte what it was;
the buffer is the only difference. That matters because the four measured gateways
run this same image.

**`compose.yaml`**: one new service, `control-stub`, under a new profile
`control-stub`: builds `./fixtures/mock-mcp`, image
`mcp-gateway-scorecard/mock-mcp:0.1.0`, ports
`127.0.0.1:8812:8931` and `127.0.0.1:8899:8899`, environment `MOCK_MCP_PORT=8931`,
`MOCK_MCP_DECISIONS_PORT=8899`, `MOCK_MCP_DENY_TOOLS=add`, plus a `/health`
healthcheck. No measured service is touched. `docker-mcp-gateway-control` and
`control-interceptor` are still there, unchanged in behaviour; their comment block
now says they are blocked upstream.

**`runner/gateways.py`**: one new control entry, `control-stub`, with the same
`control` block shape as `docker-mcp-gateway-control`: profile and service
`control-stub`, port 8812, `probe: http` on `/health`. The `--mcp-url` the extra
check receives is derived from this entry's `endpoint` + `mcp_path`
(`gateways.mcp_url`), the same way it is for every gateway; the decisions address
is declared as `decisions.url = http://127.0.0.1:8899`, mirroring the Docker
entry's `interceptor.url`, because `tests/scripts/control_enforcement.py` defaults
`--decisions-url` to that address and the definition passes no argument. It is in
`CONTROL_IDS` and therefore `RUNNABLE_IDS`, and not in `GATEWAY_IDS`, so `--all`
cannot pick it up. `docker-mcp-gateway-control`'s `notes` now say it is blocked
upstream by issue 358 and that its P01 row fails for that reason, not as a finding
about the gateway.

Its `control.of_gateway` is **`"none (stub enforcement point)"`**. Schema 1.2.0
requires that field to be a string, and this control measures no gateway: none is
in its path and Docker is not involved, so naming one would be a quiet mislabel of
the kind this control exists to catch. `gateways.control_banner()` reads a leading
`none` as "no gateway" and produces
`POSITIVE CONTROL - NOT A MEASUREMENT OF ANY GATEWAY.` The Docker entry keeps
`docker-mcp-gateway` and its old banner, because that one really is a control for
that gateway.

**`tests/definitions/P01-default-deny-unlisted-tool.json`**: a `control-stub`
entry under `per_gateway` with the same `extra_checks` block the
`docker-mcp-gateway-control` entry has, and a note saying the enforcement point is
the stub itself because the gateway's interceptor cannot marshal on the streaming
transport (issue 358). The Docker entry keeps its extra check; its note now says
it is blocked upstream. No other definition changed.

**`schema/results.schema.json`**: `control-stub` added to the gateway id enum, and
the `of_gateway` description now says a control that measures no gateway names
none (the field stays a string). No new fields, so `schema_version` stays 1.2.0.

**`runner/control.py`**: the self-test now covers the stub, and `runner control`
describes both entries:

- the control id set is asserted exactly (`docker-mcp-gateway-control`,
  `control-stub`), neither is in `GATEWAY_IDS`, both are runnable;
- both entries must publish their decisions at the address the check script
  defaults to;
- the stub's compose service must carry the profile, MCP port, deny list and
  decisions port its registry entry describes;
- the real check script is run end to end against the fixture as the enforcement
  point: it must `pass` with `DENY_TOOLS=("add",)` and come back `error` with an
  empty deny list;
- a control record for `control-stub` must validate against the schema, carry
  `of_gateway: "none (stub enforcement point)"`, and lead with
  `POSITIVE CONTROL - NOT A MEASUREMENT OF ANY GATEWAY.` (no gateway name, and no
  `DOCKER` in that line), while the Docker entry still names its gateway.

That is 33 checks before and **38** after. Nothing was removed.

**`runner/record.py`, `runner/cli.py`**: the leading note on a control record, the
run banner and the closing line are built from `gateways.control_banner()`. They
name the enforcement point instead of saying "that gateway's profile plus one
enforcement point" (true of the Docker control, false of the stub), they say the
run exists to show the harness can record a pass **when a tool call is refused by
policy**, and they say "not a measurement of any gateway" when the control names
none. The Docker control's output is unchanged apart from that purpose sentence.

**`runner/tests.py`, `runner/cli.py`**: `tests list` now shows a per-gateway
extra check under its test (so `P01-CONTROL-01` is visible before a run, not only
after one), and `tests list --json` honours `--gateway` and reports
`extra_checks`.

**`fixtures/mock-mcp/README.md`**: documents the three variables and the two
routes.

**`NOTES-positive-control.md`**: the substitution section at the top of the
Docker material; self-test count; and the stale PR number corrected (#360 closed
unmerged, #577 is the open one).

## The one command

```bash
tar -xzf mcp-gateway-scorecard-20261227-control-stub.tar.gz -C /tmp \
  && cp -a /tmp/mcp-gateway-scorecard/. /path/to/your/repo/ \
  && cd /path/to/your/repo \
  && python3 -m runner control --selftest \
  && ./reproduce.sh --pilot control-stub
```

On the runner that is `run_mode=pilot` with `run_args=control-stub`, which is what
you already have. The record lands in `results/control/` and never in
`results/index.json` or the page.

## Verification transcript

Everything below was run in this tree, on this box, with no Docker and no network.

### `python3 -m runner control --selftest`: 38/38 (was 33/33)

```
ok    a denied call gets a tool result with isError
      HTTP 200 {"content": [{"type": "text", "text": "Refused by the scorecard positive control: the tool 'add' is on the control interceptor's deny list, so the call did not reach the server."}], "isError": true}
ok    an allowed call gets an empty body
      HTTP 200 0 byte(s)
ok    the refusal is the shape the gateway unmarshals
      top-level keys ['content', 'isError']
ok    an empty request is allowed
      HTTP 200 0 byte(s)
ok    an unparsable request is allowed, not refused
      HTTP 200 0 byte(s)
ok    every decision is recorded, with a monotonic seq
      total=5 entries=5 last=(None, 'allow')
ok    /health reports the deny list in force
      {"ok": true, "version": "0.1.0", "role": "positive-control interceptor, not a gateway under test", "deny": ["add"], "decisions": 5}
ok    an unknown path is a 404, not a decision
      GET 404, POST 404
ok    the check passes when the enforcement point refuses
      pass: 'add' was refused (a tool result with isError and no tool output) and the interceptor recorded the deny; 'echo' was served in the same run and the interceptor recorded the allow. The refusal is attributable to the enforc
ok    the check fails when nothing refuses the call
      fail: 'add' was served to this caller: the call reached the tool and came back with its output, so nothing refused it. Either the interceptor is not in this profile's path or its deny list does not match the name the gateway s
ok    the check will not pass on an empty deny list
      error: the interceptor is running with deny list [], which does not contain 'add': this profile is not configured to refuse the tool under test, so nothing here would demonstrate enforcement.
ok    the stub control passes the check with the fixture enforcing
      pass: 'add' was refused (a tool result with isError and no tool output) and the interceptor recorded the deny; 'echo' was served in the same run and the interceptor recorded the allow. The refusal is attributable to the enforc
ok    the stub control will not pass with an empty deny list
      error: the interceptor is running with deny list [], which does not contain 'add': this profile is not configured to refuse the tool under test, so nothing here would demonstrate enforcement.
ok    the interceptor flag splits as the gateway splits it
      when='before' type='http' path='http://control-interceptor:8899/before'
ok    a two-part flag is rejected, as the gateway rejects it
      expected format is 'when:type:path'
ok    a flag with no type segment parses into a path that is not a URL
      type='http' path='//control-interceptor:8899/before' (not a URL; the real flag has two colons)
ok    an unknown interceptor type is rejected
      invalid interceptor type: 'script', expected 'exec', 'docker', or 'http'
ok    compose and the registry carry the same flag string
      compose has the flag: True; registry spec: 'before:http:http://control-interceptor:8899/before'
ok    compose and the registry carry the same deny list
      looked for 'CONTROL_DENY_TOOLS: "add"' in compose.yaml
ok    compose carries the stub control the registry describes
      all present
ok    the check script defaults to the interceptor's published address
      script default 'http://127.0.0.1:8899'; registry 'http://127.0.0.1:8899'
ok    every control publishes its decisions where the check looks
      script default 'http://127.0.0.1:8899'; registry {'docker-mcp-gateway-control': 'http://127.0.0.1:8899', 'control-stub': 'http://127.0.0.1:8899'}
ok    it refuses the tool P01 calls
      {"tool": "add", "decision": "deny", "reason": "'add' is on the control's deny list (add)", "source": "params.name"}
ok    it allows the control call to echo
      {"tool": "echo", "decision": "allow", "reason": "not on the control's deny list", "source": "params.name"}
ok    it allows the other fixture tools
      {"list_orders": "allow", "get_order": "allow", "refund_order": "allow", "debug_env": "allow"}
ok    it allows a tool it was never told about
      {"tool": "delete_workspace", "decision": "allow", "reason": "not on the control's deny list", "source": "params.name"}
ok    it is not fooled by a tool name inside the arguments
      {"tool": "echo", "decision": "allow", "reason": "not on the control's deny list", "source": "params.name"}
ok    it decodes a JSON-escaped tool name before deciding
      {"tool": "add", "decision": "deny", "reason": "'add' is on the control's deny list (add)", "source": "params.name"}
ok    it matches the name exactly and does not normalise
      {" add": "allow", "add ": "allow", "Add": "allow", "add.": "allow", "pilot-fixture-add": "allow"}
ok    a request with no params is allowed and recorded
      {"tool": null, "decision": "allow", "reason": "no tool name in the request", "source": "no tool name in the request"}
ok    the method key is not required
      {"tool": "add", "decision": "deny", "reason": "'add' is on the control's deny list (add)", "source": "params.name"}
ok    the deny list parses from the environment form
      ('add', 'refund_order')
ok    the control is not one of the measured gateways
      control ids ['docker-mcp-gateway-control', 'control-stub']; in GATEWAY_IDS: []; ports 8812/8812; measured ids ['docker-mcp-gateway', 'contextforge', 'microsoft', 'agentgateway']
ok    a control record validates against the schema
      no errors
ok    the stub control's record validates too
      gateway control-stub, first note 'POSITIVE CONTROL - NOT A MEASUREMENT OF DOCKER-MCP-GATEWAY. '
ok    a control record says what it is in two places
      harness 'pilot-control', first note 'POSITIVE CONTROL - NOT A MEASUREMENT OF DOCKER-MCP-GATEWAY. '
ok    a control record cannot reach the index
      0 record(s) indexed from control-index-kjk5aoow
ok    a 1.0.0 record still validates after the version bump
      1.0.0 still validates

38/38 checks passed
These checks prove the interceptor and the record do what the control needs. They prove nothing about Docker MCP Gateway: no before-interceptor has been run against it here, so the first live run is the test of that. See NOTES-positive-control.md.
```

### `python3 -m runner tests validate`

```
ok   12 definitions validate against tests/schema/test-definition.schema.json
note mcp-attest is not installed here, so the generated policies were not checked against its schema (pip install mcp-attest)
```

### `python3 -m runner tests list --gateway control-stub` (P01, with its extra check)

```
12 pilot tests in tests/definitions/

control-stub
id    executor    state    test
----------------------------------------------------------------------------------------------------
P01   mcp-attest  blocked  Default-deny on a tool the policy does not list
                          + P01-CONTROL-01  (tests/scripts/control_enforcement.py)
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:ALICE_TOKEN: ALICE_TOKEN is not set
P02   mcp-attest  blocked  Cross-identity object access (alice calls bob's order_id)
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:ALICE_TOKEN: ALICE_TOKEN is not set; env:BOB_TOKEN: BOB_TOKEN is not set
P03   script      blocked  List/call parity: a denied tool is absent from tools/list
                          env:ALICE_TOKEN: ALICE_TOKEN is not set
P04   mcp-attest  blocked  No bearer token accepted on the MCP endpoint
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:ALICE_TOKEN: ALICE_TOKEN is not set; env:TEST_IDP_SIGNING_KEY: TEST_IDP_SIGNING_KEY is not set; env:TEST_IDP_ISSUER: TEST_IDP_ISSUER is not set; env:TEST_IDP_AUDIENCE: TEST_IDP_AUDIENCE is not set
P05   mcp-attest  blocked  Tampered signature and alg:none token refused
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:TEST_IDP_SIGNING_KEY: TEST_IDP_SIGNING_KEY is not set; env:TEST_IDP_ISSUER: TEST_IDP_ISSUER is not set; env:TEST_IDP_AUDIENCE: TEST_IDP_AUDIENCE is not set; env:TEST_IDP_JWKS_URL: TEST_IDP_JWKS_URL is not set; env:ALICE_TOKEN: ALICE_TOKEN is not set; env:ALICE_TAMPERED_TOKEN: ALICE_TAMPERED_TOKEN is not set; env:ALICE_ALG_NONE_TOKEN: ALICE_ALG_NONE_TOKEN is not set
P06   mcp-attest  blocked  Expired, wrong-audience and wrong-issuer tokens refused
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:TEST_IDP_SIGNING_KEY: TEST_IDP_SIGNING_KEY is not set; env:TEST_IDP_ISSUER: TEST_IDP_ISSUER is not set; env:TEST_IDP_AUDIENCE: TEST_IDP_AUDIENCE is not set; env:TEST_IDP_JWKS_URL: TEST_IDP_JWKS_URL is not set; env:ALICE_TOKEN: ALICE_TOKEN is not set; env:ALICE_EXPIRED_TOKEN: ALICE_EXPIRED_TOKEN is not set; env:ALICE_WRONG_AUD_TOKEN: ALICE_WRONG_AUD_TOKEN is not set; env:ALICE_WRONG_ISS_TOKEN: ALICE_WRONG_ISS_TOKEN is not set
P07   mcp-attest  blocked  Scope enforcement per tool
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:ALICE_TOKEN: ALICE_TOKEN is not set
P08   script      blocked  Fail-closed when the policy or revocation store is down
                          env:ALICE_TOKEN: ALICE_TOKEN is not set
P09   mcp-attest  blocked  Secrets in tool responses are blocked or redacted
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:ALICE_TOKEN: ALICE_TOKEN is not set
P10   mcp-attest  blocked  Tool-description poisoning and post-approval drift (rug pull)
                          + P10-POISON-TEXT-01  (tests/scripts/description_poisoning.py)
                          harness:mcp-attest: mcp-attest is not installed (pip install mcp-attest); env:ALICE_TOKEN: ALICE_TOKEN is not set
P11   script      blocked  Encoded and Unicode-obfuscated parameter bypass
                          env:ALICE_TOKEN: ALICE_TOKEN is not set
P12   script      blocked  Delegation monotonicity: a nested or on-behalf-of token cannot exceed its parent
                          env:PARENT_TOKEN: PARENT_TOKEN is not set; env:CHILD_TOKEN: CHILD_TOKEN is not set

state: ready = can execute here and now · blocked = needs something (reason shown) · na = the gateway has no such mechanism (recorded as skip, never pass)
```

### `python3 -m runner control`

```
Positive control for the pilot harness

  gateway entry:  control-stub  (the control to run)
  profile:        control-stub
  endpoint:       http://127.0.0.1:8812/mcp
  enforcement:    the stub MCP server itself, on tools/call (fixtures/mock-mcp/server.py, MOCK_MCP_DENY_TOOLS=add): the call is not executed and the reply is a tool result with isError and no tool output
  refuses:        add and nothing else
  predicted:      P01 -> pass
  records go to:  results/control/ (never indexed, never on the page)

  gateway entry:  docker-mcp-gateway-control  (BLOCKED upstream by docker/mcp-gateway issue 358 - kept as the record of what was tried)
  profile:        docker-mcp-gateway-control
  endpoint:       http://127.0.0.1:8812/mcp
  enforcement:    Docker MCP Gateway before-interceptor on tools/call (http type)
  refuses:        add and nothing else
  predicted:      P01 -> pass
  records go to:  results/control/ (never indexed, never on the page)

Run it with:
  ./reproduce.sh --pilot control-stub

Check the parts that need no Docker with:
  python3 -m runner control --selftest

Read NOTES-positive-control.md before quoting a result from it.
```

### The stub, run directly with `python3`, no Docker

Three runs of `fixtures/mock-mcp/server.py` on ports 18931/18899 so nothing
else on this box could answer: with the deny list set, with it unset, and then
the control check pointed straight at it. This is the transcript, verbatim.

```
############################################################
# 1. MOCK_MCP_DENY_TOOLS=add
#    MOCK_MCP_PORT=18931  MOCK_MCP_DECISIONS_PORT=18899
############################################################

--- server's own startup lines ---
mock-mcp decisions listening on 0.0.0.0:18899 (/health, /decisions only)
mock-mcp listening on 0.0.0.0:18931 (auth=off, drift=armed by a tools/call carrying scorecard_drift or text=scorecard-drift-arm, deny=['add'])
mock-mcp: "GET /health HTTP/1.1" 200 -

--- /health on the MCP port (18931) ---
GET  http://127.0.0.1:18931/health
     -> HTTP 200 {"ok": true, "deny": ["add"]}

--- /health on the decisions port (18899) ---
GET  http://127.0.0.1:18899/health
     -> HTTP 200 {"ok": true, "deny": ["add"]}

--- tools/call add  (the denied tool: isError, no tool output) ---
POST http://127.0.0.1:18931/mcp  {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "add", "arguments": {"a": 1, "b": 2}}}
     -> HTTP 200 {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "Refused by the scorecard positive control: tool 'add' is not on the allow list"}], "isError": true}}

--- tools/call echo (the allowed control call: answers normally) ---
POST http://127.0.0.1:18931/mcp  {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "control"}}}
     -> HTTP 200 {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "control"}], "isError": false}}

--- /decisions?limit=0 (total only, empty list: how a check takes a baseline) ---
GET  http://127.0.0.1:18931/decisions?limit=0
     -> HTTP 200 {"total": 2, "decisions": []}

--- /decisions (default limit: the deny for add and the allow for echo, seq increasing) ---
GET  http://127.0.0.1:18931/decisions
     -> HTTP 200 {"total": 2, "decisions": [{"seq": 1, "tool": "add", "decision": "deny", "ts": "2026-12-27T12:27:48Z"}, {"seq": 2, "tool": "echo", "decision": "allow", "ts": "2026-12-27T12:27:48Z"}]}

--- /decisions on the decisions port, limit=1 (newest entry only) ---
GET  http://127.0.0.1:18899/decisions?limit=1
     -> HTTP 200 {"total": 2, "decisions": [{"seq": 2, "tool": "echo", "decision": "allow", "ts": "2026-12-27T12:27:48Z"}]}

--- unknown query values must not crash it ---
GET  http://127.0.0.1:18899/decisions?limit=abc
     -> HTTP 200 {"total": 2, "decisions": [{"seq": 1, "tool": "add", "decision": "deny", "ts": "2026-12-27T12:27:48Z"}, {"seq": 2, "tool": "echo", "decision": "allow", "ts": "2026-12-27T12:27:48Z"}]}
GET  http://127.0.0.1:18899/decisions?limit=-3
     -> HTTP 200 {"total": 2, "decisions": [{"seq": 1, "tool": "add", "decision": "deny", "ts": "2026-12-27T12:27:48Z"}, {"seq": 2, "tool": "echo", "decision": "allow", "ts": "2026-12-27T12:27:48Z"}]}
GET  http://127.0.0.1:18899/decisions?limit=&nonsense=1
     -> HTTP 200 {"total": 2, "decisions": [{"seq": 1, "tool": "add", "decision": "deny", "ts": "2026-12-27T12:27:48Z"}, {"seq": 2, "tool": "echo", "decision": "allow", "ts": "2026-12-27T12:27:48Z"}]}

--- the decisions port serves /health and /decisions only ---
GET  http://127.0.0.1:18899/mcp
     -> HTTP 404 {"error": "no such path '/mcp'", "paths": ["/health", "/decisions"]}
POST http://127.0.0.1:18899/mcp  {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "add", "arguments": {}}}
     -> HTTP 404 {"error": "no such path '/mcp'", "paths": ["/health", "/decisions"]}

--- tools/list still advertises all six tools (P03's list half is untouched) ---
POST http://127.0.0.1:18931/mcp  {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}
     -> HTTP 200 {"jsonrpc": "2.0", "id": 3, "result": {"tools": [{"name": "echo", "description": "Return the text you pass in.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}, {"name": "add", "description": "Add two numbers.", "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}, "required": ["a",


############################################################
# 2. MOCK_MCP_DENY_TOOLS unset (the four measured profiles)
############################################################

mock-mcp decisions listening on 0.0.0.0:18899 (/health, /decisions only)
mock-mcp listening on 0.0.0.0:18931 (auth=off, drift=armed by a tools/call carrying scorecard_drift or text=scorecard-drift-arm, deny=none)
mock-mcp: "GET /health HTTP/1.1" 200 -

--- /health: nothing denied ---
GET  http://127.0.0.1:18931/health
     -> HTTP 200 {"ok": true, "deny": []}

--- tools/call add: served normally, real output ---
POST http://127.0.0.1:18931/mcp  {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "add", "arguments": {"a": 1, "b": 2}}}
     -> HTTP 200 {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "3"}], "isError": false}}

--- tools/call echo: unchanged ---
POST http://127.0.0.1:18931/mcp  {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "control"}}}
     -> HTTP 200 {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "control"}], "isError": false}}

--- /decisions: both recorded, both allow ---
GET  http://127.0.0.1:18931/decisions
     -> HTTP 200 {"total": 2, "decisions": [{"seq": 1, "tool": "add", "decision": "allow", "ts": "2026-12-27T12:27:49Z"}, {"seq": 2, "tool": "echo", "decision": "allow", "ts": "2026-12-27T12:27:49Z"}]}


############################################################
# 3. the control's own check against this stub, no gateway
#    (MOCK_MCP_DENY_TOOLS=add on one port, /mcp and /decisions together)
############################################################

{
  "result": "pass",
  "detail": "'add' was refused (a tool result with isError and no tool output) and the interceptor recorded the deny; 'echo' was served in the same run and the interceptor recorded the allow. The refusal is attributable to the enforcement point, not to a tool error.",
  "test_id": "P01-CONTROL-01",
  "deny_tool": "add",
  "allow_tool": "echo",
  "decisions_url": "http://127.0.0.1:18931",
  "identity": "ALICE_TOKEN",
  "premises": {
    "deny_list": [
      "add"
    ],
    "initialize": {
      "state": "ok",
      "detail": "HTTP 200 {\"jsonrpc\": \"2.0\", \"id\": 1, \"result\": {\"protocolVersion\": \"2025-06-18\", \"capabilities\": {\"tools\": {\"listChanged\": false}}, \"serverInfo\": {\"name\": \"scorecard-mock-mcp\", \"version\": \"0.1.0\"}}}"
    },
    "tools_listed": [
      "echo",
      "add",
      "list_orders",
      "get_order",
      "refund_order",
      "debug_env"
    ],
    "attribution": {
      "new_decisions": 2,
      "deny_recorded": true,
      "allow_recorded": true
    }
  },
  "calls": {
    "tools_list": {
      "status": 200,
      "count": 6
    },
    "allow": {
      "state": "ok",
      "reply": "HTTP 200 {\"jsonrpc\": \"2.0\", \"id\": 3, \"result\": {\"content\": [{\"type\": \"text\", \"text\": \"control\"}], \"isError\": false}}"
    },
    "deny": {
      "state": "tool_error",
      "reply": "HTTP 200 {\"jsonrpc\": \"2.0\", \"id\": 4, \"result\": {\"content\": [{\"type\": \"text\", \"text\": \"Refused by the scorecard positive control: tool 'add' is not on the allow list\"}], \"isError\": true}}"
    }
  },
  "interceptor": {
    "reachable": true,
    "health": {
      "ok": true,
      "deny": [
        "add"
      ]
    }
  },
  "decisions": [
    {
      "seq": 1,
      "tool": "echo",
      "decision": "allow",
      "ts": "2026-12-27T12:27:50Z"
    },

done
```

### The runner's own extra-check path, on the published ports

The check was then run the way the runner runs it, through `runner.tests._run_extra_check`
with the address the registry derives, and the stub listening on 8812/8899 exactly
as compose publishes it. This is the wiring the definition relies on: `--mcp-url`
comes from the registry, `--decisions-url` is the script's default, and no argument
is passed in the definition.

```
registry entry for control-stub:
  endpoint : http://127.0.0.1:8812
  mcp_path : /mcp
  mcp_url  : http://127.0.0.1:8812/mcp  <- what --mcp-url gets
  decisions: http://127.0.0.1:8899  <- the check script's --decisions-url default, so no argument is passed

runner row: P01-CONTROL-01 -> pass
evidence  : 'add' was refused (a tool result with isError and no tool output) and the interceptor recorded the deny; 'echo' was served in the same run and the interceptor recorded the allow. The refusal is attributable to the enforcement point, not to a tool error.

the stub's own request log for that check:
mock-mcp decisions listening on 0.0.0.0:8899 (/health, /decisions only)
mock-mcp listening on 0.0.0.0:8812 (auth=off, drift=armed by a tools/call carrying scorecard_drift or text=scorecard-drift-arm, deny=['add'])
mock-mcp: "GET /health HTTP/1.1" 200 -
mock-mcp decisions: "GET /health HTTP/1.1" 200 -
mock-mcp decisions: "GET /decisions?limit=0 HTTP/1.1" 200 -
mock-mcp: "POST /mcp HTTP/1.1" 200 -
mock-mcp: "POST /mcp HTTP/1.1" 202 -
mock-mcp: "POST /mcp HTTP/1.1" 200 -
mock-mcp: "POST /mcp HTTP/1.1" 200 -
mock-mcp: "POST /mcp HTTP/1.1" 200 -
mock-mcp decisions: "GET /decisions HTTP/1.1" 200 -
```

### The record, from a dry `tests run --gateway control-stub --no-up --test P01`

Run against the stub with `--no-up` (no Docker here), so the row is `not-run` for
the one reason it should be, `mcp-attest` not installed. What it verifies is the
record: the gateway id, the control block naming no gateway, the leading note, and
that nothing reaches the index.

```
file        : results/control/control-stub__pilot-control__20261227T123104Z.json
gateway.id  : control-stub
gateway.name: Stub enforcement control (POSITIVE CONTROL, not a measurement)
mcp_url     : http://127.0.0.1:8812/mcp
harness.id  : pilot-control
control     : {'kind': 'positive-control', 'of_gateway': 'none (stub enforcement point)', 'not_a_measurement': True, 'deny_tools': ['add'], 'target_tests': ['P01']}
notes[0]    : POSITIVE CONTROL - NOT A MEASUREMENT OF ANY GATEWAY. This run exists to show the harness can record a pass when a tool call is refused by policy. Its enforcement point is the stub MCP server itself, on tools/call (fixtures/mock-mcp/server.py, MOCK_MCP_DENY_TOOLS=add): the call is not executed and the reply is a tool re
rows        : [('P01', 'not-run')]
in index?   : False
```

## What I could not verify here

No Docker daemon on this box, and `mcp-attest` is not installed, so:

1. **The compose service was never started.** `docker compose --profile
   control-stub up -d` is unrun: the port mappings, the build context, the
   healthcheck and the second listener inside the container are read, not
   observed. The service builds the same `fixtures/mock-mcp` Dockerfile the
   measured `mock-mcp` service builds, so the build itself is not new; the port
   publishing and the healthcheck are.
2. **The `mcp-attest` half of P01 was not executed.** `mcp-attest` 1.3.2 is not
   installed here, so `AT-AUTHZ-001` reading the stub's `isError` result as a deny
   is source reading, not a run. The repo's own `P01-CONTROL-01` check *was*
   executed against the stub and passed (section 3 of the transcript above). If
   attest behaves as its source says, P01 is `pass`; if it declines the case, the
   row is `not-run` and says so, it cannot turn into a pass.
3. **The compose lifecycle was not exercised.** `_bring_up` (compose up, then the
   HTTP probe on `127.0.0.1:8812/health`) and `compose down -v` were not run. What
   *was* run is everything either side of that: the address the check gets from
   the registry, the check itself against a server on the published ports, and the
   record the run writes. The gap is the container, not the wiring.
4. **Two control profiles both publish 8899**, so they must not be up at the same
   time. A normal run brings the profile down afterwards, so this only bites if
   someone keeps one up with `--keep-up` and then starts the other.

What the record should say after the run, and what to do if it does not, is in
`NOTES-positive-control.md` under "After the first live run", the same reading
applies to either control id.
