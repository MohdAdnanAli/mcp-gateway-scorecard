"""Harness adapters. One per harness, no harness logic anywhere else."""

from runner.adapters import mcp_attest, mcpsec

ADAPTERS = {mcpsec.McpsecAdapter.id: mcpsec.McpsecAdapter, mcp_attest.McpAttestAdapter.id: mcp_attest.McpAttestAdapter}


def get(harness_id: str):
    try:
        return ADAPTERS[harness_id]()
    except KeyError:
        raise SystemExit(
            f"unknown harness {harness_id!r}. Known: {', '.join(ADAPTERS)}"
        ) from None
