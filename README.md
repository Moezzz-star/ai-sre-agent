## Demo

[![Watch the demo](https://img.youtube.com/vi/2yGrMMKvTDc/hqdefault.jpg)](https://www.youtube.com/watch?v=2yGrMMKvTDc)
# AI SRE Agent

An agent that investigates an incident on Kubernetes using real metrics, pod status and logs,
explains it with a local LLM, and restarts the service only after a human approves.

**Stack:** Python, FastAPI, LangGraph, MCP, Ollama (`qwen3:4b`), Prometheus, Kubernetes (kind), Docker.

## Architecture

```mermaid
flowchart TD
    subgraph cluster["kind cluster, namespace ai-sre"]
        T[Traffic generator] --> A[demo-api]
        P[Prometheus] -- scrapes metrics --> A
        subgraph job["Agent job (read-only account)"]
            C[Collect evidence] --> R[Analyze with rules] --> L[Write report]
        end
        C -- Prometheus MCP --> P
        C -- "Kubernetes MCP: pods, events, logs" --> K[Kubernetes API]
    end
    L <--> O[Ollama on the host]
    L --> S[remediate.py on the host]
    S --> H{Human approves?}
    H -- yes --> X[Restart demo-api] --> V[Run the agent again to verify]
    H -- no --> N[Nothing changes]
```

## Design choices

- **Code measures and decides, the model explains.** In early tests the small model misread
  numbers and blamed traffic that had not changed, so comparisons now happen in Python.
- **The agent cannot change anything.** Its Kubernetes role only reads pods, logs and events.
  The restart runs from the operator's machine, after typing `yes`.
- **Local inference.** No paid API is needed.

## Result

![CPU and latency during the fault and after the restart](docs/results.png)

A CPU fault was injected, the agent proposed a restart, it was approved, and a second
investigation confirmed the recovery. This is a single run, not a benchmark.

## Run it

Requirements: Docker Desktop, kind, kubectl, Python, and Ollama with `qwen3:4b`.
The commands are for PowerShell, from the project root.

    ollama pull qwen3:4b
    kind create cluster --name ai-sre
    docker build -t demo-api:v1 .
    docker build -f Dockerfile.agent -t sre-agent:v1 .
    kind load docker-image demo-api:v1 --name ai-sre
    kind load docker-image sre-agent:v1 --name ai-sre
    kubectl apply -f infrastructure/kubernetes/
    kubectl -n ai-sre rollout status deployment/demo-api
    kubectl -n ai-sre rollout status deployment/prometheus

Wait two minutes for metrics, then:

    python scripts/remediate.py inject
    Start-Sleep 60
    python scripts/remediate.py

The agent reaches Ollama at `host.docker.internal:11434`.

## Layout

| Path | Contents |
|---|---|
| `app/main.py` | Demo service with metrics and lab-only fault endpoints |
| `app/agents/` | LangGraph workflow |
| `app/mcp_servers/` | Read-only MCP servers for Prometheus, Kubernetes and log files |
| `infrastructure/` | Kubernetes manifests and Prometheus configuration |
| `scripts/remediate.py` | Approval, restart and verification |

## Limitations

- Only the CPU fault has been tested end to end.
- Diagnosis uses fixed rules, with "normal" values (1.8 requests/s, 14 ms) measured on one laptop.
- A CPU fault during a real traffic increase would be blamed on the traffic.
- The model's written explanation can still overstate what the evidence shows.
- Runs are started by hand, and a restart is the only remediation.
- The `/chaos` endpoints are for the local lab. Never expose them.

## Next

- More fault scenarios with a diagnosis scorecard
- Automatic triggering with Alertmanager
- A live dashboard
