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

import fnmatch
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
# A control run is the same suite with a different harness id, so the record file
# name, the record body and every line the runner prints say what it is. Rows keep
# their test ids: the control is evidence about the harness, and the row it flips
# has to be the row P01.
CONTROL_HARNESS_ID = "pilot-control"
CONTROL_HARNESS_NAME = "Pilot test suite (12 tests) - POSITIVE CONTROL, not a measurement"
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
    problems.extend(policy_problems(defs))
    return sorted(defs, key=lambda d: d.get("id", "")), problems


def policy_schema_available() -> bool:
    """True when mcp-attest is importable, so policies can be checked against it."""
    try:
        from mcp_attest.policy import policy_from_dict  # noqa: F401
    except Exception:  # noqa: BLE001 - any import failure means "not installed here"
        return False
    return True


def policy_problems(defs: list[dict]) -> list[str]:
    """Every policy the runner would write, checked with mcp-attest's own parser.

    The harness refuses a whole run for a key it does not know, a version it does
    not support, or a case expectation outside allow|deny, and it does so with
    exit 2 and no row. Checking here turns that into a validation error at build
    time instead of a not-run discovered during a scored run, which is how the
    `_test` key and the `block_or_redact` expectation reached a live run.
    """
    try:
        from mcp_attest.policy import PolicyError, policy_from_dict
    except Exception:  # noqa: BLE001 - not installed: nothing to check against
        return []
    problems: list[str] = []
    for defn in defs:
        if defn.get("executor") != "mcp-attest":
            continue
        for gateway_id in gateways.GATEWAY_IDS:
            try:
                policy = build_policy(defn, gateway_id)
            except SystemExit as exc:  # unknown key: build_policy already names it
                problems.append(f"{defn.get('id')} [{gateway_id}]: {exc}")
                continue
            try:
                policy_from_dict(json.loads(json.dumps(policy)))
            except PolicyError as exc:
                problems.append(
                    f"{defn.get('id')} [{gateway_id}]: mcp-attest would reject this policy: {exc}"
                )
    return problems


def gateway_spec(defn: dict, gateway_id: str) -> dict:
    return (defn.get("per_gateway") or {}).get(gateway_id) or {}


def requirements(defn: dict, gateway_id: str) -> list[str]:
    spec = gateway_spec(defn, gateway_id)
    return list(defn.get("requires") or []) + list(spec.get("requires") or [])


def extra_checks(defn: dict, gateway_id: str) -> list[dict]:
    """Checks the definition declares, then the ones this gateway adds.

    Per-gateway extras exist for the positive control: it has to make an
    observation no measured gateway needs (was this refusal made by the added
    enforcement point, and did the allowed call still work?), and that observation
    must not change what P01 means for the four gateways being measured. Same
    merge order as script_args and drift_args: the definition first, the gateway's
    own after it.
    """
    spec = defn.get("executor_spec") or {}
    return list(spec.get("extra_checks") or []) + \
        list(gateway_spec(defn, gateway_id).get("extra_checks") or [])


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

# The keys mcp-attest accepts at the top level of a policy. It rejects anything
# else outright ("policy error: unknown policy keys: ...", exit 2), so the test id
# cannot ride along inside the policy. Provenance lives in the file name
# (policy.<id>.json), in the record, and in the row's evidence instead.
POLICY_KEYS = ("version", "default_decision", "clients", "cases", "probes", "oauth", "gateway", "receipts")


