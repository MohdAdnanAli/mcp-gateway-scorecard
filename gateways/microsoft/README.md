# Microsoft MCP Gateway

- Image: `ghcr.io/microsoft/mcp-gateway:1.0.1` (plus `ghcr.io/microsoft/tool-gateway:1.0.1`)
- Source: https://github.com/microsoft/mcp-gateway
- Endpoint in this scaffold: `http://127.0.0.1:8080`

**Expect this profile not to work in plain Docker Compose.** The gateway is
Kubernetes-native: it registers tools by asking the Kubernetes API to create
pods, and its documented local path is a kind/Docker-Desktop cluster with
`kubectl apply -f deployment/k8s/local-deployment.yml`.

It is kept in the matrix on purpose. A gateway that cannot be brought up by the
same one command is a finding about the study, not something to hide by quietly
dropping the row: the run is recorded as `not-run` with the container logs
attached as evidence.

To make this row real, add a kind-based profile (`kind create cluster`, apply the
upstream manifests, port-forward the service) and point `--endpoint` at it.
Nothing else in the runner needs to change.
