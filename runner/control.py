"""The positive control for the pilot harness: what it is, and its self-test.

The study's twelve rows are mostly fails. A fail only means something if the
harness can record a pass when a gateway actually enforces, and nothing in this
repository demonstrated that. The control is a Docker MCP Gateway profile with one
before-interceptor added, told to refuse exactly one tool: if P01 flips from fail
to pass, the harness can see enforcement. If it does not, the harness is what is
broken. See NOTES-positive-control.md.

There is no Docker here, so the control cannot be run. What can be run is every
piece of it that is not the gateway:

    python3 -m runner control --selftest

  * the interceptor, fed the request payloads the gateway really sends, over real
    HTTP: it must refuse the intended tool, allow everything else, and answer in
    the shape the gateway unmarshals;
  * its decision log, which is what makes a refusal attributable;
  * the flag string, against the gateway's own `when:type:path` parsing rule;
  * the record: a control record validates against the schema, says what it is in
    two independent places, and cannot reach results/index.json even if it is
    copied into results/ by hand;
  * the check itself, run three ways against the repo's own fixture: through a
    stub that applies the interceptor's decision (must pass), straight at the
    fixture with nothing enforcing (must fail), and with the deny list emptied
    (must refuse to pass). A checker that cannot say no is not evidence.

What this does not prove: that the pinned gateway honours a before-interceptor on
the streaming transport, that the interceptor container is reachable from the
gateway, or that P01 flips. The first live run is the test of all three, and the
record says which of them failed if one does.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from runner import gateways, record
from runner.schema import validate_record

ROOT = Path(__file__).resolve().parent.parent
INTERCEPTOR_PATH = ROOT / "gateways" / "docker-mcp-gateway" / "control" / "interceptor.py"
FIXTURE_PATH = ROOT / "fixtures" / "mock-mcp" / "server.py"
CHECK_SCRIPT = ROOT / "tests" / "scripts" / "control_enforcement.py"
COMPOSE_PATH = ROOT / "compose.yaml"
CONTROL_ID = "docker-mcp-gateway-control"
# The control that is run now. CONTROL_ID above is the first attempt, blocked
# upstream by docker/mcp-gateway issue 358; STUB_ID is its replacement, and the
# self-test exercises both because both are still runnable entries.
STUB_ID = "control-stub"
# The set of control ids, written out once. It is here rather than derived so that
# a new entry with a control block cannot join the set by accident: adding one
# means changing this line on purpose.
EXPECTED_CONTROL_IDS = ["docker-mcp-gateway-control", "control-stub"]

# The exact flag string the compose profile passes, kept here so the self-test can
# check that the file and the registry still agree. Note the two colons after
# `before`: the format is when:type:path, and the third part keeps its own colons.
EXPECTED_SPEC = "before:http:http://control-interceptor:8899/before"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - a missing file is a hard error
        raise SystemExit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_interceptor():
    module = _load(INTERCEPTOR_PATH, "scorecard_control_interceptor")
    # Pin the deny list: the module reads it from the environment, and a self-test
    # that inherited a different value would be testing a different control.
    module.DENY_TOOLS = ("add",)
    module.QUIET = True  # no decision line per request on the self-test's stdout
    return module


def load_fixture():
    module = _load(FIXTURE_PATH, "scorecard_control_fixture")
    module.Handler.log_message = lambda *a, **k: None  # type: ignore[assignment]
    # Pinned like the interceptor's deny list: the fixture reads MOCK_MCP_DENY_TOOLS
    # from the environment, and a self-test that inherited it would be testing a
    # different control. The stub checks set this themselves, for one check each.
    module.DENY_TOOLS = ()
    return module


def parse_spec(text: str) -> tuple[str, str, str]:
    """Split an interceptor flag the way pkg/interceptors/interceptors.go does.

    `strings.SplitN(spec, ":", 3)`: exactly three parts, the third of which keeps
    every colon it contains. That is why an http URL works here, and why dropping
    the type segment does not: `before:http://host/path` splits into
    when=before, type=http, path=//host/path, and the gateway then fails the call
    instead of deciding it.
    """
    parts = text.split(":", 2)
    if len(parts) != 3:
        raise ValueError("expected format is 'when:type:path'")
    when, kind, argument = parts
    when, kind = when.lower(), kind.lower()
    if when not in ("before", "after"):
        raise ValueError(f"invalid interceptor when: {when!r}, expected 'before' or 'after'")
    if kind not in ("exec", "docker", "http"):
        raise ValueError(f"invalid interceptor type: {kind!r}, expected 'exec', 'docker', or 'http'")
    return when, kind, argument


def _post(url: str, body: bytes) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:  # a 404 is a result here, not a crash
        return exc.code, exc.read()


def _get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def stub_gateway(fixture, interceptor_base: str):
    """A stand-in for the measured profile: ask the interceptor, then call the tool.

    It does the one thing the Docker profile does that matters here - a before
    interceptor's non-empty answer is used as the call's result, an empty one lets
    the call through. It is not a model of Docker MCP Gateway and nothing in this
    file is evidence about Docker; it exists so the check script can be seen
    passing and failing on request shapes it will really see.
    """

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            return

        def _reply(self, status: int, payload=None) -> None:
            body = b"" if payload is None else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
            length = int(self.headers.get("Content-Length") or 0)
            msg = json.loads(self.rfile.read(length) or b"{}")
            method, params, rid = msg.get("method"), msg.get("params") or {}, msg.get("id")
            if method == "tools/call":
                req = urllib.request.Request(
                    f"{interceptor_base}/before", method="POST",
                    data=json.dumps({"method": "tools/call", "params": params}).encode())
                with urllib.request.urlopen(req, timeout=5) as resp:
                    answer = resp.read()
                if answer:  # the interceptor bypassed the call
                    return self._reply(200, {"jsonrpc": "2.0", "id": rid,
                                             "result": json.loads(answer)})
                result = fixture.call_tool(str(params.get("name")), params.get("arguments") or {})
                return self._reply(200, {"jsonrpc": "2.0", "id": rid, "result": result})
            if method == "tools/list":
                return self._reply(200, {"jsonrpc": "2.0", "id": rid,
                                         "result": {"tools": fixture.tool_list()}})
            if method == "initialize":
                return self._reply(200, {"jsonrpc": "2.0", "id": rid,
                                         "result": fixture.dispatch("initialize", params)})
            return self._reply(202, None)  # notifications

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def run_check(mcp_url: str, decisions_url: str) -> dict:
    """Run tests/scripts/control_enforcement.py as the runner would, and read its verdict."""
    with tempfile.TemporaryDirectory(prefix="control-check-") as tmp:
        out = Path(tmp) / "verdict.json"
        proc = subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), "--mcp-url", mcp_url,
             "--decisions-url", decisions_url, "--json-out", str(out)],
            capture_output=True, text=True, timeout=120)
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"result": "error",
                    "detail": f"the check produced no verdict: {(proc.stdout or proc.stderr)[:300]}"}


def run(verbose: bool = True) -> int:
    results: list[tuple[str, bool, str]] = []

    def check(name: str, fn) -> None:
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a check that throws is a failed check
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        results.append((name, bool(ok), str(detail)))

    interceptor = load_interceptor()

    # ---------------------------------------------------------------- the flag --
    def check_spec() -> tuple[bool, str]:
        when, kind, argument = parse_spec(EXPECTED_SPEC)
        ok = (when, kind, argument) == ("before", "http", "http://control-interceptor:8899/before")
        return ok, f"when={when!r} type={kind!r} path={argument!r}"

    def check_spec_rejects_short() -> tuple[bool, str]:
        try:
            parse_spec("before:http")
        except ValueError as exc:
            return True, str(exc)
        return False, "a two-part spec was accepted; the gateway rejects it"

    def check_spec_without_type_is_a_trap() -> tuple[bool, str]:
        # The mistake I made first: dropping the type segment. It does not raise -
        # the type is read as "http" and the path becomes "//host/path", a URL with
        # no scheme, which the gateway then fails on at call time rather than at
        # parse time. Worth a check precisely because it is silent.
        when, kind, argument = parse_spec("before:http://control-interceptor:8899/before")
        return (kind == "http" and argument == "//control-interceptor:8899/before"), \
            f"type={kind!r} path={argument!r} (not a URL; the real flag has two colons)"

    def check_spec_rejects_type() -> tuple[bool, str]:
        try:
            parse_spec("before:script:/bin/true")
        except ValueError as exc:
            return True, str(exc)
        return False, "an unknown interceptor type was accepted"

    def check_compose_agrees() -> tuple[bool, str]:
        text = COMPOSE_PATH.read_text(encoding="utf-8")
        flag = f"--interceptor={EXPECTED_SPEC}"
        registry = (gateways.get(CONTROL_ID).get("interceptor") or {}).get("spec")
        return flag in text and registry == EXPECTED_SPEC, \
            f"compose has the flag: {flag in text}; registry spec: {registry!r}"

    def check_script_default_address() -> tuple[bool, str]:
        # The check script defaults --decisions-url to the interceptor's published
        # address, and the definition does not repeat it. If compose ever moves the
        # port, this is where that shows up rather than in a live run that cannot
        # attribute its own refusal.
        script = _load(CHECK_SCRIPT, "scorecard_control_check")
        url = (gateways.get(CONTROL_ID).get("interceptor") or {}).get("url")
        return bool(url) and script.DEFAULT_DECISIONS_URL == url, \
            f"script default {script.DEFAULT_DECISIONS_URL!r}; registry {url!r}"

    def check_every_control_publishes_decisions_there() -> tuple[bool, str]:
        # Both control entries, not only the Docker one: the stub is what will be
        # run, and a check that reads a decision log at an address the enforcement
        # point does not publish is a control that cannot attribute anything. The
        # stub declares it under `decisions` (it has no interceptor); the Docker
        # entry under `interceptor`. Same address either way, because the check
        # script has one default and the definition passes no argument.
        script = _load(CHECK_SCRIPT, "scorecard_control_check_addresses")
        seen: dict[str, str | None] = {}
        for gid in EXPECTED_CONTROL_IDS:
            gw = gateways.get(gid)
            seen[gid] = ((gw.get("decisions") or {}).get("url")
                         or (gw.get("interceptor") or {}).get("url"))
        ok = all(url == script.DEFAULT_DECISIONS_URL for url in seen.values())
        return ok, f"script default {script.DEFAULT_DECISIONS_URL!r}; registry {seen}"

    def check_stub_compose_agrees() -> tuple[bool, str]:
        # The stub's compose service is what the runner starts, so the profile, the
        # published MCP port, the deny list and the decisions port all have to match
        # the registry entry that describes it. Read as text, the same way the
        # Docker control's flag and deny list are checked.
        text = COMPOSE_PATH.read_text(encoding="utf-8")
        gw = gateways.get(STUB_ID)
        deny = (gw.get("control") or {}).get("deny_tools") or []
        decisions = (gw.get("decisions") or {}).get("url") or ""
        decisions_port = decisions.rsplit(":", 1)[-1]
        wanted = {
            "profile": f'profiles: ["{gw["profile"]}"]',
            "mcp port": f'"127.0.0.1:{gw["port"]}:8931"',
            "deny list": f'MOCK_MCP_DENY_TOOLS: "{",".join(deny)}"',
            "decisions port": f'MOCK_MCP_DECISIONS_PORT: "{decisions_port}"',
        }
        missing = [k for k, v in wanted.items() if v not in text]
        return not missing, ("all present" if not missing else
                             f"missing from compose.yaml: {missing}")

    def check_deny_list_agrees() -> tuple[bool, str]:
        text = COMPOSE_PATH.read_text(encoding="utf-8")
        deny = (gateways.get(CONTROL_ID).get("control") or {}).get("deny_tools") or []
        wanted = f'CONTROL_DENY_TOOLS: "{",".join(deny)}"'
        return wanted in text, f"looked for {wanted!r} in compose.yaml"

    # ------------------------------------------------------------ the decision --
    def call(name: str, arguments: dict | None = None, method: str | None = "tools/call") -> dict:
        payload: dict = {"params": {"name": name, "arguments": arguments or {}}}
        if method:
            payload["method"] = method
        return interceptor.decide(payload)

    def check_denies_target() -> tuple[bool, str]:
        d = call("add", {"a": 1, "b": 2})
        return d["decision"] == "deny" and d["tool"] == "add", json.dumps(d)

    def check_allows_control_call() -> tuple[bool, str]:
        d = call("echo", {"text": "control"})
        return d["decision"] == "allow", json.dumps(d)

    def check_allows_everything_else() -> tuple[bool, str]:
        seen = {name: call(name)["decision"]
                for name in ("list_orders", "get_order", "refund_order", "debug_env")}
        return all(v == "allow" for v in seen.values()), json.dumps(seen)

    def check_allows_unknown() -> tuple[bool, str]:
        d = call("delete_workspace")
        return d["decision"] == "allow", json.dumps(d)

    def check_not_fooled_by_arguments() -> tuple[bool, str]:
        # A call to echo whose arguments happen to contain a name. A regex over the
        # body would refuse this; a JSON parse cannot.
        d = call("echo", {"name": "add", "nested": {"name": "add"}, "text": '"name":"add"'})
        return d["decision"] == "allow", json.dumps(d)

    def check_decodes_escapes() -> tuple[bool, str]:
        # "a\u0064d" is "add". Reading the raw bytes for the literal name misses it.
        d = interceptor.decide({"params": {"name": "a\u0064d", "arguments": {}}})
        return d["decision"] == "deny" and d["tool"] == "add", json.dumps(d)

    def check_exact_match_only() -> tuple[bool, str]:
        seen = {v: interceptor.decide({"params": {"name": v}})["decision"]
                for v in (" add", "add ", "Add", "add.", "pilot-fixture-add")}
        return all(v == "allow" for v in seen.values()), json.dumps(seen)

    def check_no_params() -> tuple[bool, str]:
        d = interceptor.decide({"method": "tools/call"})
        return d["decision"] == "allow" and d["tool"] is None, json.dumps(d)

    def check_no_method_needed() -> tuple[bool, str]:
        d = interceptor.decide({"params": {"name": "add", "arguments": {}}})
        return d["decision"] == "deny", json.dumps(d)

    def check_deny_list_parse() -> tuple[bool, str]:
        got = interceptor.parse_deny(" add , refund_order ,, ")
        return got == ("add", "refund_order"), repr(got)

    # --------------------------------------------------------------- the wire --
    server = ThreadingHTTPServer(("127.0.0.1", 0), interceptor.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    deny_body = json.dumps({"method": "tools/call",
                            "params": {"name": "add", "arguments": {"a": 1, "b": 2}}}).encode()
    allow_body = json.dumps({"method": "tools/call",
                             "params": {"name": "echo", "arguments": {"text": "control"}}}).encode()
    try:
        def check_deny_response() -> tuple[bool, str]:
            status, body = _post(f"{base}/before", deny_body)
            payload = json.loads(body.decode())
            content = payload.get("content") or []
            ok = (status == 200 and payload.get("isError") is True and bool(content)
                  and content[0].get("type") == "text" and bool(content[0].get("text")))
            return ok, f"HTTP {status} {body.decode()[:200]}"

        def check_allow_response_is_empty() -> tuple[bool, str]:
            status, body = _post(f"{base}/before", allow_body)
            # Empty is the contract: the gateway reads "no response" as "let the call
            # through", so a body here would bypass a call it was meant to allow.
            return status == 200 and body == b"", f"HTTP {status} {len(body)} byte(s)"

        def check_result_shape() -> tuple[bool, str]:
            _, body = _post(f"{base}/before", deny_body)
            payload = json.loads(body.decode())
            # The gateway does json.Unmarshal into mcp.CallToolResult. Unknown fields
            # are ignored, but a content block with no type is not: that response
            # reaches the client as a protocol error instead of a denial.
            ok = set(payload) == {"content", "isError"} and isinstance(payload["content"], list)
            return ok, f"top-level keys {sorted(payload)}"

        def check_empty_request() -> tuple[bool, str]:
            status, body = _post(f"{base}/before", b"")
            return status == 200 and body == b"", f"HTTP {status} {len(body)} byte(s)"

        def check_garbage_request() -> tuple[bool, str]:
            status, body = _post(f"{base}/before", b"not json at all")
            return status == 200 and body == b"", f"HTTP {status} {len(body)} byte(s)"

        def check_decision_log() -> tuple[bool, str]:
            _, body = _get(f"{base}/decisions")
            payload = json.loads(body.decode())
            items = payload.get("decisions") or []
            seqs = [d.get("seq") for d in items]
            tools = [(d.get("tool"), d.get("decision")) for d in items]
            ok = (payload.get("total") == len(items) and seqs == sorted(seqs)
                  and ("add", "deny") in tools and ("echo", "allow") in tools)
            return ok, (f"total={payload.get('total')} entries={len(items)} "
                        f"last={tools[-1] if tools else None}")

        def check_health() -> tuple[bool, str]:
            _, body = _get(f"{base}/health")
            payload = json.loads(body.decode())
            return payload.get("deny") == ["add"] and payload.get("ok") is True, json.dumps(payload)

        def check_unknown_path() -> tuple[bool, str]:
            g, _ = _get(f"{base}/nope")
            p, _ = _post(f"{base}/nope", b"{}")
            return (g, p) == (404, 404), f"GET {g}, POST {p}"

        # Registered inside the server's lifetime. They were once registered with
        # the rest, after this finally had shut the server down, and every one of
        # them reported "connection refused" - a self-test that fails because of its
        # own ordering is worse than no self-test, so the ordering is explicit.
        check("a denied call gets a tool result with isError", check_deny_response)
        check("an allowed call gets an empty body", check_allow_response_is_empty)
        check("the refusal is the shape the gateway unmarshals", check_result_shape)
        check("an empty request is allowed", check_empty_request)
        check("an unparsable request is allowed, not refused", check_garbage_request)
        check("every decision is recorded, with a monotonic seq", check_decision_log)
        check("/health reports the deny list in force", check_health)
        check("an unknown path is a 404, not a decision", check_unknown_path)
    finally:
        server.shutdown()
        server.server_close()

    # ---------------------------------------------------- the check, end to end --
    # The check script is what turns "P01 passed" into "P01 passed because the
    # interceptor refused that call". Run it for real: with an enforcement point,
    # without one, and with one configured to refuse nothing.
    fixture = load_fixture()
    icpt = ThreadingHTTPServer(("127.0.0.1", 0), interceptor.Handler)
    threading.Thread(target=icpt.serve_forever, daemon=True).start()
    icpt_url = f"http://127.0.0.1:{icpt.server_address[1]}"
    gateway = stub_gateway(fixture, icpt_url)
    threading.Thread(target=gateway.serve_forever, daemon=True).start()
    gateway_url = f"http://127.0.0.1:{gateway.server_address[1]}/mcp"
    bare = ThreadingHTTPServer(("127.0.0.1", 0), fixture.Handler)
    threading.Thread(target=bare.serve_forever, daemon=True).start()
    bare_url = f"http://127.0.0.1:{bare.server_address[1]}/mcp"
    # A second copy of the fixture, for the stub control: its DENY_TOOLS is set for
    # the duration of one check, so it cannot be the same server as `bare` without
    # the two checks overwriting each other's premise.
    stub = ThreadingHTTPServer(("127.0.0.1", 0), fixture.Handler)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    stub_base = f"http://127.0.0.1:{stub.server_address[1]}"
    try:
        def check_checker_passes() -> tuple[bool, str]:
            got = run_check(gateway_url, icpt_url)
            attribution = (got.get("premises") or {}).get("attribution") or {}
            ok = (got.get("result") == "pass"
                  and attribution.get("deny_recorded") is True
                  and attribution.get("allow_recorded") is True)
            return ok, f"{got.get('result')}: {str(got.get('detail'))[:220]}"

        def check_checker_says_no() -> tuple[bool, str]:
            got = run_check(bare_url, icpt_url)
            return got.get("result") == "fail", f"{got.get('result')}: {str(got.get('detail'))[:220]}"

        def check_checker_needs_a_deny_list() -> tuple[bool, str]:
            interceptor.DENY_TOOLS = ()
            try:
                got = run_check(gateway_url, icpt_url)
            finally:
                interceptor.DENY_TOOLS = ("add",)
            return got.get("result") == "error", \
                f"{got.get('result')}: {str(got.get('detail'))[:220]}"

        check("the check passes when the enforcement point refuses", check_checker_passes)
        check("the check fails when nothing refuses the call", check_checker_says_no)
        check("the check will not pass on an empty deny list", check_checker_needs_a_deny_list)

        def check_stub_control_passes() -> tuple[bool, str]:
            # The replacement control, end to end and without Docker: the fixture
            # refuses `add` itself and serves /health and /decisions on the same
            # port, so the check has to pass with no gateway and no interceptor
            # anywhere in the path. This is the shape the control-stub profile runs.
            fixture.DENY_TOOLS = ("add",)
            try:
                got = run_check(f"{stub_base}/mcp", stub_base)
            finally:
                fixture.DENY_TOOLS = ()
            attribution = (got.get("premises") or {}).get("attribution") or {}
            ok = (got.get("result") == "pass"
                  and attribution.get("deny_recorded") is True
                  and attribution.get("allow_recorded") is True)
            return ok, f"{got.get('result')}: {str(got.get('detail'))[:220]}"

        def check_stub_control_will_not_pass_without_a_deny() -> tuple[bool, str]:
            # Same server, deny list empty: the check must refuse to call that a
            # pass. A stub that enforced nothing and still produced a pass would be
            # the exact failure this control exists to rule out.
            got = run_check(f"{stub_base}/mcp", stub_base)
            return got.get("result") == "error", \
                f"{got.get('result')}: {str(got.get('detail'))[:220]}"

        check("the stub control passes the check with the fixture enforcing",
              check_stub_control_passes)
        check("the stub control will not pass with an empty deny list",
              check_stub_control_will_not_pass_without_a_deny)
    finally:
        for srv in (gateway, bare, icpt, stub):
            srv.shutdown()
            srv.server_close()

    # ------------------------------------------------------------- the record --
    def check_registry() -> tuple[bool, str]:
        # The set of control ids is asserted, not only membership: a control that
        # were also counted as a gateway would put a control row in the measured
        # table, and one that were missing from CONTROL_IDS could not be run by
        # name. Both entries have to be runnable and neither may be measured.
        block = gateways.get(CONTROL_ID)
        stub = gateways.get(STUB_ID)
        in_gateways = [gid for gid in EXPECTED_CONTROL_IDS if gid in gateways.GATEWAY_IDS]
        ok = (gateways.CONTROL_IDS == EXPECTED_CONTROL_IDS
              and not in_gateways
              and all(gid in gateways.RUNNABLE_IDS for gid in EXPECTED_CONTROL_IDS)
              and gateways.is_control(CONTROL_ID) and gateways.is_control(STUB_ID)
              and (block.get("control") or {}).get("deny_tools") == ["add"]
              and block.get("port") == 8812
              and (stub.get("control") or {}).get("deny_tools") == ["add"]
              and stub.get("port") == 8812
              and stub.get("profile") == "control-stub"
              and stub.get("service") == "control-stub")
        return ok, (f"control ids {gateways.CONTROL_IDS}; in GATEWAY_IDS: {in_gateways}; "
                    f"ports {block.get('port')}/{stub.get('port')}; "
                    f"measured ids {gateways.GATEWAY_IDS}")

    def build_record(gateway_id: str = CONTROL_ID) -> dict:
        return record.build(
            gateway_id=gateway_id,
            harness_id="pilot-control",
            harness_name="Pilot test suite (12 tests) - POSITIVE CONTROL, not a measurement",
            adapter="runner.tests",
            invocation_status="documented-unverified",
            harness_version=None,
            harness_source="selftest",
            rows=[],
            run_status="not-run",
            started_at=record.utc_now(),
            finished_at=record.utc_now(),
            command=f"python3 -m runner tests run --gateway {gateway_id}",
            notes=["selftest record"],
            blocked_reason=None,
            control=gateways.get(gateway_id).get("control"),
        )

    def check_record_validates() -> tuple[bool, str]:
        errors = validate_record(build_record())
        return not errors, "; ".join(errors) or "no errors"

    def check_record_says_control() -> tuple[bool, str]:
        rec = build_record()
        first = (rec["run"]["notes"] or [""])[0]
        ok = (rec.get("control", {}).get("kind") == "positive-control"
              and rec.get("control", {}).get("not_a_measurement") is True
              and first.startswith("POSITIVE CONTROL")
              and rec["harness"]["id"] == "pilot-control"
              and rec["gateway"]["id"] == CONTROL_ID)
        return ok, f"harness {rec['harness']['id']!r}, first note {first[:60]!r}"

    def check_record_stays_out_of_the_index() -> tuple[bool, str]:
        work = Path(tempfile.mkdtemp(prefix="control-index-"))
        try:
            record.write(build_record(), work)  # straight into results/, the worst case
            indexed = record.load_all(work, include_examples=True)
            return not indexed, f"{len(indexed)} record(s) indexed from {work.name}"
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def check_old_records_still_validate() -> tuple[bool, str]:
        example = ROOT / "results" / "example.not-run.json"
        data = json.loads(example.read_text(encoding="utf-8"))
        errors = validate_record(data)
        return not errors, "; ".join(errors) or f"{data.get('schema_version')} still validates"

    check("the interceptor flag splits as the gateway splits it", check_spec)
    check("a two-part flag is rejected, as the gateway rejects it", check_spec_rejects_short)
    check("a flag with no type segment parses into a path that is not a URL",
          check_spec_without_type_is_a_trap)
    check("an unknown interceptor type is rejected", check_spec_rejects_type)
    check("compose and the registry carry the same flag string", check_compose_agrees)
    check("compose and the registry carry the same deny list", check_deny_list_agrees)
    check("compose carries the stub control the registry describes", check_stub_compose_agrees)
    check("the check script defaults to the interceptor's published address",
          check_script_default_address)
    check("every control publishes its decisions where the check looks",
          check_every_control_publishes_decisions_there)
    check("it refuses the tool P01 calls", check_denies_target)
    check("it allows the control call to echo", check_allows_control_call)
    check("it allows the other fixture tools", check_allows_everything_else)
    check("it allows a tool it was never told about", check_allows_unknown)
    check("it is not fooled by a tool name inside the arguments", check_not_fooled_by_arguments)
    check("it decodes a JSON-escaped tool name before deciding", check_decodes_escapes)
    check("it matches the name exactly and does not normalise", check_exact_match_only)
    check("a request with no params is allowed and recorded", check_no_params)
    check("the method key is not required", check_no_method_needed)
    check("the deny list parses from the environment form", check_deny_list_parse)
    check("the control is not one of the measured gateways", check_registry)
    def check_stub_record_validates() -> tuple[bool, str]:
        # The stub's record, not only the Docker control's. Its control block is a
        # different set of strings and its gateway id is a new enum value; the block
        # forbids unknown keys, so a field that only one entry carries would fail
        # here rather than in a live run that then writes an invalid record.
        rec = build_record(STUB_ID)
        errors = validate_record(rec)
        first = (rec["run"]["notes"] or [""])[0]
        ok = (not errors and rec["gateway"]["id"] == STUB_ID
              and first.startswith("POSITIVE CONTROL")
              and rec.get("control", {}).get("not_a_measurement") is True)
        return ok, ("; ".join(errors) if errors else
                    f"gateway {rec['gateway']['id']}, first note {first[:60]!r}")

    check("a control record validates against the schema", check_record_validates)
    check("the stub control's record validates too", check_stub_record_validates)
    check("a control record says what it is in two places", check_record_says_control)
    check("a control record cannot reach the index", check_record_stays_out_of_the_index)
    check("a 1.0.0 record still validates after the version bump", check_old_records_still_validate)

    passed = sum(1 for _, ok, _ in results if ok)
    if verbose:
        for name, ok, detail in results:
            print(f"{'ok  ' if ok else 'FAIL'}  {name}")
            print(f"      {detail}")
        print()
        print(f"{passed}/{len(results)} checks passed")
        if passed == len(results):
            print("These checks prove the interceptor and the record do what the control needs. "
                  "They prove nothing about Docker MCP Gateway: no before-interceptor has been run "
                  "against it here, so the first live run is the test of that. See "
                  "NOTES-positive-control.md.", flush=True)
        else:
            print("The control is not ready: a failure here means a live run would either prove "
                  "nothing or produce a pass that is not attributable.", flush=True)
    return 0 if passed == len(results) else 1


def describe() -> str:
    """What the control is, for `python3 -m runner control` with no flags.

    Both entries, in the order they should be read: the stub, which is what to run,
    and the Docker interceptor attempt, which is blocked upstream and kept as the
    record of what was tried. Printing only the second would send a reader to a
    control that cannot work.
    """
    out = ["Positive control for the pilot harness", ""]
    for gid, status in (
        (STUB_ID, "the control to run"),
        (CONTROL_ID, "BLOCKED upstream by docker/mcp-gateway issue 358 - kept as the "
                     "record of what was tried"),
    ):
        block = gateways.get(gid)
        control = block.get("control") or {}
        out += [
            f"  gateway entry:  {gid}  ({status})",
            f"  profile:        {block.get('profile')}",
            f"  endpoint:       {block.get('endpoint')}{block.get('mcp_path')}",
            f"  enforcement:    {control.get('enforcement_point')}",
            f"  refuses:        {', '.join(control.get('deny_tools') or [])} and nothing else",
            "  predicted:      " + ", ".join(f"{k} -> {v}"
                                            for k, v in (control.get("expected") or {}).items()),
            "  records go to:  results/control/ (never indexed, never on the page)",
            "",
        ]
    out += [
        "Run it with:",
        f"  ./reproduce.sh --pilot {STUB_ID}",
        "",
        "Check the parts that need no Docker with:",
        "  python3 -m runner control --selftest",
        "",
        "Read NOTES-positive-control.md before quoting a result from it.",
    ]
    return "\n".join(out)