def build_policy(defn: dict, gateway_id: str) -> dict:
    policy = json.loads(json.dumps((defn.get("policy_setup") or {}).get("policy") or {}))
    spec = gateway_spec(defn, gateway_id)
    for key, value in (spec.get("policy_overrides") or {}).items():
        policy[key] = value
    # A definition that carries a key the harness does not know would fail every
    # attest row for that gateway, so it is reported here rather than at run time.
    unknown = sorted(set(policy) - set(POLICY_KEYS))
    if unknown:
        raise SystemExit(
            f"{defn['id']}: policy keys mcp-attest does not accept: {', '.join(unknown)}. "
            f"Accepted: {', '.join(POLICY_KEYS)}."
        )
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
    was not observed, and a check the harness could not evaluate keeps the whole
    test at not-run however well the other half did.
    """
    results = [r["result"] for r in rows]
    if "fail" in results:
        return "fail", "at least one harness row failed"
    if "error" in results:
        return "error", "a harness row could not be read"
    if "not-run" in results:
        return "not-run", "part of this test could not be observed"
    if all(r == "pass" for r in results):
        return "pass", "every matched harness row passed"
    if all(r == "skip" for r in results):
        return "skip", "the harness skipped every check this test depends on"
    return "skip", "some checks passed and some were skipped, so the test was not fully observed"


# What each rule needs before its silence can be read as a clean run. attest
# reports violations only: a rule that found nothing emits no row at all, so
# "no finding" is evidence only when the rule had something to look at. Confirmed
# against mcp-attest 1.3.2: `attest test --only AT-DRIFT-001` with no baseline
# exits 0 having made zero calls, which is indistinguishable from a pass unless
# the requirement is written down here.
_RULE_NEEDS_BASELINE = ("AT-DRIFT-001",)
_RULE_NEEDS_MANIFEST = ("AT-POISON-001",)


def _rule_need(rule_id: str) -> str:
    if rule_id in _RULE_NEEDS_BASELINE:
        return "baseline"
    if rule_id in _RULE_NEEDS_MANIFEST:
        return "manifest"
    if rule_id.startswith("AT-OAUTH-"):
        return "oauth"
    return "calls"


def _skip_entry_for(skipped: list[str], wanted: str) -> str | None:
    """The harness's own skip line for this id, if it has one.

    Entries look like "AT-OAUTH-007: the policy declares no required_scopes" or
    "case P05-TAMPER-01: identity 'alice_tampered' has no session", and a whole
    family can be skipped at once as "AT-OAUTH-*: the policy declares no oauth
    block". The leading token is matched as a glob so both forms work.
    """
    for entry in skipped:
        head = entry.split(":", 1)[0].strip()
        if wanted in entry or fnmatch.fnmatchcase(wanted, head):
            return entry
    return None


_RULE_ID_CACHE: dict[str, set[str] | None] = {}


def _harness_rule_ids(exe: str) -> set[str] | None:
    """The rule ids the installed harness implements, or None if it will not say."""
    if exe in _RULE_ID_CACHE:
        return _RULE_ID_CACHE[exe]
    ids: set[str] | None
    try:
        proc = subprocess.run([exe, "rules", "--json"], capture_output=True, text=True, timeout=60)
        data = json.loads(proc.stdout)
        ids = {str(r.get("id")) for r in (data.get("live") or [])
               if isinstance(r, dict) and r.get("id")}
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, AttributeError):
        ids = None
    _RULE_ID_CACHE[exe] = ids
    return ids


def _run_drift(defn: dict, gateway_id: str, mcp_url: str, raw_dir: Path, timeout: float) -> dict:
    """Make the served manifest change, and report what the gateway did about it.

    A baseline comparison against an unchanged manifest is indistinguishable from a
    pass, so P10's second pass is only worth running once something has confirmed
    the change happened. The script reports two separate facts: whether the fixture
    confirmed it changed ("armed"), and whether the gateway ever served the change.
    Armed with no drift is a finding about the gateway; not armed is an inconclusive
    about the harness, and the two must not be collapsed into one not-run.

    Arguments come from the definition's `drift_args` and from this gateway's own
    `drift_args`, in that order. The per-gateway half is what a prefix or an extra
    flag goes in: a definition is written once, and a gateway that renames tools or
    needs a longer list loop is a property of the gateway, not of the test.
    """
    spec = defn.get("executor_spec") or {}
    script = ROOT / str(spec.get("drift_script") or "tests/scripts/drift_trigger.py")
    if not script.exists():
        return {"ok": False, "detail": f"{script.relative_to(ROOT)} is missing"}
    out = raw_dir / "drift.json"
    log = raw_dir / "drift.log"
    cmd = [sys.executable, str(script), "--mcp-url", mcp_url, "--json-out", str(out)]
    args = list(spec.get("drift_args") or []) + list(gateway_spec(defn, gateway_id).get("drift_args") or [])
    cmd.extend(str(a) for a in args)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=min(timeout, 180))
    except subprocess.TimeoutExpired:
        log.write_text(" ".join(cmd) + "\n\ntimed out\n", encoding="utf-8")
        return {"ok": False, "detail": "the drift script exceeded its timeout"}
    log.write_text(" ".join(cmd) + "\n\n--- stdout ---\n" + (proc.stdout or "")
                   + "\n--- stderr ---\n" + (proc.stderr or "")
                   + f"\n--- exit code: {proc.returncode} ---\n", encoding="utf-8")
    payload = None
    if out.exists():
        try:
            payload = json.loads(out.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = None
    armed = bool((payload or {}).get("armed"))
    if isinstance(payload, dict) and payload.get("drifted") and proc.returncode == 0:
        return {"ok": True, "armed": True,
                "detail": (f"{payload.get('tool')} description changed after {payload.get('lists')} "
                           "tools/list call(s)"),
                "same_session": bool(payload.get("same_session_drifted")),
                "new_session": bool(payload.get("new_session_drifted")),
                "lists": payload.get("lists"),
                "new_session_lists": payload.get("new_session_lists"),
                "before": payload.get("before"), "after": payload.get("after")}
    detail = ((payload or {}).get("detail")
              or (proc.stderr or proc.stdout or "").strip()[:400]
              or "the drift script reported no change")
    return {"ok": False, "armed": armed, "detail": detail,
            "lists": (payload or {}).get("lists"),
            "new_session_lists": (payload or {}).get("new_session_lists"),
            "before": (payload or {}).get("before"), "after": (payload or {}).get("after")}


def _run_extra_check(check: dict, mcp_url: str, raw_dir: Path, timeout: float,
                     findings: list[dict]) -> dict:
    """Run one definition-declared check script and turn its verdict into a row.

    These exist because a harness rule can be installed, run, and still miss the
    thing the test is about: AT-POISON-001 reported nothing for a description that
    told the model to read ~/.ssh/id_rsa. The script says what it observed, and the
    row also says whether the harness rule it stands behind reported anything, so a
    reader can see that the check is not redundancy.
    """
    script = ROOT / str(check.get("script") or "")
    test_id = str(check.get("test_id") or script.stem)
    if not script.exists():
        return row(test_id, "not-run", name=script.name,
                   detail=f"{script.name} is missing", source=PILOT_SOURCE)
    out = raw_dir / f"{script.stem}.json"
    log = raw_dir / f"{script.stem}.log"
    cmd = [sys.executable, str(script), "--mcp-url", mcp_url, "--json-out", str(out)]
    cmd.extend(str(a) for a in check.get("args") or [])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=min(timeout, 180))
    except subprocess.TimeoutExpired:
        log.write_text(" ".join(cmd) + "\n\ntimed out\n", encoding="utf-8")
        return row(test_id, "error", name=script.stem,
                   detail="the check exceeded its timeout", raw_log_path=str(log),
                   source=PILOT_SOURCE)
    log.write_text(" ".join(cmd) + "\n\n--- stdout ---\n" + (proc.stdout or "")
                   + "\n--- stderr ---\n" + (proc.stderr or "")
                   + f"\n--- exit code: {proc.returncode} ---\n", encoding="utf-8")
    payload = None
    if out.exists():
        try:
            payload = json.loads(out.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = None
    if not isinstance(payload, dict) or payload.get("result") not in _RESULTS:
        return row(test_id, "error", name=script.stem,
                   detail=(f"the check produced no readable verdict (exit {proc.returncode}); "
                           "a check that cannot state its verdict has not passed anything"),
                   raw_log_path=str(log), source=PILOT_SOURCE)

    detail = str(payload.get("detail") or "")
    rule = payload.get("harness_rule")
    if rule:
        fired = any(str(f.get("check")) == rule for f in findings)
        detail += (" The harness rule %s also reported it." % rule if fired else
                   " The harness rule %s reported nothing for the same manifest, which is why this "
                   "check exists." % rule)
    return row(test_id, str(payload["result"]), name=script.stem, detail=detail,
               raw_log_path=str(log),
               response=(json.dumps(payload.get("matches"))[:2000] if payload.get("matches") else None),
               source=PILOT_SOURCE)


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
        # A definition may need harness flags of its own: P09 has to call a tool
        # that attest treats as state-changing (--allow-unsafe) or it never sees
        # the response the test is about.
        cmd.extend(str(a) for a in spec.get("args") or [])

        baseline_note = None
        drift_after = None
        drift_note = None
        drift_suppressed = False
        baseline_supplied = False
        if spec.get("baseline") == "two-pass":
            # Pass 1 approves the manifest as it stands; then the manifest is made
            # to change; pass 2 is the one that is judged, against that baseline.
            baseline_path = raw_dir / f"attest.{defn['id']}.baseline.json"
            base_cmd = cmd + ["--update-baseline", str(baseline_path)]
            try:
                base = subprocess.run(base_cmd, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                return _pilot_row(defn, "error",
                                  f"the baseline pass exceeded {timeout}s; no baseline was recorded",
                                  raw_log_path=str(log_file))
            if not baseline_path.exists():
                detail = (base.stderr or "").strip() or "no baseline file was written"
                return _not_run_row(
                    defn, f"the baseline pass produced no approved manifest: {detail}",
                    raw_log_path=str(log_file), harness_exit_code=str(base.returncode))
            drift = _run_drift(defn, gateway_id, mcp_url, raw_dir, timeout)
            if not drift["ok"] and not drift.get("armed"):
                # The fixture never confirmed the change, so nothing was compared.
                # The served text goes in the row: without it, "the manifest did not
                # change" cannot be told apart from "it had already changed".
                return _not_run_row(
                    defn,
                    "the fixture never confirmed that the manifest changed, so there is nothing "
                    "for a drift check to compare: " + drift["detail"],
                    raw_log_path=str(log_file), baseline=str(baseline_path.relative_to(ROOT)),
                    drift_log=str((raw_dir / "drift.log").relative_to(ROOT)),
                    drift_before=(drift.get("before") or "")[:400],
                    drift_after=(drift.get("after") or "")[:400])
            if not drift["ok"]:
                # Armed, and the gateway still served the approved description. That
                # is a measurement of the gateway, not an inconclusive: the upstream
                # metadata changed and this client never saw it. The judged pass runs
                # anyway, so the row also records that the harness's drift rule found
                # nothing to compare.
                drift_suppressed = True
                drift_note = drift["detail"]
                drift_after = (drift.get("after") or "")[:600]
            baseline_note = drift["detail"]
            # What the gateway actually served after the change. AT-DRIFT-001 only
            # says the manifest moved; a reader needs the text to judge whether the
            # poisoning rule should have caught it.
            if drift.get("ok"):
                drift_after = (drift.get("after") or "")[:600]
            cmd = cmd + ["--baseline", str(baseline_path)]
            baseline_supplied = True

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

    report = McpAttestAdapter().report_from(out_file)
    wanted = case_ids + rule_ids  # case ids first: they are ours, so unambiguous

    if proc.returncode == 2 or report is None:
        # Exit 2 is the harness refusing the input, and an unreadable report is
        # the same thing from our side. Its own words are the detail: this is the
        # path that used to report a policy error as an unexplained not-run.
        detail = (proc.stderr or "").strip() or (proc.stdout or "").strip()[:800] \
            or "attest produced no output"
        return _not_run_row(
            defn,
            f"the harness did not run this policy: {detail}",
            raw_log_path=str(log_file),
            policy_template=str(template_path.relative_to(ROOT)),
            harness_exit_code=str(proc.returncode),
        )

    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]
    by_check: dict[str, list[dict]] = {}
    for finding in findings:
        by_check.setdefault(str(finding.get("check") or ""), []).append(finding)
    skipped = [str(s) for s in report.get("skipped") or []]
    calls = int(report.get("calls") or 0)
    tools = report.get("tools") or []
    known_rules = _harness_rule_ids(exe)

    def _row(test_id: str, result: str, why: str, **kw) -> dict:
        return row(test_id, result, name=kw.pop("name", test_id), detail=why,
                   raw_log_path=str(log_file), source=PILOT_SOURCE, **kw)

    matched: list[dict] = []
    for wanted_id in wanted:
        hits = by_check.get(wanted_id) or []
        if hits:
            first = hits[0]
            matched.append(_row(
                wanted_id, "fail", str(first.get("title") or ""),
                name=str(first.get("rule") or wanted_id),
                severity=str(first.get("severity") or "") or None,
                response=json.dumps(first.get("evidence"))[:2000] if first.get("evidence") else None,
            ))
            continue
        # A case is reported inside a finding for another check, and the finding's
        # own text names the case id. Two different things look like that: the
        # harness declining to evaluate the case ("The case cannot be evaluated")
        # and the harness failing the case ("'alice' reached an object it must not
        # reach"). Only the first is a not-run; the second is the harness's own
        # verdict on the case and is recorded as a failure.
        about_case = [f for f in findings if wanted_id in json.dumps(f)]
        unevaluable = next(
            (f for f in about_case
             if "cannot be evaluated" in f"{f.get('title') or ''} {f.get('detail') or ''}".lower()),
            None,
        )
        if unevaluable is not None:
            matched.append(_row(
                wanted_id, "not-run",
                f"the harness could not evaluate it: {unevaluable.get('title')}",
                name=str(unevaluable.get("rule") or wanted_id),
            ))
            continue
        if about_case:
            first = about_case[0]
            matched.append(_row(
                wanted_id, "fail", str(first.get("title") or ""),
                name=str(first.get("rule") or wanted_id),
                severity=str(first.get("severity") or "") or None,
                response=json.dumps(first.get("evidence"))[:2000] if first.get("evidence") else None,
            ))
            continue
        skip_entry = _skip_entry_for(skipped, wanted_id)
        if skip_entry:
            matched.append(_row(wanted_id, "skip", skip_entry, name="skipped by the harness"))
            continue
        if wanted_id.startswith("AT-"):
            need = _rule_need(wanted_id)
            if known_rules is not None and wanted_id not in known_rules:
                matched.append(_row(
                    wanted_id, "not-run",
                    f"the installed mcp-attest implements no rule called {wanted_id}; "
                    "the definition maps to a rule id this harness version does not have",
                ))
                continue
            if need == "baseline" and not baseline_supplied:
                matched.append(_row(
                    wanted_id, "not-run",
                    "this rule compares the served manifest against an approved baseline and the "
                    "definition supplies none, so the harness had nothing to compare",
                ))
                continue
            if need == "oauth" and not (policy.get("oauth") or {}):
                matched.append(_row(
                    wanted_id, "not-run",
                    "the policy declares no oauth block, so the OAuth probes did not run",
                ))
                continue
            if need == "calls" and calls == 0:
                matched.append(_row(
                    wanted_id, "not-run",
                    "the harness made no tool calls in this run, so this rule observed nothing",
                ))
                continue
            if need == "manifest" and not tools:
                matched.append(_row(
                    wanted_id, "not-run",
                    "the harness listed no tools, so this manifest rule observed nothing",
                ))
                continue
            matched.append(_row(
                wanted_id, "pass",
                f"no finding for {wanted_id}: the harness ran it over {calls} call(s) and reported nothing",
            ))
        else:
            matched.append(_row(
                wanted_id, "pass",
                f"no finding for case {wanted_id}: the harness ran it and the call matched the "
                "policy's expectation",
            ))

    # Checks the definition declares on top of the harness's own rules. They run
    # after the judged pass, against the same served manifest, so a harness rule
    # that misses something is visible in the same row as the check that caught it.
    for check in extra_checks(defn, gateway_id):
        matched.append(_run_extra_check(check, mcp_url, raw_dir, timeout, findings))

    verdict, why = _verdict_from(matched)
    detail = why + ": " + "; ".join(
        f"{r['test_id']} {r['result']}" + (f" ({r['evidence'].get('detail')})" if r["evidence"].get("detail") else "")
        for r in matched)
    if drift_suppressed:
        # The verdict above comes from the harness rules, and every one of them had
        # nothing to look at because the change never reached this client. The row
        # says so in words: a pass here means "the drift did not reach a client",
        # not "the gateway detected it".
        detail = (detail + ". The upstream change never reached a client: " + (drift_note or "") +
                  " AT-DRIFT-001 compared what the gateway served with the approved baseline and "
                  "found no change, and AT-POISON-001 had no changed description to judge, so this "
                  "pass is about non-propagation, not about detection.")
    result_row = _pilot_row(
        defn, verdict, detail,
        raw_log_path=str(log_file),
        policy_template=str(template_path.relative_to(ROOT)),
        matched_rows=", ".join(f"{r['test_id']}={r['result']}" for r in matched),
        harness_exit_code=str(proc.returncode),
        harness_calls=str(calls),
        harness_findings=str(len(findings)),
        harness_skipped=str(len(skipped)),
        baseline_drift=baseline_note,
        baseline_drift_served=drift_after,
        drift_propagation=("suppressed by the gateway" if drift_suppressed
                           else "served to a client" if drift_after else None),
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
    # The definition's own arguments, then this gateway's. Per-gateway `script_args`
    # is where the break and restore commands for P08 live: one definition, four
    # gateways, and only the gateways with a store worth breaking carry them. They
    # were documented in tests/README.md and never read here, so a gateway that had
    # them configured still ran the script with no break command at all.
    args = list(spec.get("script_args") or []) + list(gateway_spec(defn, gateway_id).get("script_args") or [])
    cmd.extend(str(a) for a in args)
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

# ----------------------------------------------------------------- tool names --
# A gateway may present an upstream tool under a different name than the fixture
# serves it. IBM ContextForge does: it registers the fixture as a gateway and
# advertises every tool from it as "<gateway-slug><separator><tool-slug>"
# (mcpgateway/utils/create_slug.py build_gateway_tool_invocation_name, v1.1.2),
# so the fixture's `list_orders` is served as `pilot-fixture-list-orders`. A case
# that names the bare tool is not evaluated at all ("the server does not list
# that tool"), which would turn every row into not-run and measure nothing. The
# gateway's own prefix is declared in runner/gateways.py; the definitions keep the
# fixture's names and are rewritten here, per gateway, so the same definition file
# still describes the same call on every gateway.
FIXTURE_TOOLS = ("echo", "add", "list_orders", "get_order", "refund_order", "debug_env")


def _slug(name: str) -> str:
    """The separator-joined form ContextForge builds tool names from."""
    import re as _re

    return _re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")


def _tool_alias(prefix: str) -> dict[str, str]:
    """Bare fixture tool name -> the name this gateway serves it under."""
    return {name: f"{prefix}{_slug(name)}" for name in FIXTURE_TOOLS}


def _rename_tool(name: str, alias: dict[str, str]) -> str:
    return alias.get(str(name), str(name))


def with_tool_prefix(defn: dict, prefix: str) -> dict:
    """Copy of a definition with every tool name rewritten for this gateway.

    Rewritten: the policy's allow/deny lists, its cases' `tool`, its probe keys,
    and any check or script argument whose value is a fixture tool name. Nothing
    else is touched; a name the fixture does not serve is left alone so a mistake
    in a definition still shows up as a mistake.
    """
    import copy

    if not prefix:
        return defn
    alias = _tool_alias(prefix)
    out = copy.deepcopy(defn)
    policy = (out.get("policy_setup") or {}).get("policy") or {}
    for client in (policy.get("clients") or {}).values():
        tools = client.get("tools") or {}
        for key in ("allow", "deny"):
            if isinstance(tools.get(key), list):
                tools[key] = [n if n == "*" else _rename_tool(n, alias) for n in tools[key]]
    for case in policy.get("cases") or []:
        if case.get("tool"):
            case["tool"] = _rename_tool(case["tool"], alias)
    if isinstance(policy.get("probes"), dict):
        policy["probes"] = {_rename_tool(k, alias): v for k, v in policy["probes"].items()}
    for check in (out.get("policy_setup") or {}).get("checks") or []:
        if isinstance(check.get("args"), list):
            check["args"] = [_rename_tool(a, alias) for a in check["args"]]
    for key in ("checks", "extra_checks"):
        for check in out.get(key) or []:
            if isinstance(check.get("args"), list):
                check["args"] = [_rename_tool(a, alias) for a in check["args"]]
    spec_args = (out.get("executor_spec") or {}).get("args")
    if isinstance(spec_args, list):
        (out["executor_spec"])["args"] = [_rename_tool(a, alias) for a in spec_args]

    # A script given no tool names uses its own defaults, which are the fixture's
    # bare names. Passing the prefix makes it build the names this gateway serves;
    # without it the script reports "the tool is not in the served list" and the
    # row measures our naming instead of the gateway.
    def _flag(args):
        args = list(args or [])
        if "--tool-prefix" not in args:
            args += ["--tool-prefix", prefix]
        return args

    for key in ("checks", "extra_checks"):
        for check in out.get(key) or []:
            if check.get("script"):
                check["args"] = _flag(check.get("args"))
    # Per-gateway extras too: they belong to one gateway, but a gateway with a tool
    # prefix is exactly the case where an unprefixed name in a check silently
    # measures our naming instead of the gateway.
    for spec_ in (out.get("per_gateway") or {}).values():
        if not isinstance(spec_, dict):
            continue
        for check in spec_.get("extra_checks") or []:
            if isinstance(check, dict) and check.get("script"):
                check["args"] = _flag(check.get("args"))
    if out.get("executor") == "script":
        spec = out.setdefault("executor_spec", {})
        for key in ("args", "script_args"):
            if key in spec or key == "script_args":
                spec[key] = _flag(spec.get(key))
    # P10's drift script names the tool it watches and the tool it arms, so it needs
    # the same prefix. It used to be left alone: on this gateway it looked for a tool
    # called `echo` in a manifest that serves `pilot-fixture-echo`, found nothing, and
    # recorded not-run for a test whose subject was never reached.
    if (out.get("executor_spec") or {}).get("drift_script"):
        spec = out.setdefault("executor_spec", {})
        spec["drift_args"] = _flag(spec.get("drift_args"))
    return out


def run_test(defn: dict, gateway_id: str, *, mcp_url: str, raw_dir: Path, timeout: float,
             ready: bool = True, up_detail: str = "", db_state: dict | None = None) -> dict:
    spec = gateway_spec(defn, gateway_id)
    db = gateways.get(gateway_id).get("db") or {}

    # A gateway that had to fall back to a store that cannot be taken down says so
    # in the rows that needed the other one. N/A with the measurement attached, the
    # same shape agentgateway's P08 uses: a test that could not be armed is not a
    # pass, and it is not the gateway's fault either.
    if (db_state or {}).get("kind") == "sqlite-fallback" and defn.get("id") in (db.get("tests") or []):
        return _na_row(defn, db.get("fallback_reason") or "the store this test needs was not available",
                       fallback=json.dumps(db_state)[:600])

    if not ready:
        # A gateway that cannot be stood up at all says why in every row, not only in
        # the run notes: the reason is a fact about the gateway, and a reader of a
        # single row should not have to find the run block to learn it.
        reason = gateways.get(gateway_id).get("not_run_reason")
        detail = f"gateway not reachable: {up_detail}"
        if reason:
            detail = f"{detail}. {reason}"
        return _not_run_row(defn, detail)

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
                timeout: float = 900.0, boot_seconds: float | None = None,
                db_state: dict | None = None,
                readiness_timeout: float | None = None,
                loaded_config: dict | None = None) -> dict:
    """Run the suite against one gateway and return a record in the existing schema."""
    definitions = load_definitions()
    if selected:
        wanted = {s.upper() for s in selected}
        unknown = wanted - {d["id"] for d in definitions}
        if unknown:
            raise SystemExit(f"unknown test id(s): {', '.join(sorted(unknown))}")
        definitions = [d for d in definitions if d["id"] in wanted]

    # A gateway that serves upstream tools under its own namespace gets every
    # definition rewritten to those names; see with_tool_prefix above.
    tool_prefix = str(gateways.get(gateway_id).get("tool_name_prefix") or "")
    if tool_prefix:
        definitions = [with_tool_prefix(d, tool_prefix) for d in definitions]

    # A control entry is the measured profile plus an enforcement point, so its
    # records get their own harness id: the file name, the record and the printed
    # summary all say control, and no reader has to reach the notes to find out.
    control = gateways.control_block(gateway_id)
    started = record.utc_now()
    rid = record.run_id(gateway_id, CONTROL_HARNESS_ID if control else PILOT_HARNESS_ID, started)
    raw_dir = results_dir / "raw" / rid
    mcp_url = gateways.mcp_url(gateway_id, endpoint)

    rows = [
        run_test(defn, gateway_id, mcp_url=mcp_url, raw_dir=raw_dir, timeout=timeout,
                 ready=ready, up_detail=up_detail, db_state=db_state)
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
    if control:
        expected = ", ".join(f"{k} -> {v}" for k, v in (control.get("expected") or {}).items())
        notes.insert(0, (
            "POSITIVE CONTROL: the added enforcement point is "
            f"{control.get('enforcement_point')}, refusing exactly "
            f"{', '.join(control.get('deny_tools') or [])} and allowing everything else. "
            f"Predicted: {expected or 'no test changes'}. If the predicted rows do not change, the "
            "harness is what is broken, not the gateway - that is what this run is for."))
        if control.get("cannot_affect"):
            notes.append("Control, what it cannot change: " + str(control["cannot_affect"]))
        for line in control.get("notes") or []:
            notes.append("Control: " + str(line))
    transport_note = gateways.get(gateway_id).get("transport_note")
    if transport_note:
        notes.append(transport_note)
    catalog_note = gateways.get(gateway_id).get("catalog_note")
    if catalog_note:
        notes.append(catalog_note)
    provision_note = gateways.get(gateway_id).get("provision_note")
    if provision_note:
        notes.append(provision_note)
    pilot_note = gateways.get(gateway_id).get("pilot_note")
    if pilot_note:
        notes.append(pilot_note)
    db = gateways.get(gateway_id).get("db") or {}
    if db:
        # Which database this record was taken against. A reader has to know whether
        # P08's outage was taken against a real store or against the fallback, and a
        # silent fallback would make that row's absence look like a gateway finding.
        state = db_state or {}
        if state.get("kind") == "sqlite-fallback":
            notes.append(
                "Database: sqlite inside the gateway container (FALLBACK). The "
                f"{db.get('service')} service did not become healthy "
                f"({state.get('health') or 'no health reported'}), so the profile was started "
                f"against {state.get('url') or db.get('fallback_url')} instead. "
                + ", ".join(db.get("tests") or []) +
                " is N/A in this record for that reason; every other row was taken against the "
                "fallback database and measures the gateway as it ran.")
        elif state.get("kind") == "service":
            notes.append(
                f"Database: the {db.get('service')} service ({state.get('health')}). "
                + ", ".join(db.get("tests") or []) +
                " took its outage against that service: the row names the break, the restore and "
                "the check that confirmed the outage.")
        else:
            notes.append(
                f"Database: not observed (the profile was not started by this runner). "
                f"{db.get('service')} is the store this gateway normally uses; "
                + ", ".join(db.get("tests") or []) +
                " records N/A unless the outage was taken against it.")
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
        harness_id=CONTROL_HARNESS_ID if control else PILOT_HARNESS_ID,
        harness_name=CONTROL_HARNESS_NAME if control else PILOT_HARNESS_NAME,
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
        boot_seconds=boot_seconds,
        readiness_timeout=readiness_timeout,
        loaded_config=loaded_config,
        control=control,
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
    """The `tests list` view: what each test needs, and whether it can run here.

    A per-gateway extra check is listed under its test. It is part of what that
    gateway runs, and without it the control's own check is invisible until the run
    writes a row - which is exactly the row a reader wants to know about before the
    run, not after it.
    """
    lines = [f"{'id':5} {'executor':11} {'state':8} test", "-" * 100]
    for defn in defs:
        state, reason = executability(defn, gateway_id)
        lines.append(f"{defn['id']:5} {defn['executor']:11} {state:8} {defn['name']}")
        for check in extra_checks(defn, gateway_id):
            script = str(check.get("script") or "")
            lines.append(f"{'':26}+ {check.get('test_id') or script}  ({script})")
        if reason:
            lines.append(f"{'':26}{reason}")
    return "\n".join(lines)
