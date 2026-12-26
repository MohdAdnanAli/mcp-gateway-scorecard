"""Docker and host facts. Nothing here is ever guessed: an unresolved value is None."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys


def _run(args: list[str], timeout: int = 60) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"{args[0]} not found"
    except PermissionError:
        # A docker binary can be present but not runnable (no daemon socket, or a
        # stub on PATH). Treat it as unavailable rather than crashing the run.
        return 126, "", f"{args[0]} is not executable by this user"
    except OSError as exc:
        return 126, "", f"{args[0]} failed: {exc}"
    except subprocess.TimeoutExpired:
        return 124, "", f"{' '.join(args)} timed out after {timeout}s"


def docker_available() -> bool:
    return shutil.which("docker") is not None


def docker_version() -> str | None:
    code, out, _ = _run(["docker", "version", "--format", "{{.Server.Version}}"])
    return out or None if code == 0 else None


def compose_version() -> str | None:
    code, out, _ = _run(["docker", "compose", "version", "--short"])
    return out or None if code == 0 else None


def image_digest(image: str) -> tuple[str | None, str | None]:
    """Return (digest, image_id) for a locally present image.

    The digest is read from RepoDigests, which is what a registry actually
    served. A tag alone is not evidence of what ran.
    """
    code, out, _ = _run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image])
    digest = None
    if code == 0 and out:
        try:
            for entry in json.loads(out) or []:
                if "@sha256:" in entry:
                    digest = entry.split("@", 1)[1]
                    break
        except json.JSONDecodeError:
            digest = None
    code2, image_id, _ = _run(["docker", "image", "inspect", "--format", "{{.Id}}", image])
    return digest, (image_id or None) if code2 == 0 else None


def image_labels(image: str) -> dict:
    code, out, _ = _run(["docker", "image", "inspect", "--format", "{{json .Config.Labels}}", image])
    if code != 0 or not out or out == "null":
        return {}
    try:
        return json.loads(out) or {}
    except json.JSONDecodeError:
        return {}


def service_health(profile: str, service: str, cwd: str | None = None) -> str | None:
    """The Compose health status of one service, or None when it has none.

    Read from `docker compose ps --format json`, which reports what the container
    itself says ("healthy", "starting", "unhealthy"), not what we hope. A service
    with no healthcheck reports no Health field, and the caller decides what that
    means rather than guessing here.
    """
    code, out, _ = compose(profile, "ps", cwd=cwd, extra=["--format", "json", service])
    if code != 0 or not out:
        return None
    rows: list[dict] = []
    try:
        parsed = json.loads(out)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    for row in rows:
        if not isinstance(row, dict):
            continue
        health = row.get("Health") or row.get("health")
        if isinstance(health, str) and health:
            return health.lower()
    return None


def compose(profile: str, action: str, cwd: str | None = None, extra: list[str] | None = None) -> tuple[int, str, str]:
    args = ["docker", "compose", "--profile", profile, action]
    if extra:
        args.extend(extra)
    return _run(args, timeout=600) if action == "up" else _run(args, timeout=300)


def host_info() -> dict:
    mem_mb = None
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    mem_mb = int(line.split()[1]) // 1024
                    break
    except OSError:
        mem_mb = None
    hostname = socket.gethostname()
    return {
        "os": platform.system() or "unknown",
        "arch": platform.machine() or "unknown",
        "kernel": platform.release() or None,
        "python": platform.python_version(),
        "docker_version": docker_version(),
        "compose_version": compose_version(),
        "cpu_count": os.cpu_count() or 0,
        "memory_mb": mem_mb,
        "host_id": hashlib.sha256(hostname.encode()).hexdigest()[:12],
    }


if __name__ == "__main__":
    print(json.dumps(host_info(), indent=2))
    sys.exit(0)
