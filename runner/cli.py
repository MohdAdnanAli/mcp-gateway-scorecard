"""Command line entry point: python3 -m runner <command>."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from runner import SCHEMA_VERSION, configcapture, dockerinfo, gateways, probe, record
from runner import tests as pilot
from runner.adapters import ADAPTERS
from runner.adapters.base import Context
from runner.schema import validate_file

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
# Where a positive control's records go. A subdirectory on purpose: record.load_all
# reads results/*.json and not this, so a control record cannot reach
# results/index.json or the page even if its own marking were ignored.
RESULTS_CONTROL = RESULTS / "control"


def _compose(gateway_id: str, action: str, extra: list[str] | None = None):
    gw = gateways.get(gateway_id)
    return dockerinfo.compose(gw["profile"], action, cwd=str(ROOT), extra=extra)


DEFAULT_READY_TIMEOUT = 180.0


def _readiness_timeout(gw: dict, override: float | None) -> float:
    """How long to wait for this profile to answer.

    A profile may declare its own window (ContextForge runs migrations on a cold
    boot and needs more than the shared default). An explicit --timeout still wins,
    because a caller who names a number means it.
    """
    if override:
        return float(override)
    return float(gw.get("ready_timeout") or DEFAULT_READY_TIMEOUT)


def _rel(path: Path) -> str:
    """A path as the run log should print it: relative to the repo when it is inside it."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _tail(path: Path, lines: int = 6) -> str:
    """The last few lines of a file, for a message that has to fit on one line."""
    try:
        return " | ".join(path.read_text(encoding="utf-8").strip().splitlines()[-lines:])
    except OSError:
        return "none"


def _provision_detail(payload: dict, stdout: str, stderr: str, code: int) -> str:
    """What failed, in the child's own words, including the HTTP status and body it got.

    This exists because of a real failure. The provisioning script used to exit on
    a missing setting before its first HTTP call: empty stdout, the reason on
    stderr. The caller parsed the empty stdout as an empty JSON object, which is
    valid JSON, so the stderr fallback never ran and the whole message the run log
    got was "provisioning failed". A provisioning step that fails silently is
    worse than one that fails, so: the child's error text first, then its
    structured failure, then its streams, and only then a sentence that names the
    step and the exit code.
    """
    if payload and not payload.get("ok"):
        step = payload.get("failed_step") or "unknown"
        error = str(payload.get("error") or "").strip()
        http = payload.get("http_failure") or {}
        if error:
            return f"step {step}: {error}"
        if http:
            return (f"step {step}: {http.get('method')} {http.get('path')} -> "
                    f"HTTP {http.get('status')}: {http.get('body')}")
        return f"step {step} failed and said nothing (child exit {code})"
    if payload and payload.get("ok"):
        steps = payload.get("steps") or []
        return "; ".join(f"{s.get('step')}: {s.get('detail')}" for s in steps)
    stream = stderr or stdout
    if stream:
        return f"the script produced no report (exit {code}): {stream[-600:]}"
    return f"the script produced no output at all (exit {code})"


