#!/usr/bin/env bash
# The one command. Brings up each gateway under its own profile, runs both
# harnesses against it, writes versioned results, rebuilds the scorecard.
#
#   ./reproduce.sh                 # every gateway
#   ./reproduce.sh agentgateway    # one gateway (repeatable via --gateway)
#   ./reproduce.sh --pilot         # the twelve pilot tests instead of the harnesses
#   ./reproduce.sh --pilot agentgateway
#   ./reproduce.sh --list          # show gateways and harnesses
#
# Exit code 0 means results were written, not that every gateway scored well.
# A gateway that never came up is recorded as not-run with the reason.
#
# Requires: python3, docker with compose v2, and (for the harness rows)
# pip install -r requirements.txt. The runner itself needs no packages.
set -euo pipefail
cd "$(dirname "$0")"

need() { command -v "$1" >/dev/null 2>&1 || { echo "missing: $1" >&2; exit 2; }; }
need python3
need docker
python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit("python 3.10+ required")
PY
docker compose version >/dev/null 2>&1 || { echo "docker compose v2 required" >&2; exit 2; }
docker info >/dev/null 2>&1 || { echo "docker daemon not reachable" >&2; exit 2; }

# ContextForge will not start with placeholder secrets, so generate real ones once.
if [ ! -f .env ]; then
  cp .env.example .env
  python3 - <<'PY'
import secrets, pathlib
p = pathlib.Path(".env")
text = p.read_text()
text = text.replace("CONTEXTFORGE_JWT_SECRET_KEY=", "CONTEXTFORGE_JWT_SECRET_KEY=" + secrets.token_urlsafe(48))
text = text.replace("CONTEXTFORGE_AUTH_ENCRYPTION_SECRET=", "CONTEXTFORGE_AUTH_ENCRYPTION_SECRET=" + secrets.token_urlsafe(48))
text = text.replace("CONTEXTFORGE_ADMIN_PASSWORD=", "CONTEXTFORGE_ADMIN_PASSWORD=" + secrets.token_urlsafe(24))
p.write_text(text)
print("wrote .env with generated secrets")
PY
fi

if [ "${1:-}" = "--list" ]; then
  python3 -m runner list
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
  python3 -m runner tests run "${ARGS[@]}"
else
  python3 -m runner run "${ARGS[@]}"
fi

echo
echo "results in results/ - rebuild the page any time with: python3 -m runner scorecard"
