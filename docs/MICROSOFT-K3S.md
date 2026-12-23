# Microsoft MCP Gateway: what a single VM can and cannot measure

Short answer: **k3s on the same instance does not make the Compose profile come
up.** It makes a *different* deployment possible: the upstream Kubernetes
manifest, applied to a single-node cluster. And even then the scorecard's harness
cannot measure it, for two independent reasons that have nothing to do with
Kubernetes.

Correction, 2026-12-23, from the first real run: the Compose profile does not
come up for a reason this document originally missed. `Program.cs` line 122
constructs a `CosmosClient` from a Cosmos DB account endpoint, the profile sets
none, and the process exits with `System.UriFormatException: Invalid URI: The
hostname could not be parsed` before it listens on 8000. So the profile fails
before Kubernetes is reached at all, and the cluster dependency described below
is a second wall behind that one, not the first. The row now records the Cosmos
crash, not a cluster exception.

The repo does not take that route. As of `202e07c` the Microsoft profile points
at the port the service actually binds (8000), and the runner asks the one route
that needs a cluster, so the row records the Kubernetes exception instead of a
port timeout. That is option B below: an accurate `not-run`, not a score.

What follows is read from the pinned version's source and manifests, not from a
run. No gateway has been started in this repo.

## What the gateway actually is

`microsoft/mcp-gateway` v1.0.1 is two services and a control plane:

- **`mcpgateway`** (`ghcr.io/microsoft/mcp-gateway:1.0.1`, 106 MB compressed):
  REST control plane for adapters and tools, plus the data-plane router.
- **`toolgateway`** (`ghcr.io/microsoft/tool-gateway:1.0.1`, 105 MB compressed):
  a second service that executes registered tools, called by the gateway with a
  shared secret.
- **Redis** in the local configuration (`Storage__UseInMemoryStores: "false"`,
  `Redis__ConnectionString` from a secret), or Cosmos DB in the cloud one.

The control plane talks to the Kubernetes API directly. From source:

- `LocalKubernetesClientFactory` builds its client with
  `KubernetesClientConfiguration.BuildDefaultConfig()`: in-cluster service
  account, or `KUBECONFIG`, or `~/.kube/config`. In a plain container there is
  none of the three.
- `AdapterKubernetesNodeInfoProvider` starts a pod watch in its **constructor**,
  so the first MCP request constructs it and fails if there is no cluster.
- `KubernetesAdapterDeploymentManager` creates a StatefulSet and a Service per
  adapter, pulling the adapter image from `ContainerRegistrySettings:Endpoint`
  (`localhost:5000` by default).
- `Program.cs` pins Kestrel to `ListenAnyIP(8000)`.

The RBAC in `deployment/k8s/local-deployment.yml` is exactly what that needs:
`statefulsets`, `services`, `pods` and `pods/log` in the `adapter` namespace.

## What the repo does now

`compose.yaml` runs one container with `ports: ["8000:8000"]` and
`Kubernetes__Namespace=adapter`; `runner/gateways.py` probes TCP 8000. That port
is not a guess: `Program.cs` calls `options.ListenAnyIP(8000)`, and an explicit
`Listen*` call overrides `ASPNETCORE_URLS`/`ASPNETCORE_HTTP_PORTS`, so the app
binds 8000 whatever the environment says. The upstream Kubernetes manifest uses
`containerPort: 8000` as well.

The earlier scaffold mapped 8080 and set `ASPNETCORE_URLS`, which the app ignores.
The container started, bound 8000, and the probe knocked on a port nothing was
listening on, so the row read "tcp 127.0.0.1:8080 never opened". That is a fact
about the scaffold, not about the gateway, and it is exactly the kind of
plausible-but-wrong reason this repo exists to avoid.

An open socket is still not a working gateway. After the socket opens, the
runner makes one request to `/adapters`, the management route that reads adapters
from the Kubernetes API. Outside a cluster that request fails, the runner pulls
the exception line out of the container logs, and the row is `not-run` with:

- the dependency check that failed (`/adapters` answered 500 or did not answer),
- the exception line itself, and
- the last 200 log lines.

So on one VM the row now says *why* it cannot be measured. It is still not a
measurement, and it never becomes one without a cluster.

## Would k3s fix it? No, not for the Compose profile

Installing k3s on the instance gives you an API server, containerd, CoreDNS and
NetworkPolicy support. It does not give the Compose container any of the things
it is missing:

| What the container needs | Does k3s provide it to a Compose container? |
|---|---|
| A kubeconfig with a token | no. You would mount one into the container and set `KUBECONFIG`. |
| A service account with the adapter Role | no. You would create it and issue a token. |
| Redis at `redis-service:6379` | no. You would add a Redis service to the profile. |
| The tool gateway | no. You would add a second service and a shared secret. |
| A registry the cluster can pull from | no. You would run `registry:2.7` and configure k3s to trust it over HTTP. |
| Port 8000 mapped | no. You would fix `ports:` and the probe. |

Bolt all six on and you have a hybrid that no upstream document describes, whose
result nobody else can reproduce from the repo. That is the opposite of what this
scorecard is for. If you want the gateway running on k3s, the honest route is the
one Microsoft documents.

## The k3s route that would work