def _provision(gateway_id: str, endpoint: str) -> tuple[bool, str]:
    """Run a profile's provisioning step, if it declares one.

    Some gateways refuse every caller until they have been told who the callers
    are, and serve nothing until they have been given something to serve. That is
    setup, not behaviour under test, so it happens once after readiness and its
    outcome is part of readiness: a gateway that cannot be provisioned cannot be
    measured, and the rows should say that instead of reporting twelve cases that
    silently had nothing to call.

    The step is a script in the repo, run with this interpreter so it needs no
    container exec and no extra dependency. It prints one JSON object; the run's
    notes keep its summary and the rows keep its failure reason. Its stderr is
    printed here as well, because this process's output is what the AWS bootstrap
    tees into scorecard-run.log: a failure that only exists in a captured stream
    nobody forwards is a failure nobody can read.
    """
    gw = gateways.get(gateway_id)
    spec = gw.get("provision") or {}
    script = spec.get("script")
    if not script:
        return True, ""
    trace_path = RESULTS / "raw" / f"provision-{gateway_id}.log"
    cmd = [sys.executable, str(ROOT / script), "--base-url", endpoint,
           "--log-file", str(trace_path)]
    env_file = ROOT / ".env"
    if env_file.exists():
        cmd += ["--env-file", str(env_file)]
    if spec.get("upstream_name"):
        cmd += ["--upstream-name", str(spec["upstream_name"])]
    if spec.get("upstream_url"):
        cmd += ["--upstream-url", str(spec["upstream_url"])]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return False, (f"provisioning timed out after 180s ({script}); last trace lines: "
                       f"{_tail(trace_path)}")
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    # Forward the child's own words: the step names and the HTTP status and body
    # it got. This is the line that lands in scorecard-run.log.
    if stderr:
        print(stderr, flush=True)
    payload: dict = {}
    if stdout:
        try:
            parsed = json.loads(stdout)
            payload = parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            payload = {}
    detail = _provision_detail(payload, stdout, stderr, proc.returncode)
    where = f"full trace: {_rel(trace_path)}" if trace_path.exists() else "no trace file was written"
    if proc.returncode != 0:
        return False, f"provisioning failed ({script}): {detail} [{where}]"
    return True, detail


def _wait_service_healthy(gateway_id: str, service: str, timeout: float, log) -> tuple[bool, str]:
    """Poll a supporting service's Compose health until it is healthy or time runs out."""
    gw = gateways.get(gateway_id)
    deadline = time.monotonic() + timeout
    last = "unknown"
    while True:
        health = dockerinfo.service_health(gw["profile"], service, cwd=str(ROOT))
        if health == "healthy":
            return True, "healthy"
        if health is not None:
            last = health
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(2)


def _start_profile(gateway_id: str, log, state: dict) -> tuple[int, str, str]:
    """Bring the profile up, with a fallback when a supporting store does not.

    A gateway whose registry needs a store (IBM ContextForge) starts its store
    first. If that service does not come up healthy, the gateway is started
    against the in-container database it used before, and the rows that depend on
    the store say so. The point of the fallback is that arming one test must never
    make the gateway worse off than it already was: a profile that produced rows
    yesterday must not produce twelve not-run rows today because of a change made
    to measure one of them.
    """
    gw = gateways.get(gateway_id)
    db = gw.get("db") or {}
    if not db:
        return _compose(gateway_id, "up", ["-d"])

    service = db["service"]
    code, out, err = _compose(gateway_id, "up", ["-d", service])
    healthy = False
    detail = "the service did not start"
    if code == 0:
        healthy, detail = _wait_service_healthy(gateway_id, service,
                                                float(db.get("health_timeout") or 180), log)
    else:
        detail = f"docker compose up {service} failed (exit {code}): {(err or out)[-400:]}"

    if healthy:
        state["db"] = {"kind": "service", "service": service, "health": detail}
        return _compose(gateway_id, "up", ["-d"])

    # Fallback: the same gateway service, pointed at the in-container database.
    log(f"[{gateway_id}] {service} not healthy ({detail}); starting against the sqlite "
        "fallback and recording the rows that need the store as N/A")
    os.environ[db["env"]] = db["fallback_url"]
    state["db"] = {"kind": "sqlite-fallback", "service": service, "health": detail,
                   "url": db["fallback_url"]}
    return _compose(gateway_id, "up", ["-d", gw["service"]])


