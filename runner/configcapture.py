"""Loaded-configuration capture: what the gateway was actually running with.

The record already keeps the policy the suite *sent* to the gateway. It did not
keep the configuration the gateway *loaded*, and those are two different claims.
Four authorization rows can fail because the gateway does not enforce a policy,
or because the policy never reached the process; without this block a reader
cannot tell those apart, and a study that says "observed behaviour" has to hedge
the one thing a reviewer will ask about.

Three sources per gateway, as far as each one supports:

    container    `docker inspect` on the running container: image digest,
                 entrypoint, command, mounts, and the environment with
                 secret-looking values scrubbed and marked as scrubbed.
    files        the contents of the config file(s) actually mounted into the
                 container - the file the process read, not the one in the repo.
    endpoints    admin, status or introspection endpoints that report the
                 effective configuration, probed, with the response stored.

Rules this module holds to:

* Nothing here may abort a run. A source that cannot be captured is recorded as
  unavailable with the reason, and the record says so. Nothing is skipped
  silently: a gateway with no introspection endpoint gets an entry saying that,
  not a missing list.
* No secret is written down. Values that look like credentials are replaced and
  the key is listed as scrubbed, and any secret seen in the container's
  environment is removed from config-file and endpoint bodies as well, so a
  secret cannot leak through a second source.
* Nothing is guessed. An endpoint is probed only where upstream documents one,
  the path and its source are recorded next to the result, and a 404 is stored
  as a 404.

The capture has never been exercised against a live gateway: this tree has no
Docker daemon and no route to a gateway. `tests/fixtures/config-capture/` holds
hand-written fixtures and `python3 -m runner config --selftest` runs the code
against them. The next real run is the capture's first test.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from runner import dockerinfo, gateways

ROOT = Path(__file__).resolve().parent.parent

# Flip to True once a live run's capture has been read and trusted. While it is
# False every capture says, in the record and in the printed summary, that it has
# not been exercised against a real gateway, so nobody quotes it as verified.
CAPTURE_EXERCISED_LIVE = False

# Ceilings. A record is read by a person and committed to a repo, so a 4 MB
# config dump does not belong in it inline; the full body goes to results/raw/
# and the record keeps a pointer plus the head of the text.
MAX_FILE_BYTES = 64 * 1024
MAX_BODY_BYTES = 64 * 1024

CONFIG_SUFFIXES = (
    ".yaml", ".yml", ".json", ".toml", ".conf", ".config", ".ini", ".cfg",
    ".properties", ".env", ".xml", ".hcl",
)
# Mounts that are never read as configuration. Key material is deliberately not
# captured: it is a secret by definition, and a capture that copies a private key
# into a results file has made the study worse.
EXCLUDED_SUFFIXES = {
    ".pem": "key or certificate material, not configuration",
    ".key": "key material, not configuration",
    ".crt": "certificate material, not configuration",
    ".p12": "key material, not configuration",
    ".jks": "key material, not configuration",
    ".sock": "a socket, not a file",
}

SECRET_MARK = "[scrubbed]"

# Key names that mean "this value is a credential". Matching is on the whole
# name, upper-cased with punctuation folded to "_", so AUTH_REQUIRED is not
# caught by anything and JWT_PUBLIC_KEY_PATH stays readable (a path is not a
# secret). Bare "AUTH" and bare "KEY" are deliberately absent: they would scrub
# settings that only say how the gateway is configured.
_SECRET_NAME_TOKENS = (
    "SECRET", "TOKEN", "PASSWORD", "PASSWD", "PWD", "APIKEY", "API_KEY",
    "PRIVATE_KEY", "SIGNING_KEY", "CREDENTIAL", "ACCESS_KEY", "CLIENT_SECRET",
    "AUTH_KEY", "ENCRYPTION_KEY", "AUTHORIZATION",
)
# A name that ends in one of these says where a secret lives, not what it is.
# JWT_PRIVATE_KEY_PATH=/keys/idp-private.pem is configuration a reader needs; the
# key itself is never captured, because the mount holding it is declined.
_NON_SECRET_SUFFIXES = ("_PATH", "_FILE", "_DIR", "_NAME")

_URL_USERINFO = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)(?P<user>[^:/@\s]+):(?P<pw>[^@/\s]+)@")
_PEM_PRIVATE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)
_CONFIG_LINE = re.compile(
    r"^(?P<indent>\s*)(?P<key>[A-Za-z0-9_.\-]+)\s*(?P<sep>[:=])\s*(?P<value>.+?)\s*$")

_PLACEHOLDER_VALUES = {"", "~", "null", "none", "[]", "{}", '""', "''", "0", "false", "true"}


# --------------------------------------------------------------------- time --

def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "", value)


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


# ------------------------------------------------------------------ sources --

class Sources:
    """Where a capture reads from.

    The live implementation below talks to the Docker daemon and to HTTP. The
    self-test swaps in a fixture implementation that answers from files, so the
    code under test is the same code that runs against a real gateway - only the
    answers differ. Nothing else in this module calls subprocess or urllib
    directly, which is what makes the self-test worth running.
    """

    kind = "live"

    def docker(self, args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        return dockerinfo._run(args, timeout=int(timeout))

    def compose(self, profile: str, action: str,
                extra: list[str] | None = None) -> tuple[int, str, str]:
        return dockerinfo.compose(profile, action, cwd=str(ROOT), extra=extra)

    def read_file(self, path: str) -> bytes:
        with open(path, "rb") as fh:
            return fh.read()

    def http(self, method: str, url: str, *, headers: dict | None = None,
             body: dict | None = None,
             timeout: float = 8.0) -> tuple[int, str, dict]:
        """One request. Returns (status, text, info); status 0 means no response.

        0 rather than an exception, because "the port is closed" is a result this
        capture records, not a failure that stops it.
        """
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method,
                                         headers=dict(headers or {}))
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                raw = resp.read() or b""
                return resp.status, raw.decode("utf-8", "replace"), {"url": url}
        except urllib.error.HTTPError as exc:
            try:
                text = (exc.read() or b"").decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - a body we cannot read is not the point
                text = ""
            return exc.code, text, {"url": url}
        except Exception as exc:  # noqa: BLE001 - any failure to answer is the result
            return 0, "", {"url": url, "error": f"{type(exc).__name__}: {exc}"}

    def env_file(self, path: str | os.PathLike) -> dict[str, str]:
        """KEY=value pairs from a dotenv file. Never prints or returns anything else."""
        values: dict[str, str] = {}
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            return values
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
        return values


# ------------------------------------------------------------------ scrubbing --

def _looks_secret_name(name: str) -> bool:
    folded = re.sub(r"[^A-Z0-9]+", "_", str(name).upper())
    if folded.endswith(_NON_SECRET_SUFFIXES):
        return False
    return any(token in folded for token in _SECRET_NAME_TOKENS)


def _scrub_url_userinfo(value: str) -> str:
    """postgresql://user:password@host -> postgresql://user:[scrubbed]@host."""
    return _URL_USERINFO.sub(lambda m: f"{m.group('scheme')}{m.group('user')}:{SECRET_MARK}@", value)


