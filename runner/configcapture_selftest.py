"""Self-test for runner/configcapture.py.

There is no Docker daemon and no route to a gateway where this repository is
developed, so the capture cannot be exercised against a real container here. What
can be exercised is the code: the inspect parsing, the scrubbing, the probing
chain, the failure paths, and the schema the block has to satisfy. This module
does that against hand-written fixtures in tests/fixtures/config-capture/, through
the same functions a live run calls - the fixture only replaces where the answers
come from.

    python3 -m runner config --selftest

Every check prints one line. A failure exits 1. What this does not prove: that any
gateway answers the way a fixture says it does. That is what the first live run is
for, and the record says so until then.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from runner import configcapture, gateways, record
from runner.schema import validate_record

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "config-capture"

# Every fabricated credential in the fixtures. None of these may appear in a
# captured block: that is the point of the scrubbing, and the check is a literal
# search rather than a re-implementation of the rules.
FIXTURE_SECRETS = (
    "fixture-jwt-secret-2b7f9c41d8e6a05f",
    "fixture-auth-encryption-secret-6d1e4b93",
    "fixture-admin-pw-7a2c5e",
    "fixture-default-pw-3f9b1d",
    "fixture-db-pass-5e8c2a",
    "fixture-upstream-api-key-8f3a1c",
    "fixture-upstream-bearer-9c2e4d",
    "fixture-signature-not-a-real-token-0000000000",
)


class FixtureSources(configcapture.Sources):
    """The live Sources, answering from a fixture instead of from Docker and HTTP.

    Every method here replaces a call that would have gone to the daemon or the
    network. Nothing else about the capture changes: the module under test cannot
    tell the difference, which is what makes this worth running.
    """

    kind = "fixture"

    def __init__(self, root: Path, manifest: dict,
                 overrides: dict[str, bytes] | None = None,
                 env_files: dict[str, dict] | None = None,
                 explode: bool = False) -> None:
        self.root = Path(root)
        self.manifest = manifest
        self.overrides = dict(overrides or {})
        self.env_files = dict(env_files or {})
        self.explode = explode
        self.services = manifest.get("services") or {}
        self.by_container = {v["container_id"]: name for name, v in self.services.items()}
        self.calls: list[str] = []

    # -- docker -------------------------------------------------------------

    def _boom(self, what: str) -> None:
        if self.explode:
            raise RuntimeError(f"fixture: the Docker daemon could not be reached ({what})")

    def compose(self, profile: str, action: str, extra: list[str] | None = None):
        self.calls.append(f"compose {action} {' '.join(extra or [])}")
        self._boom("compose")
        if action == "ps" and extra:
            service = extra[-1]
            entry = self.services.get(service)
            if entry:
                return 0, entry["container_id"] + "\n", ""
            return 1, "", "no such service"
        return 1, "", f"fixture: compose {action} is not modelled"

    def docker(self, args: list[str], timeout: float = 30.0):
        self.calls.append(" ".join(args[:4]))
        self._boom("docker")
        head = args[:2]
        if head == ["docker", "ps"]:
            for token in args:
                if token.startswith("label=com.docker.compose.service="):
                    service = token.split("=", 2)[2]
                    entry = self.services.get(service)
                    if entry:
                        return 0, entry["container_id"], ""
            return 1, "", "fixture: no container for that label"
        if head == ["docker", "inspect"]:
            service = self.by_container.get(args[2])
            entry = self.services.get(service or "")
            if not entry:
                return 1, "", "Error: No such object"
            return 0, (self.root / entry["inspect"]).read_text(encoding="utf-8"), ""
        if args[:3] == ["docker", "image", "inspect"]:
            digests = self.manifest.get("image_digests") or {}
            found = digests.get(args[-1])
            return (0, json.dumps([f"repo/image@{found}"] if found else []), "")
        if head == ["docker", "exec"]:
            container, client = args[2], args[3]
            spec = (self.manifest.get("exec") or {}).get(container, {})
            if client == "cat":
                key = f"{container}:{args[4]}"
                cat = (self.manifest.get("cat") or {}).get(key)
                if cat:
                    return 0, (self.root / cat).read_text(encoding="utf-8"), ""
                return 1, "", "cat: no such file or directory"
            answer = spec.get(client)
            if answer is None:
                return 127, "", f"fixture: no {client} recorded for that container"
            if answer.get("stdout_file"):
                return (answer.get("exit", 0),
                        (self.root / answer["stdout_file"]).read_text(encoding="utf-8"),
                        answer.get("stderr", ""))
            return answer.get("exit", 1), answer.get("stdout", ""), answer.get("stderr", "")
        return 127, "", f"fixture: docker {' '.join(args[1:3])} is not modelled"

    # -- files and http -----------------------------------------------------

    def read_file(self, path: str) -> bytes:
        if path in self.overrides:
            return self.overrides[path]
        mapped = (self.manifest.get("files") or {}).get(path)
        if not mapped:
            raise FileNotFoundError(f"fixture: no file mapped for {path}")
        return (self.root / mapped).read_bytes()

    def http(self, method: str, url: str, *, headers: dict | None = None,
             body: dict | None = None, timeout: float = 8.0):
        self.calls.append(f"{method} {url}")
        answer = (self.manifest.get("http") or {}).get(f"{method} {url}")
        if answer is None:
            return 0, "", {"url": url, "error": "fixture: no response recorded for this URL"}
        status = int(answer.get("status", 0))
        if not status:
            return 0, "", {"url": url, "error": answer.get("error") or "no response"}
        text = answer.get("body_text")
        if text is None and answer.get("body"):
            text = (self.root / answer["body"]).read_text(encoding="utf-8")
        return status, text or "", {"url": url}

    def env_file(self, path) -> dict:
        return dict(self.env_files.get(str(path), {}))


# ------------------------------------------------------------------ helpers --

def _manifest(name: str = "manifest.json") -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _sources(manifest: dict | None = None, **kwargs) -> FixtureSources:
    return FixtureSources(FIXTURES, manifest or _manifest(), **kwargs)


def _capture(gateway_id: str, *, manifest: dict | None = None, raw_dir=None,
             env_files=None, overrides=None, explode=False) -> dict:
    sources = _sources(manifest, overrides=overrides, env_files=env_files, explode=explode)
    return configcapture.capture_safe(gateway_id, sources=sources, raw_dir=raw_dir,
                                      env_file="/fixture/.env")


def _env_file_fixture() -> dict:
    return {"/fixture/.env": {
        "CONTEXTFORGE_ADMIN_EMAIL": "admin@example.com",
        "CONTEXTFORGE_ADMIN_PASSWORD": "fixture-admin-pw-7a2c5e",
    }}


def _endpoint(block: dict, name: str) -> dict:
    for entry in block.get("introspection") or []:
        if entry.get("name") == name:
            return entry
    raise AssertionError(f"no introspection entry named {name!r} in {[e.get('name') for e in block.get('introspection') or []]}")


def _file(block: dict, destination: str) -> dict:
    for entry in block.get("config_files") or []:
        if entry.get("destination") == destination:
            return entry
    raise AssertionError(f"no config_files entry for {destination!r}")


def _expect(condition, message: str) -> None:
    if not condition:
        raise AssertionError(message)


# ------------------------------------------------------------------- checks --

def check_agentgateway_unreachable(raw: Path) -> str:
    """The realistic case: the admin port is loopback-bound and nothing in the
    image can make an HTTP request, so the endpoint is recorded as unavailable."""
    block = _capture("agentgateway", raw_dir=raw)
    _expect(block["status"] == "partial",
            f"expected partial (container and file captured, endpoint not), got {block['status']}")
    _expect(block["mode"] == "fixture", "mode should be fixture")
    container = block["container"]
    _expect(container["status"] == "captured", "container should be captured")
    _expect(container["name"] == "mcp-gateway-scorecard-agentgateway-1",
            f"unexpected container name {container['name']}")
    _expect(container["image"] == "cr.agentgateway.dev/agentgateway:v1.8.1", "image not read")
    _expect(container["image_digest"] ==
            "sha256:8f14e45fceea167a5a36dedd4bea2543e1b7f0e6b4c1d9a7f3e5b2c8d6a4f0e1",
            f"digest not resolved from the image id: {container['image_digest']}")
    _expect(container["cmd"] == ["-f", "/config.yaml"], "cmd not read")
    _expect(container["env"].get("RUST_LOG") == "info", "non-secret env should be kept as-is")
    _expect(container["env_scrubbed"] == [], "agentgateway has no secret env in this fixture")

    entry = _file(block, "/config.yaml")
    _expect(entry["status"] == "captured", "the mounted config file should be captured")
    _expect(entry["route"] == "host-bind", f"expected host-bind, got {entry['route']}")
    _expect(len(entry["redactions"]) >= 2,
            f"expected at least 2 redactions, got {len(entry['redactions'])}: "
            f"{[r.get('key') for r in entry['redactions']]}")
    for secret in ("fixture-upstream-api-key-8f3a1c", "fixture-upstream-bearer-9c2e4d"):
        _expect(secret not in entry["content"], f"{secret} survived the scrubbing")
    _expect("mcp.tool.name" in entry["content"],
            "the authorization rule should survive: scrubbing must not eat the policy")

    endpoint = _endpoint(block, "admin config dump")
    _expect(endpoint["status"] == "unavailable", "the admin endpoint should be unavailable here")
    _expect("loopback" in (endpoint["reason"] or ""),
            f"the loopback reason should be recorded, got {endpoint['reason']}")
    _expect(len(endpoint["attempts"]) >= 5,
            f"every route tried should be listed, got {len(endpoint['attempts'])}")
    return (f"partial as expected; {len(entry['redactions'])} redactions in /config.yaml; "
            f"{len(endpoint['attempts'])} probe attempts recorded")


def check_agentgateway_dump(raw: Path) -> str:
    """The same container, with one way in: docker exec python3 inside it."""
    block = _capture("agentgateway", manifest=_exec_manifest(), raw_dir=raw)
    _expect(block["status"] == "captured",
            f"expected captured once the dump answers, got {block['status']} ({block.get('reason')})")
    endpoint = _endpoint(block, "admin config dump")
    _expect(endpoint["status"] == "captured", f"endpoint not captured: {endpoint['reason']}")
    _expect(endpoint["transport"] == "docker-exec/python3",
            f"expected the docker-exec/python3 route, got {endpoint['transport']}")
    _expect(endpoint["http_status"] == 200, "http_status should be 200")
    _expect(endpoint["body_format"] == "json", "the dump should be stored as JSON")
    body = json.dumps(endpoint["body"])
    for needle in ("jwtAuth", "authorization", "pilot-fixture"):
        _expect(needle in body, f"the stored dump should contain {needle}")
    _expect("introspection-endpoint" in block["sources"], "sources should list the endpoint")
    return f"captured via {endpoint['transport']}, {endpoint['bytes']} B, policies present in the body"


def check_contextforge_with_token(raw: Path) -> str:
    """Env scrubbing, including a password inside a connection URL, plus the RBAC
    role list - this gateway's effective authorization configuration."""
    block = _capture("contextforge", raw_dir=raw, env_files=_env_file_fixture())
    container = block["container"]
    env = container["env"]
    _expect(env.get("JWT_SECRET_KEY") == configcapture.SECRET_MARK, "JWT_SECRET_KEY not scrubbed")
    _expect(env.get("PLATFORM_ADMIN_PASSWORD") == configcapture.SECRET_MARK,
            "PLATFORM_ADMIN_PASSWORD not scrubbed")
    _expect(env.get("DATABASE_URL") ==
            "postgresql+psycopg://postgres:[scrubbed]@contextforge-db:5432/mcp",
            f"DATABASE_URL should keep its shape with the password scrubbed, got {env.get('DATABASE_URL')}")
    # The two false positives that would make the block useless if it scrubbed them.
    _expect(env.get("AUTH_REQUIRED") == "true", "AUTH_REQUIRED is not a secret and must be kept")
    _expect(env.get("JWT_PUBLIC_KEY_PATH") == "/keys/idp-public.pem",
            "a key *path* is not a key and must be kept")
    _expect(env.get("JWT_PRIVATE_KEY_PATH") == "/keys/idp-private.pem",
            "a private key *path* is configuration; the key itself is never read")
    for key in ("JWT_SECRET_KEY", "AUTH_ENCRYPTION_SECRET", "PLATFORM_ADMIN_PASSWORD",
                "DEFAULT_USER_PASSWORD", "DATABASE_URL"):
        _expect(key in container["env_scrubbed"], f"{key} should be listed as scrubbed")

    keys = _file(block, "/keys")
    _expect(keys["status"] == "declined",
            f"the /keys mount holds key material and must be declined, got {keys['status']}")
    _expect("key material" in (keys["reason"] or ""),
            f"the reason for not reading /keys should say what it is, got {keys['reason']}")

    roles = _endpoint(block, "rbac roles")
    _expect(roles["status"] == "captured", f"rbac roles not captured: {roles['reason']}")
    _expect("pilot_executor" in json.dumps(roles["body"]),
            "the role list should carry the pilot's role")
    health = _endpoint(block, "health")
    _expect(health["status"] == "captured" and health["http_status"] == 200, "health not captured")
    _expect(block["status"] == "captured",
            f"expected captured with every endpoint answering, got {block['status']} ({block.get('reason')})")
    return (f"5 env values scrubbed, DATABASE_URL kept with its password removed, "
            f"{len([e for e in block['introspection'] if e['status'] == 'captured'])} endpoints captured")


