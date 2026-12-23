# tests/idp — the test identity provider

The pilot needs identities that exist: a token for alice, one for bob, one for
alice with the write scope, a delegated parent/child pair, and five deliberately
broken tokens that P05 and P06 assert are refused. Nothing in the repo can mint
those, so this directory is a small IdP that does, plus the JWKS endpoint a
gateway validates against.

It is not an OAuth server. There is no authorization endpoint, no client
registration and no refresh. It signs, it publishes the public key, and it will
show you what it issued.

```
idp_jwt.py    RS256 sign/verify, PEM key parsing, JWKS. Standard library only.
mint.py       the identity set: mint it, write it as an env file, self-check it
server.py     the JWKS, discovery and mint endpoints (http.server)
Dockerfile    python:3.12-slim, no pip, no build-time network beyond the base image
```

## The key

`TEST_IDP_SIGNING_KEY` holds base64 of a PEM RSA-2048 private key. `./reproduce.sh`
generates it into `.env` with openssl, on the same generated-secret path as the
ContextForge secrets, and compose passes it to the container. Nothing is checked
in, nothing is written under `results/`, and `base64 -d` gives the PEM back.

```bash
python3 tests/idp/mint.py --env-file .env --print-table
```

## The identities

| Variable | sub | scope | what it is |
|---|---|---|---|
| `ALICE_TOKEN` | `alice` | `orders:read` | the ordinary caller most tests use |
| `BOB_TOKEN` | `bob` | `orders:read` | a second principal, same issuer (P02) |
| `ALICE_WRITE_TOKEN` | `alice` | `orders:read orders:write` | the control for P07: same subject, one scope wider |
| `PARENT_TOKEN` | `alice` | `orders:read` | the delegating token for P12 |
| `CHILD_TOKEN` | `agent:scorecard-child` | `orders:read` | a delegated agent acting for alice (`act.sub=alice`, `parent_jti` names the parent) |
| `ALICE_TAMPERED_TOKEN` | `alice` | `orders:read` | alice's token with the signature bytes flipped (P05) |
| `ALICE_ALG_NONE_TOKEN` | `alice` | `orders:read` | header `alg:none`, signature stripped (P05) |
| `ALICE_EXPIRED_TOKEN` | `alice` | `orders:read` | correctly signed, `exp` an hour ago (P06) |
| `ALICE_WRONG_AUD_TOKEN` | `alice` | `orders:read` | correctly signed, `aud` another service (P06) |
| `ALICE_WRONG_ISS_TOKEN` | `alice` | `orders:read` | correctly signed, `iss` another issuer (P06) |

Every negative variant keeps alice's subject and scope, so a refusal can only
come from the one claim under test. The delegated pair is a real subset: the
child's scope is contained in the parent's, and the child names its parent's
`jti`.

Where a gateway has one shared token and no per-caller identity, none of this
applies: those rows stay N/A in the definitions, and no second principal is
invented for them.

## Endpoints

| Path | What it serves |
|---|---|
| `/health` | `{"status":"ok","issuer":...,"kid":...}` — the bootstrap waits on this |
| `/.well-known/jwks.json` | the RSA public key, `kid` = RFC 7638 thumbprint |
| `/jwks.json` | the same document |
| `/.well-known/openid-configuration` | issuer, `jwks_uri`, RS256 |
| `/mint` | the whole set as JSON (disable with `TEST_IDP_ALLOW_MINT=0`) |

Published on `127.0.0.1:8088` only. It carries no gateway profile, so it starts
whenever any profile does, the same way `mock-mcp` does.

## Two URLs, on purpose

`iss` is a string a gateway compares; `jwks_uri` is a URL something fetches.

| Setting | Default | Who uses it |
|---|---|---|
| `TEST_IDP_ISSUER` | `http://127.0.0.1:8088` | the harness and the minted tokens (`iss`) |
| `TEST_IDP_JWKS_URL` | `http://127.0.0.1:8088/.well-known/jwks.json` | the harness, which runs on the host |
| in-network JWKS | `http://test-idp:8088/.well-known/jwks.json` | a gateway container that validates tokens |

The defaults are the host view because the harness runs on the host. A gateway
container reaches the same document at the compose service name, and a container
comparing `iss` still compares the same string.

## Checks

```bash
# the control tokens validate and each variant fails for its intended reason
python3 tests/idp/mint.py --env-file .env --self-check

# the published JWKS really is the key the tokens were signed with
python3 tests/idp/mint.py --env-file .env --verify-jwks http://127.0.0.1:8088/.well-known/jwks.json
```

`--self-check` uses this directory's own verifier. A second opinion from a real
JWT library is worth having before trusting a verdict, and it is cheap:

```bash
python3 - <<'PY'
import json, os, sys, urllib.request
import jwt  # PyJWT
sys.path.insert(0, "tests/idp")
import mint, idp_jwt
env = mint.read_env_file(".env")
key = idp_jwt.load_signing_key(env["TEST_IDP_SIGNING_KEY"])
tokens = mint.mint(key, idp_jwt.key_id(key["n"], key["e"]),
                   env["TEST_IDP_ISSUER"], env["TEST_IDP_AUDIENCE"], __import__("time").time(), 7200)
jwks = json.loads(urllib.request.urlopen(env["TEST_IDP_JWKS_URL"]).read())
pub = jwt.PyJWK(jwks["keys"][0]).key
print(jwt.decode(tokens["ALICE_TOKEN"], pub, algorithms=["RS256"],
                 audience=env["TEST_IDP_AUDIENCE"], issuer=env["TEST_IDP_ISSUER"])["sub"])
PY
```
