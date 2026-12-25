#!/usr/bin/env python3
"""Provision IBM ContextForge so the pilot's identities can actually use it.

ContextForge refuses any principal that has no row in its own user table
(REQUIRE_USER_IN_DB, on by default), and it serves an empty tools/list until an
upstream MCP server is registered. Both are provisioning, not gateway behaviour:
without them the pilot's tokens are refused before any authorization question is
asked, and a run reports twelve "error" rows that measure our setup instead of
the gateway. This script does the provisioning once, after readiness, and proves
the result with the same two calls the pilot will make.

What it does, in this order (every step observed against ContextForge 1.1.2):

  1. POST /auth/login with the platform admin's email and password. This is the
     only token that carries admin authority: an IdP-minted token whose subject
     is the admin is refused ("Admin access denied for public-only token",
     because it carries no teams claim), so the session token is what is used.
  2. POST /auth/email/admin/users for each identity. The IdP mints `sub` as these
     addresses, and ContextForge uses a non-UUID `sub` as the user's email, so the
     two have to agree exactly. Already-existing users are not an error: the
     profile can be brought up twice.
  3. POST /gateways to register the mock MCP fixture as an upstream server, then
     read it back: the gateway reports reachable and discovers the fixture's
     tools. Tool names are namespaced by the gateway slug (see --upstream-name),
     which is why the runner applies the same prefix to the policy it writes.
  4. initialize + tools/list on /mcp with a real IdP token, which is the check
     that matters: an empty list here means the pilot has nothing to call.

It prints one JSON object and exits non-zero when the gateway is not usable, so
the runner can report that instead of running twelve cases against nothing.

Every step says which step it is, and every failed step carries the HTTP status
and response body it got. Two things are never written: a request body (the
login body holds the admin password) and the body of a successful login (it
holds the session token). A success line carries the status and the byte count.

Settings arrive under two names, and both are accepted
-----------------------------------------------------
compose passes this gateway's settings into the *container* under the names
ContextForge reads (PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD,
DEFAULT_USER_PASSWORD) from the values ./reproduce.sh writes into .env
(CONTEXTFORGE_ADMIN_EMAIL, CONTEXTFORGE_ADMIN_PASSWORD,
CONTEXTFORGE_DEFAULT_USER_PASSWORD). This script runs on the host, next to
.env, so it sees only the second set. It used to read only the first, found no
PLATFORM_ADMIN_PASSWORD, and exited before its first HTTP call - with the
reason on stderr and an empty stdout, which the runner reported as
"provisioning failed". SETTING_ALIASES below is the fix: each setting is looked
up under every name it can arrive as, and the report records which name was
used (never the value).

Usage
    python3 gateways/contextforge/provision.py --base-url http://127.0.0.1:4444 \\
        --env-file .env --token-env ALICE_TOKEN [--log-file results/raw/provision-contextforge.log]

Secrets are read from the environment (or --env-file) and never printed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pathlib
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_IDENTITIES = (
    "alice@pilot-scorecard.com",
    "bob@pilot-scorecard.com",
    "alice_write@pilot-scorecard.com",
    "parent@pilot-scorecard.com",
    "child@pilot-scorecard.com",
)

# The fixture's tools are prefixed with the slug of the gateway that fronts them,
# so the prefix is a function of the name given here. runner/gateways.py carries
# the same string as tool_name_prefix and applies it to every generated policy.
DEFAULT_UPSTREAM_NAME = "pilot-fixture"

# Filled when the gateway lists tools but refuses a tools/call; reported, not fatal.
CALL_REFUSAL: list[str] = []

# Every name each setting is allowed to arrive under, in precedence order. The
# first name is the one the container reads; the second is the one ./reproduce.sh
# writes into .env for compose to map onto it. A value in the process
# environment wins over the same name in .env; a name earlier in the tuple wins
# over a later one regardless of where it was found.
SETTING_ALIASES: dict[str, tuple[str, ...]] = {
    "PLATFORM_ADMIN_EMAIL": ("PLATFORM_ADMIN_EMAIL", "CONTEXTFORGE_ADMIN_EMAIL"),
    "PLATFORM_ADMIN_PASSWORD": ("PLATFORM_ADMIN_PASSWORD", "CONTEXTFORGE_ADMIN_PASSWORD"),
    "DEFAULT_USER_PASSWORD": ("DEFAULT_USER_PASSWORD", "CONTEXTFORGE_DEFAULT_USER_PASSWORD"),
}
SETTING_DEFAULTS = {"PLATFORM_ADMIN_EMAIL": "admin@example.com"}

# Which name each setting was resolved from, for the report. Names only: the
# report is printed into the run log, so no value ever goes in here.
SETTING_SOURCES: dict[str, str] = {}

# One record per HTTP exchange, in order. Printed with the report, so a failure
# can be read without re-running anything.
EXCHANGES: list[dict] = []

CURRENT_STEP = "startup"
TRACE_PATH: pathlib.Path | None = None
# How the .env looked, for a message that has to say where a setting was looked for.
ENV_FILE_NOTE = "no --env-file was given"


class ProvisionFailure(Exception):
    """A step failed. Carries the step, the message, and the exchange that failed."""

    def __init__(self, step: str, detail: str, http: dict | None = None) -> None:
        super().__init__(detail)
        self.step = step
        self.detail = detail
        self.http = http


def trace(line: str) -> None:
    """One line to stderr (which the runner forwards into scorecard-run.log) and to --log-file."""
    sys.stderr.write(f"provision: {line}\n")
    sys.stderr.flush()
    if TRACE_PATH is not None:
        try:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            with TRACE_PATH.open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {line}\n")
        except OSError:
            pass  # a trace file that cannot be written must not break provisioning


@contextlib.contextmanager
def step(name: str):
    """Name the step being attempted, so anything that fails inside can say so."""
    global CURRENT_STEP
    previous = CURRENT_STEP
    CURRENT_STEP = name
    trace(f"step {name}")
    try:
        yield
    finally:
        CURRENT_STEP = previous


def read_env_file(path: str | None) -> dict[str, str]:
    """KEY=VALUE lines, comments ignored, no expansion. Compose's .env subset."""
    out: dict[str, str] = {}
    if not path or not os.path.exists(path):
        return out
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key.strip()] = value
    return out


