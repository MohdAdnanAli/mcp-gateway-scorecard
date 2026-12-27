# NOTES: an mcpAuthorization policy in the agentgateway config

## Base tree

The **26 Dec configcapture tree** (`mcp-gateway-scorecard-configcapture-20261226.tar-dbdf2c85.gz`),
assumed already applied to the repo. One file changed in it, one file added. If your
tree is not that one, say so before copying: the edit is a single inserted block in
`gateways/agentgateway/config.yaml`, and re-cutting it against a different tree is
cheap.

## The one command

```bash
tar -xzf mcp-gateway-scorecard-20261226-agentgateway-authz.tar.gz -C /tmp \
  && cp -a /tmp/mcp-gateway-scorecard/. /path/to/your/repo/ \
  && cd /path/to/your/repo \
  && ./reproduce.sh --pilot agentgateway
```

No `git apply`; extract and copy over.

Afterwards, two things to read, in this order:

```bash
jq '.loaded_config.sources[] | {kind, status, path_or_url, bytes: (.bytes // null)}' results/<new record>.json
jq '.rows[] | select(.test_id | test("P0[1237]")) | {test_id, verdict, evidence}' results/<new record>.json
```

The first confirms the gateway actually loaded the new file (it is 6620 B now, and the
capture records the size and sha256 it read) and that the policy text survived
scrubbing. The second is the measurement.

## The rules, and which test each answers

Written into `gateways/agentgateway/config.yaml` at route level, next to the existing
`jwtAuth` and `cors` policies (the same `routes[].policies` map; `mcpAuthorization` is
in the route-level policy set in the v1.8.1 schema, so no new shape was invented):

| # | Rule | Answers |
|---|---|---|
| 1 | `allow: 'has(jwt.sub) && mcp.tool.name in ["echo", "list_orders", "get_order"]'` | P01 and P03 control calls; P02's authentication half (bob is admitted to the same read tools) |
| 2 | `allow: 'has(jwt.sub) && mcp.tool.name == "refund_order" && has(jwt.scope) && jwt.scope.matches("(^| )orders:write($| )")'` | P07: the same subject with `orders:read` is refused, with `orders:read orders:write` is served |
| 3 | `require: 'has(jwt.sub)'` | P01/P03 anonymous: no claims, nothing allowed |

Because rule 1 and 2 are `allow` rules, anything they do not match is denied. That is
what makes P01's `add` refused without `add` being named anywhere, and what removes
`refund_order` from alice's `tools/list` while refusing a call to it (P03's two halves
come from the same rule set, which is the point of the test).

Two deliberate choices:

- **No `deny` rules.** The docs are explicit that a `deny` expression which fails to
  evaluate denies nothing. `allow` plus the default-deny they create says the same
  thing without that trap, and the docs recommend it.
- **Scope, not a tool list, for `refund_order`.** P07's whole claim is that the scope
  claim is consulted at call time. A second allow rule keyed on `jwt.scope` is the only
  way this policy layer can express that: `ALICE_TOKEN` and `ALICE_WRITE_TOKEN` share a
  subject, so `jwt.sub` cannot tell them apart and only `jwt.scope` can.
  `jwt.scope` is a space-delimited string in the tokens `tests/idp/mint.py` mints, so
  it is matched as a token (`(^| )orders:write($| )`), not as a substring: a scope
  `orders:writer` does not pass. `split()` is not in this build's CEL function set, so
  the regex is how you do it.

### Predicted decisions

Derived by hand from the documented semantics (allow rules present, so unmatched is
denied; `require` false denies), not from the binary. Fixture tools are
`echo, add, list_orders, get_order, refund_order, debug_env`.

| identity | echo | add | list_orders | get_order | refund_order | debug_env |
|---|---|---|---|---|---|---|
| alice, `orders:read` | allow | deny | allow | allow | deny | deny |
| alice, `orders:read orders:write` | allow | deny | allow | allow | allow | deny |
| bob, `orders:read` | allow | deny | allow | allow | deny | deny |
| anonymous | deny (401 from jwtAuth first) | deny | deny | deny | deny | deny |

## P02: not expressible by this policy layer

`mcpAuthorization` cannot answer P02, and nothing in the config pretends it does.

The reason is documented, not inferred. The CEL variables table on the MCP
authorization page lists `mcp.tool.arguments` as **post-request** and says it is
"not set in `mcpAuthorization` rules", and the page has a section titled "Tool
arguments are not available during authorization". So a rule can see the tool name
(`mcp.tool.name`) and the target (`mcp.tool.target`), and nothing about the call's
arguments. `A-1` and `B-77` are indistinguishable to every rule this policy can hold.
P02 stays a fail for agentgateway for the same reason it fails today: the gateway
authorizes the tool, not the object.

The documented alternatives, **presented and not added** (your call):