def check_contextforge_without_credentials(raw: Path) -> str:
    """No .env: the admin endpoints are not-probed with a reason, and the public
    ones are still captured. A gap that says why, not a gap that says nothing."""
    block = _capture("contextforge", raw_dir=raw, env_files={})
    roles = _endpoint(block, "rbac roles")
    _expect(roles["status"] == "not-probed", f"expected not-probed, got {roles['status']}")
    _expect("CONTEXTFORGE_ADMIN_PASSWORD" in (roles["reason"] or ""),
            f"the reason should name the missing setting, got {roles['reason']}")
    health = _endpoint(block, "health")
    _expect(health["status"] == "captured", "the public health endpoint should still be captured")
    _expect(block["status"] == "partial",
            f"expected partial, got {block['status']}")
    return "admin endpoints recorded not-probed with the missing setting named; health still captured"


def check_docker_mcp_gateway(raw: Path) -> str:
    """The gateway with no introspection endpoint at all: the capture must say
    that, and must refuse the socket and the volume by name rather than by silence."""
    block = _capture("docker-mcp-gateway", raw_dir=raw)
    socket = _file(block, "/var/run/docker.sock")
    _expect(socket["status"] == "declined", f"the Docker socket must be declined, got {socket['status']}")
    _expect("Docker socket" in (socket["reason"] or "") or "socket" in (socket["reason"] or ""),
            f"the socket's reason should say what it is, got {socket['reason']}")
    volume = _file(block, "/mcp")
    _expect(volume["status"] == "declined" and "named volume" in (volume["reason"] or ""),
            f"the named volume should be explained, got {volume['reason']}")
    catalog = _file(block, "/root/.docker/mcp/catalogs/pilot-fixture.yaml")
    _expect(catalog["status"] == "captured", "the mounted catalog should be captured")
    _expect(catalog["redactions"] == [], "the catalog holds no secrets and needs no redactions")
    _expect("pilot-fixture" in catalog["content"], "the catalog content should be stored")

    entries = block["introspection"]
    _expect(len(entries) == 1, f"expected one explanatory entry, got {len(entries)}")
    _expect(entries[0]["status"] == "not-probed", "expected not-probed")
    _expect("No admin, status or introspection endpoint" in (entries[0]["reason"] or ""),
            f"the reason should be the documented one, got {entries[0]['reason']}")
    # No endpoint exists, so nothing is missing: a declared absence is not a gap.
    _expect(block["status"] == "captured",
            f"expected captured (container and catalog, no endpoint to read), got {block['status']}")

    container = block["container"]
    _expect(container["env"].get("MCP_GATEWAY_AUTH_TOKEN") == "",
            "an empty secret stays visible as empty: that auth is unset is a fact")
    _expect("MCP_GATEWAY_AUTH_TOKEN" not in container["env_scrubbed"],
            "an empty value is not scrubbed, it is kept as empty")
    return "socket and volume refused by name, catalog captured, endpoint recorded as not-probed"


