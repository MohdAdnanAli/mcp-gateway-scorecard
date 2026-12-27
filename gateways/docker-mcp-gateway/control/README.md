# The positive control's enforcement point

A Docker MCP Gateway **before-interceptor** that refuses one tool, `add`, and
allows everything else. It exists so the scorecard can show its harness records a
pass when something actually refuses a call; it is not a measurement of Docker MCP
Gateway and its records never reach the page.

- `interceptor.py` - the interceptor. `POST /before` decides; an empty `200` lets
  the call through, a JSON `200` replaces the tool's result. `GET /health` names
  the deny list in force; `GET /decisions` returns every decision, which is what
  makes a refusal attributable.
- `Dockerfile` - `python:3.12-slim` and that one file. Standard library only.

Wired up by `compose.yaml` (profile `docker-mcp-gateway-control`) and described in
`runner/gateways.py`; run with `./reproduce.sh --pilot docker-mcp-gateway-control`.
Check the parts that need no Docker with `python3 -m runner control --selftest`.

Read `NOTES-positive-control.md` at the repo root for what it proves, what it
cannot, and what is still unverified.
