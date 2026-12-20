"""Shared adapter contract.

An adapter owns exactly one question: how do you invoke this harness against a
gateway, and how do you read its output back as rows. Everything about scoring,
records and the page lives outside it.

The rule every adapter follows: if the harness did not produce a result you can
read, write a not-run or error row with the evidence and the reason. Never
invent a pass, and never infer a verdict the harness did not state.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Context:
    gateway_id: str
    endpoint: str
    mcp_url: str
    workdir: Path
    raw_dir: Path
    timeout: int = 900
    extra_args: list[str] = field(default_factory=list)

    def raw_path(self, name: str) -> Path:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        return self.raw_dir / name


@dataclass
class AdapterResult:
    rows: list[dict]
    run_status: str
    blocked_reason: str | None = None
    notes: list[str] = field(default_factory=list)
    command: str | None = None
    version: str | None = None


def row(test_id: str, result: str, *, name: str | None = None, group: str | None = None,
        detail: str | None = None, request: str | None = None, response: str | None = None,
        raw_log_path: str | None = None, severity: str | None = None,
        duration_ms: int | None = None, source: str | None = None) -> dict:
    return {
        "test_id": test_id,
        "test_name": name,
        "group": group,
        "result": result,
        "severity": severity,
        "duration_ms": duration_ms,
        "evidence": {
            "detail": detail,
            "request": request,
            "response": response,
            "raw_log_path": raw_log_path,
            "source": source,
        },
    }


class Adapter:
    id: str = ""
    name: str = ""
    source: str = ""
    # "confirmed" once this invocation has actually been executed end to end.
    invocation_status: str = "stub"
    # Adapters whose invocation has not been executed end to end stay off unless
    # the operator opts in, so a scorecard cannot publish an unverified run.
    requires_opt_in: bool = True

    def opt_in(self) -> bool:
        return os.environ.get("SCORECARD_ALLOW_UNVERIFIED_ADAPTERS") == "1"

    def binary(self, *names: str) -> str | None:
        for name in names:
            found = shutil.which(name)
            if found:
                return found
        return None

    def version(self, exe: str) -> str | None:
        for flag in ("--version", "version"):
            try:
                proc = subprocess.run([exe, flag], capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                return None
            text = (proc.stdout or proc.stderr).strip().splitlines()
            if proc.returncode == 0 and text:
                return text[0][:120]
        return None

    def blocked(self, ctx: Context, reason: str, *, test_id: str, notes: list[str] | None = None) -> AdapterResult:
        return AdapterResult(
            rows=[row(test_id, "not-run", name="Harness not executed", detail=reason,
                     source=self.source)],
            run_status="not-run",
            blocked_reason=reason,
            notes=notes or [],
        )

    def run(self, ctx: Context) -> AdapterResult:  # pragma: no cover - overridden
        raise NotImplementedError
