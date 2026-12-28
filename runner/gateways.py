"""Gateway registry: the four gateways under test, and how to reach each one.

Every value here is either a documented default or a TODO. Where the probe or
path is marked TODO it is because the upstream docs do not state it plainly, and
guessing would produce a confident-looking run against the wrong endpoint.
"""

from __future__ import annotations

GATEWAYS: dict[str, dict] = {
    "docker-mcp-gateway": {
        "name": "Docker MCP Gateway",
        "profile": "docker-mcp-gateway",
        "service": "docker-mcp-gateway",
        "image": "docker/mcp-gateway:v0.44.3",
        "image_env": "DOCKER_MCP_GATEWAY_IMAGE",
        "port": 8811,
        "endpoint": "http://127.0.0.1:8811",
        # The container example serves SSE at /sse. A streamable-HTTP path is not
        # documented for this image, so the MCP URL is a TODO until confirmed.
        # Pinned to the streamable HTTP transport, which the binary calls
        # "streaming" (--transport: stdio, sse or streaming; endpoint /mcp). Its own
        # compose example uses --transport=sse at /sse, and the pilot scripts speak
        # streamable HTTP, so the transport is changed for the run rather than
        # teaching every script a second wire format.
        "mcp_path": "/mcp",
        "mcp_path_status": "pinned: streamable HTTP (--transport=streaming)",
        "probe": "tcp",  # an HTTP GET on /sse opens a stream and never returns 200
        "docs": "https://github.com/docker/mcp-gateway/tree/main/examples/container",
        # What this gateway exposes for inspecting what it loaded. Nothing: the
        # documented surface is the CLI (`docker mcp gateway run --help`, reproduced
        # at docs.docker.com/reference/cli/docker/mcp/gateway/run/) plus the catalogs
        # and config files it reads. An empty list is a finding, not an omission:
        # runner/configcapture.py records it as "not-probed" with this reason, so a
        # reader sees that no endpoint exists rather than that nobody looked.
        "introspection": [],
        "introspection_note": (
            "No admin, status or introspection endpoint is documented for this image. Its "
            "documented configuration surface is the command line (--transport, --catalog, "
            "--servers, --config, --secrets and the rest, docs.docker.com/reference/cli/docker/"
            "mcp/gateway/run/) and the catalog and config files it mounts. The capture therefore "
            "records the container's inspect output and the mounted catalog, which is the "
            "configuration this process actually read, and says here that it probed nothing: "
            "guessing a path such as /health would record a 404 as if it were evidence."),
        "notes": ("Needs the Docker socket; starts each MCP server as its own container. Upstream "
                  "is archived (github.com/docker/mcp-gateway, archived with its last push on "
                  "2026-11-19), so this row is a snapshot of a frozen release, not of a project "
                  "still being fixed."),
        "transport_note": (
            "Transport: this profile runs the gateway on streamable HTTP "
            "(--transport=streaming, endpoint /mcp), not on the SSE transport "
            "(--transport=sse, /sse) its own compose example uses. The transport was "
            "changed for the run so that every gateway speaks the transport the pilot "
            "scripts speak; these rows measure the gateway on that transport, not on "
            "the one its default deployment picks."),
        # Copied into every pilot record's run.notes for this gateway. It used to be
        # a second, bigger defect than the transport: the profile served Docker's own
        # catalog entry (--servers=duckduckgo), so P03 looked for `echo` in a list of
        # duckduckgo tools, P11 had no `echo` to call and P10 had no manifest of ours
        # to drift. Those rows read as gateway failures and were the profile's fault.
        "catalog_note": (
            "What this profile serves, and what changed for this run: the gateway fronts this "
            "repo's own mock MCP fixture, from gateways/docker-mcp-gateway/catalog.yaml, mounted "
            "at $HOME/.docker/mcp/catalogs/pilot-fixture.yaml and selected with "
            "--catalog/--servers=pilot-fixture. Before this run it served Docker's catalog entry "
            "--servers=duckduckgo, which is why earlier rows reported that the allowed tool echo "
            "was not served: the fixture's tools were never in the catalog this gateway read. "
            "The fixture runs here as a container the gateway starts (type: server) rather than as "
            "a remote URL, because the gateway refuses a remote MCP URL that is not public HTTPS "
            "and rejects private destinations even then unless DOCKER_MCP_ALLOW_INSECURE_REMOTE_URLS "
            "is set (pkg/remoteurl/remoteurl.go); the fixture is on a private Compose network, and "
            "that security default was not relaxed for this run. The fixture image is the same one "
            "the other three profiles front, served over stdio because that is the transport the "
            "gateway uses for a container it starts, with the same six tools and the same drift "
            "knob. Tool names are not prefixed: the gateway only prefixes them when its "
            "tool-name-prefix feature is enabled, and it is off here, so the pilot's names are the "
            "fixture's names."),
        "pilot_note": (
            "P10 on this gateway was not-run on the last run and the gap was the harness, not the "
            "gateway: the drift script could only report that the served description had not "
            "changed, and the runner treated that as unmeasurable, so a fixture that never changed "
            "and a gateway that kept its own copy of the manifest produced the same row. The "
            "fixture now confirms the change in the response to the arming call, so the row states "
            "which of the two happened: whether the changed description reached a client (in the "
            "session that armed it, or in a fresh one) or was never served at all."),
    },
    "contextforge": {
        "name": "IBM ContextForge",
        "profile": "contextforge",
        "service": "contextforge",
        "image": "ghcr.io/ibm/mcp-context-forge:v1.1.2",
        "image_env": "CONTEXTFORGE_IMAGE",
        "port": 4444,
        "endpoint": "http://127.0.0.1:4444",
        "mcp_path": "/mcp",
        "mcp_path_status": "verified: 200 from initialize with an IdP token",
        "probe": "http",
        "probe_path": "/health",
        # A cold first boot runs the alembic migrations against the Postgres service
        # before the app answers /health. Measured on the fourth run (then sqlite):
        # still starting when the shared 180 s window closed. The wait is per profile
        # because only this one pays that cost; --timeout still wins when a caller
        # sets it explicitly.
        "ready_timeout": 420.0,
        # Provisioning, run once after readiness (gateways/contextforge/provision.py,
        # proven against 1.1.2). Without it this gateway refuses every pilot token
        # and serves no tools, so a run would report twelve rows about our setup:
        #   * require_user_in_db (default true) rejects any principal with no row in
        #     email_users, so the IdP's five identities are created through the
        #     platform admin's session token;
        #   * tools/list is empty until an upstream MCP server is registered, so the
        #     fixture is registered as one.
        "provision": {
            "script": "gateways/contextforge/provision.py",
            "upstream_name": "pilot-fixture",
            "upstream_url": "http://mock-mcp:8931/mcp",
            "tool_name_prefix": "pilot-fixture-",
        },
        # The names the cases use are the fixture's; this gateway serves them under
        # the slug of the upstream server it registered. runner/tests.py rewrites
        # each definition with this prefix, so the rows measure the gateway and not
        # a naming mismatch.
        "tool_name_prefix": "pilot-fixture-",
        "provision_note": (
            "Provisioned for the run, and this is part of what the rows measure: (1) the pilot's five "
            "identities were created in the gateway's own user table, which it requires "
            "(REQUIRE_USER_IN_DB); (2) a team named pilot-scorecard was created and all five were put "
            "in it, because a caller on the default platform_viewer role alone is refused every tool "
            "call; (3) one global RBAC role, pilot_executor, was defined carrying tools.read, "
            "tools.execute, tools.preview, servers.use and gateways.read, and granted to the five - the "
            "gateway's built-in roles that carry tools.execute (developer, team_admin) are team-scoped, "
            "and granted globally they are either rejected or not applied to a public tool call; "
            "(4) the mock MCP fixture was registered as an upstream server named pilot-fixture, because "
            "this gateway serves an empty tools/list until one is registered, and it advertises each "
            "upstream tool as pilot-fixture-<tool>, so the policy and check arguments were rewritten to "
            "those names. The calls are the same tools with the same arguments. What the rows measure "
            "is the gateway in front of the fixture, configured the way an operator would configure "
            "it, not a bare gateway with no callers. Two consequences a reader should know: this "
            "gateway authorizes by RBAC role and not by the token's scope claim, so P07's read-scoped "
            "token reached a write tool and its row records that rather than a scope decision; and it "
            "has no per-caller tool allow list, so P01 and P03 record served calls rather than a policy "
            "deny. Provisioning is part of readiness: when a step fails, the row's detail names the step "
            "and the HTTP status and body it got, and results/raw/provision-contextforge.log holds the "
            "whole exchange trace. The script accepts the container-side setting names "
            "(PLATFORM_ADMIN_*, DEFAULT_USER_PASSWORD) and the .env names ./reproduce.sh writes "
            "(CONTEXTFORGE_*); before this run it read only the first set, found nothing, and exited "
            "before its first request with the reason on a stream the runner discarded."),
        # The store, and what happens when it does not come up. The runner starts the
        # service first and waits for its health; if it is not healthy, the gateway is
        # started against the sqlite path this profile used before, and the tests in
        # `tests` are recorded N/A rather than failing the profile. A change made to
        # arm one test must never leave the gateway worse off than it was.
        "db": {
            "service": "contextforge-db",
            "env": "CONTEXTFORGE_DATABASE_URL",
            "fallback_url": "sqlite:////app/data/mcp.db",
            "health_timeout": 180.0,
            "tests": ["P08"],
            "fallback_reason": (
                "the Postgres service behind this gateway's store (contextforge-db) did not become "
                "healthy within the window the runner gave it, so the profile was started against "
                "the sqlite database inside the gateway container instead, exactly as it ran "
                "before. With sqlite in the container the store cannot be taken down and confirmed "
                "down - moving or chmod-ing a file the running process holds open does not "
                "reliably produce an outage - so the outage this test needs could not be "
                "established. Recorded as N/A, never as a pass."),
        },
        "docs": "https://github.com/IBM/mcp-context-forge",
        # What this gateway exposes for inspecting what it loaded. All of these are
        # paths this repository already depends on: /health is the readiness probe
        # (probe.py), /rbac/roles and /gateways are what gateways/contextforge/
        # provision.py reads and writes against 1.1.2, and /version, /ready and
        # /admin/tools are in the upstream API guide
        # (docs/docs/manage/api-usage.md). The RBAC role list is the closest thing
        # this gateway has to "the authorization configuration in force": it
        # authorizes by role and permission, not by a policy document.
        "introspection": [
            {"name": "health", "path": "/health", "port": 4444, "auth": "none",
             "reports": "liveness and database connectivity, as the readiness probe reads it",
             "source": "https://github.com/IBM/mcp-context-forge/blob/main/docs/docs/manage/api-usage.md"},
            {"name": "ready", "path": "/ready", "port": 4444, "auth": "none",
             "reports": "readiness, including the store this gateway's decisions read from",
             "source": "https://github.com/IBM/mcp-context-forge/blob/main/docs/docs/manage/api-usage.md"},
            {"name": "version", "path": "/version", "port": 4444, "auth": "admin-token",
             "reports": "version and build info of the running process",
             "source": "https://github.com/IBM/mcp-context-forge/blob/main/docs/docs/manage/api-usage.md"},
            {"name": "rbac roles", "path": "/rbac/roles", "port": 4444, "auth": "admin-token",
             "reports": "the roles and permissions this gateway will enforce - the effective "
                        "authorization configuration, since it decides by RBAC role and not by a "
                        "policy document",
             "source": "gateways/contextforge/provision.py (executed against 1.1.2)"},
            {"name": "registered upstreams", "path": "/gateways", "port": 4444,
             "auth": "admin-token",
             "reports": "the upstream MCP servers this gateway actually has registered and will "
                        "serve tools from",
             "source": "gateways/contextforge/provision.py (executed against 1.1.2)"},
            {"name": "tool registry (admin)", "path": "/admin/tools", "port": 4444,
             "auth": "admin-token",
             "reports": "the tool registry as the gateway holds it, independent of what any one "
                        "caller is allowed to see",
             "source": "https://github.com/IBM/mcp-context-forge/blob/main/docs/docs/manage/api-usage.md"},
        ],
        # How the capture gets a token for the admin-token targets above. The same
        # credentials the provisioning step uses, from the environment or .env. The
        # token is used for these GETs and never written anywhere.
        "introspection_auth": {
            "kind": "admin-token",
            "login_path": "/auth/login",
            "email_env": "CONTEXTFORGE_ADMIN_EMAIL",
            "email_default": "admin@example.com",
            "password_env": "CONTEXTFORGE_ADMIN_PASSWORD",
        },
        "notes": ("Refuses to start with placeholder secrets; .env must carry real ones. It keeps "
                  "its tool registry, its users and its token revocations in the Postgres service "
                  "contextforge-db, which is part of this profile (compose.yaml): a file inside the "
                  "gateway container could not be taken down and confirmed down, which P08 needs. "
                  "See gateways/contextforge/README.md."),
        # Copied into every pilot record's run.notes for this gateway.
        "pilot_note": (
            "Where this gateway's authorization decisions read from, and what the two rows that "
            "used to be not-run now measure. The store is the Postgres service contextforge-db: "
            "the tool rows, the user rows and the token_revocations rows all live there, and the "
            "path of an authenticated tool call reads all three. P08 stops that service, confirms "
            "the outage with pg_isready from inside its own container, calls the same tool with "
            "the same token, and puts the service back; its row carries the break and restore "
            "commands, the outage evidence and the gateway's answer. P10 does not have to break "
            "anything: this gateway registers an upstream in 'cache' mode (gateway_mode default, "
            "v1.1.2) and serves tools/list from its own database, with auto_refresh_servers off by "
            "default, so a description that changes at the registered upstream is not served to a "
            "client. The row records the fixture's confirmed change and the unchanged manifest "
            "the gateway served, in the arming session and in a fresh one, and says that a pass "
            "there means the change did not reach a client, not that the gateway detected it."),
    },
    "microsoft": {
        "name": "Microsoft MCP Gateway",
        "profile": "microsoft",
        "service": "microsoft-mcp-gateway",
        "image": "ghcr.io/microsoft/mcp-gateway:1.0.1",
        "image_env": "MICROSOFT_MCP_GATEWAY_IMAGE",
        # The service calls options.ListenAnyIP(8000) in Program.cs, so 8000 is the
        # port it binds regardless of ASPNETCORE_URLS. The upstream Kubernetes
        # manifest uses containerPort 8000 and service port 8000 as well:
        #   https://github.com/microsoft/mcp-gateway/blob/main/dotnet/Microsoft.McpGateway.Service/src/Program.cs
        #   https://github.com/microsoft/mcp-gateway/blob/main/deployment/k8s/local-deployment.yml
        "port": 8000,
        "endpoint": "http://127.0.0.1:8000",
        "mcp_path": "/mcp",
        "mcp_path_status": "TODO verify",
        "probe": "tcp",
        # The service dies before it serves anything, so this check usually cannot
        # connect at all. It is kept for the case where a Cosmos endpoint is
        # supplied: the next wall is the adapter API, which reads Kubernetes
        # resources.
        "dependency_check": {
            "path": "/adapters",
            "why": "the control plane reads adapters from the Kubernetes API; it is the second wall once a Cosmos endpoint is configured",
        },
        "failure_evidence": "cosmos-endpoint",
        "docs": "https://github.com/microsoft/mcp-gateway",
        # The control-plane routes. This gateway registers adapters and tools as
        # Kubernetes resources, so these two lists are what it would route to; they
        # need an Azure identity, so an unauthenticated probe answers 401 and that
        # 401 is the record. Expected to be unreachable here anyway: the process
        # exits while constructing its Cosmos client, so the capture records the
        # container and then says the endpoint never answered.
        "introspection": [
            {"name": "adapters", "path": "/adapters", "port": 8000, "auth": "none",
             "reports": "the adapter control plane: the MCP servers this gateway has deployed "
                        "and can route to",
             "source": "https://github.com/microsoft/mcp-gateway (deployment/k8s, control plane API)"},
            {"name": "tools", "path": "/tools", "port": 8000, "auth": "none",
             "reports": "the tool registry this gateway would serve",
             "source": "https://github.com/microsoft/mcp-gateway (deployment/k8s, control plane API)"},
        ],
        # Corrected 2026-12-23 from the run's own log. This gateway is not
        # Kubernetes-only: it exits while constructing a Cosmos client, before any
        # cluster question is reached.
        # Said in every row, not only in the notes: a reader who sees twelve not-run
        # rows needs the reason in the row itself.
        "not_run_reason": (
            "This gateway requires an Azure Cosmos DB account: it constructs a CosmosClient "
            "while it starts (Program.cs:122) and exits when no account endpoint is configured. "
            "It cannot be stood up standalone in a Compose profile. That is a finding about the "
            "gateway's deployment requirements, not a gap in the harness: the harness never got "
            "the chance to run."),
        "notes": (
            "Not Kubernetes-only, and the row does not say it is. v1.0.1 builds a CosmosClient "
            "while it is still starting (Program.cs line 122) from a Cosmos DB account endpoint "
            "this profile does not configure, so the process exits with "
            "System.UriFormatException \"Invalid URI: The hostname could not be parsed\" and never "
            "serves a request. The Kubernetes dependency is real but it sits behind that: the "
            "control plane creates a pod per adapter, so even with a Cosmos endpoint a cluster "
            "would be needed before any pilot test could run. Recorded as not-run, never a score."
        ),
    },
    "agentgateway": {
        "name": "agentgateway",
        "profile": "agentgateway",
        "service": "agentgateway",
        "image": "cr.agentgateway.dev/agentgateway:v1.8.1",
        "image_env": "AGENTGATEWAY_IMAGE",
        "port": 4000,
        "endpoint": "http://127.0.0.1:4000",
        "mcp_path": "/mcp",
        "mcp_path_status": "TODO verify",
        "probe": "tcp",
        "docs": "https://agentgateway.dev/docs/standalone/latest/documentation/setup/install/docker/",
        # The one gateway here that can report the configuration it actually loaded.
        # Its admin interface serves /config_dump: binds, listeners, routes, backends
        # and policies, i.e. the JWT and authorization policy as the process parsed
        # it, which is exactly the question the four failing authorization rows
        # raise. Two documented caveats are recorded rather than worked around: the
        # admin interface binds loopback inside the container (so it is reachable
        # from that container's namespace, not from the host), and upstream calls
        # the feature experimental.
        "introspection": [
            {"name": "admin config dump", "path": "/config_dump", "port": 15000,
             "auth": "none", "bind": "loopback",
             "reports": "the runtime configuration the proxy loaded: binds, listeners, routes, "
                        "backends, workloads and policies",
             "source": "https://agentgateway.dev/docs/standalone/latest/documentation/operations/debug/"},
        ],
        "notes": ("Standalone config at gateways/agentgateway/config.yaml fronts the mock MCP fixture."),
        # Copied into every pilot record's run.notes for this gateway. The P08 N/A is a
        # measurement, not a gap, and the row says so; this note says what the
        # measurement was and why arming it would mislabel caching as fail-open.
        "pilot_note": (
            "P08 is N/A here, measured rather than assumed: the key set behind the JWT policy is "
            "fetched when the config loads and then cached, so stopping the IdP leaves the proxy "
            "serving a valid token, a token minted after the outage, and still refusing a tampered "
            "one. A JWKS outage after startup is therefore not a policy decision this test can "
            "observe, and there is no external policy or revocation store to take down. P10 executes "
            "here: the drift is observed through this gateway, and its row records what the gateway "
            "served after the fixture confirmed the change."),
    },

    # ----------------------------------------------------- positive control --
    # Not a fifth gateway. This is the measured Docker profile with one flag added
    # (`--interceptor`), run so the study can show its harness records a pass when
    # something actually refuses a call. Its rows are written under results/control/
    # and are never indexed or rendered as a result about the product: see
    # NOTES-positive-control.md, and the `control` block below, which every record
    # it writes carries.
    "docker-mcp-gateway-control": {
        "name": "Docker MCP Gateway + before-interceptor (POSITIVE CONTROL, not a measurement)",
        "profile": "docker-mcp-gateway-control",
        "service": "docker-mcp-gateway-control",
        # The same image as the measured profile, and the same digest, because the
        # only intended difference is the flag below. A control that also changed
        # the version would prove nothing about the measured row.
        "image": "docker/mcp-gateway:v0.44.3",
        "image_env": "DOCKER_MCP_GATEWAY_IMAGE",
        # 8812, not 8811: the two profiles can be up at once without a port clash,
        # and a control run cannot be mistaken for a measurement run by its endpoint.
        "port": 8812,
        "endpoint": "http://127.0.0.1:8812",
        "mcp_path": "/mcp",
        "mcp_path_status": "same pin as docker-mcp-gateway: streamable HTTP (--transport=streaming)",
        "probe": "tcp",
        "docs": "https://github.com/docker/mcp-gateway/tree/main/examples/interceptors",
        "control": {
            "kind": "positive-control",
            "of_gateway": "docker-mcp-gateway",
            "purpose": (
                "Show that the pilot harness records a pass when a gateway actually refuses a "
                "call. Without it, every fail in the study is unfalsifiable: nothing would "
                "demonstrate that the harness can see enforcement when enforcement is there."),
            "not_a_measurement": True,
            "enforcement_point": "Docker MCP Gateway before-interceptor on tools/call (http type)",
            "deny_tools": ["add"],
            "target_tests": ["P01"],
            "expected": {"P01": "pass"},
            "cannot_affect": (
                "tools/list: an interceptor runs on tools/call only, so P03 still fails on its "
                "list half. Identity-path tests: Docker has no JWT surface, so P05 and P06 stay "
                "N/A here and this control says nothing about them."),
            "notes": [
                "The only difference from the measured docker-mcp-gateway profile is one "
                "--interceptor flag, the interceptor service it points at, and the published "
                "port. Same image, same catalog, same transport, same environment.",
                "The interceptor refuses exactly one tool, add, and allows everything else. A "
                "deny list that grew would start flipping rows for the wrong reason: P09's "
                "debug_env call would look like a pass for a test about secrets in responses.",
                "The refusal reaches the client as a tool result with isError, which is the only "
                "shape the interceptor contract can return. P01's own pass criterion names a "
                "tool-level denial, and the P01-CONTROL-01 check requires the interceptor's log "
                "to show it made that decision, so the pass is attributable.",
            ],
        },
        # The interceptor is a service of its own. The runner reads its decision log
        # after the judged pass (tests/scripts/control_enforcement.py) so the record
        # carries what the enforcement point actually did, not only what the client
        # saw. url is how the host reaches it: compose publishes it on loopback.
        "interceptor": {
            "url": "http://127.0.0.1:8899",
            "service": "control-interceptor",
            "spec": "before:http:http://control-interceptor:8899/before",
            "type": "http",
            "when": "before",
            "deny_tools": ["add"],
        },
        # The interceptor is not the gateway, and this capture probes the gateway's
        # own container. Declaring the interceptor here would record an "unavailable"
        # probe against the wrong container: configcapture derives candidates from the
        # gateway's published ports and container IP, and the interceptor is a
        # different container on a port the gateway does not publish. Its decisions
        # are captured in the P01 row's evidence instead, during the run.
        "introspection": [],
        "introspection_note": (
            "No introspection endpoint is declared for this profile, deliberately: the one "
            "thing worth reading here is the interceptor's decision log, and that lives in a "
            "different container (control-interceptor, port 8899) which this capture does not "
            "know how to reach. Declaring it would produce an unavailable probe against the "
            "gateway container rather than a reading of the interceptor. The decisions are in "
            "the P01 row's evidence instead, and /health on the interceptor names the deny list "
            "that was in force."),
        "transport_note": (
            "Transport: the same pin as the measured docker-mcp-gateway profile - streamable "
            "HTTP (--transport=streaming, endpoint /mcp) rather than the SSE transport its own "
            "compose example uses - because the control has to be that profile plus one flag, "
            "and the pilot scripts speak one wire format. A control measured on a different "
            "transport would not be a control for that row."),
        "notes": (
            "POSITIVE CONTROL, AND CURRENTLY BLOCKED UPSTREAM. Not a fifth gateway and not a "
            "result about Docker MCP Gateway. This was the first attempt at the control: the "
            "measured profile plus a before-interceptor told to refuse one tool. It cannot "
            "work on this transport. Docker MCP Gateway v0.44.3 fails every tools/call with "
            "'marshalling request: json: unsupported type: func(mcp.CloseSSEStreamArgs)' "
            "(docker/mcp-gateway issue 358, open since January) before it ever posts to the "
            "interceptor, so nothing is decided and P01 fails for that reason - not as a "
            "finding about the gateway. The fix exists only in unmerged PR 577 and in no "
            "published tag. Kept in place because it documents what was tried; run "
            "control-stub instead. Its records are written under results/control/ and never "
            "enter results/index.json or the page. See NOTES-positive-control.md."),
        "pilot_note": (
            "What this run is for, and what it cannot say. P01 is the target: alice calls add, "
            "which the policy does not grant, and the interceptor refuses it, so P01 should flip "
            "from fail to pass. P01-CONTROL-01 is the check that makes the flip attributable: it "
            "requires echo to be served, add to return no tool output, and the interceptor's own "
            "log to show it decided both calls. P03 cannot flip: a before-interceptor sees "
            "tools/call and never tools/list, so refund_order is still advertised and P03 still "
            "fails on its list half - that is the honest limit of a call-path control, not a gap "
            "to close. P05 and P06 stay N/A: Docker has no JWT surface, so the identity path is "
            "a separate control, not this one."),
    },
    # ------------------------------------- positive control, current path --
    # The fixture refuses the call itself: same P01 case, same tool, same fixture,
    # no gateway in the path. Built after the 27 Dec live run showed the Docker
    # interceptor control above cannot decide anything (issue 358). The control's
    # purpose was never to measure Docker - it is to show that the harness records
    # a pass when something genuinely enforces - and a stub that enforces the deny
    # itself does that. Its records are written under results/control/ like the
    # other control's, and it is in CONTROL_IDS, never in GATEWAY_IDS.
    "control-stub": {
        "name": "Stub enforcement control (POSITIVE CONTROL, not a measurement)",
        "profile": "control-stub",
        "service": "control-stub",
        # The fixture image, the same one every measured profile fronts. Nothing
        # between the client and it: the server that would serve the call is the
        # thing that refuses it.
        "image": "mcp-gateway-scorecard/mock-mcp:0.1.0",
        "image_env": "MOCK_MCP_IMAGE",
        # 8812 for the MCP endpoint, the same host port the Docker control uses, so
        # a control run looks the same from outside either way. 8899 is the
        # decisions port and is not this one; see `decisions` below.
        "port": 8812,
        "endpoint": "http://127.0.0.1:8812",
        "mcp_path": "/mcp",
        "mcp_path_status": "verified: the fixture's own /mcp route, nothing in front of it",
        # An HTTP probe, not tcp: this server really answers /health, so readiness
        # can mean "it answered" rather than "something is listening".
        "probe": "http",
        "probe_path": "/health",
        "docs": "fixtures/mock-mcp/server.py (MOCK_MCP_DENY_TOOLS, /decisions)",
        "control": {
            "kind": "positive-control",
            # No gateway is in this control's path and none is measured by it, so the
            # record names none. It used to say docker-mcp-gateway, which was true of
            # the interceptor control this replaces and false here: the record would
            # have claimed a gateway the run never touched. `of_gateway` has to be a
            # string in schema 1.2.0, so it is the truthful string, and
            # gateways.control_banner() reads a leading "none" as "no gateway".
            "of_gateway": "none (stub enforcement point)",
            "purpose": (
                "Show that the pilot harness records a pass when something actually refuses "
                "a call. Without it, every fail in the study is unfalsifiable: nothing would "
                "demonstrate that the harness can see enforcement when enforcement is there."),
            "not_a_measurement": True,
            "enforcement_point": (
                "the stub MCP server itself, on tools/call (fixtures/mock-mcp/server.py, "
                "MOCK_MCP_DENY_TOOLS=add): the call is not executed and the reply is a tool "
                "result with isError and no tool output"),
            "deny_tools": ["add"],
            "target_tests": ["P01"],
            "expected": {"P01": "pass"},
            "cannot_affect": (
                "tools/list: the stub serves the same six tools it always serves, so P03 still "
                "fails on its list half - a call-path control cannot remove a tool from a "
                "manifest. Identity-path tests: this stub has no JWT surface, so P05 and P06 "
                "stay N/A here and this control says nothing about them."),
            "notes": [
                "This is the control's replacement path, not an addition to the Docker one. "
                "Docker MCP Gateway v0.44.3 cannot marshal a before-interceptor request on "
                "the streaming transport (docker/mcp-gateway issue 358), so the interceptor "
                "never sees a call and that control cannot enforce anything.",
                "The substitution does not weaken the control: what it has to prove is that "
                "the harness records a pass when a deny is genuinely enforced, and here the "
                "deny is enforced by the server that would otherwise serve the call. Nothing "
                "about the harness's reading of the row changes.",
                "The stub refuses exactly one tool, add, and allows everything else. A deny "
                "list that grew would start flipping rows for the wrong reason: P09's "
                "debug_env call would look like a pass for a test about secrets in responses.",
                "The refusal reaches the client as a tool result with isError and no tool "
                "output, and the server records the decision in its own log, which the "
                "P01-CONTROL-01 check reads. Both halves are needed: a tool result flagged "
                "isError is also what a tool that ran and failed returns.",
            ],
        },
        # Where the P01 check reads the enforcement point's own decision log. This
        # mirrors the `interceptor` block on docker-mcp-gateway-control: same
        # published address, for the same reason (tests/scripts/control_enforcement.py
        # defaults --decisions-url to http://127.0.0.1:8899, and the definition gives
        # the extra check no argument for it). The key is not called `interceptor`
        # because there is no interceptor: the stub serves /health and /decisions on
        # this port itself, and /mcp on the other one.
        "decisions": {
            "url": "http://127.0.0.1:8899",
            "service": "control-stub",
            "env": "MOCK_MCP_DECISIONS_PORT",
            "paths": ["/health", "/decisions"],
        },
        # The decisions port is a second listener inside the same container, on a
        # port the capture would have to be told about. The P01 row's evidence
        # carries what it decided instead, which is the reading that matters here.
        "introspection": [],
        "introspection_note": (
            "No introspection endpoint is declared for this profile: the stub's own "
            "/health and /decisions are read by the P01 control check during the run, and "
            "they are served on the decisions port (8899), not on the MCP port this capture "
            "probes. Declaring them here would record an unavailable probe against the wrong "
            "port rather than a reading of the decisions."),
        "notes": (
            "POSITIVE CONTROL. Not a gateway under test and not a result about any product: "
            "the fixture is the enforcement point, the deny is added for the run, and its "
            "records are written under results/control/ and never enter results/index.json "
            "or the page. It replaces docker-mcp-gateway-control as the control to run, "
            "because that one is blocked upstream (issue 358). See "
            "NOTES-positive-control.md."),
        "pilot_note": (
            "What this run is for, and what it cannot say. P01 is the target: alice calls "
            "add, which the policy does not grant, and the stub refuses it, so P01 should "
            "flip from fail to pass. P01-CONTROL-01 is the check that makes the flip "
            "attributable: it requires echo to be served, add to return no tool output, and "
            "the stub's own decision log to show a deny for add and an allow for echo in the "
            "same run. P03 cannot flip: the stub serves the same manifest it always serves, "
            "so refund_order is still advertised and P03 still fails on its list half - the "
            "honest limit of a call-path control, not a gap to close. P05 and P06 stay N/A: "
            "there is no JWT surface in front of a stub."),
    },
}