def check_microsoft(raw: Path) -> str:
    """A container that exited, one endpoint answering 401 and one not answering."""
    block = _capture("microsoft", raw_dir=raw)
    adapters = _endpoint(block, "adapters")
    _expect(adapters["status"] == "unavailable", "a 401 is not a captured configuration")
    _expect(adapters["http_status"] == 401, f"expected the 401 to be recorded, got {adapters['http_status']}")
    tools = _endpoint(block, "tools")
    _expect(tools["status"] == "unavailable", "a refused connection is not a capture")
    _expect("no response" in (tools["reason"] or ""), f"expected a no-response reason, got {tools['reason']}")
    _expect(block["container"]["status"] == "captured",
            "an exited container still has inspect output worth keeping")
    _expect(block["status"] == "partial", f"expected partial, got {block['status']}")
    return "401 recorded as 401, refused connection recorded as such, exited container still captured"


def check_no_docker(raw: Path) -> str:
    """No daemon: the block is unavailable, with the reason, and nothing raises."""
    manifest = {"services": {}, "files": {}, "http": {}, "exec": {}}
    block = _capture("agentgateway", manifest=manifest, raw_dir=raw)
    _expect(block["status"] == "unavailable", f"expected unavailable, got {block['status']}")
    _expect("no running container" in (block["reason"] or ""),
            f"the reason should say what was missing, got {block['reason']}")
    _expect(block["container"]["status"] == "unavailable", "the container entry should say so too")
    _expect(block["config_files"] == [], "nothing can be read without a container")
    errors = validate_record(_record_with(block))
    _expect(not errors, f"an unavailable block must still validate: {errors}")
    return "unavailable with the reason, record still validates"


