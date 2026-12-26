# tests/fixtures/config-capture/

Fixtures for the loaded-configuration capture (`runner/configcapture.py`). They are
**hand-written**, not captured from a real run: this repository is developed on a
machine with no Docker daemon and no route to a gateway. They exist so the capture
code - the inspect parsing, the scrubbing, the endpoint probing chain, the failure
paths - can be executed and checked by something other than hope.

```bash
python3 -m runner config --selftest
```

| File | What it is |
|---|---|
| `manifest.json` | How the fixture answers a Docker or HTTP call: which container id belongs to a service, which inspect file to return, which host path maps to which file, which URL answers what. |
| `inspect-*.json` | `docker inspect` output, shaped like the real thing and modelled on the three profiles in `compose.yaml`: agentgateway, contextforge, docker-mcp-gateway. |
| `files/` | The mounted config files those containers would have read. |
| `endpoints/` | The responses the introspection endpoints would return. |

## The secrets in here are fabricated

`fixture-jwt-secret-...`, `fixture-admin-pw-...` and the rest are invented strings,
chosen to look like the values `reproduce.sh` generates so the scrubbing paths run
on something realistic. They are not, and never were, credentials for anything. The
self-test fails if any of them appears in a captured block.

## What a fixture proves, and what it does not

It proves the code path runs, the scrubbing removes what it says it removes, the
schema accepts what the capture writes, and a failure is recorded rather than
raised. It proves nothing about any gateway. Only a live run does that.
