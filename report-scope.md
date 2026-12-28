# What the 8-page sample assessment must change

The current draft was built on 25 December from the agentgateway record alone. Its finding list is F-01
(High, "policy deny did not stop calls", P01, P02, P03 and P07 rolled into one finding), F-02 (High,
"credential returned to client", P09), F-03 (Medium, "changed tool description served unannounced", P10),
U-01 and U-02 unrated, and P08 not applicable. Two of those three rated findings cannot go to a buyer as
written.

## F-01 has to go

Two reasons, both from the records.

1. The run the draft is built on had no authorization policy configured. The config capture taken in the
   next run (26 December record, `loaded_config.config_files[0]`) is 2,240 bytes and holds `jwtAuth`, `cors`
   and the backend target only, with no `mcpAuthorization` block. So the four authorization rows measured a
   gateway with nothing to enforce, not a gateway ignoring its policy. The draft already names this as one
   of two possible causes. It is now the established cause.
2. The 28 December run with `mcpAuthorization` configured shows the opposite shape. A denied tool is removed
   from `tools/list`, so P01's call never happens, and P03 passes: `refund_order` absent from the list and
   refused on call while `echo` is listed and served in the same run. On this gateway the deny holds.

So F-01 cannot be published as "policy deny did not stop calls". That sentence is now false for the
gateway it was written about.

## F-03 cannot lead

P10 has no claim behind it on any of the four gateways. AG-8, CF-8, DK-8 and MS-8 are all silent, and
Docker's register records description poisoning as explicitly out of scope. A finding whose claim column
is empty is measured behaviour, not a breach of a published promise. Keep the observation, drop the rating
and the lead position.

## F-02 survives, with a different owner and a caveat

The credential pass-through is real, and on the 28 December records it belongs to ContextForge: `debug_env`
returned a value shaped like an AWS access key and nothing blocked it. Two caveats must travel with it. The
value is a planted fake from the mock server, and ContextForge's `secrets_detection` plugin ships off by
default (`PLUGINS_ENABLED=false`, CF-7), so the finding is about a default rather than a broken filter.

## What should replace them, in order

1. **agentgateway enforces default-deny at the list layer, and the call-path test cannot see it.** This is
   the corrected F-01 and it is a capability finding, not a vulnerability. It confirms AG-3 and it carries
   its own limit from AG-2: this layer cannot read tool arguments, which is why P02 fails.
2. **ContextForge let a credential-shaped value through to the client** (the corrected F-02, with the
   plugin-off caveat above).
3. **ContextForge's four authorization failures** (P01, P02, P03, P07) stated as expectations it does not
   meet. Its docs are silent on default-deny, argument-level authorization and per-tool scope, and its
   parity claim is about visibility of tool records. Presenting these as broken claims would be the same
   error as F-01 in the other direction.
4. **Docker's structural ceiling.** One shared bearer token, no per-caller identity, so the whole
   authorization group has no component to test. Cite DK-4 and DK-1.

Then a short measured-behaviour section holding the P10 drift result on agentgateway, unrated.

## Mechanical changes

- Rebuild from the 28 December records, not the 25 December ones, and name the record id under each table.
- Use the ten-row table from `results-table.md`. Do not print a score.
- Keep the "what was not tested" section and strengthen it: Microsoft unmeasured, P11 and P12 dropped,
  agentgateway's list-layer enforcement not call-testable, P10 unclaimed on all four.
- Keep the severity rubric, since the record's own severity field is null on every row.
