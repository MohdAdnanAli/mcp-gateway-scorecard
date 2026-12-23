# Microsoft MCP Gateway

- Image: `ghcr.io/microsoft/mcp-gateway:1.0.1` (plus `ghcr.io/microsoft/tool-gateway:1.0.1`)
- Source: https://github.com/microsoft/mcp-gateway
- Endpoint in this scaffold: `http://127.0.0.1:8000`

## The port is 8000, and that is not a guess

The service calls `options.ListenAnyIP(8000)` in `Program.cs`, so 8000 is the port
it binds regardless of `ASPNETCORE_URLS`:

- https://github.com/microsoft/mcp-gateway/blob/main/dotnet/Microsoft.McpGateway.Service/src/Program.cs
- https://github.com/microsoft/mcp-gateway/blob/main/deployment/k8s/local-deployment.yml
  (`containerPort: 8000`, service `port: 8000`, `targetPort: 8000`)

The Compose profile maps `8000:8000` to match. It previously mapped 8080 and set
`ASPNETCORE_URLS`, which the app ignores: the container started, bound 8000, and
the probe knocked on a port nothing was listening on. The row then read "tcp
127.0.0.1:8080 never opened", which is a fact about the scaffold rather than about
the gateway.

## Why the row says not-run

The first version of this note said the gateway needs a Kubernetes cluster. The
run's own log says otherwise, and the row now records what happened:

```
Unhandled exception. System.UriFormatException: Invalid URI: The hostname could not be parsed.
   at System.Uri..ctor(String uriString)
   at Microsoft.Azure.Cosmos.CosmosClient..ctor(String accountEndpoint, ...)
   at Program.<Main>$(String[] args) in .../Microsoft.McpGateway.Service/src/Program.cs:line 122
```

`Program.cs` line 122 builds a `CosmosClient` from a Cosmos DB account endpoint,
and this profile sets no endpoint, so the string it parses is empty and .NET
throws before the service listens. The container exits during startup. That is a
missing-dependency finding, not a Kubernetes finding: nothing about the cluster
is reached.

Kubernetes is still a real wall behind that one. The control plane registers a
tool by creating a pod for an adapter through the Kubernetes API, so even with a
Cosmos endpoint configured the profile would fail at the first adapter request.
Both facts belong in the row; the crash that actually happens is the one that
goes in the not-run reason.

## What the row says now

After the socket opens, the runner makes one request to `/adapters`, the
management route that reads adapters from Kubernetes. If that returns a server
error or does not answer, the gateway is treated as not ready, and the row
carries:

- the dependency check that failed (`/adapters returned 500: ...`),
- the exception line pulled from the container logs, and
- the last 200 log lines.

In practice the socket never stays open long enough to answer: the process exits
while it constructs the Cosmos client, so the check records a connection reset
and the row carries the `UriFormatException` frame from `Program.cs:122`. It is
recorded as `not-run` with that evidence, never as a score.

## If you want the row to be real

Do not add a Compose shim. The honest options are a kind-based profile
(`kind create cluster`, apply the upstream manifests, port-forward the service)
and `--endpoint` pointed at the forwarded port, or leaving the row as `not-run`
with the exception attached. The k3s route was considered and dropped.

The analysis behind the dropped k3s route - what it would take, what it would add
to a run, and what the harness still could not measure - is in
[`docs/MICROSOFT-K3S.md`](../../docs/MICROSOFT-K3S.md).