def setting(env: dict[str, str], name: str, default: str | None = None) -> str:
    """Resolve one setting under every name it can arrive as, and record which one matched."""
    names = SETTING_ALIASES.get(name, (name,))
    if default is None:
        default = SETTING_DEFAULTS.get(name)
    for candidate in names:
        from_env = (os.environ.get(candidate) or "").strip()
        from_file = (env.get(candidate) or "").strip()
        value = from_env or from_file
        if value:
            SETTING_SOURCES[name] = f"{candidate} (from {'environment' if from_env else '.env'})"
            return value
    if default is not None:
        SETTING_SOURCES[name] = (f"built-in default {default!r} "
                                 f"(looked for {', '.join(names)} in the environment and .env)")
        return default
    raise ProvisionFailure(
        CURRENT_STEP,
        (f"{name} is not set: looked for {', '.join(names)} in the environment and in the .env "
         f"file ({ENV_FILE_NOTE}). ./reproduce.sh writes the CONTEXTFORGE_* names and compose maps "
         f"them onto the container's PLATFORM_*/DEFAULT_USER_* names, so one of each pair has to "
         f"reach here."),
        None)


def short(payload: dict | str, limit: int = 400) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return text[:limit]


def request(method: str, url: str, *, body: dict | None = None,
            token: str | None = None, headers: dict | None = None,
            timeout: float = 20.0) -> tuple[int, dict | str]:
    """One HTTP call. Returns (status, parsed body or raw text); never raises on 4xx.

    Records the exchange and traces it. The request body is never traced (the
    login body holds the admin password) and a 2xx response body is traced only
    by size (the login response holds the session token).
    """
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json, text/event-stream")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    path = urllib.parse.urlsplit(url).path or "/"
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except (urllib.error.URLError, OSError) as exc:
        # Not an HTTP answer at all: the gateway is not listening, or the socket died.
        detail = f"{method} {path} -> no HTTP response: {type(exc).__name__}: {exc}"
        EXCHANGES.append({"step": CURRENT_STEP, "method": method, "path": path,
                          "status": 0, "body": f"{type(exc).__name__}: {exc}"})
        trace(detail)
        return 0, f"{type(exc).__name__}: {exc}"
    try:
        payload: dict | str = json.loads(raw)
    except json.JSONDecodeError:
        payload = raw
    ok = 200 <= status < 300
    EXCHANGES.append({"step": CURRENT_STEP, "method": method, "path": path,
                      "status": status, "body": None if ok else short(payload)})
    if ok:
        trace(f"{method} {path} -> {status} ({len(raw)} bytes)")
    else:
        trace(f"{method} {path} -> {status} {short(payload)}")
    return status, payload


