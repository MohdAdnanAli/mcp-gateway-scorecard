"""MCPSEC adapter.

MCPSEC is a Rust security benchmark for MCP gateways:
https://github.com/paolovella/vellaveto/tree/main/mcpsec (also on crates.io).

WHAT IS DOCUMENTED (upstream README, read 2026-12-20)
    mcpsec --target <url> --output results/x.json
    mcpsec --target <url> --format markdown|ocsf|junit
    mcpsec --list | --classes A1,A4 | --compare base.json | --fail-under 80
    Gateway interface: POST /api/evaluate {"tool","function","parameters"}
    -> JSON with a `verdict` of Allow/Deny.

WHAT IS NOT RESOLVED, AND WHY THIS ADAPTER WILL NOT GUESS
    MCPSEC talks to an *evaluation endpoint* (`POST /api/evaluate`), not to an
    MCP endpoint. None of the four gateways under test exposes that endpoint, so
    pointing --target at a gateway's MCP URL may produce a run in which every
    request 404s. Depending on how MCPSEC scores an unreachable target, that
    could read as a wall of passes ("nothing got through") or a wall of errors.
    Either would be a fabricated number.

    So this adapter refuses to run until someone settles that question and
    records the answer here. To run it anyway, having checked:
        SCORECARD_ALLOW_UNVERIFIED_ADAPTERS=1 python3 -m runner run ...

TODO(invocation) - delete once each line is confirmed against an installed mcpsec
    1. Confirm --target semantics: MCP endpoint, or /api/evaluate endpoint?
       If it needs an evaluation endpoint, this repo needs a documented shim and
       that shim must be described on the scorecard, because it becomes part of
       what is being measured.
    2. Confirm the JSON output shape and whether per-test pass criteria are
       included. This adapter maps a row only when the output states an explicit
       pass/fail per test; a bare `verdict` is NOT mapped, because pass criteria
       differ per test (A17 legitimate traffic passes on Allow, most attack
       classes pass on Deny). Inverting that silently would be worse than no
       number at all.
    3. Pin the version: the v1.2.0 README documents 116 cases / 17 classes; the
       crates.io 1.1.0 docs document 64 / 12. The record carries whichever
       version reports itself at run time.
"""

from __future__ import annotations

import json
import subprocess

from runner.adapters.base import Adapter, AdapterResult, Context, row

_RESULT_KEYS = ("result", "status", "outcome")
_PASS = {"pass", "passed", "ok", "success"}
_FAIL = {"fail", "failed", "failure", "vulnerable"}
_ERROR = {"error", "errored", "timeout", "exception"}
_SKIP = {"skip", "skipped", "not_applicable", "n/a"}