def _bring_up(gateway_id: str, timeout: float, log, state: dict | None = None) -> tuple[bool, str, float | None]:
    """Start the profile and report readiness, with the seconds it took.

    boot_seconds runs from the compose call to the ready answer (or to the
    timeout), because "it was still booting when we killed it" is a number the
    record has to keep. A profile that never becomes ready reports it too.
    """
    gw = gateways.get(gateway_id)
    state = state if state is not None else {}
    started = time.monotonic()
    code, out, err = _start_profile(gateway_id, log, state)
    if code != 0:
        return False, f"docker compose up failed (exit {code}): {(err or out)[-800:]}", None
    ok, detail = probe.wait_for(gw, timeout=timeout)
    boot_seconds = round(time.monotonic() - started, 1)
    if ok:
        prov_ok, prov_detail = _provision(gateway_id, gw["endpoint"])
        if not prov_ok:
            ok, detail = False, prov_detail
        elif prov_detail:
            detail = f"{detail}; provisioned: {prov_detail}"
    if ok:
        dep_ok, dep_detail = probe.dependency_check(gw)
        if not dep_ok:
            ok, detail = False, f"{detail}, but {dep_detail}"
        elif dep_detail:
            detail = f"{detail}; {dep_detail}"
    if not ok:
        # 200 lines only where the failure has to be dug out of the logs; every other
        # gateway keeps the 120-line tail it had before.
        tail = 200 if gw.get("failure_evidence") else 120
        logs = _compose(gateway_id, "logs", [f"--tail={tail}", gw["service"]])[1]
        hint = probe.extract_failure_hint(logs, gw.get("failure_evidence"))
        # A gateway that declares what its failure looks like gets that line first,
        # because it is the reason the row exists. Gateways that do not declare one
        # produce exactly the message they produced before.
        prefix = f"{hint}. " if hint else ""
        return (False,
                f"gateway never became ready after {boot_seconds}s ({detail}). {prefix}"
                f"Last logs:\n{logs[-1500:]}",
                boot_seconds)
    return True, detail, boot_seconds


def _bring_down(gateway_id: str) -> None:
    _compose(gateway_id, "down", ["-v", "--remove-orphans"])


def cmd_run(args) -> int:
    targets = gateways.GATEWAY_IDS if args.all else [args.gateway]
    # argparse appends to a list default, so "all" arrives alongside the defaults
    requested = [h for h in (args.harness or []) if h != "all"]
    harness_ids = requested or list(ADAPTERS)
    written: list[Path] = []

    for gateway_id in targets:
        gw = gateways.get(gateway_id)
        endpoint = args.endpoint or gw["endpoint"]
        up_detail = "assumed running (--no-up)"
        ready = True
        boot_seconds = None
        ready_timeout = _readiness_timeout(gw, args.timeout)
        up_state: dict = {}
        if not args.no_up:
            print(f"[{gateway_id}] starting profile {gw['profile']} ...", flush=True)
            ready, up_detail, boot_seconds = _bring_up(gateway_id, ready_timeout, print, up_state)
            print(f"[{gateway_id}] {up_detail}"
                  + (f" (ready in {boot_seconds}s of a {ready_timeout:g}s window)" if boot_seconds else ""),
                  flush=True)

        # What this gateway is actually running with, captured before any harness
        # touches it. One capture per gateway, not per harness: the same container
        # answers every harness in this loop.
        loaded_config = configcapture.capture_safe(
            gateway_id, endpoint=endpoint, raw_dir=RESULTS / "raw",
            env_file=ROOT / ".env", log=print)

        try:
            for harness_id in harness_ids:
                adapter = ADAPTERS[harness_id]()
                started = record.utc_now()
                rid = record.run_id(gateway_id, harness_id, started)
                raw_dir = RESULTS / "raw" / rid
                ctx = Context(
                    gateway_id=gateway_id,
                    endpoint=endpoint,
                    mcp_url=gateways.mcp_url(gateway_id, endpoint),
                    workdir=ROOT,
                    raw_dir=raw_dir,
                    timeout=args.harness_timeout,
                    extra_args=args.extra_arg or [],
                )
                if not ready:
                    result_rows = [{
                        "test_id": f"{harness_id.upper()}-GATEWAY-001",
                        "test_name": "Gateway not reachable",
                        "group": None,
                        "result": "not-run",
                        "severity": None,
                        "duration_ms": None,
                        "evidence": {
                            "detail": up_detail,
                            "request": None, "response": None,
                            "raw_log_path": None,
                            "source": gw["docs"],
                        },
                    }]
                    res = type("R", (), {})()
                    res.rows, res.run_status, res.blocked_reason = result_rows, "not-run", up_detail
                    res.notes, res.command, res.version = [], None, None
                else:
                    res = adapter.run(ctx)

                rec = record.build(
                    gateway_id=gateway_id,
                    harness_id=harness_id,
                    harness_name=adapter.name,
                    adapter=f"runner.adapters.{harness_id.replace('-', '_')}",
                    invocation_status=adapter.invocation_status,
                    harness_version=res.version,
                    harness_source=adapter.source,
                    rows=res.rows,
                    run_status=res.run_status,
                    started_at=started,
                    finished_at=record.utc_now(),
                    command=res.command,
                    notes=res.notes,
                    blocked_reason=res.blocked_reason,
                    endpoint=endpoint,
                    boot_seconds=boot_seconds,
                    readiness_timeout=None if args.no_up else ready_timeout,
                    loaded_config=loaded_config,
                )
                path = record.write(rec, RESULTS)
                written.append(path)
                print(
                    f"[{gateway_id}/{harness_id}] {res.run_status}: "
                    f"{rec['summary']['pass']} pass, {rec['summary']['fail']} fail, "
                    f"{rec['summary']['error']} error, {rec['summary']['not_run']} not-run -> {path.name}",
                    flush=True,
                )
        finally:
            if not args.no_up and not args.keep_up:
                _bring_down(gateway_id)
        # The quotable summary: a reader should be able to put the captured
        # configuration in a report without opening the JSON.
        print(configcapture.render_summary(loaded_config), flush=True)

    if written:
        index = record.build_index(RESULTS)
        print(f"index written: {index.relative_to(ROOT)}")
    else:
        print("no records written", file=sys.stderr)
        return 1
    return 0


