"""Read-only MCP server for Prometheus."""
import os

import httpx
from mcp.server.fastmcp import FastMCP

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
mcp = FastMCP("prometheus", log_level="WARNING")


def _get(path: str, params: dict | None = None) -> dict:
    try:
        r = httpx.get(f"{PROMETHEUS_URL}{path}", params=params, timeout=10)
        body = r.json()
    except (httpx.HTTPError, ValueError) as e:
        return {"error": f"Prometheus request failed: {e}"}
    if body.get("status") != "success":
        return {"error": body.get("error", "query failed")}
    return body["data"]


@mcp.tool()
def query_metrics(promql: str) -> dict:
    """Run an instant PromQL query and return the current values."""
    return _get("/api/v1/query", {"query": promql})


@mcp.tool()
def get_alerts() -> dict:
    """List the alerts that are currently pending or firing."""
    return _get("/api/v1/alerts")


if __name__ == "__main__":
    mcp.run()