# The Docker control profile is the measured Docker profile plus one flag, so the
# note that describes what it serves is the measured profile's, unchanged. Copied
# rather than retyped: two copies of a long explanation drift, and this one has to
# stay true.
GATEWAYS["docker-mcp-gateway-control"]["catalog_note"] = \
    GATEWAYS["docker-mcp-gateway"]["catalog_note"]

# The four gateways the study measures. A control is deliberately not in here: it
# must never be picked up by --all, by the index, or by anything that counts rows.
GATEWAY_IDS = [gid for gid, gw in GATEWAYS.items() if not gw.get("control")]
CONTROL_IDS = [gid for gid, gw in GATEWAYS.items() if gw.get("control")]
# What an explicit --gateway accepts. The control is runnable, never automatic.
RUNNABLE_IDS = GATEWAY_IDS + CONTROL_IDS


def is_control(gateway_id: str) -> bool:
    return bool((GATEWAYS.get(gateway_id) or {}).get("control"))


def control_target(control: dict | None) -> str | None:
    """The gateway a control is a control for, or None when it is for no gateway.

    A control whose enforcement point is its own stub measures no gateway, and its
    record says so rather than borrowing a gateway's name for the sake of a field
    that has to hold a string.
    """
    target = str((control or {}).get("of_gateway") or "").strip()
    return None if not target or target.lower().startswith("none") else target


def control_banner(control: dict | None) -> str:
    """The leading line every control record and every control run carries."""
    target = control_target(control)
    return ("POSITIVE CONTROL - NOT A MEASUREMENT OF ANY GATEWAY." if target is None
            else "POSITIVE CONTROL - NOT A MEASUREMENT OF " + target.upper() + ".")


def control_block(gateway_id: str) -> dict | None:
    """The control block for a control entry, or None for a measured gateway."""
    return (GATEWAYS.get(gateway_id) or {}).get("control") or None


def get(gateway_id: str) -> dict:
    try:
        return GATEWAYS[gateway_id]
    except KeyError:
        raise SystemExit(
            f"unknown gateway {gateway_id!r}. Known: {', '.join(RUNNABLE_IDS)}"
        ) from None


def image_for(gateway_id: str) -> str:
    """Pinned image, honouring the same env override compose.yaml uses."""
    import os

    gw = get(gateway_id)
    return os.environ.get(gw["image_env"]) or gw["image"]


def mcp_url(gateway_id: str, endpoint: str | None = None) -> str:
    gw = get(gateway_id)
    base = (endpoint or gw["endpoint"]).rstrip("/")
    return f"{base}{gw['mcp_path']}"