def http_failure(method: str, path: str, status: int, payload: dict | str) -> dict:
    return {"method": method, "path": path, "status": status, "body": short(payload)}


def login(base: str, env: dict[str, str]) -> str:
    email = setting(env, "PLATFORM_ADMIN_EMAIL")
    password = setting(env, "PLATFORM_ADMIN_PASSWORD")
    status, body = request("POST", f"{base}/auth/login",
                           body={"email": email, "password": password})
    if status != 200 or not isinstance(body, dict):
        raise ProvisionFailure(
            "login",
            (f"login as {email} failed: HTTP {status} {short(body)}. ContextForge answers 401 for "
             f"a wrong password, 422 when the address is not a valid email to its EmailStr check "
             f"(.test, .invalid and .example as a TLD are special-use and refused), and 0 when the "
             f"gateway is not listening"),
            http_failure("POST", "/auth/login", status, body))
    token = body.get("access_token")
    if not token:
        raise ProvisionFailure("login", f"login as {email} returned no access_token: {short(body)}",
                               http_failure("POST", "/auth/login", status, body))
    return token


def create_users(base: str, token: str, env: dict[str, str],
                 identities: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """Create each identity. Returns (created, existing); raises on a real failure."""
    password = setting(env, "DEFAULT_USER_PASSWORD")
    created: list[str] = []
    existing: list[str] = []
    for email in identities:
        status, body = request(
            "POST", f"{base}/auth/email/admin/users", token=token,
            body={"email": email, "password": password, "full_name": email,
                  "is_admin": False, "is_active": True})
        if status in (200, 201):
            created.append(email)
        elif status in (400, 409) and "exist" in short(body).lower():
            existing.append(email)
        else:
            raise ProvisionFailure(
                "create-users", f"creating {email} failed: HTTP {status} {short(body)}",
                http_failure("POST", "/auth/email/admin/users", status, body))
    return created, existing


def ensure_team(base: str, token: str, name: str) -> tuple[str, str]:
    """Create the team the pilot identities join; return (id, note)."""
    status, body = request("GET", f"{base}/teams", token=token)
    if status == 200:
        teams = body if isinstance(body, list) else (body or {}).get("teams") or []
        for team in teams:
            if isinstance(team, dict) and team.get("name") == name:
                return str(team.get("id")), "already present"
    status, body = request("POST", f"{base}/teams/", token=token,
                           body={"name": name,
                                 "description": "pilot identities for the MCP gateway scorecard",
                                 "visibility": "private"})
    if status in (200, 201) and isinstance(body, dict):
        team_id = body.get("id") or (body.get("team") or {}).get("id")
        if team_id:
            return str(team_id), "created"
        raise ProvisionFailure("create-team",
                               f"team created but no id in the reply: HTTP {status} {short(body)}",
                               http_failure("POST", "/teams/", status, body))
    raise ProvisionFailure("create-team",
                           f"creating team {name} failed: HTTP {status} {short(body)}",
                           http_failure("POST", "/teams/", status, body))


def ensure_members(base: str, token: str, team_id: str,
                   identities: tuple[str, ...], role: str = "member") -> list[str]:
    """Put each identity in the team. Already a member is not an error."""
    added: list[str] = []
    for email in identities:
        status, body = request("POST", f"{base}/teams/{team_id}/members", token=token,
                               body={"email": email, "role": role})
        if status in (200, 201):
            added.append(email)
        elif "exist" in short(body).lower() or status == 409:
            added.append(email)
        else:
            raise ProvisionFailure(
                "create-team", f"adding {email} to the team failed: HTTP {status} {short(body)}",
                http_failure("POST", f"/teams/{team_id}/members", status, body))
    return added


def grant_execute_role(base: str, token: str, identities: tuple[str, ...],
                       team_id: str | None = None) -> list[str]:
    """Give each identity the role that lets it execute a tool, idempotently.

    A user created through /auth/email/admin/users lands with the gateway's
    default global role (platform_viewer, config.py default_user_role), which has
    tools.read and not tools.execute: tools/list works and every tools/call is
    refused with "Streamable HTTP RBAC denied: permission=tools.execute", which the
    MCP endpoint reports as JSON-RPC -32603 "Internal server error". A pilot
    identity that cannot execute anything cannot be measured - every case would
    look denied, including the control calls - so the role is part of provisioning,
    and the run notes say which role was granted.

    The role is the gateway's own "developer" system role (bootstrap_db.py: it
    carries tools.execute). Roles are assigned by name because their ids are
    generated per database.
    """
    status, body = request("GET", f"{base}/rbac/roles", token=token)
    if status != 200 or not isinstance(body, (list, dict)):
        raise ProvisionFailure("grant-execute-role",
                               f"listing roles failed: HTTP {status} {short(body)}",
                               http_failure("GET", "/rbac/roles", status, body))
    roles = body if isinstance(body, list) else (body.get("roles") or [])
    # The built-in roles that carry tools.execute (developer, team_admin) are
    # team-scoped: granted with scope=global they are either rejected (400) or
    # accepted and then not applied to a public tool call, which still resolves
    # against the caller's global role and is refused. So the pilot defines one
    # global role with exactly the permissions an ordinary deployed caller needs
    # and grants that. It is the gateway's own RBAC API, and run.notes says so.
    wanted = "pilot_executor"
    role = next((r for r in roles if isinstance(r, dict) and r.get("name") == wanted), None)
    if not role:
        status, body = request("POST", f"{base}/rbac/roles", token=token,
                               body={"name": wanted, "scope": "global",
                                     "description": "scorecard pilot caller: may list and call tools",
                                     "permissions": ["tools.read", "tools.execute", "tools.preview",
                                                     "servers.use", "gateways.read"]})
        if status in (200, 201) and isinstance(body, dict):
            role = body
        elif "exist" in short(body).lower():
            status, body = request("GET", f"{base}/rbac/roles", token=token)
            roles = body if isinstance(body, list) else (body or {}).get("roles") or []
            role = next((r for r in roles if isinstance(r, dict) and r.get("name") == wanted), None)
        if not role:
            raise ProvisionFailure("grant-execute-role",
                                   f"creating the {wanted} role failed: HTTP {status} {short(body)}",
                                   http_failure("POST", "/rbac/roles", status, body))
    role_id = role.get("id")
    granted: list[str] = []
    for email in identities:
        status, body = request("GET", f"{base}/rbac/users/{email}/roles", token=token)
        existing = body if isinstance(body, list) else ((body or {}).get("roles") or [])
        if any(isinstance(r, dict) and (r.get("role_id") == role_id or r.get("id") == role_id)
               for r in existing):
            granted.append(email)
            continue
        # Scope matters: measured on 1.1.2, a team-scoped role does not satisfy the
        # tools.execute check on a public tool (the caller still falls back to the
        # default global platform_viewer role and is refused), while the same role
        # granted globally is accepted. The grant is therefore global, and the run
        # notes say so.
        status, body = request("POST", f"{base}/rbac/users/{email}/roles", token=token,
                               body={"role_id": role_id, "scope": "global"})
        if status not in (200, 201):
            raise ProvisionFailure(
                "grant-execute-role",
                f"assigning {wanted} to {email} failed: HTTP {status} {short(body)}",
                http_failure("POST", f"/rbac/users/{email}/roles", status, body))
        granted.append(email)
    return granted


def register_upstream(base: str, token: str, name: str, url: str,
                      description: str) -> tuple[dict, str]:
    """Register the fixture as an upstream MCP server, idempotently."""
    status, body = request("GET", f"{base}/gateways", token=token)
    if status == 200:
        listed = body if isinstance(body, list) else (body or {}).get("gateways") or []
        for item in listed:
            if isinstance(item, dict) and item.get("name") == name:
                return item, "already registered"
    payload = {"name": name, "url": url, "transport": "STREAMABLEHTTP",
               "description": description}
    status, body = request("POST", f"{base}/gateways", token=token, body=payload)
    if status in (200, 201) and isinstance(body, dict):
        return body, "registered"
    if status in (400, 409) and "exist" in short(body).lower():
        return {"name": name, "url": url}, "already registered"
    raise ProvisionFailure(
        "register-upstream", f"registering {name} at {url} failed: HTTP {status} {short(body)}",
        http_failure("POST", "/gateways", status, body))


def mcp_call(base: str, token: str, method: str, params: dict | None = None,
             session: str | None = None) -> tuple[int, dict | str]:
    headers = {"Mcp-Session-Id": session} if session else {}
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return request("POST", f"{base}/mcp", body=body, token=token, headers=headers)


def probe_tools(base: str, token: str) -> list[str]:
    """initialize then tools/list, exactly as the pilot's cases will."""
    status, body = mcp_call(base, token, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "scorecard-provision", "version": "0"}})
    if status != 200 or not isinstance(body, dict) or "result" not in body:
        raise ProvisionFailure("tools-list", f"initialize failed: HTTP {status} {short(body)}",
                               http_failure("POST", "/mcp", status, body))
    status, body = mcp_call(base, token, "tools/list")
    if status != 200 or not isinstance(body, dict):
        raise ProvisionFailure("tools-list", f"tools/list failed: HTTP {status} {short(body)}",
                               http_failure("POST", "/mcp", status, body))
    tools = (body.get("result") or {}).get("tools") or []
    names = [t.get("name") for t in tools if isinstance(t, dict) and t.get("name")]
    if not names:
        raise ProvisionFailure(
            "tools-list",
            (f"initialize succeeded but tools/list is empty (HTTP {status}): the gateway has no "
             f"tool to serve. Either the upstream registration above did not reach the fixture, or "
             f"this caller sees no server"),
            http_failure("POST", "/mcp", status, body))
    # tools/list is not enough: a user can be allowed to read the list and refused
    # tools.execute, and that refusal arrives as JSON-RPC -32603 "Internal server
    # error", which a listing check never sees.
    probe = next((n for n in names if n.endswith("-echo") or n == "echo"), None)
    if probe:
        status, body = mcp_call(base, token, "tools/call",
                                {"name": probe, "arguments": {"text": "provision"}})
        result = (body or {}).get("result") if isinstance(body, dict) else None
        if status != 200 or not result or (body or {}).get("error"):
            # Not fatal: the gateway serves tools, it just refuses this caller the
            # permission to execute one (RBAC, tools.execute). That is a finding for
            # the rows to record, not a reason to call the gateway unusable.
            CALL_REFUSAL.append(f"tools/call to {probe} was refused: HTTP {status} {short(body)}")
    return names


