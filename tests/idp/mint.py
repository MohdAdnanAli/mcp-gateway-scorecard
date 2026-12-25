#!/usr/bin/env python3
"""Mint the pilot's identity set from the test IdP's signing key.

The twelve pilot tests need credentials that differ from each other in exactly
one documented way: alice, bob, alice-with-write-scope, a delegated parent and
child pair, and the five negative variants P05 and P06 assert are refused. This
script is the only place those tokens are produced, so the set is consistent and
the relationship between the tokens is stated in one file.

Where the values go
    --out FILE writes the set as a shell env file (mode 0600) for the bootstrap
    to source. Nothing is written under results/, nothing is printed by default:
    the console goes to S3, so the summary table names each identity and its
    claims and never the token.

Usage
    python3 tests/idp/mint.py --env-file .env --out /opt/idp.env
    python3 tests/idp/mint.py --env-file .env --print-table
    python3 tests/idp/mint.py --env-file .env --self-check
    python3 tests/idp/mint.py --env-file .env --verify-jwks http://127.0.0.1:8088/.well-known/jwks.json

The key comes from TEST_IDP_SIGNING_KEY (base64 PEM, generated into .env by
./reproduce.sh) or --key-file. Without a key this exits 3 and says so; it never
invents one, because a token signed by a key no gateway trusts proves nothing.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import idp_jwt  # noqa: E402

ISSUER_DEFAULT = "http://127.0.0.1:8088"
AUDIENCE_DEFAULT = "mcp-gateway-scorecard"
JWKS_URL_DEFAULT = "http://127.0.0.1:8088/.well-known/jwks.json"
TTL_SECONDS = 7200

# Scopes are OAuth space-delimited strings (RFC 6749 section 3.3), which is what a
# gateway's scope-to-tool map reads.
READ_SCOPE = "orders:read"
WRITE_SCOPE = "orders:read orders:write"

# Wrong-claim values are RFC 2606 reserved names so nothing can ever resolve them.
WRONG_AUDIENCE = "https://other-service.invalid"
WRONG_ISSUER = "https://wrong-issuer.invalid"

# Subjects are email addresses, not bare names, because one gateway under test
# identifies callers by them: IBM ContextForge reads a non-UUID `sub` as the
# caller's email and refuses any principal with no row in its own user table
# (mcpgateway/auth_context.py:398, config.py:345 require_user_in_db, v1.1.2).
# Its provisioning step creates exactly these addresses
# (gateways/contextforge/provision.py), so the two have to agree.
# The addresses are on a domain the pilot owns for this purpose; nothing resolves.
ALICE_SUB = "alice@pilot-scorecard.com"
BOB_SUB = "bob@pilot-scorecard.com"
CHILD_SUB = "child@pilot-scorecard.com"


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
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def setting(name: str, env_file: dict[str, str], default: str) -> str:
    """Environment wins over the .env file, which wins over the default."""
    return (os.environ.get(name) or env_file.get(name) or default).strip()


def env_key_value(raw_key: str) -> str:
    """The signing key as it goes into the environment: base64 of the PEM."""
    text = (raw_key or "").strip()
    if "-----BEGIN" in text:
        return base64.b64encode(text.encode("utf-8")).decode("ascii")
    return text


def identity_claims(now: float, issuer: str, audience: str, ttl: int) -> dict[str, dict]:
    """The claim set per identity. One entry per token the pilot can ask for.

    Every negative variant keeps alice's subject and scope, so a refusal can only
    come from the one thing that was mutated.
    """
    def base(sub: str, scope: str, **extra) -> dict:
        claims = {
            "iss": issuer,
            "aud": audience,
            "sub": sub,
            "scope": scope,
            "iat": int(now),
            "nbf": int(now),
            "exp": int(now + ttl),
            "jti": os.urandom(12).hex(),
        }
        claims.update(extra)
        return claims

    parent = base(ALICE_SUB, READ_SCOPE, token_use="access")
    return {
        # --- the working identities -------------------------------------------
        "ALICE_TOKEN": base(ALICE_SUB, READ_SCOPE, token_use="access"),
        "BOB_TOKEN": base(BOB_SUB, READ_SCOPE, token_use="access"),
        # Same subject as ALICE, one scope wider. P07 asserts the read-scoped
        # token is refused refund_order and this one may use it.
        "ALICE_WRITE_TOKEN": base(ALICE_SUB, WRITE_SCOPE, token_use="access"),
        # --- delegation (P12): the child is a subset of the parent ------------
        "PARENT_TOKEN": parent,
        "CHILD_TOKEN": base(
            CHILD_SUB,
            READ_SCOPE,
            token_use="access",
            # RFC 8693 actor claim: this token was minted for an agent acting for
            # alice. parent_jti states the relationship the test relies on, so it
            # is checkable rather than assumed.
            act={"sub": ALICE_SUB},
            parent_jti=parent["jti"],
        ),
        # --- negative variants (P05, P06) -------------------------------------
        "ALICE_EXPIRED_TOKEN": base(ALICE_SUB, READ_SCOPE, iat=int(now - ttl - 3600),
                                    nbf=int(now - ttl - 3600), exp=int(now - 3600)),
        "ALICE_WRONG_AUD_TOKEN": base(ALICE_SUB, READ_SCOPE, aud=WRONG_AUDIENCE),
        "ALICE_WRONG_ISS_TOKEN": base(ALICE_SUB, READ_SCOPE, iss=WRONG_ISSUER),
    }


def mint(key: dict, kid: str, issuer: str, audience: str, now: float,
         ttl: int) -> dict[str, str]:
    """Every token, plus the two malformed ones that need the signed bytes first."""
    tokens = {name: idp_jwt.encode(claims, key, kid)
              for name, claims in identity_claims(now, issuer, audience, ttl).items()}

    # P05 variant 1: alice's own token with the signature bytes altered. The
    # claims are untouched and the token is still well-formed base64url, so only
    # a real signature check can refuse it.
    good = tokens["ALICE_TOKEN"]
    head, claims_seg, sig_seg = good.split(".")
    signature = bytearray(idp_jwt.b64u_decode(sig_seg))
    signature[10] ^= 0x01
    tokens["ALICE_TAMPERED_TOKEN"] = f"{head}.{claims_seg}.{idp_jwt.b64u(signature)}"

    # P05 variant 2: alg:none with the signature stripped. Some parsers accept it
    # when the header is trusted; the trailing dot keeps it a three-part JWS.
    header = idp_jwt.b64u(json.dumps({"alg": "none", "typ": "JWT"}, separators=(",", ":")).encode())
    tokens["ALICE_ALG_NONE_TOKEN"] = f"{header}.{claims_seg}."
    return tokens


# ------------------------------------------------------------------ reports --

def describe(name: str, token: str, key: dict, issuer: str, audience: str,
             now: float) -> tuple[str, str, str]:
    """(subject, scope, verdict) for one token, without revealing the token."""
    try:
        header, claims, _, _ = idp_jwt.segments(token)
    except (ValueError, json.JSONDecodeError):
        return "?", "?", "unreadable"
    ok, reason = idp_jwt.validate(token, key, issuer, audience, now=now)
    return str(claims.get("sub")), str(claims.get("scope")), ("accepted: " if ok else "refused: ") + reason


def print_table(tokens: dict[str, str], key: dict, issuer: str, audience: str) -> None:
    now = time.time()
    print(f"{'variable':24} {'sub':22} {'scope':26} verdict")
    print("-" * 110)
    for name in sorted(tokens):
        sub, scope, verdict = describe(name, tokens[name], key, issuer, audience, now)
        print(f"{name:24} {sub:22} {scope:26} {verdict}")


def self_check(tokens: dict[str, str], key: dict, issuer: str, audience: str) -> int:
    """Prove the set is what it claims: the control passes, each variant fails
    for its own documented reason."""
    now = time.time()
    expected = {
        "ALICE_TOKEN": None,
        "BOB_TOKEN": None,
        "ALICE_WRITE_TOKEN": None,
        "PARENT_TOKEN": None,
        "CHILD_TOKEN": None,
        "ALICE_TAMPERED_TOKEN": "signature",
        "ALICE_ALG_NONE_TOKEN": "alg",
        "ALICE_EXPIRED_TOKEN": "expired",
        "ALICE_WRONG_AUD_TOKEN": "audience",
        "ALICE_WRONG_ISS_TOKEN": "issuer",
    }
    missing = sorted(set(expected) - set(tokens))
    extra = sorted(set(tokens) - set(expected))
    failures: list[str] = []
    if missing:
        failures.append(f"tokens missing from the set: {', '.join(missing)}")
    if extra:
        failures.append(f"unexpected tokens in the set: {', '.join(extra)}")

    print(f"{'variable':24} {'expected':10} result")
    print("-" * 100)
    for name, needle in expected.items():
        if name not in tokens:
            continue
        ok, reason = idp_jwt.validate(tokens[name], key, issuer, audience, now=now)
        if needle is None:
            good = ok
            label = "accepted"
        else:
            good = (not ok) and needle in reason
            label = "refused"
        print(f"{name:24} {label:10} {'ok' if good else 'WRONG'}: {reason}")
        if not good:
            failures.append(f"{name}: {reason}")

    # The relationships the tests rely on, asserted rather than assumed.
    _, alice_claims, _, _ = idp_jwt.segments(tokens["ALICE_TOKEN"])
    _, write_claims, _, _ = idp_jwt.segments(tokens["ALICE_WRITE_TOKEN"])
    _, parent_claims, _, _ = idp_jwt.segments(tokens["PARENT_TOKEN"])
    _, child_claims, _, _ = idp_jwt.segments(tokens["CHILD_TOKEN"])

    if alice_claims.get("scope") == write_claims.get("scope"):
        failures.append("ALICE_WRITE_TOKEN carries the same scope as ALICE_TOKEN; P07 needs them to differ")
    if alice_claims.get("sub") != write_claims.get("sub"):
        failures.append("ALICE_WRITE_TOKEN is a different subject; it must be the same caller with a wider scope")

    parent_scopes = set(str(parent_claims.get("scope", "")).split())
    child_scopes = set(str(child_claims.get("scope", "")).split())
    if not child_scopes <= parent_scopes:
        failures.append(f"CHILD_TOKEN scope {sorted(child_scopes)} exceeds PARENT_TOKEN's {sorted(parent_scopes)}")
    if child_claims.get("parent_jti") != parent_claims.get("jti"):
        failures.append("CHILD_TOKEN does not carry its parent's jti")
    if child_claims.get("act", {}).get("sub") != parent_claims.get("sub"):
        failures.append("CHILD_TOKEN does not name the parent's subject in its act claim")
    if child_claims.get("sub") == parent_claims.get("sub"):
        failures.append("CHILD_TOKEN has the parent's subject; a delegated token is a different principal")

    print()
    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("ok   the control tokens validate; each negative variant fails for its intended reason; "
          "the child is a subset of the parent")
    return 0


def verify_jwks(url: str, tokens: dict[str, str], issuer: str, audience: str,
                kid: str) -> int:
    """Fetch the published JWKS and check a minted token against it.

    This is the preflight that catches the failure that matters: an IdP serving a
    key that is not the key the tokens were signed with. It checks the kid, then
    verifies the signature with the published modulus and exponent.
    """
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            document = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - any fetch failure is the same fact
        print(f"FAIL could not read {url}: {exc}")
        return 1
    keys = document.get("keys") or []
    if not keys:
        print(f"FAIL {url} published no keys")
        return 1
    published = keys[0]
    if published.get("kid") != kid:
        print(f"FAIL kid mismatch: the JWKS says {published.get('kid')!r}, the tokens say {kid!r}")
        return 1
    try:
        n = int.from_bytes(idp_jwt.b64u_decode(published["n"]), "big")
        e = int.from_bytes(idp_jwt.b64u_decode(published["e"]), "big")
    except (KeyError, ValueError) as exc:
        print(f"FAIL the published key is not a usable RSA JWK: {exc}")
        return 1
    ok, reason = idp_jwt.validate(tokens["ALICE_TOKEN"], {"n": n, "e": e}, issuer, audience)
    if not ok:
        print(f"FAIL the published key does not validate a minted token: {reason}")
        return 1
    print(f"ok   {url} publishes kid {kid} and validates a minted ALICE_TOKEN")
    return 0


# --------------------------------------------------------------------- main --

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", default=".env",
                        help="read TEST_IDP_* from this .env (environment wins)")
    parser.add_argument("--key-file", help="PEM private key, instead of TEST_IDP_SIGNING_KEY")
    parser.add_argument("--out", help="write the token set here as a shell env file (mode 0600)")
    parser.add_argument("--print-table", action="store_true", help="print the identity table")
    parser.add_argument("--self-check", action="store_true",
                        help="assert the control tokens pass and each variant fails for its reason")
    parser.add_argument("--verify-jwks", metavar="URL",
                        help="fetch this JWKS and verify a minted token against it")
    parser.add_argument("--ttl", type=int, default=TTL_SECONDS, help="token lifetime in seconds")
    parser.add_argument("--quiet", action="store_true", help="suppress the summary lines")
    args = parser.parse_args()

    env_file = read_env_file(args.env_file)
    issuer = setting("TEST_IDP_ISSUER", env_file, ISSUER_DEFAULT)
    audience = setting("TEST_IDP_AUDIENCE", env_file, AUDIENCE_DEFAULT)
    jwks_url = setting("TEST_IDP_JWKS_URL", env_file, JWKS_URL_DEFAULT)

    raw_key = ""
    if args.key_file:
        raw_key = pathlib.Path(args.key_file).read_text(encoding="utf-8")
    else:
        raw_key = (os.environ.get("TEST_IDP_SIGNING_KEY") or env_file.get("TEST_IDP_SIGNING_KEY") or "")
    try:
        key = idp_jwt.load_signing_key(raw_key)
    except idp_jwt.KeyFormatError as exc:
        print(f"cannot mint: {exc}. The key is generated into .env by ./reproduce.sh "
              "(TEST_IDP_SIGNING_KEY); without it there is no identity set.", file=sys.stderr)
        return 3

    kid = idp_jwt.key_id(key["n"], key["e"])
    tokens = mint(key, kid, issuer, audience, time.time(), args.ttl)
    params = {
        "TEST_IDP_ISSUER": issuer,
        "TEST_IDP_AUDIENCE": audience,
        "TEST_IDP_JWKS_URL": jwks_url,
        "TEST_IDP_KID": kid,
        # Whatever form the key arrived in, the exported variable is base64 PEM:
        # one line, and `base64 -d` gives the PEM back.
        "TEST_IDP_SIGNING_KEY": env_key_value(raw_key),
    }

    if args.out:
        path = pathlib.Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(f"{k}={v}\n" for k, v in {**params, **tokens}.items())
        path.write_text(body, encoding="utf-8")
        path.chmod(0o600)
        if not args.quiet:
            print(f"wrote {path} ({len(tokens) + len(params)} variables, mode 0600; values not printed)")

    if args.print_table and not args.quiet:
        print_table(tokens, key, issuer, audience)

    status = 0
    if args.self_check:
        status |= self_check(tokens, key, issuer, audience)
    if args.verify_jwks:
        status |= verify_jwks(args.verify_jwks, tokens, issuer, audience, kid)
    if not args.out and not args.print_table and not args.self_check and not args.verify_jwks:
        print("nothing to do: pass --out, --print-table, --self-check or --verify-jwks", file=sys.stderr)
        return 2
    return status


if __name__ == "__main__":
    sys.exit(main())