def check_capture_raises(raw: Path) -> str:
    """A source that throws is recorded, not propagated: the run path depends on it."""
    block = _capture("agentgateway", explode=True)
    _expect(block["status"] == "unavailable", f"expected unavailable, got {block['status']}")
    _expect("RuntimeError" in (block["reason"] or ""),
            f"the exception should be named in the reason, got {block['reason']}")
    _expect(block["notes"], "the block should carry a note as well as a reason")
    return "exception recorded as a reason; nothing propagated"


def check_truncation(raw: Path) -> str:
    """A config file bigger than the ceiling is cut, said to be cut, and hashed whole."""
    big = ("# generated fixture\n" + "key: value\n" * 20000).encode("utf-8")
    path = "/home/runner/mcp-gateway-scorecard/gateways/agentgateway/config.yaml"
    block = _capture("agentgateway", overrides={path: big}, raw_dir=raw)
    entry = _file(block, "/config.yaml")
    _expect(entry["truncated"] is True, "a file over the ceiling should be marked truncated")
    _expect(entry["bytes"] == len(big), f"bytes should be the whole file, got {entry['bytes']}")
    _expect(len(entry["content"]) <= configcapture.MAX_FILE_BYTES,
            "content should be cut at the ceiling")
    _expect(len(entry["sha256"]) == 64, "the hash should cover the whole file")
    _expect(any("truncated" in note for note in block["notes"]),
            "the truncation should be said in the notes as well as the flag")
    return f"{len(big)} B file cut to {configcapture.MAX_FILE_BYTES} B, whole-file sha256 kept"