def _scrub_value(value: str) -> tuple[str, str | None]:
    """Scrub one value. Returns (new value, what was done) or (value, None)."""
    if _PEM_PRIVATE.search(value):
        return _PEM_PRIVATE.sub("[scrubbed pem private key]", value), "pem private key"
    if _URL_USERINFO.search(value):
        return _scrub_url_userinfo(value), "url userinfo password"
    return value, None


def _scrub_env(env_list: list[str]) -> tuple[dict[str, str], list[str], set[str]]:
    """Scrub a container environment.

    Returns (env, scrubbed keys, secret values). The secret values are kept in
    memory only, so the same string can be removed from a config file or an
    endpoint body that echoes it. They are never written anywhere.
    """
    env: dict[str, str] = {}
    scrubbed: list[str] = []
    secret_values: set[str] = set()
    for entry in env_list or []:
        if not isinstance(entry, str):
            continue
        key, sep, value = entry.partition("=")
        if not sep:
            env[key] = ""
            continue
        if _looks_secret_name(key):
            if value:
                secret_values.add(value)
                env[key] = SECRET_MARK
                scrubbed.append(key)
            else:
                # An empty secret is not hidden: "the token is unset" is a fact
                # about how the gateway was configured, and hiding it would make
                # an unauthenticated gateway look authenticated.
                env[key] = ""
            continue
        cleaned, what = _scrub_value(value)
        if what:
            if what == "url userinfo password":
                found = _URL_USERINFO.search(value)
                if found:
                    secret_values.add(found.group("pw"))
            elif value:
                secret_values.add(value)
            env[key] = cleaned
            scrubbed.append(key)
            continue
        env[key] = value
    return env, scrubbed, secret_values


def _scrub_text(text: str, secret_values: set[str]) -> tuple[str, list[dict]]:
    """Scrub a config file or an endpoint body.

    Three passes, in order: any literal value already known to be a secret from
    the container environment, PEM private keys, then key/value lines whose key
    name says credential (and URLs with a password in them).
    """
    redactions: list[dict] = []
    if not text:
        return text, redactions

    for secret in sorted(secret_values, key=len, reverse=True):
        if len(secret) < 8:
            # Too short to replace safely: it would match ordinary text.
            continue
        if secret in text:
            text = text.replace(secret, SECRET_MARK)
            redactions.append({"line": None, "key": None,
                               "what": "a value that is a secret in the container environment"})

    text, pem_count = _PEM_PRIVATE.subn("[scrubbed pem private key]", text)
    if pem_count:
        redactions.append({"line": None, "key": None, "what": "pem private key block"})

    out_lines: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = _CONFIG_LINE.match(line)
        if match:
            key, value = match.group("key"), match.group("value")
            if value and value not in _PLACEHOLDER_VALUES and not value.startswith("${"):
                if _looks_secret_name(key):
                    line = f"{match.group('indent')}{key}{match.group('sep')} {SECRET_MARK}"
                    redactions.append({"line": number, "key": key,
                                       "what": "key name says credential"})
                elif _URL_USERINFO.search(value):
                    line = (f"{match.group('indent')}{key}{match.group('sep')} "
                            f"{_scrub_url_userinfo(value)}")
                    redactions.append({"line": number, "key": key,
                                       "what": "url userinfo password"})
        out_lines.append(line)
    return "\n".join(out_lines), redactions