def cmd_list(_args) -> int:
    print("gateways:")
    for gid, gw in gateways.GATEWAYS.items():
        mark = "  <- POSITIVE CONTROL, not a measurement" if gw.get("control") else ""
        print(f"  {gid:28} {gw['image']:40} endpoint {gw['endpoint']:22} mcp {gw['mcp_path']} "
              f"({gw['mcp_path_status']}){mark}")
    print("\nharnesses:")
    for hid, cls in ADAPTERS.items():
        inst = cls()
        print(f"  {hid:22} {inst.name:14} invocation: {inst.invocation_status}")
    return 0


def cmd_index(_args) -> int:
    path = record.build_index(RESULTS)
    print(path.relative_to(ROOT))
    return 0


def cmd_validate(args) -> int:
    if args.paths:
        paths = [Path(p) for p in args.paths]
    else:
        # Control records are validated too: they are written by the same builder and
        # the same schema, and a control record that did not validate would be a hole
        # in exactly the file whose job is to be trustworthy.
        paths = sorted(RESULTS.glob("*.json")) + sorted(RESULTS_CONTROL.glob("*.json"))
    paths = [p for p in paths if p.name != "index.json"]
    if not paths:
        print("no result files to validate")
        return 0
    bad = 0
    for path in paths:
        errors = validate_file(path)
        if errors:
            bad += 1
            for err in errors:
                print(err)
        else:
            print(f"ok   {path.name}")
    return 1 if bad else 0


def cmd_scorecard(args) -> int:
    from runner.scorecard_build import build

    out = Path(args.out) if args.out else ROOT / "dist" / "index.html"
    path = build(RESULTS, out)
    print(f"scorecard written: {path}")
    return 0