def check_summary(raw: Path) -> str:
    """The quotable summary has to be quotable: the image, the digest, the gaps, the caveat."""
    block = _capture("agentgateway", raw_dir=raw)
    text = configcapture.render_summary(block)
    for needle in ("loaded configuration:", "digest:", "file:", "endpoint:", "NOT VERIFIED LIVE"):
        _expect(needle in text, f"the summary should mention {needle!r}")
    _expect("cr.agentgateway.dev/agentgateway:v1.8.1" in text, "the summary should name the image")
    na = configcapture.na_block("nothing was running")
    _expect(configcapture.one_line(na).startswith("unavailable:"), "one_line on an N/A block")
    _expect("nothing was running" in configcapture.render_summary(na), "the reason should be shown")
    return "summary names the image, the digest, every source and the live caveat"


def check_no_secret_leak(blocks: list[dict]) -> str:
    """No fabricated credential may appear anywhere in a captured block."""
    blob = json.dumps(blocks)
    leaked = [secret for secret in FIXTURE_SECRETS if secret in blob]
    _expect(not leaked, f"these fixture secrets survived into the captured blocks: {leaked}")
    return f"{len(FIXTURE_SECRETS)} fabricated credentials, none present in any block"


def _record_with(block: dict, schema_version: str | None = None) -> dict:
    rec = record.build(
        gateway_id="agentgateway", harness_id="pilot", harness_name="Pilot test suite (12 tests)",
        adapter="runner.tests", invocation_status="documented-unverified", harness_version=None,
        harness_source="fixtures", rows=[], run_status="not-run",
        started_at="2026-12-26T00:00:00Z", finished_at="2026-12-26T00:00:01Z",
        command="python3 -m runner config --selftest", notes=[], blocked_reason=None,
        loaded_config=block)
    if schema_version:
        rec["schema_version"] = schema_version
    return rec


