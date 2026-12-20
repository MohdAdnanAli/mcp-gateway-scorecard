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

## What the row says now

The gateway is Kubernetes-native: it registers tools by asking the Kubernetes API
to create pods, and its documented local path is a kind/Docker-Desktop cluster
with `kubectl apply -f deployment/k8s/local-deployment.yml`.

So an open socket is not a working gateway. After the socket opens, the runner
makes one request to `/adapters`, the management route that reads adapters from
Kubernetes. If that returns a server error or does not answer, the gateway is
treated as not ready, and the row carries:

- the dependency check that failed (`/adapters returned 500: ...`),
- the exception line pulled from the container logs, and
- the last 200 log lines.

That is the finding the row is supposed to record: outside a cluster this gateway
cannot serve, and here is the exception that says so. It is recorded as `not-run`
with that evidence, never as a score.

## If you want the row to be real

Do not add a Compose shim. The honest options are a kind-based profile
(`kind create cluster`, apply the upstream manifests, port-forward the service)
and `--endpoint` pointed at the forwarded port, or leaving the row as `not-run`
with the exception attached. The k3s route was considered and dropped.

The analysis behind the dropped k3s route - what it would take, what it would add
to a run, and what the harness still could not measure - is in
[`docs/MICROSOFT-K3S.md`](../../docs/MICROSOFT-K3S.md).
