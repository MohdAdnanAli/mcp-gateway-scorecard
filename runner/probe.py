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