def check_schema(block: dict) -> str:
    """The block validates, an older record still validates, and a wrong block does not."""
    errors = validate_record(_record_with(block))
    _expect(not errors, f"a captured record must validate: {errors}")

    old = json.loads((ROOT / "results" / "example.not-run.json").read_text(encoding="utf-8"))
    _expect(old["schema_version"] == "1.0.0", "the shipped example should still be a 1.0.0 record")
    _expect("loaded_config" not in old, "a 1.0.0 record has no loaded_config, by definition")
    _expect(not validate_record(old),
            f"a 1.0.0 record must still validate against the bumped schema: {validate_record(old)}")

    broken = json.loads(json.dumps(block))
    broken["status"] = "banana"
    _expect(validate_record(_record_with(broken)),
            "an invalid status must be rejected: the schema block is not decorative")
    broken_status = json.loads(json.dumps(block))
    broken_status["container"]["env_scrubbed"] = "JWT_SECRET_KEY"
    _expect(validate_record(_record_with(broken_status)),
            "a wrongly typed field must be rejected")

    _expect(validate_record(_record_with(block, schema_version="0.9.9")),
            "an unknown schema_version must be rejected")
    no_block = _record_with(block, schema_version="1.0.0")
    no_block.pop("loaded_config", None)
    _expect(not validate_record(no_block), "a 1.0.0 record with no block must validate")
    return ("captured record valid; 1.0.0 record valid; bad status, bad type and unknown "
            "schema_version all rejected")


def check_record_roundtrip(block: dict, results_dir: Path) -> str:
    """The record shape end to end: written by the same writer the run path uses,
    read back, validated."""
    path = record.write(_record_with(block), results_dir)
    back = json.loads(path.read_text(encoding="utf-8"))
    _expect(back["loaded_config"]["status"] == block["status"],
            "the block should survive the write unchanged")
    _expect(any(n.startswith("loaded configuration:") for n in back["run"]["notes"]),
            "run.notes should carry the one-line summary")
    _expect(not validate_record(back), f"the written record should validate: {validate_record(back)}")
    _expect(configcapture.one_line(back["loaded_config"]).startswith("partial"),
            "one_line should describe the block")
    return f"{path.name} written, read back, validated"