def cmd_tests_list(args) -> int:
    defs, problems = pilot.validate_definitions()
    for problem in problems:
        print(f"definition problem: {problem}", file=sys.stderr)
    if problems:
        return 1
    if args.json:
        out = []
        # --gateway narrows this view like the text one does; without it the four
        # measured gateways are listed, never a control.
        json_targets = [args.gateway] if args.gateway else gateways.GATEWAY_IDS
        for defn in defs:
            for gateway_id in json_targets:
                state, reason = pilot.executability(defn, gateway_id)
                out.append({"test_id": defn["id"], "name": defn["name"],
                            "executor": defn["executor"], "gateway": gateway_id,
                            "state": state, "reason": reason,
                            "requires": pilot.requirements(defn, gateway_id),
                            "extra_checks": [c.get("test_id") or c.get("script")
                                             for c in pilot.extra_checks(defn, gateway_id)]})
        print(json.dumps(out, indent=2))
        return 0
    print(f"{len(defs)} pilot tests in tests/definitions/")
    targets = [args.gateway] if args.gateway else gateways.GATEWAY_IDS
    for gateway_id in targets:
        print(f"\n{gateway_id}")
        print(pilot.render_table(defs, gateway_id))
    print("\nstate: ready = can execute here and now · blocked = needs something (reason shown) "
          "· na = the gateway has no such mechanism (recorded as skip, never pass)")
    return 0


def cmd_tests_validate(args) -> int:
    defs, problems = pilot.validate_definitions()
    for problem in problems:
        print(f"problem: {problem}")
    if not problems:
        print(f"ok   {len(defs)} definitions validate against tests/schema/test-definition.schema.json")
        if pilot.policy_schema_available():
            print("ok   every generated policy parses under mcp-attest's own policy schema")
        else:
            print("note mcp-attest is not installed here, so the generated policies were not "
                  "checked against its schema (pip install mcp-attest)")
    return 1 if problems else 0


def cmd_tests_run(args) -> int:
    targets = gateways.GATEWAY_IDS if args.all else [args.gateway]
    written: list[Path] = []
    for gateway_id in targets:
        gw = gateways.get(gateway_id)
        control = gateways.control_block(gateway_id)
        if control:
            print("=" * 78)
            print(gateways.control_banner(control))
            print(f"  enforcement point: {control.get('enforcement_point')}")
            print(f"  refusing exactly:  {', '.join(control.get('deny_tools') or [])}")
            print(f"  predicted:          " + ", ".join(
                f"{k} -> {v}" for k, v in (control.get("expected") or {}).items()))
            print(f"  record goes to:     {RESULTS_CONTROL.relative_to(ROOT)}/ (never indexed)")
            print("  this run proves the harness can record a pass when a call is refused by")
            print("  policy. It says nothing about "
                  + ("any gateway." if gateways.control_target(control) is None else "the gateway.")
                  + " See NOTES-positive-control.md.")
            print("=" * 78, flush=True)
        endpoint = args.endpoint or gw["endpoint"]
        ready, detail = True, "assumed running (--no-up)"
        boot_seconds = None
        # Defined here, not only in cmd_run: this path reads it for the compose
        # fallback state and passed it to _bring_up, and in the p08-p10 tree the
        # name was never bound on this path, so `tests run` raised NameError before
        # the first test whenever it started the profile itself.
        up_state: dict = {}
        ready_timeout = _readiness_timeout(gw, args.timeout)
        if not args.no_up:
            print(f"[{gateway_id}] starting profile {gw['profile']} ...", flush=True)
            ready, detail, boot_seconds = _bring_up(gateway_id, ready_timeout, print, up_state)
            print(f"[{gateway_id}] {detail}"
                  + (f" (ready in {boot_seconds}s of a {ready_timeout:g}s window)" if boot_seconds else ""),
                  flush=True)
        # Before the tests run, and after readiness, so the container exists: this is
        # the capture that makes a failed authorization row tell two causes apart.
        # capture_safe never raises; a capture that fails is a gap in the record.
        loaded_config = configcapture.capture_safe(
            gateway_id, endpoint=endpoint, raw_dir=RESULTS / "raw",
            env_file=ROOT / ".env", log=print)
        try:
            rec = pilot.run_gateway(
                gateway_id, endpoint=endpoint, results_dir=RESULTS, ready=ready,
                up_detail=detail, selected=args.test, timeout=args.harness_timeout,
                boot_seconds=boot_seconds, db_state=up_state.get("db"),
                readiness_timeout=None if args.no_up else ready_timeout,
                loaded_config=loaded_config)
        finally:
            if not args.no_up and not args.keep_up:
                _bring_down(gateway_id)
        out_dir = RESULTS_CONTROL if control else RESULTS
        path = record.write(rec, out_dir)
        written.append(path)
        label = f"{gateway_id}/pilot-control" if control else f"{gateway_id}/pilot"
        print(f"[{label}] {rec['run']['run_status']}: {pilot.summary_line(rec)} -> {path.name}")
        for row in rec["results"]:
            print(f"    {row['test_id']}  {row['result']:8} {row['test_name']}")
        if control:
            about = ("any gateway" if gateways.control_target(control) is None
                     else "the gateway")
            print(f"POSITIVE CONTROL: this record is {path.relative_to(ROOT)}, is not in "
                  f"results/index.json, and is not a result about {about}.", flush=True)
        print(configcapture.render_summary(rec.get("loaded_config") or {}), flush=True)

    if not written:
        print("no records written", file=sys.stderr)
        return 1
    index = record.build_index(RESULTS)
    print(f"index written: {index.relative_to(ROOT)}")
    return 0


