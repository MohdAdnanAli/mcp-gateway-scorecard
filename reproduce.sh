#!/usr/bin/env bash
# The one command. Brings up each gateway under its own profile, runs both
# harnesses against it, writes versioned results, rebuilds the scorecard.
#
#   ./reproduce.sh                 # every gateway
#   ./reproduce.sh agentgateway    # one gateway (repeatable via --gateway)
#   ./reproduce.sh --pilot         # the twelve pilot tests instead of the harnesses
#   ./reproduce.sh --pilot agentgateway
#   ./reproduce.sh --list          # show gateways and harnesses
#   ./reproduce.sh --env-only      # write/top up .env with the generated secrets, then stop
#
# Exit code 0 means results were written, not that every gateway scored well.
# A gateway that never came up is recorded as not-run with the reason.
#
# Requires: python3 (or python on Windows), docker with compose v2, and (for the harness rows)
# pip install -r requirements.txt. The runner itself needs no packages.
set -euo pipefail
cd "$(dirname "$0")"

need() { command -v "$1" >/dev/null 2>&1 || { echo "missing: $1" >&2; exit 2; }; }
# Python is `python3` on Linux and macOS, but on Windows it is usually `python`,
# and under Git Bash from the python.org installer `python3` may not exist at all.
# Resolve it once, honour a PYTHON already set in the environment, and use
# $PYTHON everywhere below.
if [ -z "${PYTHON:-}" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then PYTHON="$candidate"; break; fi
  done
fi
[ -n "${PYTHON:-}" ] || { echo "missing: python3 or python" >&2; exit 2; }
"$PYTHON" - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit("python 3.10+ required")
PY

# --------------------------------------------------------- generated secrets --
# ContextForge refuses to start with a placeholder or with a value under its own
# minimum, and the test IdP needs a signing key nobody committed. Every secret the
# stack requires is generated here, once, into .env; compose passes them in.
#
# Idempotent on purpose. An .env written before a setting existed is topped up
# instead of failing the next boot on a variable the file has never heard of, and
# an existing non-empty value is never replaced (a token minted under it stays
# valid across runs). Values are never printed: this script's output goes to the
# console log and to S3.
ensure_env() {
  [ -f .env ] || cp .env.example .env
  "$PYTHON" - <<'PY'
import base64
import pathlib
import re
import secrets
import string
import subprocess
import sys

path = pathlib.Path(".env")
text = path.read_text()
generated, kept, problems = [], [], []


def current(key):
    match = re.search(rf"^{re.escape(key)}=(.*)$", text, re.M)
    return (match.group(1).strip().strip('"').strip("'") if match else "")


def put(key, value):
    global text
    line = f"{key}={value}"
    if re.search(rf"^{re.escape(key)}=.*$", text, re.M):
        text = re.sub(rf"^{re.escape(key)}=.*$", lambda _m: line, text, count=1, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"


def ensure(key, make, why):
    if current(key):
        kept.append(key)
        return
    value = make()
    if not value:
        problems.append(f"{key}: {why}")
        return
    put(key, value)
    generated.append(f"{key} ({len(value)} chars)")


# Character set without # or $, so a generated value cannot start a comment or
# trip compose's variable interpolation. Three character classes minimum, which
# is what ContextForge's password policy asks of a user password.
SPECIALS = "!%^*()-_=+@"


def password(length=28):
    alphabet = string.ascii_letters + string.digits + SPECIALS
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        classes = sum((
            any(c.islower() for c in value),
            any(c.isupper() for c in value),
            any(c.isdigit() for c in value),
            any(c in SPECIALS for c in value),
        ))
        if classes >= 3:
            return value


def rsa_signing_key():
    """base64 of a PEM RSA-2048 key: openssl generates it, one line travels."""
    try:
        proc = subprocess.run(["openssl", "genrsa", "2048"], capture_output=True,
                              text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0 or "PRIVATE KEY" not in proc.stdout:
        return ""
    return base64.b64encode(proc.stdout.encode()).decode()


# ContextForge v1.1.2 minimums (mcpgateway/config.py): jwt_secret_key and
# auth_encryption_secret are >= 32 chars with an entropy floor and are checked
# unconditionally; platform_admin_password and default_user_password are >= 12
# and are checked because EMAIL_AUTH_ENABLED defaults to true.
ensure("CONTEXTFORGE_JWT_SECRET_KEY", lambda: secrets.token_urlsafe(48), "could not generate")
ensure("CONTEXTFORGE_AUTH_ENCRYPTION_SECRET", lambda: secrets.token_urlsafe(48), "could not generate")
ensure("CONTEXTFORGE_ADMIN_PASSWORD", password, "could not generate")
ensure("CONTEXTFORGE_DEFAULT_USER_PASSWORD", password, "could not generate")
# The Postgres the gateway keeps its registry and revocation rows in. URL-safe on
# purpose: this value is interpolated into DATABASE_URL, where an '@' or ':' from
# the general password alphabet would end the userinfo part and the gateway would
# try to resolve a hostname that does not exist.
ensure("CONTEXTFORGE_DB_PASSWORD", lambda: secrets.token_urlsafe(24), "could not generate")
# The URL the gateway is started with, so that the runner can replace it with the
# sqlite fallback without a second compose file. Derived, never regenerated: it
# embeds the password above, which is generated once and kept.
if not current("CONTEXTFORGE_DATABASE_URL") and current("CONTEXTFORGE_DB_PASSWORD"):
    put("CONTEXTFORGE_DATABASE_URL",
        "postgresql+psycopg://postgres:" + current("CONTEXTFORGE_DB_PASSWORD")
        + "@contextforge-db:5432/mcp")
    generated.append("CONTEXTFORGE_DATABASE_URL (derived from CONTEXTFORGE_DB_PASSWORD)")

# The test IdP (tests/idp). The issuer is the host view, because the harness runs
# on the host; a gateway container reaches the same JWKS at http://test-idp:8088.
ensure("TEST_IDP_SIGNING_KEY", rsa_signing_key,
       "openssl genrsa is unavailable, so the test IdP has no key to sign with")
ensure("TEST_IDP_ISSUER", lambda: "http://127.0.0.1:8088", "could not set")
ensure("TEST_IDP_AUDIENCE", lambda: "mcp-gateway-scorecard", "could not set")
ensure("TEST_IDP_JWKS_URL", lambda: "http://127.0.0.1:8088/.well-known/jwks.json", "could not set")

path.write_text(text)
try:
    path.chmod(0o600)  # it holds the test IdP's private key
except OSError:
    pass
for item in generated:
    print(f"generated {item}")
if kept:
    print("kept existing " + ", ".join(kept))
for problem in problems:
    print(f"ERROR {problem}", file=sys.stderr)
PY
}

# ------------------------------------------------ the IdP keypair, as files ----
# ContextForge validates one algorithm against one key file (v1.1.2), so the test
# IdP's keypair has to exist on disk before compose starts it. Written here from
# the same TEST_IDP_SIGNING_KEY the IdP signs with, so the two cannot drift, and
# rewritten whenever the key changes. Gitignored; the private key is mode 0600.
write_idp_keypair() {
  "$PYTHON" - <<'PY'
import base64
import pathlib
import subprocess
import sys

env = {}
for line in pathlib.Path(".env").read_text().splitlines():
    if "=" in line and not line.strip().startswith("#"):
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip()

raw = env.get("TEST_IDP_SIGNING_KEY", "")
if not raw:
    print("warn: no TEST_IDP_SIGNING_KEY, so ContextForge has no IdP keypair", file=sys.stderr)
    raise SystemExit(0)
try:
    pem = base64.b64decode(raw, validate=True).decode("utf-8")
except Exception:  # noqa: BLE001 - a raw PEM is fine too
    pem = raw
if "PRIVATE KEY" not in pem:
    print("warn: TEST_IDP_SIGNING_KEY is not a PEM private key", file=sys.stderr)
    raise SystemExit(0)

keys = pathlib.Path("gateways/contextforge/keys")
keys.mkdir(parents=True, exist_ok=True)
private = keys / "idp-private.pem"
public = keys / "idp-public.pem"
changed = not private.exists() or private.read_text() != pem
private.write_text(pem)
# Readable by the container, which runs as uid 10001 (the image's USER), so a
# root-owned 0600 file would fail its startup key check. The key is generated per
# run, lives in a gitignored directory, and .env keeps its own copy at 0600.
private.chmod(0o644)
if changed or not public.exists():
    proc = subprocess.run(["openssl", "rsa", "-in", str(private), "-pubout", "-out", str(public)],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        print(f"warn: openssl could not derive the public key: {(proc.stderr or '').strip()[:200]}",
              file=sys.stderr)
        raise SystemExit(0)
    public.chmod(0o644)
if changed:
    print("wrote the test IdP keypair into gateways/contextforge/keys/")
PY
}

ensure_env
write_idp_keypair
if [ "${1:-}" = "--env-only" ]; then
  exit 0
fi

need docker
docker compose version >/dev/null 2>&1 || { echo "docker compose v2 required" >&2; exit 2; }
docker info >/dev/null 2>&1 || { echo "docker daemon not reachable" >&2; exit 2; }

if [ "${1:-}" = "--list" ]; then
  "$PYTHON" -m runner list
  exit 0
fi

# --pilot swaps the subcommand: the twelve pilot tests instead of the two harnesses.
PILOT=0
ARGS=()
for arg in "$@"; do
  case "$arg" in
    --pilot) PILOT=1 ;;
    --*)     ARGS+=("$arg") ;;
    *)       ARGS+=(--gateway "$arg") ;;
  esac
done
if [ "${#ARGS[@]}" -eq 0 ]; then
  ARGS+=(--all)
fi

if [ "$PILOT" = "1" ]; then
  "$PYTHON" -m runner tests run "${ARGS[@]}"
else
  "$PYTHON" -m runner run "${ARGS[@]}"
fi

echo
echo "results in results/ - rebuild the page any time with: $PYTHON -m runner scorecard"