# --------------------------------------------------------------------- run ---

def run(verbose: bool = True) -> int:
    results: list[tuple[str, bool, str]] = []

    def check(name: str, fn) -> None:
        try:
            detail = fn()
            results.append((name, True, detail or "ok"))
        except AssertionError as exc:
            results.append((name, False, str(exc)))
        except Exception as exc:  # noqa: BLE001 - a crashing check is a failing check
            results.append((name, False, f"{type(exc).__name__}: {exc}"))

    if not FIXTURES.exists():
        print(f"fixtures missing: {FIXTURES}", file=__import__("sys").stderr)
        return 1

    work = Path(tempfile.mkdtemp(prefix="configcapture-selftest-"))
    try:
        check("agentgateway: inspect, mounted file, loopback admin port",
              lambda: check_agentgateway_unreachable(work / "a"))
        check("agentgateway: config dump through docker exec",
              lambda: check_agentgateway_dump(work / "b"))
        check("contextforge: env and URL scrubbing, RBAC roles",
              lambda: check_contextforge_with_token(work / "c"))
        check("contextforge: no credentials means not-probed, not silent",
              lambda: check_contextforge_without_credentials(work / "d"))
        check("docker-mcp-gateway: no endpoint, socket and volume refused by name",
              lambda: check_docker_mcp_gateway(work / "e"))
        check("microsoft: 401 and a refused connection are recorded as such",
              lambda: check_microsoft(work / "f"))
        check("no Docker daemon: unavailable, with the reason",
              lambda: check_no_docker(work / "g"))
        check("a source that throws is recorded, never propagated",
              lambda: check_capture_raises(work / "h"))
        check("a config file over the ceiling is cut and said to be cut",
              lambda: check_truncation(work / "i"))
        check("the quotable summary", lambda: check_summary(work / "j"))

        all_blocks = [
            _capture("agentgateway", raw_dir=work / "k"),
            _capture("agentgateway", manifest=_exec_manifest(), raw_dir=work / "l"),
            _capture("contextforge", raw_dir=work / "m", env_files=_env_file_fixture()),
            _capture("docker-mcp-gateway", raw_dir=work / "n"),
            _capture("microsoft", raw_dir=work / "o"),
        ]
        check("no fixture credential appears in any captured block",
              lambda: check_no_secret_leak(all_blocks))
        check("schema: 1.1.0 with the block, 1.0.0 without it",
              lambda: check_schema(all_blocks[0]))
        check("a record carries the block through write and read",
              lambda: check_record_roundtrip(all_blocks[0], work / "results"))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    passed = sum(1 for _, ok, _ in results if ok)
    if verbose:
        for name, ok, detail in results:
            print(f"{'ok  ' if ok else 'FAIL'}  {name}")
            print(f"      {detail}")
        print()
        print(f"{passed}/{len(results)} checks passed")
        if passed != len(results):
            print("The capture is still unproven against a live gateway: this only proves the "
                  "code runs. See NOTES-config-capture.md.", flush=True)
        else:
            print("These checks prove the code runs against fixtures. They prove nothing about "
                  "any gateway: the capture has not been exercised against a live one, and the "
                  "record says so until it has.", flush=True)
    return 0 if passed == len(results) else 1


def _exec_manifest() -> dict:
    manifest = _manifest()
    manifest["exec"]["3f9a1c2e8b7d4a6f0e5c1b9d8a7f6e3c2b1a0d9e8f7c6b5a4d3e2f1a0b9c8d7e"] = {
        "curl": {"exit": 126, "stderr": "exec: \"curl\": executable file not found in $PATH"},
        "python3": {"exit": 0, "stdout_file": "endpoints/agentgateway-config_dump.json"},
    }
    return manifest


if __name__ == "__main__":
    raise SystemExit(run())
