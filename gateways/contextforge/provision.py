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

Usage
    python3 gateways/contextforge/provision.py --base-url http://127.0.0.1:4444 \\
        --env-file .env --token-env ALICE_TOKEN

Secrets are read from the environment (or --env-file) and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import urllib.error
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
    value = (os.environ.get(name) or env.get(name) or default or "").strip()
    if not value:
        raise SystemExit(f"provision: {name} is not set (environment or .env)")
    return value


def request(method: str, url: str, *, body: dict | None = None,
            token: str | None = None, headers: dict | None = None,
            timeout: float = 20.0) -> tuple[int, dict | str]:
    """One HTTP call. Returns (status, parsed body or raw text); never raises on 4xx."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json, text/event-stream")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except (urllib.error.URLError, OSError) as exc:
        return 0, f"{type(exc).__name__}: {exc}"
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw


def short(payload: dict | str, limit: int = 300) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return text[:limit]


def login(base: str, env: dict[str, str]) -> tuple[str | None, str]:
    email = setting(env, "PLATFORM_ADMIN_EMAIL", "admin@example.com")
    password = setting(env, "PLATFORM_ADMIN_PASSWORD")
    status, body = request("POST", f"{base}/auth/login", body={"email": email, "password": password})
    if status != 200 or not isinstance(body, dict):
        return None, f"login as {email} failed: HTTP {status} {short(body)}"
    token = body.get("access_token")
    if not token:
        return None, f"login as {email} returned no access_token: {short(body)}"
    return token, ""


def create_users(base: str, token: str, env: dict[str, str],
                 identities: tuple[str, ...]) -> tuple[list[str], list[str], list[str]]:
    """Create each identity. Returns (created, existing, errors)."""
    password = setting(env, "DEFAULT_USER_PASSWORD")
    created: list[str] = []
    existing: list[str] = []
    errors: list[str] = []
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
            errors.append(f"{email}: HTTP {status} {short(body)}")
    return created, existing, errors


def ensure_team(base: str, token: str, name: str) -> tuple[str | None, str]:
    """Create the team the pilot identities join; return its id."""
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
        return None, f"team created but no id in the reply: {short(body)}"
    return None, f"creating team {name} failed: HTTP {status} {short(body)}"


def ensure_members(base: str, token: str, team_id: str,
                   identities: tuple[str, ...], role: str = "member") -> tuple[list[str], str]:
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
            return added, f"adding {email} to the team failed: HTTP {status} {short(body)}"
    return added, ""


def grant_execute_role(base: str, token: str, identities: tuple[str, ...],
                       team_id: str | None = None) -> tuple[list[str], str]:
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
        return [], f"listing roles failed: HTTP {status} {short(body)}"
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
            return [], f"creating the {wanted} role failed: HTTP {status} {short(body)}"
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
        body_out = {"role_id": role_id, "scope": "global"}
        status, body = request("POST", f"{base}/rbac/users/{email}/roles", token=token,
                               body=body_out)
        if status not in (200, 201):
            return granted, f"assigning developer to {email} failed: HTTP {status} {short(body)}"
        granted.append(email)
    return granted, ""


def register_upstream(base: str, token: str, name: str, url: str,
                      description: str) -> tuple[dict | None, str]:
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
    return None, f"registering {name} at {url} failed: HTTP {status} {short(body)}"


def mcp_call(base: str, token: str, method: str, params: dict | None = None,
             session: str | None = None) -> tuple[int, dict | str, dict]:
    headers = {"Mcp-Session-Id": session} if session else {}
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return request("POST", f"{base}/mcp", body=body, token=token, headers=headers)


def probe_tools(base: str, token: str) -> tuple[list[str], str]:
    """initialize then tools/list, exactly as the pilot's cases will."""
    status, body = mcp_call(base, token, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "scorecard-provision", "version": "0"}})
    if status != 200 or not isinstance(body, dict) or "result" not in body:
        return [], f"initialize failed: HTTP {status} {short(body)}"
    status, body = mcp_call(base, token, "tools/list")
    if status != 200 or not isinstance(body, dict):
        return [], f"tools/list failed: HTTP {status} {short(body)}"
    tools = (body.get("result") or {}).get("tools") or []
    names = [t.get("name") for t in tools if isinstance(t, dict) and t.get("name")]
    if not names:
        return [], ""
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
    return names, ""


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
                        help="do not assign the team_admin role; a plain team member cannot execute tools")
    parser.add_argument("--grant-role", action="store_true",
                        help=("also assign the gateway's developer role, which carries tools.execute. "
                              "Off by default: measured on 1.1.2, a user with that role and no team sees "
                              "an empty tools/list, so it trades a refusal for a blind client. Left as a "
                              "decision, not a default: see the note in the report"))
    parser.add_argument("--no-upstream", action="store_true",
                        help="create the users only; do not register the fixture")
    args = parser.parse_args(argv)

    base = args.base_url.rstrip("/")
    env = read_env_file(args.env_file)
    identities = tuple(args.identity) if args.identity else DEFAULT_IDENTITIES
    report: dict = {"base_url": base, "ok": False, "steps": []}

    token, problem = login(base, env)
    if not token:
        report["error"] = problem
        report["steps"].append({"step": "login", "ok": False, "detail": problem})
        print(json.dumps(report, indent=2))
        return 1
    report["steps"].append({"step": "login", "ok": True,
                            "detail": "platform admin session token"})

    created, existing, errors = create_users(base, token, env, identities)
    report["users"] = {"created": created, "existing": existing, "errors": errors}
    report["steps"].append({"step": "create-users", "ok": not errors,
                            "detail": f"{len(created)} created, {len(existing)} already present"})
    if errors:
        report["error"] = "could not create every identity: " + "; ".join(errors)
        print(json.dumps(report, indent=2))
        return 1

    team_id = None
    if args.team:
        team_id, note = ensure_team(base, token, args.team)
        if not team_id:
            report["error"] = note
            report["steps"].append({"step": "create-team", "ok": False, "detail": note})
            print(json.dumps(report, indent=2))
            return 1
        added, problem = ensure_members(base, token, team_id, identities)
        report["team"] = {"name": args.team, "id": team_id, "members": added,
                          "result": note, "errors": [problem] if problem else []}
        report["steps"].append({"step": "create-team", "ok": not problem,
                                "detail": f"{note}; {len(added)} members" if not problem else problem})
        if problem:
            report["error"] = problem
            print(json.dumps(report, indent=2))
            return 1

    if args.no_grant_role:
        report["steps"].append({"step": "grant-execute-role", "ok": True,
                                "detail": "skipped (--grant-role not given)"})
        report["roles"] = {"granted": [], "skipped": True}
    else:
        granted, problem = grant_execute_role(base, token, identities, team_id)
        report["roles"] = {"granted": granted, "errors": [problem] if problem else []}
        report["steps"].append({"step": "grant-execute-role", "ok": not problem,
                                "detail": f"pilot_executor role on {len(granted)} identities" if not problem
                                else problem})
        if problem:
            report["error"] = problem
            print(json.dumps(report, indent=2))
            return 1

    upstream = None
    if not args.no_upstream:
        upstream, note = register_upstream(
            base, token, args.upstream_name, args.upstream_url,
            "mock MCP fixture the scorecard's cases call")
        report["upstream"] = {"name": args.upstream_name, "url": args.upstream_url,
                              "result": note,
                              "reachable": (upstream or {}).get("reachable")}
        if upstream is None:
            report["error"] = note
            report["steps"].append({"step": "register-upstream", "ok": False, "detail": note})
            print(json.dumps(report, indent=2))
            return 1
        report["steps"].append({"step": "register-upstream", "ok": True, "detail": note})
        if upstream.get("reachable") is False:
            report["error"] = (f"{args.upstream_name} is registered but not reachable at "
                               f"{args.upstream_url}")
            print(json.dumps(report, indent=2))
            return 1

    token_value = (os.environ.get(args.token_env) or env.get(args.token_env) or "").strip()
    if not token_value:
        report["tools"] = {"checked": False,
                           "detail": f"{args.token_env} is not set, so tools/list was not probed"}
        report["steps"].append({"step": "tools-list", "ok": False,
                                "detail": f"{args.token_env} is not set"})
        print(json.dumps(report, indent=2))
        return 1

    names, problem = probe_tools(base, token_value)
    report["tools"] = {"checked": True, "count": len(names), "names": names,
                       "prefix": f"{args.upstream_name}-"}
    if problem:
        report["error"] = problem
        report["steps"].append({"step": "tools-list", "ok": False, "detail": problem})
        print(json.dumps(report, indent=2))
        return 1
    if not names:
        report["error"] = ("initialize succeeded but tools/list is empty: the gateway has no "
                           "tool to serve")
        report["steps"].append({"step": "tools-list", "ok": False, "detail": "empty tools/list"})
        print(json.dumps(report, indent=2))
        return 1

    if CALL_REFUSAL:
        report["call_probe"] = {"ok": False, "detail": CALL_REFUSAL[0]}
        report["steps"].append({"step": "tools-call", "ok": False, "detail": CALL_REFUSAL[0]})
    else:
        report["steps"].append({"step": "tools-call", "ok": True, "detail": "a tool call was served"})
    report["steps"].append({"step": "tools-list", "ok": True,
                            "detail": f"{len(names)} tools, namespaced {args.upstream_name}-*"})
    report["ok"] = True
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