# ----------------------------------------------------------------- container --

def _unavailable_container(reason: str) -> dict:
    return {
        "status": "unavailable",
        "reason": reason,
        "container_id": None,
        "name": None,
        "image": None,
        "image_id": None,
        "image_digest": None,
        "created": None,
        "entrypoint": [],
        "cmd": [],
        "workdir": None,
        "user": None,
        "env": {},
        "env_scrubbed": [],
        "mounts": [],
        "published_ports": [],
        "network_ips": [],
    }


def _container_id(gw: dict, sources: Sources) -> tuple[str | None, str]:
    """The running container for a profile's service, by id.

    `compose ps -q` first because it is the same lookup the rest of the runner
    uses. The label filter is the fallback for a gateway started outside compose,
    which is exactly the `--no-up` case: the operator brought it up by hand and
    the record still has to say what it was running.
    """
    code, out, err = sources.compose(gw["profile"], "ps", ["-q", gw["service"]])
    if code == 0 and out.strip():
        first = out.strip().splitlines()[0].strip()
        if first:
            return first, f"docker compose ps -q {gw['service']}"
    code, out, err = sources.docker([
        "docker", "ps", "--filter", f"label=com.docker.compose.service={gw['service']}",
        "--format", "{{.ID}}"])
    if code == 0 and out.strip():
        return out.strip().splitlines()[0].strip(), (
            f"docker ps --filter label=com.docker.compose.service={gw['service']}")
    detail = (err or out or "").strip()
    return None, (f"no running container for service {gw['service']}"
                  + (f" ({detail[:200]})" if detail else ""))