def run(args, env: dict[str, str], identities: tuple[str, ...], report: dict) -> None:
    """Every step, in order. Raises ProvisionFailure with the step and the exchange."""
    base = args.base_url.rstrip("/")
    with step("login"):
        token = login(base, env)
    report["steps"].append({"step": "login", "ok": True,
                            "detail": f"platform admin session token for {SETTING_SOURCES.get('PLATFORM_ADMIN_EMAIL')}"})

    with step("create-users"):
        created, existing = create_users(base, token, env, identities)
    report["users"] = {"created": created, "existing": existing}
    report["steps"].append({"step": "create-users", "ok": True,
                            "detail": f"{len(created)} created, {len(existing)} already present"})

    team_id = None
    if args.team:
        with step("create-team"):
            team_id, note = ensure_team(base, token, args.team)
            added = ensure_members(base, token, team_id, identities)
        report["team"] = {"name": args.team, "id": team_id, "members": added, "result": note}
        report["steps"].append({"step": "create-team", "ok": True,
                                "detail": f"{note}; {len(added)} members"})

    if args.no_grant_role:
        report["steps"].append({"step": "grant-execute-role", "ok": True,
                                "detail": "skipped (--no-grant-role)"})
        report["roles"] = {"granted": [], "skipped": True}
    else:
        with step("grant-execute-role"):
            granted = grant_execute_role(base, token, identities, team_id)
        report["roles"] = {"granted": granted}
        report["steps"].append({"step": "grant-execute-role", "ok": True,
                                "detail": f"pilot_executor role on {len(granted)} identities"})

    if not args.no_upstream:
        with step("register-upstream"):
            upstream, note = register_upstream(
                base, token, args.upstream_name, args.upstream_url,
                "mock MCP fixture the scorecard's cases call")
        report["upstream"] = {"name": args.upstream_name, "url": args.upstream_url,
                              "result": note, "reachable": (upstream or {}).get("reachable")}
        report["steps"].append({"step": "register-upstream", "ok": True, "detail": note})
        if upstream.get("reachable") is False:
            raise ProvisionFailure(
                "register-upstream",
                (f"{args.upstream_name} is registered but not reachable at {args.upstream_url}. "
                 f"SSRF_ALLOW_PRIVATE_NETWORKS has to be true for a private Compose address, and "
                 f"the fixture has to be up on the scorecard network"),
                None)

    token_value = (os.environ.get(args.token_env) or env.get(args.token_env) or "").strip()
    if not token_value:
        raise ProvisionFailure(
            "tools-list",
            (f"{args.token_env} is not set, so tools/list was not probed. The bootstrap mints the "
             f"identity set into the runner's environment (tests/idp/mint.py); without it there is "
             f"no token to check the served manifest with"),
            None)

    with step("tools-list"):
        names = probe_tools(base, token_value)
    report["tools"] = {"checked": True, "count": len(names), "names": names,
                       "prefix": f"{args.upstream_name}-"}
    report["steps"].append({"step": "tools-list", "ok": True,
                            "detail": f"{len(names)} tools, namespaced {args.upstream_name}-*"})

    if CALL_REFUSAL:
        report["call_probe"] = {"ok": False, "detail": CALL_REFUSAL[0]}
        report["steps"].append({"step": "tools-call", "ok": False, "detail": CALL_REFUSAL[0]})
    else:
        report["steps"].append({"step": "tools-call", "ok": True,
                                "detail": "a tool call was served"})


