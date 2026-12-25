"""Read-only MCP server for the pods in one namespace."""
import os
import re
from datetime import datetime, timedelta, timezone

import httpx
from mcp.server.fastmcp import FastMCP

SA = os.getenv("SA_DIR", "/var/run/secrets/kubernetes.io/serviceaccount")
API = os.getenv("KUBE_API", "https://kubernetes.default.svc")
NAMESPACE = "ai-sre"  # fixed here, so the model cannot choose another one
ROUTINE = {"/work", "/health", "/metrics"}
# A uvicorn access log line, prefixed with the timestamp Kubernetes adds.
ACCESS = re.compile(r'^(\S+) .*"(\w+) (/[^ ?"]*)\S* HTTP/[\d.]+" (\d{3})')
mcp = FastMCP("kubernetes", log_level="WARNING")


def _get(path: str, **params) -> httpx.Response:
    with open(f"{SA}/token") as f:
        headers = {"Authorization": f"Bearer {f.read().strip()}"}
    verify = f"{SA}/ca.crt" if API.startswith("https") else True
    url = f"{API}/api/v1/namespaces/{NAMESPACE}/{path}"
    r = httpx.get(url, params=params, headers=headers, verify=verify, timeout=10)
    r.raise_for_status()
    return r


def _pods() -> list:
    return _get("pods", labelSelector="app=demo-api").json()["items"]


@mcp.tool()
def get_pods() -> dict:
    """Status, readiness and restart count of the demo-api pods."""
    pods = []
    for p in _pods():
        containers = p["status"].get("containerStatuses", [])
        last = [c.get("lastState", {}).get("terminated", {}).get("reason") for c in containers]
        pods.append({
            "name": p["metadata"]["name"],
            "phase": p["status"]["phase"],
            "ready": bool(containers) and all(c["ready"] for c in containers),
            "restarts": sum(c["restartCount"] for c in containers),
            "last_termination": next((r for r in last if r), None),
        })
    return {"pods": pods}


@mcp.tool()
def get_events(minutes: int = 10) -> dict:
    """Warning events from the last N minutes, with their age."""
    now = datetime.now(timezone.utc)
    recent = []
    for e in _get("events", fieldSelector="type=Warning").json()["items"]:
        stamp = (e.get("lastTimestamp") or e.get("eventTime")
                 or e["metadata"]["creationTimestamp"])
        age = now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if age <= timedelta(minutes=minutes):
            recent.append(f'{e["involvedObject"]["name"]}: {e.get("reason")} '
                          f'{int(age.total_seconds() // 60)} min ago - {e.get("message")}')
    return {"events": recent[-10:]}


@mcp.tool()
def get_unusual_requests(minutes: int = 10) -> dict:
    """Group recent requests from the pod logs, leaving out routine traffic."""
    groups: dict = {}
    for pod in _pods():
        log = _get(f'pods/{pod["metadata"]["name"]}/log', timestamps="true",
                   sinceSeconds=60 * max(1, min(minutes, 60))).text
        for line in log.splitlines():
            m = ACCESS.match(line)
            if not m:
                continue
            when, method, path, status = m.groups()
            if path in ROUTINE and int(status) < 500:
                continue
            clock = datetime.fromisoformat(when[:19]).strftime("%H:%M:%S")
            groups.setdefault(f"{method} {path} -> {status}", []).append(clock)
    events = [f"{k}, {len(t)} time(s), last at {max(t)}" for k, t in groups.items()]
    return {"events": events[:10]}


if __name__ == "__main__":
    mcp.run()
