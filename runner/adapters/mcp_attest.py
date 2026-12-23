"""mcp-attest adapter.

mcp-attest is a Python authorization conformance harness:
https://github.com/Balanov/mcp-attest (PyPI: mcp-attest, 1.3.2 at the time of
writing). Standard library only, so it installs without a compiler.

WHAT IS DOCUMENTED (upstream README, read 2026-12-20)
    attest test --command "python my_server.py" --policy policy.json
    attest test --url https://mcp.example.com/mcp --policy policy.json \\
                --evidence bundle.json
    attest init | suite | verify | check | receipts | shadow | posture | rules
    --json prints machine-readable findings, --sarif writes SARIF 2.1.0
    exit codes: 0 clean, 1 blocking finding, 2 bad input
    policy schema: {version, default_decision, clients{identity{tools{allow,deny},
                    identity{headers|env}}}, cases[], probes{}, oauth{}}

WHAT THIS ADAPTER STILL NEEDS FROM A HUMAN
    A per-gateway policy file at harnesses/mcp-attest/policy.<gateway>.json.
    The policy is the thing under test - it encodes who may call what - so it
    cannot be generated from the outside without inventing the expectations.
    A template lives at harnesses/mcp-attest/policy.template.json.

TODO(invocation) - delete once each line is confirmed against an installed attest
    1. Confirm that `--json` emits a per-rule list including rules that passed.
       If it emits findings only, passes cannot be enumerated and the record
       stays "partial" with that stated, rather than counting silence as a pass.
    2. Confirm how skipped OAuth rules appear (upstream says rules that need a
       signing key are reported as skipped, never as passed - keep that).
    3. Confirm the identity header form each gateway expects; the template uses
       ${ALICE_TOKEN}-style environment expansion so no credential is committed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from runner.adapters.base import Adapter, AdapterResult, Context, row

_RESULT_KEYS = ("result", "status", "outcome")
_PASS = {"pass", "passed", "ok", "clean"}
_FAIL = {"fail", "failed", "finding", "violation"}
_ERROR = {"error", "errored"}
_SKIP = {"skip", "skipped"}


class McpAttestAdapter(Adapter):
    id = "mcp-attest"
    name = "mcp-attest"
    source = "https://github.com/Balanov/mcp-attest"
    invocation_status = "documented-unverified"

    def policy_path(self, ctx: Context) -> Path:
        return Path(__file__).resolve().parent.parent.parent / "harnesses" / "mcp-attest" / f"policy.{ctx.gateway_id}.json"

    def run(self, ctx: Context) -> AdapterResult:
        exe = self.binary("attest", "mcp-attest")
        if not exe:
            return self.blocked(
                ctx,
                "attest is not installed. Install it with `pip install mcp-attest` and re-run.",
                test_id="ATTEST-ENV-001",
            )
        policy = self.policy_path(ctx)
        if not policy.exists():
            return self.blocked(
                ctx,
                f"No policy for this gateway at {policy.relative_to(policy.parent.parent.parent)}. "
                "Copy harnesses/mcp-attest/policy.template.json and write the expectations for this "
                "gateway; the adapter will not invent an access-control policy.",
                test_id="ATTEST-POLICY-001",
            )
        version = self.version(exe)
        if not self.opt_in():
            return AdapterResult(
                rows=[row("ATTEST-UNVERIFIED-001", "not-run", name="Adapter invocation not confirmed",
                          detail=("The documented invocation is in place, but it has never been executed "
                                  "end to end here. Run with SCORECARD_ALLOW_UNVERIFIED_ADAPTERS=1 to try it."),
                          source=self.source)],
                run_status="not-run",
                blocked_reason="adapter invocation unverified; see runner/adapters/mcp_attest.py TODO",
                version=version,
            )

        out_file = ctx.raw_path("mcp-attest.json")
        evidence = ctx.raw_path("mcp-attest.evidence.json")
        cmd = [exe, "test", "--url", ctx.mcp_url, "--policy", str(policy),
               "--json", "--evidence", str(evidence)]
        if ctx.extra_args:
            cmd.extend(ctx.extra_args)
        log_file = ctx.raw_path("mcp-attest.stdout.log")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=ctx.timeout)
        except subprocess.TimeoutExpired:
            return AdapterResult(
                rows=[row("ATTEST-TIMEOUT-001", "error", name="Harness timed out",
                          detail=f"attest exceeded {ctx.timeout}s", raw_log_path=str(log_file),
                          source=self.source)],
                run_status="failed", command=" ".join(cmd), version=version,
            )
        out_file.write_text(proc.stdout or "", encoding="utf-8")
        log_file.write_text((proc.stdout or "") + "\n--- stderr ---\n" + (proc.stderr or "")
                            + f"\n--- exit code: {proc.returncode} ---", encoding="utf-8")
        rows, notes, status = self.parse(out_file, log_file, proc.returncode)
        return AdapterResult(rows=rows, run_status=status, notes=notes,
                             command=" ".join(cmd), version=version)

    @staticmethod
    def report_from(out_file: Path) -> dict | None:
        """The harness's JSON report, or None when stdout carried none.

        attest 1.3.2 prints the report to stdout and then a human line
        ("wrote 7 evidence record(s) to ..."), so the object has to be read with
        raw_decode from the first brace. json.loads fails on that trailing line,
        which is why the first run of this adapter reported "stdout is not JSON"
        for every test that actually ran.
        """
        if not out_file.exists():
            return None
        text = out_file.read_text(encoding="utf-8", errors="replace")
        start = text.find("{")
        if start < 0:
            return None
        try:
            data, _end = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def parse(self, out_file: Path, log_file: Path, exit_code: int) -> tuple[list[dict], list[str], str]:
        notes = [f"attest exit code {exit_code} (0 clean, 1 blocking finding, 2 bad input)"]
        text = out_file.read_text(encoding="utf-8").strip() if out_file.exists() else ""
        if not text:
            return ([row("ATTEST-OUTPUT-001", "error", name="No JSON output",
                         detail="attest produced no stdout; raw log kept",
                         raw_log_path=str(log_file), source=self.source)],
                    notes, "failed")
        data = self.report_from(out_file)
        if data is None:
            return ([row("ATTEST-OUTPUT-002", "error", name="Unreadable output",
                         detail="attest stdout carries no JSON report; raw log kept",
                         raw_log_path=str(log_file), source=self.source)],
                    notes, "failed")

        # 1.3.2 reports violations only: a rule that found nothing emits no row,
        # and a rule it could not run is named in "skipped". Both lists are read;
        # silence is not turned into a pass here.
        items = None
        for key in ("results", "rules", "findings", "checks"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if items is None:
            return ([row("ATTEST-OUTPUT-003", "error", name="Unrecognised output shape",
                         detail=("No findings list in attest output. Add the real field names to "
                                 "McpAttestAdapter.parse; raw output is kept."),
                         raw_log_path=str(log_file), source=self.source)],
                    notes, "failed")

        rows: list[dict] = []
        unmapped = 0
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                unmapped += 1
                continue
            rule_id = str(item.get("check") or item.get("id") or item.get("rule")
                          or item.get("rule_id") or f"item-{i}")
            raw_result = next((str(item[k]).lower() for k in _RESULT_KEYS if k in item), None)
            mapped = {"pass": "pass", "fail": "fail", "error": "error", "skip": "skip"}.get(
                "pass" if raw_result in _PASS else
                "fail" if raw_result in _FAIL else
                "error" if raw_result in _ERROR else
                "skip" if raw_result in _SKIP else ""
            )
            if mapped is None:
                unmapped += 1
                rows.append(row(rule_id, "error", name=item.get("title") or item.get("name"),
                                group=rule_id.split("-")[1] if "-" in rule_id else None,
                                detail=f"Unmapped result {raw_result!r}; keys: {sorted(item)[:10]}",
                                response=json.dumps(item)[:2000], raw_log_path=str(log_file),
                                severity=item.get("severity"), source=self.source))
                continue
            rows.append(row(rule_id, mapped,
                            name=item.get("title") or item.get("name"),
                            group=rule_id.split("-")[1] if "-" in rule_id else None,
                            detail=item.get("detail") or item.get("message") or item.get("fix"),
                            request=json.dumps(item.get("request"))[:2000] if item.get("request") else None,
                            response=json.dumps(item.get("response"))[:2000] if item.get("response") else None,
                            severity=item.get("severity"), raw_log_path=str(log_file),
                            source=self.source))

        skipped = [str(s) for s in data.get("skipped") or []]
        for i, entry in enumerate(skipped, start=1):
            rows.append(row(f"ATTEST-SKIPPED-{i:02d}", "skip", name="the harness skipped this",
                            detail=entry, raw_log_path=str(log_file), source=self.source))
        notes.append(f"{len(data.get('findings') or [])} finding(s), {len(skipped)} skipped, "
                     f"{data.get('calls')} call(s)")
        if unmapped:
            notes.append(f"{unmapped} row(s) could not be mapped; see the raw log")
        notes.append("attest reports violations only: a rule with no finding is not a row here")
        return rows, notes, ("partial" if unmapped else "completed")
