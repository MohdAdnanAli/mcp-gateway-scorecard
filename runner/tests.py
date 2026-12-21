"""The pilot test suite: twelve tests, one definition file each.

A definition is data, not code. It names the claim under test, the identities and
the policy, the action, and the pass and fail criteria. This module executes
definitions; it holds no test knowledge of its own.

Execution paths
    mcp-attest  the definition's policy is written out and handed to `attest test`;
                the verdict is read back from the harness's own per-rule or
                per-case rows. No matching row, no verdict.
    script      a standalone script in tests/scripts/ that prints a JSON verdict.
    none        the definition has no executor yet; the row is not-run with the
                reason and what it would need.

Result vocabulary (unchanged from schema/results.schema.json)
    pass / fail   observed by an executor
    skip          N/A: the gateway has no such mechanism, or the harness skipped a
                  check it could not perform. A skip is never a pass.
    error         the executor ran but the observation is unusable
    not-run       the test did not execute; the detail says what is missing

The one rule that matters here: a test that did not run is not a test that passed,
and no code path in this module turns an absent row into a pass.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from runner import dockerinfo, gateways, record
from runner.adapters.base import row
from runner.adapters.mcp_attest import McpAttestAdapter
from runner.schema import validate_with

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / "tests"
DEFINITIONS_DIR = TESTS_DIR / "definitions"
DEFINITION_SCHEMA = TESTS_DIR / "schema" / "test-definition.schema.json"

PILOT_HARNESS_ID = "pilot"
PILOT_HARNESS_NAME = "Pilot test suite (12 tests)"
PILOT_SOURCE = "https://github.com/MohdAdnanAli/mcp-gateway-scorecard/tree/main/tests"
# Flips to "confirmed" the first time the suite is executed end to end against a
# real gateway. Until then every record says so.
PILOT_INVOCATION_STATUS = "documented-unverified"

EXPECTED_COUNT = 12
EXECUTORS = ("mcp-attest", "script", "none")
_RESULTS = ("pass", "fail", "error", "skip", "not-run")


# --------------------------------------------------------------- definitions --

def definition_paths() -> list[Path]:
    return sorted(DEFINITIONS_DIR.glob("*.json"))


def load_definitions() -> list[dict]:
    """Every definition, validated. A malformed definition stops the run."""
    defs: list[dict] = []
    seen: dict[str, Path] = {}
    for path in definition_paths():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path.name}: not valid JSON: {exc}") from None
        errors = validate_with(data, DEFINITION_SCHEMA)
        if errors:
            raise SystemExit(
                f"{path.name}: " + "; ".join(errors) + "\n"
                "Fix the definition; the runner will not execute a test it cannot read."
            )
        if data["id"] in seen:
            raise SystemExit(f"{path.name}: duplicate test id {data['id']} (also in {seen[data['id']].name})")
        seen[data["id"]] = path
        data["_path"] = str(path.relative_to(ROOT))
        defs.append(data)
    defs.sort(key=lambda d: d["id"])
    return defs


def validate_definitions() -> tuple[list[dict], list[str]]:
    """Definition errors as a list, for `tests validate`."""
    problems: list[str] = []
    defs: list[dict] = []
    for path in definition_paths():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            problems.append(f"{path.name}: not valid JSON: {exc}")
            continue
        problems.extend(f"{path.name}: {e}" for e in validate_with(data, DEFINITION_SCHEMA))
        defs.append(data)
    if len(defs) != EXPECTED_COUNT:
        problems.append(f"expected {EXPECTED_COUNT} definitions, found {len(defs)}")
    refs = sorted(d.get("shortlist_ref") for d in defs if isinstance(d.get("shortlist_ref"), int))
    if refs and refs != list(range(1, len(refs) + 1)):
        problems.append(f"shortlist_ref values are not 1..{len(refs)}: {refs}")
    ids = [d.get("id") for d in defs]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        problems.append(f"duplicate test ids: {sorted(dupes)}")
    return sorted(defs, key=lambda d: d.get("id", "")), problems


def gateway_spec(defn: dict, gateway_id: str) -> dict:
    return (defn.get("per_gateway") or {}).get(gateway_id) or {}


def requirements(defn: dict, gateway_id: str) -> list[str]:
    spec = gateway_spec(defn, gateway_id)
    return list(defn.get("requires") or []) + list(spec.get("requires") or [])


# ------------------------------------------------------------- capabilities --

def _attest_binary() -> str | None:
    for name in ("attest", "mcp-attest"):
        found = shutil.which(name)
        if found:
            return found
    return None


def capability_problem(token: str) -> str | None:
    """None when the capability is present, else a short reason it is not."""
    kind, _, name = token.partition(":")
    if kind == "harness" and name == "mcp-attest":
        return None if _attest_binary() else "mcp-attest is not installed (pip install mcp-attest)"
    if kind == "harness" and name == "mcpsec":
        return "MCPSEC is not installed, and it cannot drive these gateways as shipped (see runner/adapters/mcpsec.py)"
    if kind == "env":
        return None if (os.environ.get(name) or "").strip() else f"{name} is not set"
    if kind == "script":
        script = TESTS_DIR / "scripts" / f"{name}.py"
        return None if script.exists() else f"{script.relative_to(ROOT)} is missing"
    if kind == "docker":
        return None if dockerinfo.docker_available() else "no docker binary on PATH"
    return f"unknown capability requirement {token!r}"


def missing_capabilities(defn: dict, gateway_id: str) -> list[str]:
    out = []
    for token in requirements(defn, gateway_id):
        problem = capability_problem(token)
        if problem:
            out.append(f"{token}: {problem}")
    return out


def executability(defn: dict, gateway_id: str) -> tuple[str, str]:
    """(state, reason) for one test against one gateway, without running it.

    state is one of: na, blocked, ready. 'na' means the gateway has no such
    mechanism; 'blocked' means the test applies but something is missing here.
    """
    spec = gateway_spec(defn, gateway_id)
    if spec.get("na") is True:
        return "na", spec.get("reason") or "N/A on this gateway"
    chain = spec.get("token_chain") or {}
    if chain.get("support") == "none":
        return "na", chain.get("reason") or "N/A on this gateway"
    if spec.get("execution") == "unsupported":
        return "blocked", spec.get("reason") or "no executor for this gateway"
    if defn.get("executor") == "none":
        spec_ = defn.get("executor_spec") or {}
        return "blocked", spec_.get("note") or "no executor for this test"
    missing = missing_capabilities(defn, gateway_id)
    if missing:
        return "blocked", "; ".join(missing)
    return "ready", ""


# ------------------------------------------------------------------- policy --

def build_policy(defn: dict, gateway_id: str) -> dict:
    policy = json.loads(json.dumps((defn.get("policy_setup") or {}).get("policy") or {}))
    spec = gateway_spec(defn, gateway_id)
    for key, value in (spec.get("policy_overrides") or {}).items():
        policy[key] = value
    policy.setdefault("_test", {"id": defn["id"], "shortlist_ref": defn.get("shortlist_ref")})
    return policy


def _expand(value, env: dict[str, str], missing: set[str]):
    if isinstance(value, str):
        out = value
        start = 0
        while True:
            i = out.find("${", start)
            if i < 0:
                break
            j = out.find("}", i)
            if j < 0:
                break
            name = out[i + 2:j]
            if not env.get(name):
                missing.add(name)
                start = j + 1
                continue
            out = out[:i] + env[name] + out[j + 1:]
            start = i + len(env[name])
        return out
    if isinstance(value, dict):
        return {k: _expand(v, env, missing) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, env, missing) for v in value]
    return value


# --------------------------------------------------------------------- rows --

def _pilot_row(defn: dict, result: str, detail: str, **evidence) -> dict:
    if result not in _RESULTS:
        raise ValueError(f"{defn['id']}: {result!r} is not a result value")
    out = row(defn["id"], result, name=defn["name"], group=defn.get("group"),
              detail=detail, source=PILOT_SOURCE)
    out["evidence"].update(evidence)
    out["evidence"]["claims"] = ", ".join(c["id"] for c in defn.get("claims") or [])
    out["evidence"]["pass_criterion"] = defn.get("pass_criterion")
    out["evidence"]["fail_criterion"] = defn.get("fail_criterion")
    out["evidence"]["shortlist_ref"] = str(defn.get("shortlist_ref"))
    out["evidence"]["executor"] = defn.get("executor")
    return out


def _na_row(defn: dict, reason: str, **evidence) -> dict:
    return _pilot_row(defn, "skip", f"N/A: {reason}", na=True, **evidence)


def _not_run_row(defn: dict, reason: str, **evidence) -> dict:
    return _pilot_row(defn, "not-run", reason, **evidence)


# ------------------------------------------------------------ attest path --

def _verdict_from(rows: list[dict]) -> tuple[str, str]:
    """Map the harness's own rows for this test to one verdict.

    Strict on purpose: a pass needs every matched row to pass. One failure is a
    failure. A mix of pass and skip is a skip, because the half that was skipped
    was not observed.
    """
    results = [r["result"] for r in rows]
    if "fail" in results:
        return "fail", "at least one harness row failed"
    if "error" in results:
        return "error", "a harness row could not be read"
    if all(r == "pass" for r in results):
        return "pass", "every matched harness row passed"
    if all(r == "skip" for r in results):
        return "skip", "the harness skipped every check this test depends on"
    return "skip", "some checks passed and some were skipped, so the test was not fully observed"


def _run_attest(defn: dict, gateway_id: str, mcp_url: str, raw_dir: Path, timeout: float,
                exe: str) -> dict:
    spec = defn.get("executor_spec") or {}
    rule_ids = [r["id"] for r in spec.get("rules") or []]
    case_ids = list(spec.get("case_ids") or [])
    policy = build_policy(defn, gateway_id)

    raw_dir.mkdir(parents=True, exist_ok=True)
    # Provenance copy with the ${VAR} placeholders intact: no credential is ever
    # written under results/, because that tree is published as a CI artifact.
    template_path = raw_dir / f"policy.{defn['id']}.json"
    template_path.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")

    missing: set[str] = set()
    expanded = _expand(policy, dict(os.environ), missing)
    if missing:
        return _not_run_row(
            defn,
            "credentials referenced by the policy are not set: " + ", ".join(sorted(missing)),
            policy_template=str(template_path.relative_to(ROOT)),
            needs=", ".join(sorted(missing)),
        )

    out_file = raw_dir / f"attest.{defn['id']}.json"
    log_file = raw_dir / f"attest.{defn['id']}.log"
    evidence_file = raw_dir / f"attest.{defn['id']}.evidence.json"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="scorecard-policy-") as tmp:
        policy_path = Path(tmp) / "policy.json"
        policy_path.write_text(json.dumps(expanded), encoding="utf-8")
        os.chmod(policy_path, 0o600)
        cmd = [exe, "test", "--url", mcp_url, "--policy", str(policy_path),
               "--json", "--evidence", str(evidence_file)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return _pilot_row(
                defn, "error",
                f"attest exceeded {timeout}s and was killed; no verdict",
                raw_log_path=str(log_file), policy_template=str(template_path.relative_to(ROOT)),
            )
        except OSError as exc:
            return _not_run_row(defn, f"could not execute attest: {exc}")
        out_file.write_text(proc.stdout or "", encoding="utf-8")
        log_file.write_text(
            " ".join(cmd) + "\n\n--- stdout ---\n" + (proc.stdout or "")
            + "\n--- stderr ---\n" + (proc.stderr or "")
            + f"\n--- exit code: {proc.returncode} ---\n", encoding="utf-8")
    duration_ms = int((time.monotonic() - started) * 1000)

    harness_rows, notes, _status = McpAttestAdapter().parse(out_file, log_file, proc.returncode)
    wanted = case_ids + rule_ids  # case ids first: they are ours, so unambiguous
    by_id = {r["test_id"]: r for r in harness_rows}
    matched = [by_id[i] for i in wanted if i in by_id]

    if not matched:
        observed = ", ".join(sorted(by_id)[:24]) or "none"
        harness_error = next((r for r in harness_rows
                              if r["test_id"].startswith("ATTEST-") and r["result"] == "error"), None)
        detail = (
            f"the harness emitted no row for {', '.join(wanted)}; "
            f"rows it did emit: {observed}. "
            "That is a not-run, not a pass: the rule id may differ in the installed version, "
            "or the harness may report findings only."
        )
        if harness_error:
            detail = f"{harness_error['evidence'].get('detail') or ''} {detail}".strip()
        return _pilot_row(defn, "not-run", detail,
                          raw_log_path=str(log_file),
                          policy_template=str(template_path.relative_to(ROOT)),
                          expected_rows=", ".join(wanted),
                          harness_rows=str(len(harness_rows)))

    verdict, why = _verdict_from(matched)
    detail = why + ": " + "; ".join(
        f"{r['test_id']} {r['result']}" + (f" ({r['evidence'].get('detail')})" if r["evidence"].get("detail") else "")
        for r in matched)
    result_row = _pilot_row(
        defn, verdict, detail,
        raw_log_path=str(log_file),
        policy_template=str(template_path.relative_to(ROOT)),
        harness_rows=str(len(harness_rows)),
        matched_rows=", ".join(f"{r['test_id']}={r['result']}" for r in matched),
        harness_exit_code=str(proc.returncode),
        request=json.dumps([{"identity": c.get("identity"), "tool": c.get("tool"), "args": c.get("args")}
                            for c in (policy.get("cases") or [])])[:2000] or None,
        response="; ".join(filter(None, (r["evidence"].get("response") for r in matched)))[:2000] or None,
    )
    result_row["duration_ms"] = duration_ms
    return result_row


# ------------------------------------------------------------ script path --

def _run_script(defn: dict, gateway_id: str, mcp_url: str, raw_dir: Path, timeout: float) -> dict:
    spec = defn.get("executor_spec") or {}
    script = ROOT / str(spec.get("script") or "")
    if not script.exists():
        return _not_run_row(defn, f"script missing: {spec.get('script')}")
    raw_dir.mkdir(parents=True, exist_ok=True)
    out_file = raw_dir / f"{defn['id']}.verdict.json"
    log_file = raw_dir / f"{defn['id']}.log"
    cmd = [sys.executable, str(script), "--mcp-url", mcp_url, "--json-out", str(out_file)]
    cmd.extend(str(a) for a in spec.get("script_args") or [])
    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        return _pilot_row(defn, "error", f"{script.name} exceeded {timeout}s and was killed",
                          raw_log_path=str(log_file))
    duration_ms = int((time.monotonic() - started) * 1000)
    log_file.write_text(
        " ".join(cmd) + "\n\n--- stdout ---\n" + (proc.stdout or "")
        + "\n--- stderr ---\n" + (proc.stderr or "")
        + f"\n--- exit code: {proc.returncode} ---\n", encoding="utf-8")

    payload = None
    if out_file.exists():
        try:
            payload = json.loads(out_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = None
    if payload is None:
        try:
            payload = json.loads((proc.stdout or "").strip() or "null")
        except json.JSONDecodeError:
            payload = None
    if not isinstance(payload, dict) or payload.get("result") not in _RESULTS:
        return _pilot_row(
            defn, "error",
            f"{script.name} produced no readable verdict (exit {proc.returncode}); "
            "a script that cannot state its verdict has not passed anything",
            raw_log_path=str(log_file),
        )
    result_row = _pilot_row(
        defn, payload["result"], payload.get("detail") or "",
        raw_log_path=str(log_file),
        script=spec.get("script"),
        script_exit_code=str(proc.returncode),
        request=json.dumps(payload.get("request"))[:2000] if payload.get("request") else None,
        response=json.dumps(payload.get("response"))[:2000] if payload.get("response") else None,
    )
    if payload.get("na"):
        result_row["evidence"]["na"] = True
    for key in ("baseline", "during_outage", "break_cmd", "restore_cmd", "parent", "child",
                "classes", "premises", "outage_evidence"):
        if key in payload:
            result_row["evidence"][key] = json.dumps(payload[key])[:4000]
    result_row["duration_ms"] = duration_ms
    return result_row


# --------------------------------------------------------------- execution --

def run_test(defn: dict, gateway_id: str, *, mcp_url: str, raw_dir: Path, timeout: float,
             ready: bool = True, up_detail: str = "") -> dict:
    spec = gateway_spec(defn, gateway_id)

    if not ready:
        return _not_run_row(defn, f"gateway not reachable: {up_detail}")

    if spec.get("na") is True:
        return _na_row(defn, spec.get("reason") or "this gateway has no such mechanism",
                       claims_ref=", ".join(spec.get("claims") or []))
    chain = spec.get("token_chain") or {}
    if chain.get("support") == "none":
        return _na_row(defn, chain.get("reason") or "no token chain on this gateway",
                       claims_ref=", ".join(filter(None, [chain.get("evidence")])))
    if spec.get("execution") == "unsupported":
        return _not_run_row(defn, spec.get("reason") or "no executor for this gateway")
    if defn.get("executor") == "none":
        spec_ = defn.get("executor_spec") or {}
        return _not_run_row(
            defn,
            (spec_.get("note") or "no executor for this test")
            + (" Needs: " + "; ".join(defn.get("needs_to_become_executable") or [])
               if defn.get("needs_to_become_executable") else ""),
            blocked_by=spec_.get("blocked_by"),
        )

    missing = missing_capabilities(defn, gateway_id)
    if missing:
        return _not_run_row(defn, "missing: " + "; ".join(missing),
                            needs=", ".join(t.split(":", 1)[1] for t in requirements(defn, gateway_id)))

    if defn["executor"] == "mcp-attest":
        exe = _attest_binary()
        if not exe:
            return _not_run_row(defn, "attest is not installed (pip install mcp-attest)")
        return _run_attest(defn, gateway_id, mcp_url, raw_dir, timeout, exe)
    if defn["executor"] == "script":
        return _run_script(defn, gateway_id, mcp_url, raw_dir, timeout)
    return _not_run_row(defn, f"unknown executor {defn['executor']!r}")


def _run_status(rows: list[dict]) -> tuple[str, str | None]:
    executed = sum(1 for r in rows if r["result"] in ("pass", "fail"))
    terminal = all(r["result"] in ("pass", "fail", "skip") for r in rows)
    if executed == 0:
        reasons = [r["evidence"].get("detail") or "" for r in rows if r["result"] == "not-run"]
        reason = "nothing executed: " + "; ".join(dict.fromkeys(reasons[:3])) if reasons else \
            "nothing executed"
        return "not-run", reason[:2000]
    return ("completed" if terminal else "partial"), None


def run_gateway(gateway_id: str, *, endpoint: str, results_dir: Path, ready: bool = True,
                up_detail: str = "", selected: list[str] | None = None,
                timeout: float = 900.0) -> dict:
    """Run the suite against one gateway and return a record in the existing schema."""
    definitions = load_definitions()
    if selected:
        wanted = {s.upper() for s in selected}
        unknown = wanted - {d["id"] for d in definitions}
        if unknown:
            raise SystemExit(f"unknown test id(s): {', '.join(sorted(unknown))}")
        definitions = [d for d in definitions if d["id"] in wanted]

    started = record.utc_now()
    rid = record.run_id(gateway_id, PILOT_HARNESS_ID, started)
    raw_dir = results_dir / "raw" / rid
    mcp_url = gateways.mcp_url(gateway_id, endpoint)

    rows = [
        run_test(defn, gateway_id, mcp_url=mcp_url, raw_dir=raw_dir, timeout=timeout,
                 ready=ready, up_detail=up_detail)
        for defn in definitions
    ]

    run_status, blocked_reason = _run_status(rows)
    attest_rows = sum(1 for d in definitions if d.get("executor") == "mcp-attest")
    script_rows = sum(1 for d in definitions if d.get("executor") == "script")
    no_executor = len(definitions) - attest_rows - script_rows
    notes = [
        f"Pilot suite: {len(definitions)} of {len(load_definitions())} definitions executed against "
        f"{gateway_id} ({attest_rows} via mcp-attest, {script_rows} standalone scripts, "
        f"{no_executor} with no executor).",
        "A skip row is N/A: the gateway has no such mechanism, or the harness skipped a check it "
        "could not perform. Skips never count as passes and never enter the score.",
        "A not-run row means the test did not execute; its detail names what was missing.",
        "Definitions live in tests/definitions/. Credentials are read from the environment and are "
        "never written under results/; the policy copy kept there retains ${VAR} placeholders.",
    ]
    skipped = [r["test_id"] for r in rows if r["result"] == "skip"]
    if skipped:
        notes.append("N/A on this gateway: " + ", ".join(skipped))
    attest_version = None
    if attest_rows:
        exe = _attest_binary()
        if exe:
            from runner.adapters.base import Adapter

            attest_version = Adapter().version(exe)

    rec = record.build(
        gateway_id=gateway_id,
        harness_id=PILOT_HARNESS_ID,
        harness_name=PILOT_HARNESS_NAME,
        adapter="runner.tests",
        invocation_status=PILOT_INVOCATION_STATUS,
        harness_version=attest_version if attest_rows == len(definitions) else None,
        harness_source=PILOT_SOURCE,
        rows=rows,
        run_status=run_status,
        started_at=started,
        finished_at=record.utc_now(),
        command=f"python3 -m runner tests run --gateway {gateway_id}" + (
            " --test " + " --test ".join(sorted(d["id"] for d in definitions)) if selected else ""),
        notes=notes,
        blocked_reason=blocked_reason,
        endpoint=endpoint,
    )
    if attest_version and attest_rows != len(definitions):
        rec["run"]["notes"].append(
            f"mcp-attest {attest_version} was used for {attest_rows} of {len(definitions)} tests; "
            "harness.version is null because this record mixes executors.")
    return rec


def summary_line(rec: dict) -> str:
    s = rec["summary"]
    return (f"{s['pass']} pass, {s['fail']} fail, {s['error']} error, "
            f"{s['skip']} N/A, {s['not_run']} not-run")


def render_table(defs: list[dict], gateway_id: str) -> str:
    """The `tests list` view: what each test needs, and whether it can run here."""
    lines = [f"{'id':5} {'executor':11} {'state':8} test", "-" * 100]
    for defn in defs:
        state, reason = executability(defn, gateway_id)
        lines.append(f"{defn['id']:5} {defn['executor']:11} {state:8} {defn['name']}")
        if reason:
            lines.append(f"{'':26}{reason}")
    return "\n".join(lines)
