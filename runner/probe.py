"""Readiness probes.

Compose healthchecks are not used: several of these gateways have no documented
health endpoint, and a container in "running" state is not a gateway that
answers. The runner waits on the socket or the documented health path itself.
"""

from __future__ import annotations

import socket
import time
import urllib.error
import urllib.request


def wait_tcp(host: str, port: int, timeout: float = 180.0, interval: float = 1.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2.0):
                return True
        except OSError:
            time.sleep(interval)
    return False


def wait_http(url: str, timeout: float = 180.0, interval: float = 2.0) -> tuple[bool, str]:
    """Poll an HTTP path until it answers without a 5xx.

    Returns (ready, detail). A 401/403 counts as ready: the gateway is up and
    enforcing auth, which is exactly what a security harness needs to see.
    """
    deadline = time.monotonic() + timeout
    last = "no attempt"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return True, f"{resp.status} {url}"
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return True, f"{exc.code} {url} (auth enforced, gateway up)"
            last = f"{exc.code} {url}"
        except Exception as exc:  # noqa: BLE001 - any failure means "not ready yet"
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(interval)
    return False, last


def wait_for(gateway: dict, endpoint: str | None = None, timeout: float = 180.0) -> tuple[bool, str]:
    base = (endpoint or gateway["endpoint"]).rstrip("/")
    host_port = base.split("//", 1)[-1].split("/")[0]
    host, _, port_s = host_port.partition(":")
    port = int(port_s or gateway["port"])
    if gateway["probe"] == "http":
        return wait_http(base + gateway.get("probe_path", "/health"), timeout=timeout)
    ok = wait_tcp(host or "127.0.0.1", port, timeout=timeout)
    return ok, f"tcp {host or '127.0.0.1'}:{port} {'open' if ok else 'never opened'}"


def dependency_check(gateway: dict, endpoint: str | None = None, timeout: float = 20.0) -> tuple[bool, str]:
    """One request to the endpoint a gateway's dependencies surface on.

    An open socket only proves something is listening. For a gateway whose real
    dependency is an external service (here: the Kubernetes API), this asks the
    one documented route that needs that service, so the failure is attributed to
    the dependency instead of arriving later as a pile of confusing harness errors.

    Returns (ok, detail). ok is True when the gateway has no such check configured,
    or when the route answered at all with anything but a server error: a 401/403
    means the service is alive and enforcing auth, which is a question for the
    harness, not a dependency failure.
    """
    spec = gateway.get("dependency_check")
    if not spec:
        return True, ""
    base = (endpoint or gateway["endpoint"]).rstrip("/")
    url = base + spec["path"]
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return True, f"{spec['path']} answered {resp.status}"
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = (exc.read() or b"").decode("utf-8", "replace")[:300].strip()
        except Exception:  # noqa: BLE001 - a body we cannot read is not a reason to fail the check
            body = ""
        if exc.code in (401, 403):
            return True, f"{spec['path']} answered {exc.code} (auth enforced, gateway up)"
        if exc.code == 404:
            return True, f"{spec['path']} answered 404; dependency check path may differ in this version"
        detail = f"{spec['path']} returned {exc.code}" + (f": {body}" if body else "")
        return False, detail
    except Exception as exc:  # noqa: BLE001 - any failure to answer is the failure
        return False, f"{spec['path']} did not answer: {type(exc).__name__}: {exc}"


_HINT_PATTERNS = {
    "kubernetes": (
        "kubernetes", "kubeconfig", "kube", "in-cluster", "incluster", "cluster",
        "forbidden", "httprequestexception", "exception", "unhandled",
    ),
    # Microsoft MCP Gateway v1.0.1 exits before it serves anything: Program.cs:122
    # constructs a CosmosClient from an account endpoint the profile does not set,
    # and .NET throws while parsing the empty URI. The Kubernetes wall is behind
    # that one, so the hint has to name the crash that actually happened.
    "cosmos-endpoint": (
        "cosmos", "uriformatexception", "invalid uri", "hostname could not be parsed",
        "unhandled exception", "exception",
    ),
}


def extract_failure_hint(logs: str, kind: str | None, limit: int = 3, width: int = 700) -> str | None:
    """Pull the line that says why a container failed, out of its logs.

    Only used for gateways that declare what their failure looks like, so no other
    gateway's evidence changes. Returns None when nothing matches, which keeps the
    caller's message identical to what it was before.
    """
    if not kind or not logs:
        return None
    patterns = _HINT_PATTERNS.get(kind)
    if not patterns:
        return None
    hits: list[str] = []
    for line in logs.splitlines():
        low = line.lower()
        if any(p in low for p in patterns):
            hits.append(line.strip())
    if not hits:
        return None
    hits.sort(key=lambda l: 0 if ("exception" in l.lower() or "error" in l.lower()) else 1)
    chosen: list[str] = []
    for line in dict.fromkeys(hits):
        if len(" | ".join(chosen + [line])) > width:
            break
        chosen.append(line)
        if len(chosen) >= limit:
            break
    return " | ".join(chosen) or None
