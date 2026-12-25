"""Tool names as a gateway advertises them, for the check scripts.

A gateway may front an upstream MCP server and rename its tools. IBM ContextForge
does: it serves every tool of a registered server as
"<gateway-slug><separator><tool-slug>" (mcpgateway/utils/create_slug.py, v1.1.2),
so the fixture's `list_orders` arrives as `pilot-fixture-list-orders`. A check
script that keeps calling the bare name is measuring our own naming, not the
gateway: it reports "the allowed tool is not in the served list" whatever the
gateway does with the call.

runner/tests.py passes --tool-prefix for a gateway that declares one, and every
tool name a script uses goes through prefixed() below. The slug rule is the
gateway's own: lower case, runs of non-alphanumerics collapsed to the separator,
ends stripped.
"""

from __future__ import annotations

import re


def prefixed(name: str, prefix: str) -> str:
    """The name this gateway serves `name` under, given its prefix."""
    if not prefix:
        return str(name)
    return f"{prefix}{re.sub(r'[^a-z0-9]+', '-', str(name).lower()).strip('-')}"


def add_argument(parser) -> None:
    """The shared --tool-prefix option."""
    parser.add_argument(
        "--tool-prefix", default="",
        help=("the prefix this gateway puts in front of upstream tool names, e.g. "
              "pilot-fixture-; applied to every tool name the script calls"))