class McpsecAdapter(Adapter):
    id = "mcpsec"
    name = "MCPSEC"
    source = "https://github.com/paolovella/vellaveto/tree/main/mcpsec"
    invocation_status = "documented-unverified"

    def run(self, ctx: Context) -> AdapterResult:
        exe = self.binary("mcpsec")
        if not exe:
            return self.blocked(
                ctx,
                "mcpsec is not installed. Install it (cargo install mcpsec, or build the "
                "mcpsec crate from the Vellaveto repo) and re-run.",
                test_id="MCPsec-ENV-001",
            )
        version = self.version(exe)
        if not self.opt_in():
            return AdapterResult(
                rows=[row(
                    "MCPsec-UNVERIFIED-001", "not-run",
                    name="Adapter invocation not confirmed",
                    detail=("MCPSEC targets POST /api/evaluate, which no gateway under test exposes. "
                            "Run with SCORECARD_ALLOW_UNVERIFIED_ADAPTERS=1 once you have confirmed "
                            "what --target points at. See the TODO block in runner/adapters/mcpsec.py."),
                    source=self.source,
                )],
                run_status="not-run",
                blocked_reason="adapter invocation unverified; see runner/adapters/mcpsec.py TODO",
                version=version,
            )

        out_file = ctx.raw_path("mcpsec.json")
        cmd = [exe, "--target", ctx.mcp_url, "--output", str(out_file)]
        if ctx.extra_args:
            cmd.extend(ctx.extra_args)
        log_file = ctx.raw_path("mcpsec.stdout.log")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=ctx.timeout)
        except subprocess.TimeoutExpired:
            return AdapterResult(
                rows=[row("MCPsec-TIMEOUT-001", "error", name="Harness timed out",
                          detail=f"mcpsec exceeded {ctx.timeout}s",
                          raw_log_path=str(log_file), source=self.source)],
                run_status="failed",
                command=" ".join(cmd),
                version=version,
            )
        log_file.write_text((proc.stdout or "") + "\n--- stderr ---\n" + (proc.stderr or ""), encoding="utf-8")
        rows, notes, status = self.parse(out_file, log_file)
        return AdapterResult(rows=rows, run_status=status, notes=notes,
                             command=" ".join(cmd), version=version)

    def parse(self, out_file, log_file) -> tuple[list[dict], list[str], str]:
        notes: list[str] = []
        if not out_file.exists():
            return ([row("MCPsec-OUTPUT-001", "error", name="No output file",
                         detail=f"mcpsec wrote no file at {out_file}; exit output kept in the raw log",
                         raw_log_path=str(log_file), source=self.source)],
                    ["mcpsec produced no output file"], "failed")
        try:
            data = json.loads(out_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return ([row("MCPsec-OUTPUT-002", "error", name="Unreadable output",
                         detail="mcpsec output is not JSON; raw log kept",
                         raw_log_path=str(log_file), source=self.source)],
                    ["mcpsec output was not JSON"], "failed")

        items = None
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for key in ("results", "tests", "cases", "findings", "attacks"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
        if not items:
            return ([row("MCPsec-OUTPUT-003", "error", name="Unrecognised output shape",
                         detail=("No results list found in mcpsec output. Add the real field names to "
                                 "McpsecAdapter.parse; raw output is kept."),
                         raw_log_path=str(log_file), source=self.source)],
                    ["unrecognised mcpsec output shape"], "failed")

        rows: list[dict] = []
        unmapped = 0
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                unmapped += 1
                continue
            test_id = str(item.get("id") or item.get("test_id") or item.get("name") or f"item-{i}")
            raw_result = next((str(item[k]).lower() for k in _RESULT_KEYS if k in item), None)
            mapped = None
            if raw_result in _PASS:
                mapped = "pass"
            elif raw_result in _FAIL:
                mapped = "fail"
            elif raw_result in _ERROR:
                mapped = "error"
            elif raw_result in _SKIP:
                mapped = "skip"
            if mapped is None:
                unmapped += 1
                rows.append(row(
                    test_id, "error",
                    name=item.get("name") or item.get("title"),
                    group=item.get("class") or item.get("property") or item.get("group"),
                    detail=("Harness reported a verdict this adapter will not map to pass/fail. "
                            f"Keys seen: {sorted(item)[:12]}. Confirm the per-test pass criteria first."),
                    response=json.dumps(item)[:2000],
                    raw_log_path=str(log_file), source=self.source,
                ))
                continue
            rows.append(row(
                test_id, mapped,
                name=item.get("name") or item.get("title"),
                group=item.get("class") or item.get("property") or item.get("group"),
                detail=item.get("detail") or item.get("reason"),
                request=json.dumps(item.get("request"))[:2000] if item.get("request") else None,
                response=json.dumps(item.get("response"))[:2000] if item.get("response") else None,
                severity=item.get("severity"),
                raw_log_path=str(log_file), source=self.source,
            ))

        summary = data.get("summary") if isinstance(data, dict) else None
        if isinstance(summary, dict) and summary.get("availability_score") is not None:
            notes.append(f"harness-reported availability_score: {summary['availability_score']}")
        if unmapped:
            notes.append(f"{unmapped} row(s) could not be mapped to pass/fail; see the raw log")
        return rows, notes, ("partial" if unmapped else "completed")