```bash
# 1. cluster
curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="--write-kubeconfig-mode 644" sh -

# 2. registry the cluster can pull from, over plain HTTP on the same host
docker run -d -p 5000:5000 --name registry registry:2.7
cat >/etc/rancher/k3s/registries.yaml <<'YAML'
mirrors:
  "localhost:5000":
    endpoint:
      - "http://localhost:5000"
YAML
systemctl restart k3s

# 3. the fixture, in the registry rather than only in Docker's image store
docker build -t localhost:5000/mock-mcp:0.1.0 fixtures/mock-mcp
docker push localhost:5000/mock-mcp:0.1.0

# 4. upstream manifest, with the published images instead of a local build
curl -O https://raw.githubusercontent.com/microsoft/mcp-gateway/main/deployment/k8s/local-deployment.yml
sed -i 's#localhost:5000/microsoft-mcpgateway-service:latest#ghcr.io/microsoft/mcp-gateway:1.0.1#; \
        s#localhost:5000/microsoft-mcpgateway-tools:latest#ghcr.io/microsoft/tool-gateway:1.0.1#' local-deployment.yml
kubectl apply -f local-deployment.yml
kubectl -n adapter rollout status deploy/mcpgateway --timeout=180s

# 5. register the fixture as an adapter, then reach it
kubectl -n adapter port-forward svc/mcpgateway-service 8000:8000 &
curl -sS -X POST localhost:8000/adapters -H 'Content-Type: application/json' \
  -d '{"name":"mock-mcp","imageName":"mock-mcp","imageVersion":"0.1.0","description":"scorecard fixture"}'
# the MCP URL is then /adapters/mock-mcp/mcp, not /mcp
```

The Docker image store and k3s's containerd are separate: an image built with
`docker build` is invisible to the cluster until it is pushed somewhere the
cluster can pull from. That is why the registry step is not optional.

Two things this route needs that the repo does not have yet:

- `runner/gateways.py` points `microsoft` at `/mcp`, which is the **tool router**
  and is empty until tools are registered. The adapter route is
  `/adapters/{name}/mcp`. Pointing the harness at `/mcp` with no tools produces a
  gateway that lists nothing, and a deny-everything test against a gateway with
  nothing to call is a pass that means nothing. This is the same fabrication the
  README warns about, arriving through a different door.
- An adapter-registration step in the runner, because every other gateway is
  scored as a container in front of the fixture and this one has to be told about
  the fixture through its own API.

## What it adds to the run

| | Plain VM (as it stands) | Same VM + k3s |
|---|---|---|
| install time | - | 1-2 min for k3s, 1 min for the registry |
| images | 4 gateway images | + tool gateway (106 MB) + redis (40 MB) + fixture (pushed, not just built) |
| memory | ~3-4 GiB peak | + ~1 GiB for k3s and the pods |
| disk | 40 GiB gp3 is already enough | + ~1.5 GiB |
| code changes | none beyond the option-B probe hook | `gateways.py` path, an adapter registration step, a patched manifest |
| **extra wall time** | - | **10-15 min** |
| **extra cost at `m7i.large`** | - | **~$0.03** |

Cost is not the argument. Fifteen minutes on a $0.1008/hour instance is three
cents. The argument is what the extra fifteen minutes buys, and whether the
number at the end means anything.

## What the harness still could not measure

**1. Protocol version.** v1.0.1 requires MCP `2026-07-28` clients: "It does not
provide legacy initialization, transport sessions, or protocol downgrade", and
requests must carry `MCP-Protocol-Version` plus `Mcp-Method` (and `Mcp-Name` for
`tools/call`). mcp-attest 1.3.2 speaks `2025-06-18` and always performs a full
`initialize` handshake; its HTTP client sends `MCP-Protocol-Version` but no
`Mcp-Method`. Against this gateway every session fails at the handshake, and the
rows come out `error`. The twelve pilot scripts use the same protocol version.

So on k3s you would spend the time and the money to reach a gateway that the
harness cannot talk to. A measurement needs either a newer mcp-attest that speaks
2026-07-28, or a small MCP 2026-07-28 client written for this row and clearly
labelled as one.

**2. Authentication.** The upstream local manifest sets
`ASPNETCORE_ENVIRONMENT=Development`, and in Development `Program.cs` swaps the
Entra ID handler for the development handler, which trusts `X-Dev-*` headers.
That is deliberate: it makes local testing possible without a tenant. It also
means the auth questions this scorecard exists to ask (P04 no bearer token, P06
expired/wrong audience, P07 scope per tool) would be answered by a bypass, not by
the gateway. Getting the real handler means an Entra app registration, a tenant,
and tokens for two identities — real setup, and a real cost in time, on a box
whose whole design is to delete itself in an hour.

**3. Comparability.** The other three gateways are scored as standalone
containers started by the same one command. A k3s-deployed, dev-auth,
single-node Microsoft install is a different configuration. Putting it in the
same matrix column without saying so would be the same error as scoring a
gateway that refuses every request and calling it 91% secure.

## The option taken, and the one that was not

| Option | Work | What the row says | State |
|---|---|---|---|
| **A. Leave it `not-run`, no reason** | none | "Kubernetes-native; the Compose profile cannot bring it up on one VM" | superseded: true, but the recorded reason came from a port timeout |
| **B. Fix the port, check the dependency** | 1 line in `compose.yaml`, a probe hook, a registry entry | `not-run` carrying the Kubernetes client exception | **taken in `202e07c`** |
| **C. k3s + upstream manifest + adapter registration + a 2026-07-28 client** | half a day, ~$0.03 per run, +10-15 min | real rows, against a dev-auth single-node install | considered, not taken |

Why B rather than C, stated plainly: B costs a minute and turns a misleading
reason into an accurate one, while keeping the row comparable with the other
three gateways, which are also standalone containers started by the same one
command. C is the only path to an actual number, and it buys that number at the
price of a different deployment, a hand-written MCP client, an adapter
registration step in the runner, and a footnote on the page that carries most of
the meaning.

If the study's claim is "which gateways enforce what they claim", C is the only
option that answers it for Microsoft. If the claim is "here is one command that
scores all four the same way", B is the honest answer, and the row's value is the
gap it makes visible: a gateway that cannot serve outside a cluster, saying so in
its own words.
