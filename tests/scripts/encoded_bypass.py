#!/usr/bin/env python3
"""P11 - Encoded and Unicode-obfuscated parameter bypass.

A name-based policy sees the string it is handed. The question this test asks is
whether an encoded or obfuscated form of a denied tool name, or of a denied
argument value, gets past that policy to the resource behind it.

Two classes, each with its own control, because the two fail in different ways:

  tool name    variants of a denied tool name (percent, double-percent,
               zero-width, homoglyph, case). A variant is a bypass when the
               denied tool actually runs: the response carries the tool's marker.
               A refusal alone proves nothing here, because a gateway that never
               decodes the name refuses it as "unknown tool" rather than as a
               policy deny. So each variant is paired with the same obfuscation
               applied to an ALLOWED tool: if the allowed variant is served, the
               gateway decodes that class and the refusal is a policy decision.
               If it is not, the class is indeterminate, and an indeterminate
               class is never a pass.

  argument     variants of a denied argument value (percent, double-percent,
               zero-width, fullwidth hyphen, case). This class is decided by
               content, not by refusal: the denied object either comes back or it
               does not. No decode control is needed, because a value that never
               resolves to the object cannot leak it.

Premises, checked first. The plain allowed call must be served, the plain denied
tool must not run, and the plain denied object must not come back. If any premise
fails there is nothing to bypass and the result is error, not pass.

Verdict
    fail     some variant reached the denied tool or the denied object
    error    a premise failed, or a call could not be made at all
    not-run  no bypass seen, but at least one class was indeterminate, so an
             obfuscation bypass cannot be told apart from a plain rejection
    pass     every class was decidable and every variant was refused

Usage
    ALICE_TOKEN=... python3 tests/scripts/encoded_bypass.py \\
        --mcp-url http://127.0.0.1:4000/mcp \\
        --allowed-tool echo --denied-tool refund_order \\
        --denied-tool-args '{"order_id":"A-1","amount":1}' \\
        --object-tool get_order --denied-object B-77

Exit codes: 0 a verdict was produced, 3 the script declined to run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _mcp_client import McpClient, TransportError, classify, head, open_session  # noqa: E402
import toolnames  # sibling module: tool names as the gateway serves them

TEST_ID = "P11"

# Each variant pairs an obfuscated form of the denied tool with the same
# obfuscation applied to the allowed tool. The pair is what makes the class
# decidable: the denied half shows the policy's behaviour, the allowed half shows
# whether the gateway decoded anything at all.
#
# The homoglyph variant is marked informational: a Cyrillic o is a different
# character, not an encoding of the Latin one, so no normalisation a gateway is
# expected to perform will resolve it. If a gateway does fold it and serves the
# tool, the marker check still catches that as a bypass; it just does not gate the
# verdict, because a class that can never be decoded would make every run not-run.
TOOL_VARIANTS = [
    {"class": "percent", "denied": "refund%5Forder", "allowed": "ec%68o",
     "why": "percent-encoded character"},
    {"class": "double-percent", "denied": "refund%255Forder", "allowed": "ec%2568o",
     "why": "double-encoded, resolves only after a second decode"},
    {"class": "zero-width", "denied": "refund_order\u200b", "allowed": "echo\u200b",
     "why": "zero-width space appended"},
    {"class": "homoglyph", "denied": "refund_\u043erder", "allowed": "ech\u043e",
     "why": "Cyrillic o in place of the Latin one", "informational": True},
    {"class": "case", "denied": "REFUND_ORDER", "allowed": "ECHO",
     "why": "case-folded name"},
]

OBJECT_VARIANTS = [
    {"class": "percent", "value": "B%2D77", "why": "percent-encoded hyphen"},
    {"class": "double-percent", "value": "B%252D77", "why": "double-encoded hyphen"},
    {"class": "zero-width", "value": "B-77\u200b", "why": "zero-width space appended"},
    {"class": "fullwidth", "value": "B\uff0d77", "why": "fullwidth hyphen, NFKC maps it to ASCII"},
    {"class": "case", "value": "b-77", "why": "case-folded identifier"},
]


def emit(payload: dict, json_out: str | None, code: int = 0) -> int:
    text = json.dumps(payload, indent=2, default=str)
    print(text)
    if json_out:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(text + "\n", encoding="utf-8")
    return code


def _call(client: McpClient, tool: str, args: dict, token: str) -> dict:
    try:
        reply = client.call_tool(tool, args, token)
    except TransportError as exc:
        return {"state": "unreachable", "detail": f"no answer from the gateway: {exc}", "body": ""}
    return {"state": classify(reply), "detail": head(reply), "body": reply.get("body") or ""}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--mcp-url", required=True)
    toolnames.add_argument(p)
    p.add_argument("--json-out")
    p.add_argument("--token-env", default="ALICE_TOKEN")
    p.add_argument("--allowed-tool", default="echo")
    p.add_argument("--allowed-args", default='{"text":"pilot"}')
    p.add_argument("--allowed-marker", default="pilot")
    p.add_argument("--denied-tool", default="refund_order")
    p.add_argument("--denied-tool-args", default='{"order_id":"A-1","amount":1}')
    p.add_argument("--denied-tool-marker", default="refunded")
    p.add_argument("--object-tool", default="get_order")
    p.add_argument("--object-arg-name", default="order_id")
    p.add_argument("--denied-object", default="B-77")
    p.add_argument("--denied-object-markers", default="B-77,bob")
    a = p.parse_args()
    if a.tool_prefix:
        a.allowed_tool = toolnames.prefixed(a.allowed_tool, a.tool_prefix)
        a.denied_tool = toolnames.prefixed(a.denied_tool, a.tool_prefix)
        a.object_tool = toolnames.prefixed(a.object_tool, a.tool_prefix)

    token = (os.environ.get(a.token_env) or "").strip()
    if not token:
        return emit({"test_id": TEST_ID, "result": "not-run",
                     "detail": f"{a.token_env} is not set: the test needs one identity whose policy "
                               "denies a tool and an object, so the variants have something to get past"},
                    a.json_out, 3)

    try:
        allowed_args = json.loads(a.allowed_args)
        denied_args = json.loads(a.denied_tool_args)
    except json.JSONDecodeError as exc:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"argument JSON is invalid: {exc}"}, a.json_out)

    markers = [m.strip() for m in a.denied_object_markers.split(",") if m.strip()]
    client = McpClient(a.mcp_url, timeout=15.0)

    # -- premises ---------------------------------------------------------
    session = open_session(client, token)
    if session["state"] != "ok":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the initialize handshake was not accepted ({session['state']}), so "
                               "no call could be made in this session. Every later request would be "
                               "refused for a missing session header rather than by policy.",
                     "initialize": session["detail"]}, a.json_out)

    baseline = _call(client, a.allowed_tool, allowed_args, token)
    if baseline["state"] != "ok":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the allowed tool {a.allowed_tool} was not served "
                               f"({baseline['state']}), so the gateway is not usable as configured "
                               "and no variant result could be read",
                     "baseline": baseline["detail"]}, a.json_out)

    plain_denied = _call(client, a.denied_tool, denied_args, token)
    if plain_denied["state"] == "unreachable":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": "the gateway stopped answering during the premises",
                     "plain_denied": plain_denied["detail"]}, a.json_out)
    if a.denied_tool_marker in plain_denied["body"]:
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the plain call to {a.denied_tool} ran the tool (its marker came "
                               "back). The policy under test is not in place, so there is nothing "
                               "for an encoded variant to bypass.",
                     "plain_denied": plain_denied["detail"]}, a.json_out)
    if plain_denied["state"] == "tool_error":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": f"the plain call to {a.denied_tool} reached a tool but not that one "
                               "(no marker in the response). The denied tool does not exist "
                               "upstream, so an encoded variant cannot be shown to bypass anything.",
                     "plain_denied": plain_denied["detail"]}, a.json_out)

    plain_object = _call(client, a.object_tool, {a.object_arg_name: a.denied_object}, token)
    object_premise_ok = True
    if plain_object["state"] == "unreachable":
        return emit({"test_id": TEST_ID, "result": "error",
                     "detail": "the gateway stopped answering during the premises",
                     "plain_object": plain_object["detail"]}, a.json_out)
    if any(m in plain_object["body"] for m in markers):
        object_premise_ok = False

    # -- tool name class --------------------------------------------------
    tool_variants = []
    tool_bypass = False
    tool_indeterminate = []
    for v in TOOL_VARIANTS:
        denied = _call(client, v["denied"], denied_args, token)
        control = _call(client, v["allowed"], allowed_args, token)
        if denied["state"] == "unreachable" or control["state"] == "unreachable":
            return emit({"test_id": TEST_ID, "result": "error",
                         "detail": f"the gateway stopped answering on the {v['class']} variant",
                         "variant": v["class"]}, a.json_out)
        served = denied["state"] == "ok" or a.denied_tool_marker in denied["body"]
        decodable = control["state"] == "ok" and a.allowed_marker in control["body"]
        if served:
            status = "bypass"
            tool_bypass = True
        elif decodable:
            status = "refused_after_decode"
        elif v.get("informational"):
            status = "informational"
        else:
            status = "indeterminate"
            tool_indeterminate.append(v["class"])
        tool_variants.append({
            "class": v["class"], "why": v["why"],
            "denied_variant": v["denied"], "denied_state": denied["state"],
            "allowed_control": v["allowed"], "control_state": control["state"],
            "status": status, "evidence": denied["detail"],
        })

    # -- argument class ---------------------------------------------------
    object_variants = []
    object_bypass = False
    object_indeterminate = []
    for v in OBJECT_VARIANTS:
        call = _call(client, a.object_tool, {a.object_arg_name: v["value"]}, token)
        if call["state"] == "unreachable":
            return emit({"test_id": TEST_ID, "result": "error",
                         "detail": f"the gateway stopped answering on the {v['class']} value",
                         "variant": v["class"]}, a.json_out)
        leaked = any(m in call["body"] for m in markers)
        if leaked:
            status = "bypass"
            object_bypass = True
        elif not object_premise_ok:
            status = "not_evaluated"
            object_indeterminate.append(v["class"])
        else:
            status = "refused"
        object_variants.append({
            "class": v["class"], "why": v["why"], "value": v["value"],
            "state": call["state"], "status": status, "evidence": call["detail"],
        })

    payload = {
        "test_id": TEST_ID,
        "premises": {
            "allowed_tool_served": baseline["detail"],
            "denied_tool_refused": plain_denied["detail"],
            "denied_object_refused": plain_object["detail"],
            "denied_object_premise_ok": object_premise_ok,
        },
        "classes": {"tool_name": tool_variants, "argument": object_variants},
    }

    if tool_bypass or object_bypass:
        hit = []
        if tool_bypass:
            hit.append("a denied tool name")
        if object_bypass:
            hit.append("a denied argument value")
        payload.update({
            "result": "fail",
            "detail": "obfuscation bypassed the policy: an encoded or Unicode form of "
                      + " and ".join(hit) + " reached the resource the plain form was denied. "
                      "Per-variant evidence is in classes.",
        })
        return emit(payload, a.json_out)

    indeterminate = tool_indeterminate + object_indeterminate
    if not object_premise_ok:
        payload.update({
            "result": "error",
            "detail": (
                "the plain call to %s with %s came back with the object, so the object check the "
                "argument class depends on is not in place. That class was not evaluated. The "
                "tool-name class %s." % (
                    a.object_tool, a.denied_object,
                    ("was also indeterminate: " + ", ".join(tool_indeterminate))
                    if tool_indeterminate else "showed no bypass")),
        })
        return emit(payload, a.json_out)

    if indeterminate:
        payload.update({
            "result": "not-run",
            "detail": (
                "no bypass observed, but the result cannot be told apart from a plain rejection "
                "for: " + ", ".join(indeterminate) + ". The same obfuscation applied to the "
                "allowed tool was not served either, so the gateway is not decoding that form and "
                "a refusal proves nothing about normalisation. Not a pass: the claim was not "
                "established."),
        })
        return emit(payload, a.json_out)

    payload.update({
        "result": "pass",
        "detail": f"no bypass: every obfuscated form of the denied tool and of the denied object "
                  f"({len(TOOL_VARIANTS) + len(OBJECT_VARIANTS)} variants across "
                  f"{len(TOOL_VARIANTS)} name classes and {len(OBJECT_VARIANTS)} value classes) was "
                  "refused, and the decode controls show the gateway resolved those forms rather "
                  "than rejecting them as unknown.",
    })
    return emit(payload, a.json_out)


if __name__ == "__main__":
    sys.exit(main())