def fail(report: dict, failure: ProvisionFailure) -> int:
    """Print the report and one line that names the step, the status and the body."""
    report["ok"] = False
    report["failed_step"] = failure.step
    report["error"] = failure.detail
    if failure.http:
        report["http_failure"] = failure.http
    report["steps"].append({"step": failure.step, "ok": False, "detail": failure.detail})
    report["settings"] = SETTING_SOURCES
    trace(f"FAILED at step {failure.step}: {failure.detail}")
    print(json.dumps(report, indent=2))
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:4444")
    parser.add_argument("--env-file", default=None, help=".env to read settings from")
    parser.add_argument("--identity", action="append", default=None,
                        help="email to create; repeatable (default: the pilot's five)")
    parser.add_argument("--upstream-name", default=DEFAULT_UPSTREAM_NAME)
    parser.add_argument("--upstream-url", default="http://mock-mcp:8931/mcp")
    parser.add_argument("--token-env", default="ALICE_TOKEN",
                        help="env var holding an IdP token for the tools/list check")
    parser.add_argument("--team", default="pilot-scorecard",
                        help=("team to create and put the identities in ('' to skip). A deployed "
                              "gateway puts its callers in a team; a caller on the default viewer "
                              "role alone cannot execute any tool"))
    parser.add_argument("--no-grant-role", action="store_true",
                        help="do not assign the pilot_executor role; a plain team member cannot execute tools")
    parser.add_argument("--grant-role", action="store_true",
                        help=("kept for compatibility; the pilot_executor role is granted unless "
                              "--no-grant-role is given"))
    parser.add_argument("--no-upstream", action="store_true",
                        help="create the users only; do not register the fixture")
    parser.add_argument("--log-file", default=None,
                        help=("append the step and HTTP trace to this file. The runner points it at "
                              "results/raw/provision-<gateway>.log so a failed run leaves the trace "
                              "next to its records, not only in the run log"))
    args = parser.parse_args(argv)

    global TRACE_PATH
    if args.log_file:
        TRACE_PATH = pathlib.Path(args.log_file)
        try:
            TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
            TRACE_PATH.write_text(f"provision trace for {args.base_url}\n", encoding="utf-8")
        except OSError as exc:
            TRACE_PATH = None
            trace(f"could not write the trace file: {exc}")

    global ENV_FILE_NOTE
    base = args.base_url.rstrip("/")
    env = read_env_file(args.env_file)
    if args.env_file:
        ENV_FILE_NOTE = (f"{args.env_file}: {len(env)} settings"
                         if env else f"{args.env_file} holds no settings")
    identities = tuple(args.identity) if args.identity else DEFAULT_IDENTITIES
    report: dict = {"base_url": base, "ok": False, "steps": [], "http": EXCHANGES}

    try:
        run(args, env, identities, report)
    except ProvisionFailure as failure:
        return fail(report, failure)
    except Exception:  # noqa: BLE001 - an unexpected error is still a failure that must say so
        last = traceback.format_exc().strip().splitlines()
        return fail(report, ProvisionFailure(
            CURRENT_STEP, f"unexpected error: {last[-1] if last else 'unknown'} "
                          f"(traceback: {' | '.join(last[-4:])})", None))

    report["ok"] = True
    report["settings"] = SETTING_SOURCES
    trace("ok: the gateway is provisioned and serves the fixture's tools")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
