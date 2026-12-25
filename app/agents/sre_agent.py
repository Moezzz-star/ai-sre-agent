"""SRE agent: code collects and compares the metrics, the model explains them."""
import asyncio
import json
import math
import os
import sys
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_ollama import ChatOllama
from langgraph.graph import END, START, StateGraph

# Measured on this laptop with the traffic loop running and no fault.
NORMAL_RPS = float(os.getenv("NORMAL_RPS", "1.8"))
NORMAL_LATENCY_MS = float(os.getenv("NORMAL_LATENCY_MS", "14"))

WORK = 'job="demo-api",path="/work"'
QUERIES = {
    "cpu_cores": 'max(rate(process_cpu_seconds_total{job="demo-api"}[30s]))',
    "requests_per_s": f"sum(rate(http_requests_total{{{WORK}}}[1m]))",
    "latency_ms": f"1000 * sum(rate(http_request_duration_seconds_sum{{{WORK}}}[1m]))"
                  f" / sum(rate(http_request_duration_seconds_count{{{WORK}}}[1m]))",
    "errors_per_s": 'sum(rate(http_requests_total{job="demo-api",status=~"5.."}[1m])) or vector(0)',
    "memory_mib": 'max(process_resident_memory_bytes{job="demo-api"}) / 1048576',
}

PROMPT = """You are an SRE writing up an incident check of "demo-api".
The findings you receive were computed from real metrics. Do not contradict them
and do not add causes they do not support. You cannot change anything.
Write two short parts: "Probable cause" and "Recommended next step"."""


class State(TypedDict):
    metrics: dict
    events: list
    cluster: dict
    findings: list
    report: str


def as_text(result):
    """MCP results arrive as a string or a list of text blocks."""
    if isinstance(result, str):
        return result
    return "".join(block.get("text", "") for block in result)


def first_value(result):
    """Return the number in a query_metrics result, or None if there is no data."""
    data = json.loads(as_text(result))
    if "error" in data:
        raise RuntimeError(data["error"])
    if not data["result"]:
        return None
    value = float(data["result"][0]["value"][1])
    return None if math.isnan(value) else round(value, 3)


def analyze(state: State):
    m = state["metrics"]
    if m["cpu_cores"] is None:
        return {"findings": ["No data for demo-api: it may be down or not scraped."]}
    rps, latency = m["requests_per_s"] or 0, m["latency_ms"]
    saturated = m["cpu_cores"] > 0.45
    findings = ["CPU is SATURATED (limit 0.5 cores)." if saturated else "CPU is within limits."]
    if rps == 0:
        findings.append("There is no user traffic, so latency cannot be judged.")
    else:
        more_load = rps > 1.5 * NORMAL_RPS
        findings.append("Traffic is ABOVE normal." if more_load else "Traffic is NOT above normal.")
        if latency is not None:
            slow = latency > 2 * NORMAL_LATENCY_MS
            findings.append(f"Latency is {latency / NORMAL_LATENCY_MS:.1f}x normal"
                            + (" (SLOW)." if slow else " (acceptable)."))
    if saturated and rps <= 1.5 * NORMAL_RPS:
        findings.append("More user requests do not explain the CPU use: something inside "
                        "the service is consuming CPU. Metrics alone cannot say what.")
    elif saturated:
        findings.append("Increased load is a likely reason for the CPU use.")
    if (m["memory_mib"] or 0) > 230:
        findings.append("Memory is close to the 256 MiB limit.")
    if (m["errors_per_s"] or 0) > 0:
        findings.append("The service is returning 5xx errors.")
    cluster = state["cluster"]
    for pod in cluster.get("pods", []):
        findings.append(f'Pod {pod["name"]}: {pod["phase"]}, ready={pod["ready"]}, '
                        f'restarts={pod["restarts"]}, last termination={pod["last_termination"]}.')
    if cluster:
        # A readiness failure only matters for a pod that exists and is still not ready.
        unready = {p["name"] for p in cluster["pods"] if not p["ready"]}
        warnings = [w for w in cluster["warnings"]
                    if "Readiness probe failed" not in w or w.split(":")[0] in unready]
        findings.append("Kubernetes warning events: " + "; ".join(warnings) if warnings
                        else "No Kubernetes warning events.")
    if state["events"]:
        findings.append("Unusual requests in the last 10 minutes (times in UTC): "
                        + "; ".join(state["events"])
                        + ". Timing alone does not prove they caused the problem.")
    else:
        findings.append("The request log shows no unusual requests in the last 10 minutes.")
    return {"findings": findings}


async def main():
    # Inside Kubernetes the logs come from the pods; with Compose, from the log file.
    in_cluster = "KUBERNETES_SERVICE_HOST" in os.environ
    scripts = {"prometheus": "prometheus.py",
               "logs": "k8s.py" if in_cluster else "logs.py"}
    client = MultiServerMCPClient({
        name: {"transport": "stdio", "command": sys.executable,
               "args": [f"app/mcp_servers/{script}"], "env": dict(os.environ)}
        for name, script in scripts.items()
    })
    tools = {t.name: t for t in await client.get_tools()}
    query, unusual = tools["query_metrics"], tools["get_unusual_requests"]
    llm = ChatOllama(
        model=os.getenv("OLLAMA_MODEL", "qwen3:4b"),
        base_url=os.getenv("OLLAMA_URL", "http://localhost:11434"),
        temperature=0,
        reasoning=True,  # keeps the model's thinking out of the answer
        num_ctx=4096,
    )

    async def collect(state: State):
        metrics = {name: first_value(await query.ainvoke({"promql": q}))
                   for name, q in QUERIES.items()}
        logs = json.loads(as_text(await unusual.ainvoke({"minutes": 10})))
        cluster = {}
        if in_cluster:
            pods = json.loads(as_text(await tools["get_pods"].ainvoke({})))
            warnings = json.loads(as_text(await tools["get_events"].ainvoke({})))
            cluster = {"pods": pods["pods"], "warnings": warnings["events"]}
        return {"metrics": metrics, "events": logs["events"], "cluster": cluster}

    async def report(state: State):
        facts = "\n".join(state["findings"])
        reply = await llm.ainvoke([SystemMessage(PROMPT), HumanMessage(facts)])
        return {"report": reply.content.strip()}

    graph = StateGraph(State)
    graph.add_node("collect", collect)
    graph.add_node("analyze", analyze)
    graph.add_node("report", report)
    graph.add_edge(START, "collect")
    graph.add_edge("collect", "analyze")
    graph.add_edge("analyze", "report")
    graph.add_edge("report", END)
    result = await graph.compile().ainvoke({})

    print("\nEVIDENCE")
    for name, value in result["metrics"].items():
        print(f"  {name}: {'no data' if value is None else value}")
    print("\nFINDINGS")
    for finding in result["findings"]:
        print(f"  - {finding}")
    print("\n" + result["report"])

    # The action is chosen by rule, not by the model, and is only a proposal.
    m = result["metrics"]
    internal = (m["cpu_cores"] or 0) > 0.45 and (m["requests_per_s"] or 0) <= 1.5 * NORMAL_RPS
    print("\nPROPOSED_ACTION: " + ("restart" if internal else "none"))


if __name__ == "__main__":
    asyncio.run(main())