def cmd_control(args) -> int:
    """The positive control: what it is, and the self-test for its Docker-free parts."""
    from runner import control as positive_control

    if args.selftest:
        return positive_control.run()
    print(positive_control.describe())
    return 0


def cmd_config(args) -> int:
    """Capture a live gateway's loaded configuration on its own.

    This exists so the capture can be checked without a six-second test run behind
    it: point it at a gateway that is already up, read the summary, and only then
    believe the block that a full run would write. `--selftest` runs the capture
    against hand-written fixtures instead, which is all that is possible where
    there is no Docker daemon.
    """
    if args.selftest:
        from runner import configcapture_selftest

        return configcapture_selftest.run()

    targets = gateways.GATEWAY_IDS if args.all else [args.gateway]
    written: list[Path] = []
    unavailable: list[str] = []
    for gateway_id in targets:
        gw = gateways.get(gateway_id)
        endpoint = args.endpoint or gw["endpoint"]
        block = configcapture.capture_safe(
            gateway_id, endpoint=endpoint, raw_dir=RESULTS / "raw",
            env_file=ROOT / ".env", log=None)
        if not args.quiet:
            print(configcapture.render_summary(block))
        if args.json:
            print(json.dumps(block, indent=2, sort_keys=False))
        if args.out:
            out = Path(args.out)
            if len(targets) > 1:
                out.mkdir(parents=True, exist_ok=True)
                out = out / f"loaded-config-{gateway_id}.json"
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(block, indent=2, sort_keys=False) + "\n", encoding="utf-8")
            written.append(out)
        # A capture that could not read the container is reported as such, and the
        # exit code says so: 2, not 1, because nothing about the gateway is known
        # to be wrong - the capture simply could not look.
        if block.get("status") == "unavailable":
            unavailable.append(f"{gateway_id}: {block.get('reason')}")
    if written:
        print(f"written: {', '.join(str(w) for w in written)}")
    if unavailable and not args.allow_unavailable:
        for line in unavailable:
            print(f"capture unavailable: {line}", file=sys.stderr)
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python3 -m runner", description="MCP Gateway Scorecard runner")
    p.add_argument("--version", action="version", version=f"scorecard runner {SCHEMA_VERSION}")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run a harness against a gateway and write a result record")
    run.add_argument("--gateway", choices=gateways.GATEWAY_IDS)
    run.add_argument("--all", action="store_true", help="every gateway, in turn")
    run.add_argument("--harness", action="append", default=None, choices=list(ADAPTERS) + ["all"],
                     help="harness to run (default: all)")
    run.add_argument("--no-up", action="store_true", help="do not start or stop compose; use a running gateway")
    run.add_argument("--keep-up", action="store_true", help="leave the gateway running afterwards")
    run.add_argument("--endpoint", help="override the gateway base URL")
    run.add_argument("--timeout", type=float, default=None,
                     help="readiness timeout in seconds (default: the profile's, 180 s unless it "
                          "declares its own)")
    run.add_argument("--harness-timeout", type=float, default=900.0, help="harness timeout in seconds")
    run.add_argument("--extra-arg", action="append", help="extra argument passed to the harness binary")
    run.set_defaults(func=cmd_run)

    sub.add_parser("list", help="show gateways and harness adapters").set_defaults(func=cmd_list)
    sub.add_parser("index", help="rebuild results/index.json").set_defaults(func=cmd_index)

    val = sub.add_parser("validate", help="validate result files against the schema")
    val.add_argument("paths", nargs="*")
    val.set_defaults(func=cmd_validate)

    sc = sub.add_parser("scorecard", help="build the standalone scorecard page")
    sc.add_argument("--out", help="output path (default dist/index.html)")
    sc.set_defaults(func=cmd_scorecard)

    ctl = sub.add_parser(
        "control", help="the positive control for the pilot harness: what it is, and its self-test")
    ctl.add_argument("--selftest", action="store_true",
                     help="check the interceptor and the control record against fixtures; no Docker, "
                          "no gateway, no network")
    ctl.set_defaults(func=cmd_control)

    cfg = sub.add_parser(
        "config", help="capture what a running gateway actually loaded, on its own")
    cfg.add_argument("--gateway", choices=gateways.GATEWAY_IDS)
    cfg.add_argument("--all", action="store_true", help="every gateway, in turn")
    cfg.add_argument("--endpoint", help="override the gateway base URL")
    cfg.add_argument("--json", action="store_true", help="print the block as JSON")
    cfg.add_argument("--out", help="write the block here (a directory when --all)")
    cfg.add_argument("--quiet", action="store_true", help="only what --json or --out produce")
    cfg.add_argument("--selftest", action="store_true",
                     help="run the capture against tests/fixtures/config-capture; no gateway, no Docker")
    cfg.add_argument("--allow-unavailable", action="store_true",
                     help="exit 0 even when the capture could not read the container")
    cfg.set_defaults(func=cmd_config)

    tests = sub.add_parser("tests", help="the twelve pilot tests from the claims matrix shortlist")
    tsub = tests.add_subparsers(dest="tests_command", required=True)

    tl = tsub.add_parser("list", help="the twelve tests, what each needs, and whether it can run here")
    tl.add_argument("--gateway", choices=gateways.RUNNABLE_IDS,
                    help="one gateway (default: all four; the control is listed only when named)")
    tl.add_argument("--json", action="store_true")
    tl.set_defaults(func=cmd_tests_list)

    tv = tsub.add_parser("validate", help="validate every definition against the definition schema")
    tv.set_defaults(func=cmd_tests_validate)

    tr = tsub.add_parser("run", help="run the pilot suite against a gateway and write a result record")
    tr.add_argument("--gateway", choices=gateways.RUNNABLE_IDS,
                    help="a measured gateway, or docker-mcp-gateway-control for the positive control")
    tr.add_argument("--all", action="store_true", help="every gateway, in turn")
    tr.add_argument("--test", action="append", default=None,
                    help="run only these test ids (repeatable), e.g. --test P04")
    tr.add_argument("--no-up", action="store_true", help="do not start or stop compose")
    tr.add_argument("--keep-up", action="store_true", help="leave the gateway running afterwards")
    tr.add_argument("--endpoint", help="override the gateway base URL")
    tr.add_argument("--timeout", type=float, default=None,
                    help="readiness timeout in seconds (default: the profile's, 180 s unless it "
                         "declares its own)")
    tr.add_argument("--harness-timeout", type=float, default=900.0,
                    help="per-test timeout in seconds")
    tr.set_defaults(func=cmd_tests_run)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "run" and not args.all and not args.gateway:
        print("pass --gateway <id> or --all", file=sys.stderr)
        return 2
    if args.command == "tests" and args.tests_command == "run" and not args.all and not args.gateway:
        print("pass --gateway <id> or --all", file=sys.stderr)
        return 2
    if args.command == "config" and not args.selftest and not args.all and not args.gateway:
        print("pass --gateway <id>, --all, or --selftest", file=sys.stderr)
        return 2
    return args.func(args)