def _image_digest_for(image_id: str | None, sources: Sources) -> str | None:
    """The digest the registry served for the image the container is running.

    Read from the container's image id rather than from the tag, because the tag
    in compose.yaml is what was asked for, not what ran.
    """
    if not image_id:
        return None
    code, out, _ = sources.docker([
        "docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image_id])
    if code != 0 or not out:
        return None
    try:
        for entry in json.loads(out) or []:
            if isinstance(entry, str) and "@sha256:" in entry:
                return entry.split("@", 1)[1]
    except json.JSONDecodeError:
        return None
    return None


def _capture_container(gw: dict, sources: Sources,
                       notes: list[str]) -> tuple[dict, set[str]]:
    container_id, how = _container_id(gw, sources)
    if not container_id:
        return _unavailable_container(how), set()

    code, out, err = sources.docker(["docker", "inspect", container_id])
    if code != 0 or not out.strip():
        return _unavailable_container(
            f"docker inspect {container_id[:12]} failed (exit {code}): "
            f"{(err or out or 'no output').strip()[:300]}"), set()
    try:
        parsed = json.loads(out)
        data = parsed[0] if isinstance(parsed, list) and parsed else parsed
    except json.JSONDecodeError as exc:
        return _unavailable_container(f"docker inspect output was not JSON: {exc}"), set()
    if not isinstance(data, dict):
        return _unavailable_container("docker inspect returned no container object"), set()

    config = data.get("Config") or {}
    host_config = data.get("HostConfig") or {}
    env, scrubbed, secret_values = _scrub_env(config.get("Env") or [])

    mounts: list[dict] = []
    for mount in (data.get("Mounts") or host_config.get("Mounts") or []):
        if not isinstance(mount, dict):
            continue
        mounts.append({
            "type": mount.get("Type"),
            "source": mount.get("Source") or mount.get("Name"),
            "destination": mount.get("Destination"),
            "read_only": (not mount.get("RW", True)) if mount.get("RW") is not None else None,
        })

    networks = ((data.get("NetworkSettings") or {}).get("Networks") or {})
    ips: list[str] = []
    for name in sorted(networks):
        ip = (networks[name] or {}).get("IPAddress")
        if ip:
            ips.append(ip)

    ports: list[str] = []
    for port_spec, bindings in ((data.get("NetworkSettings") or {}).get("Ports") or {}).items():
        for binding in (bindings or []):
            if isinstance(binding, dict) and binding.get("HostPort"):
                ports.append(f"{binding.get('HostIp') or '0.0.0.0'}:{binding['HostPort']}"
                             f"->{port_spec}")

    image_id = data.get("Image")
    container = {
        "status": "captured",
        "reason": None,
        "container_id": data.get("Id") or container_id,
        "name": (data.get("Name") or "").lstrip("/") or None,
        "image": config.get("Image"),
        "image_id": image_id,
        "image_digest": _image_digest_for(image_id, sources),
        "created": data.get("Created"),
        "entrypoint": [str(x) for x in (config.get("Entrypoint") or [])],
        "cmd": [str(x) for x in (config.get("Cmd") or [])],
        "workdir": config.get("WorkingDir") or None,
        "user": config.get("User") or None,
        "env": env,
        "env_scrubbed": scrubbed,
        "mounts": mounts,
        "published_ports": ports,
        "network_ips": ips,
        "_found_by": how,
    }
    if scrubbed:
        notes.append(
            "environment scrubbed before it was written down: " + ", ".join(scrubbed)
            + " (the value is replaced with " + SECRET_MARK + " and the key is listed)")
    if not container["image_digest"]:
        notes.append("image digest unresolved: the running image's RepoDigests were not readable, "
                     "so the record carries the image id only")
    return container, secret_values


# ------------------------------------------------------------- config files --

def _config_candidates(container: dict) -> list[dict]:
    """Every mount, split into "read this as configuration" and "explain why not"."""
    out: list[dict] = []
    for mount in container.get("mounts") or []:
        destination = mount.get("destination") or ""
        source = mount.get("source") or ""
        lower = destination.lower()
        suffix = Path(lower).suffix
        if "docker.sock" in source or suffix in EXCLUDED_SUFFIXES:
            out.append({"destination": destination, "source": source,
                        "type": mount.get("type"),
                        "skip": EXCLUDED_SUFFIXES.get(suffix)
                        or "the Docker socket, which is not configuration"})
            continue
        if suffix in CONFIG_SUFFIXES or lower.endswith("/config") or Path(lower).name in (
                ".env", "config"):
            out.append({"destination": destination, "source": source,
                        "type": mount.get("type"), "skip": None})
            continue
        if mount.get("type") == "volume":
            out.append({"destination": destination, "source": source,
                        "type": mount.get("type"),
                        "skip": "a named volume with no host path, and its destination does not "
                                "look like a configuration file"})
            continue
        if Path(lower).name in ("keys", "certs", "secrets", "tls", "pki"):
            # Named for key material, so it is not read: the capture does not copy
            # keys, and a key copied into a results file has made the study worse.
            out.append({"destination": destination, "source": source,
                        "type": mount.get("type"),
                        "skip": "a mount named for key material; not read, because the capture "
                                "does not copy keys"})
            continue
        out.append({"destination": destination, "source": source,
                    "type": mount.get("type"),
                    "skip": "not a configuration file by name or suffix"})
    return out


def _capture_config_files(container: dict, sources: Sources, secret_values: set[str],
                          raw_root: Path | None, notes: list[str]) -> list[dict]:
    entries: list[dict] = []
    for candidate in _config_candidates(container):
        destination = candidate["destination"]
        source = candidate["source"]
        if candidate["skip"]:
            entries.append({
                "destination": destination, "source": source, "route": None,
                "status": "declined", "reason": candidate["skip"],
                "bytes": None, "sha256": None, "truncated": False,
                "content": None, "redactions": [], "raw_path": None,
            })
            continue

        raw: bytes | None = None
        route: str | None = None
        reason: str | None = None
        if source and candidate.get("type") == "bind":
            try:
                raw = sources.read_file(source)
                route = "host-bind"
            except OSError as exc:
                reason = f"the host path behind the bind mount could not be read: {exc}"
        if raw is None and container.get("container_id"):
            code, out, err = sources.docker(
                ["docker", "exec", container["container_id"], "cat", destination])
            if code == 0 and out:
                raw = out.encode("utf-8")
                route = "docker-exec"
                reason = None
            else:
                reason = (reason + "; " if reason else "") + (
                    f"docker exec cat {destination} failed (exit {code}): "
                    f"{(err or 'no output').strip()[:200]}")
        if raw is None:
            entries.append({
                "destination": destination, "source": source, "route": None,
                "status": "unavailable", "reason": reason or "no route to the file contents",
                "bytes": None, "sha256": None, "truncated": False,
                "content": None, "redactions": [], "raw_path": None,
            })
            notes.append(f"config file {destination} could not be captured: "
                         f"{reason or 'no route to the file contents'}")
            continue

        digest = hashlib.sha256(raw).hexdigest()
        text = raw.decode("utf-8", "replace")
        truncated = len(raw) > MAX_FILE_BYTES
        if truncated:
            text = text[:MAX_FILE_BYTES]
        text, redactions = _scrub_text(text, secret_values)
        raw_path = _write_raw(raw_root, f"config{_safe_name(destination)}.txt", text)
        entries.append({
            "destination": destination, "source": source, "route": route,
            "status": "captured", "reason": None,
            "bytes": len(raw), "sha256": digest, "truncated": truncated,
            "content": text, "redactions": redactions, "raw_path": raw_path,
        })
        if redactions:
            notes.append(
                f"config file {destination} was scrubbed in {len(redactions)} place(s): "
                + ", ".join(sorted({r["what"] for r in redactions})))
        if truncated:
            notes.append(f"config file {destination} is {len(raw)} bytes and was truncated to "
                         f"{MAX_FILE_BYTES} in the record; the same head is in {raw_path}")
    if not entries:
        notes.append("no config file is mounted into the container: this gateway's configuration "
                     "is its command line and its environment, both recorded above")
    return entries


def _safe_name(destination: str) -> str:
    return "-" + re.sub(r"[^A-Za-z0-9.]+", "-", destination).strip("-")


def _write_raw(raw_root: Path | None, name: str, text: str) -> str | None:
    if raw_root is None:
        return None
    try:
        raw_root.mkdir(parents=True, exist_ok=True)
        path = raw_root / name
        path.write_text(text, encoding="utf-8")
        return _rel(path)
    except OSError:
        return None


# -------------------------------------------------------------- introspection --

_EXEC_CLIENTS = (
    ("curl", ["curl", "-fsS", "-m", "5"]),
    ("wget", ["wget", "-q", "-O", "-", "-T", "5"]),
    ("python3", ["python3", "-c",
                 "import urllib.request,sys;"
                 "sys.stdout.write(urllib.request.urlopen(sys.argv[1], timeout=5).read().decode())"]),
    ("node", ["node", "-e",
              "fetch(process.argv[1]).then(r=>r.text()).then(t=>process.stdout.write(t))"]),
)


def _endpoint_host(endpoint: str | None, port: int | None) -> str:
    if endpoint and port is not None:
        try:
            from urllib.parse import urlsplit

            parts = urlsplit(endpoint)
            if parts.port == port and parts.hostname:
                return parts.hostname
        except ValueError:
            pass
    return "127.0.0.1"


def _admin_token(gw: dict, endpoint: str, sources: Sources,
                 env_file: str | os.PathLike | None) -> tuple[str | None, str]:
    """Log in for an admin-token target. The token is used and never stored.

    Returns (token, reason-when-absent). A capture that cannot authenticate says
    so in the record; it does not quietly return an empty body.
    """
    spec = gw.get("introspection_auth") or {}
    if spec.get("kind") != "admin-token":
        return None, "no admin-token scheme is declared for this gateway"
    values = sources.env_file(env_file) if env_file else {}
    email = (os.environ.get(spec.get("email_env", "")) or values.get(spec.get("email_env", ""))
             or spec.get("email_default"))
    password = (os.environ.get(spec.get("password_env", ""))
                or values.get(spec.get("password_env", "")))
    if not password:
        return None, (f"{spec.get('password_env')} is not set in the environment or in "
                      f"{env_file or 'any .env file'}, so an admin token could not be obtained")
    status, text, info = sources.http("POST", endpoint.rstrip("/") + spec.get("login_path", "/auth/login"),
                                      body={"email": email, "password": password})
    if status != 200:
        detail = (text or info.get("error") or "").strip()[:200]
        return None, f"POST {spec.get('login_path')} -> HTTP {status or 'no response'}: {detail}"
    try:
        token = (json.loads(text) or {}).get("access_token")
    except json.JSONDecodeError:
        token = None
    if not token:
        return None, (f"POST {spec.get('login_path')} answered {status} but the reply carried no "
                      "access_token")
    return token, ""


def _probe_one(target: dict, gw: dict, container: dict, endpoint: str, sources: Sources,
               secret_values: set[str], token: str | None, auth_reason: str,
               raw_root: Path | None, timeout: float) -> dict:
    path = target.get("path") or ""
    port = target.get("port") or gw.get("port")
    name = target.get("name") or path or "endpoint"
    entry = {
        "name": name,
        "reports": target.get("reports") or "",
        "path": path or None,
        "port": port,
        "auth": target.get("auth") or "none",
        "url": None,
        "transport": None,
        "http_status": None,
        "status": "not-probed",
        "reason": None,
        "bytes": None,
        "truncated": False,
        "body": None,
        "body_format": None,
        "raw_path": None,
        "redactions": [],
        "attempts": [],
        "source": target.get("source"),
    }

    if entry["auth"] == "admin-token" and token is None:
        entry["reason"] = f"needs an admin token and none could be obtained: {auth_reason}"
        return entry

    published = {int(p.split("->")[0].split(":")[-1]) for p in container.get("published_ports") or []}
    candidates: list[tuple[str, str]] = []
    if port is not None:
        if port in published or (endpoint and _endpoint_host(endpoint, port) != "127.0.0.1"):
            candidates.append(("host", f"http://{_endpoint_host(endpoint, port)}:{port}{path}"))
        for ip in container.get("network_ips") or []:
            candidates.append(("container-ip", f"http://{ip}:{port}{path}"))
    if container.get("container_id") and port is not None:
        candidates.append(("docker-exec", f"http://127.0.0.1:{port}{path}"))

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    for transport, url in candidates:
        if transport == "docker-exec":
            for client, argv in _EXEC_CLIENTS:
                code, out, err = sources.docker(
                    ["docker", "exec", container["container_id"]] + argv + [url],
                    timeout=max(10.0, timeout + 5))
                entry["attempts"].append({
                    "transport": f"docker-exec/{client}", "url": url,
                    "result": "ok" if code == 0 and out else
                              f"exit {code}: {(err or 'no output').strip()[:160]}"})
                if code == 0 and out:
                    entry.update(url=url, transport=f"docker-exec/{client}",
                                 http_status=200, status="captured")
                    _store_body(entry, out, secret_values, raw_root, name, port)
                    return entry
            continue
        status, text, info = sources.http("GET", url, headers=headers, timeout=timeout)
        entry["attempts"].append({
            "transport": transport, "url": url,
            "result": f"HTTP {status}" if status else f"no response: {info.get('error') or ''}"[:200]})
        if status:
            entry.update(url=url, transport=transport, http_status=status)
            if 200 <= status < 300:
                entry["status"] = "captured"
                _store_body(entry, text, secret_values, raw_root, name, port)
            else:
                entry["status"] = "unavailable"
                entry["reason"] = (f"HTTP {status} from {url}"
                                   + (f": {text.strip()[:200]}" if text.strip() else ""))
                _store_body(entry, text, secret_values, raw_root, name, port)
            return entry

    entry["status"] = "unavailable"
    tried = ", ".join(a["transport"] for a in entry["attempts"]) or "nothing reachable"
    entry["reason"] = f"no response from {path or name} (tried {tried})"
    if target.get("bind") == "loopback":
        entry["reason"] += (
            "; upstream documents this endpoint as bound to loopback inside the container, so it "
            "is only reachable from that container's own network namespace")
    return entry


def _store_body(entry: dict, text: str, secret_values: set[str], raw_root: Path | None,
                name: str, port: int | None) -> None:
    text = text or ""
    cleaned, redactions = _scrub_text(text, secret_values)
    entry["bytes"] = len(text.encode("utf-8"))
    entry["truncated"] = len(cleaned.encode("utf-8")) > MAX_BODY_BYTES
    body = cleaned
    if entry["truncated"]:
        body = cleaned[:MAX_BODY_BYTES]
    try:
        entry["body"] = json.loads(body)
        entry["body_format"] = "json"
    except (json.JSONDecodeError, TypeError):
        entry["body"] = body
        entry["body_format"] = "text"
    if redactions:
        entry["redactions"] = redactions
    entry["raw_path"] = _write_raw(
        raw_root, f"endpoint{_safe_name(name)}-{port or 0}.json", cleaned)


def _probe_endpoints(gw: dict, container: dict, endpoint: str, sources: Sources,
                     secret_values: set[str], raw_root: Path | None, env_file,
                     timeout: float, notes: list[str]) -> list[dict]:
    targets = gw.get("introspection")
    if container.get("status") != "captured":
        # Nothing was running to probe. Say that once per declared target, rather
        # than reporting a connection failure for a container that does not exist.
        return [{
            "name": (t.get("name") or t.get("path") or "endpoint"),
            "reports": t.get("reports") or "",
            "path": t.get("path"),
            "port": t.get("port") or gw.get("port"),
            "auth": t.get("auth") or "none",
            "url": None, "transport": None, "http_status": None,
            "status": "not-probed",
            "reason": (f"the container was not captured ({container.get('reason')}), so there was "
                       "nothing to probe"),
            "bytes": None, "truncated": False, "body": None, "body_format": None,
            "raw_path": None, "redactions": [], "attempts": [],
            "source": t.get("source"),
        } for t in targets]

    if targets is None:
        return [{
            "name": "introspection endpoints", "reports": "", "path": None, "port": None,
            "auth": "none", "url": None, "transport": None, "http_status": None,
            "status": "not-probed",
            "reason": ("this gateway declares no admin, status or introspection endpoint, so there "
                       "is nothing to probe. The container and its config files above are the "
                       "evidence; nothing was guessed."),
            "bytes": None, "truncated": False, "body": None, "body_format": None,
            "raw_path": None, "redactions": [], "attempts": [], "source": None,
        }]
    if not targets:
        return [{
            "name": "introspection endpoints", "reports": "", "path": None, "port": None,
            "auth": "none", "url": None, "transport": None, "http_status": None,
            "status": "not-probed",
            "reason": gw.get("introspection_note")
                      or "no introspection endpoint is documented for this gateway",
            "bytes": None, "truncated": False, "body": None, "body_format": None,
            "raw_path": None, "redactions": [], "attempts": [], "source": None,
        }]

    token: str | None = None
    auth_reason = ""
    if any((t.get("auth") or "none") == "admin-token" for t in targets):
        token, auth_reason = _admin_token(gw, endpoint, sources, env_file)

    out: list[dict] = []
    for target in targets:
        entry = _probe_one(target, gw, container, endpoint, sources, secret_values,
                           token, auth_reason, raw_root, timeout)
        out.append(entry)
        if entry["status"] != "captured":
            notes.append(f"endpoint {entry['name']} not captured: {entry['reason']}")
    return out


# ------------------------------------------------------------------- capture --

def na_block(reason: str, notes: list[str] | None = None) -> dict:
    """The block written when nothing could be captured. Never empty, never silent."""
    return {
        "status": "unavailable",
        "reason": reason,
        "captured_at": utc_now(),
        "duration_ms": None,
        "mode": Sources.kind,
        "live_verified": CAPTURE_EXERCISED_LIVE,
        "sources": [],
        "container": _unavailable_container(reason),
        "config_files": [],
        "introspection": [],
        "notes": list(notes or []) + [reason],
    }


def capture(gateway_id: str, *, endpoint: str | None = None, sources: Sources | None = None,
            raw_dir: Path | str | None = None, env_file: str | os.PathLike | None = None,
            log=None, timeout: float = 8.0) -> dict:
    """Capture what this gateway is running with, before its tests run.

    Never raises: every failure becomes a recorded reason. `raw_dir`, when given,
    gets a per-capture directory holding the scrubbed copies of everything that
    was read, and the block points at them.
    """
    sources = sources or Sources()
    gw = gateways.get(gateway_id)
    started = time.monotonic()
    captured_at = utc_now()
    notes: list[str] = []
    base = (endpoint or gw["endpoint"]).rstrip("/")
    raw_root = None
    if raw_dir is not None:
        raw_root = Path(raw_dir) / f"loaded-config-{gateway_id}-{_stamp(captured_at)}"

    # Each stage is wrapped on its own: a stage that fails must cost the record that
    # stage, not the ones around it. The alternative - one try around all three - is
    # how a record ends up saying "unavailable" about a container that was captured
    # perfectly well.
    secret_values: set[str] = set()
    try:
        container, secret_values = _capture_container(gw, sources, notes)
    except Exception as exc:  # noqa: BLE001 - recorded, never raised
        container = _unavailable_container(f"container capture raised "
                                           f"{type(exc).__name__}: {exc}")
    if container["status"] != "captured":
        notes.append(f"container not captured: {container['reason']}")

    files: list[dict] = []
    if container["status"] == "captured":
        try:
            files = _capture_config_files(container, sources, secret_values, raw_root, notes)
        except Exception as exc:  # noqa: BLE001 - recorded, never raised
            notes.append(f"config file capture raised {type(exc).__name__}: {exc}")
    try:
        endpoints = _probe_endpoints(gw, container, base, sources, secret_values, raw_root,
                                     env_file, timeout, notes)
    except Exception as exc:  # noqa: BLE001 - recorded, never raised
        endpoints = [{
            "name": "introspection endpoints", "reports": "", "path": None, "port": None,
            "auth": "none", "url": None, "transport": None, "http_status": None,
            "status": "not-probed",
            "reason": f"probing raised {type(exc).__name__}: {exc}",
            "bytes": None, "truncated": False, "body": None, "body_format": None,
            "raw_path": None, "redactions": [], "attempts": [], "source": None,
        }]

    captured_files = [f for f in files if f["status"] == "captured"]
    captured_endpoints = [e for e in endpoints if e["status"] == "captured"]
    declined = [f for f in files if f["status"] == "declined"]
    if declined:
        # Named, not silent: a mount that was deliberately not read says so once in
        # the notes as well as in its own entry.
        notes.append("not read as configuration: " + "; ".join(
            f"{f['destination']} ({f['reason']})" for f in declined))

    # A gateway that declares no endpoint at all is not a gap: there was nothing to
    # probe. A gateway whose endpoint needed credentials that were not there is a
    # gap, and says so. Everything else that was not read is a gap too.
    no_endpoint_declared = not gw.get("introspection")
    gaps = [f"config file {f['destination']} ({f['reason']})"
            for f in files if f["status"] == "unavailable"]
    gaps += [f"endpoint {e['name']} ({e['reason']})" for e in endpoints
             if e["status"] == "unavailable"
             or (e["status"] == "not-probed" and not no_endpoint_declared)]
    if container["status"] != "captured":
        status = "unavailable"
        reason = container["reason"]
    elif gaps:
        status = "partial"
        reason = "not captured: " + "; ".join(gaps)
    elif captured_files or captured_endpoints:
        # A declined mount is a decision, not a failure: the /keys directory holding
        # the IdP keypair must not turn a complete capture into a partial one.
        status, reason = "captured", None
    else:
        status = "partial"
        reason = ("the container was captured but no config file and no introspection endpoint "
                  "could be, so the block holds the command line and the environment only")

    declared = []
    if container["status"] == "captured":
        declared.append("docker-inspect")
    if captured_files:
        declared.append("mounted-config-file")
    if captured_endpoints:
        declared.append("introspection-endpoint")

    if not CAPTURE_EXERCISED_LIVE:
        notes.append(
            "this capture has never been exercised against a live gateway (no Docker and no route "
            "to a gateway where it was built); its first live result is the test of the capture "
            "itself, not only of the gateway")
    notes.append("secrets are never written down: a value that looks like a credential is "
                 "replaced with " + SECRET_MARK + " and its key is listed")

    block = {
        "status": status,
        "reason": reason,
        "captured_at": captured_at,
        "duration_ms": int(round((time.monotonic() - started) * 1000)),
        "mode": sources.kind,
        "live_verified": CAPTURE_EXERCISED_LIVE,
        "sources": declared,
        "container": {k: v for k, v in container.items() if not k.startswith("_")},
        "config_files": files,
        "introspection": endpoints,
        "notes": notes,
    }
    if log:
        log(f"[{gateway_id}] loaded configuration: {one_line(block)}")
    return block


def capture_safe(gateway_id: str, **kwargs) -> dict:
    """capture(), with the promise the run path depends on: it cannot abort a run.

    A capture that fails is a gap in the record, not a failed run. The reason is
    the exception's own words so it can be fixed rather than guessed at.
    """
    try:
        return capture(gateway_id, **kwargs)
    except Exception as exc:  # noqa: BLE001 - this is the boundary that must not raise
        return na_block(f"capture raised {type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ summary --

def one_line(block: dict) -> str:
    """The capture in one line, for run.notes and for the console."""
    if not isinstance(block, dict) or not block:
        return "not captured"
    if block.get("status") == "unavailable":
        return f"unavailable: {block.get('reason') or 'no reason recorded'}"
    container = block.get("container") or {}
    files = [f for f in block.get("config_files") or [] if f.get("status") == "captured"]
    endpoints = [e for e in block.get("introspection") or [] if e.get("status") == "captured"]
    parts = [f"{block.get('status')} ({block.get('mode')})"]
    if container.get("image"):
        parts.append(f"image {container['image']}")
    if container.get("image_digest"):
        parts.append(f"digest {container['image_digest']}")
    parts.append(f"{len(files)} config file(s)")
    parts.append(f"{len(endpoints)} introspection endpoint(s)")
    if not block.get("live_verified"):
        parts.append("NOT YET VERIFIED LIVE")
    return "; ".join(parts)


def render_summary(block: dict, indent: str = "  ") -> str:
    """A short human-readable summary, meant to be quoted without opening the JSON."""
    if not isinstance(block, dict) or not block:
        return "loaded configuration: not captured"
    lines = [f"loaded configuration: {block.get('status')} "
             f"({block.get('mode')}, {block.get('captured_at')})"]
    reason = block.get("reason")
    if reason:
        lines.append(f"{indent}reason: {reason}")
    container = block.get("container") or {}
    if container.get("status") == "captured":
        lines.append(f"{indent}container: {container.get('name')} "
                     f"image {container.get('image')}")
        digest = container.get("image_digest") or "digest unresolved"
        lines.append(f"{indent}digest:    {digest}")
        lines.append(f"{indent}entrypoint: {container.get('entrypoint') or 'none'}  "
                     f"cmd: {container.get('cmd') or 'none'}")
        env = container.get("env") or {}
        scrubbed = container.get("env_scrubbed") or []
        lines.append(f"{indent}env:       {len(env)} variable(s), {len(scrubbed)} scrubbed"
                     + (f" ({', '.join(scrubbed)})" if scrubbed else ""))
        lines.append(f"{indent}mounts:    {len(container.get('mounts') or [])}")
    else:
        lines.append(f"{indent}container: not captured ({container.get('reason')})")

    for entry in block.get("config_files") or []:
        if entry.get("status") == "captured":
            redacted = len(entry.get("redactions") or [])
            lines.append(
                f"{indent}file:      {entry.get('destination')}  {entry.get('bytes')} B  "
                f"sha256 {str(entry.get('sha256'))[:12]}  via {entry.get('route')}, "
                f"{redacted} redaction(s)" + ("  TRUNCATED" if entry.get("truncated") else ""))
        elif entry.get("status") == "declined":
            lines.append(f"{indent}file:      {entry.get('destination')}  NOT READ: "
                         f"{entry.get('reason')}")
        else:
            lines.append(f"{indent}file:      {entry.get('destination')}  NOT CAPTURED: "
                         f"{entry.get('reason')}")
    for entry in block.get("introspection") or []:
        if entry.get("status") == "captured":
            size = entry.get("bytes")
            lines.append(
                f"{indent}endpoint:  {entry.get('name')} ({entry.get('path')})  "
                f"HTTP {entry.get('http_status')}  {size} B  via {entry.get('transport')}"
                + ("  TRUNCATED" if entry.get("truncated") else ""))
            if entry.get("reports"):
                lines.append(f"{indent}           reports {entry['reports']}")
        else:
            lines.append(f"{indent}endpoint:  {entry.get('name')} ({entry.get('path')})  "
                         f"{str(entry.get('status')).upper()}: {entry.get('reason')}")
    if not block.get("live_verified"):
        lines.append(f"{indent}NOT VERIFIED LIVE: the capture has never been exercised against a "
                     "real gateway; the next run is its test.")
    return "\n".join(lines)