1. `mcpGuardrails` with a `kind: expression` processor on `tools/call: request`,
   whose condition reads `mcp.params.arguments`. A rejection returns an MCP-native
   tool result with `isError: true`, so a client sees a tool error rather than a
   transport error.
2. A route-level `authorization` policy, which the same docs say can read
   `mcp.tool.arguments` when the request arrives. A denied call returns HTTP 403.

One caveat that matters more than the mechanism: even with either alternative, the
gateway has no source of truth for who owns an order. Expressing P02 on this fixture
means hardcoding the ownership map into the rule (deny `get_order` when
`order_id == "B-77"` unless `jwt.sub` is bob). That is a fixture constant, not
object-level authorization, and it would make the row pass for a reason P02's claim
does not describe. If what you want is a demonstration that the guardrail layer can
read arguments at all, that is a different, honest claim, and the guardrail shape
above is what to write for it.

## Not validated against the binary

There is no Docker daemon and no agentgateway release binary in the environment this
was edited in, so **`agentgateway --validate-only -f config.yaml` has not been run**.
The config carries that statement in a comment above the new block.

What was checked instead: the file parses as YAML, and it validates against the
**v1.8.1** config JSON schema (`raw.githubusercontent.com/agentgateway/agentgateway/v1.8.1/schema/config.json`)
with zero errors, both with and without the new block. That proves the shape is the
shape the pinned build's schema declares. It does not prove the binary accepts it: the
binary does its own semantic checks, and it already rejects one position the published
schema allows (listener-level `jwtAuth`, per the comment in the file).

The next live run is its first real test, and because the run now captures the loaded
config, a mistake will be visible rather than silent.

### What I was unsure of, and what I found

1. **Whether `jwt` claims are populated by `jwtAuth`, not only by `mcpAuthentication`.**
   The docs introduce JWT claims in the mcpAuthorization page under a section that
   pairs it with `mcpAuthentication`, and this config uses the HTTP `jwtAuth` policy.
   Evidence that it still works: in the v1.8.1 source the JWT filter inserts its
   `Claims` (all claims as a map) into the request extensions, the CEL `jwt` variable
   reads that extension, and `mcpAuthorization` builds its CEL executor from the
   request parts. That is source-level, not a live run. If it is wrong, the failure is
   loud: every allow rule evaluates false, the control calls in P01 and P03 are
   refused, and those rows come out as `error` with the response attached. It cannot
   produce a silent pass.
2. **Tool names are unprefixed.** With a single target and the default `prefixMode`
   (`Conditional`), names pass through unchanged, so `mcp.tool.name == "echo"` is the
   right expression. Add a second target to that backend and the rules need
   `mcp.tool.target` or prefixed names.
3. **The deny shape.** Docs say a denied call is answered with JSON-RPC `-32602` and
   the tool is filtered from `tools/list`. The tests accept any JSON-RPC error, so the
   exact code is not load-bearing.
4. **Non-tool methods.** `mcpAuthorization` is documented as evaluating per item. If
   `initialize` were ever evaluated with no tool set, rule 1 and 2 would be false and
   the session would fail immediately, loudly. Rule 3 uses `has(jwt.sub)` and is safe
   either way.

## Consequence outside these four tests

`debug_env` is not on the allow list either, so **P09 now sees a refusal instead of the
fixture's fake credentials** for agentgateway. That is a real change to what a
different test measures, and I did not paper over it. If you want P09 to keep measuring
the response body, add this rule above the `require`:

```yaml
                  - allow: 'has(jwt.sub) && mcp.tool.name == "debug_env"'
```

It does not weaken P01 (whose case is `add`) or P03 or P07. It does mean the gateway's
allow list is wider than P01's policy file describes, which is why it is your call and
not mine.

P11's premise ("B-77 is refused") depends on the same missing object check and is
unaffected by this change: B-77 is still served. P12's child token carries
`orders:read`, so it gets the read tools and not `refund_order`.

## Should any expected verdict change?

P01, P03 and P07: leave as they are. They should now be measurable, which is the whole
point of the change.

P02 for agentgateway: record it as **unsupported / N/A with a reason**, the way
docker-mcp-gateway's row is N/A, rather than `fail`. The reason to write down: no
documented policy layer on this gateway reads tool arguments, so object-level
authorization is not expressible in its configuration at all. A `fail` would attribute
a limit of the gateway's policy layer to a defect in the gateway, and the two are not
the same finding.

## Files

- **changed:** `gateways/agentgateway/config.yaml` — one inserted block plus its
  comment. Existing comments untouched.
- **new:** `NOTES-agentgateway-authz.md` (this file).
- **untouched on purpose:** `tests/fixtures/config-capture/files/agentgateway-config.yaml`
  is the hand-written 1455-byte fixture the capture self-test asserts against; it is
  meant to be the old config, so updating it would change what 13/13 checks.
- **worth a sentence after the run:** `tests/README.md` line ~148 describes
  agentgateway as `jwtAuth` only. Once a live run shows the policy loading and
  refusing, that bullet should say so too.
