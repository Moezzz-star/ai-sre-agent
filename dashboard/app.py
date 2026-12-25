"""Dashboard for the AI SRE Agent. Run from the project root: streamlit run dashboard/app.py"""
import json
import math
import os
import random
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)  # remediate.py uses paths relative to the project root
sys.path.insert(0, str(ROOT / "scripts"))
import remediate  # noqa: E402

PROM = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
HISTORY = ROOT / "dashboard" / "runs.jsonl"
WORK = 'job="demo-api",path="/work"'
CHARTS = {  # title: (PromQL, sample normal value)
    "CPU (cores)": ('max(rate(process_cpu_seconds_total{job="demo-api"}[30s]))', 0.498),
    "Latency (ms)": (f"1000*sum(rate(http_request_duration_seconds_sum{{{WORK}}}[1m]))"
                     f"/sum(rate(http_request_duration_seconds_count{{{WORK}}}[1m]))", 61),
    "Requests per second": (f"sum(rate(http_requests_total{{{WORK}}}[1m]))", 1.8),
}
SAMPLE = """
EVIDENCE
  cpu_cores: 0.498
  requests_per_s: 1.7
  latency_ms: 61.2

FINDINGS
  - CPU is SATURATED (limit 0.5 cores).
  - Traffic is NOT above normal.
  - Latency is 4.4x normal (SLOW).

Probable cause: something inside the service is consuming CPU.
Recommended next step: restart demo-api, then check again.

PROPOSED_ACTION: restart
"""


def parse(output):
    """Split the agent's printed output into its parts."""
    head, _, rest = output.partition("\nFINDINGS\n")
    block, _, tail = rest.partition("\n\n")
    evidence = dict(line.strip().split(": ", 1)
                    for line in head.partition("EVIDENCE")[2].splitlines() if ": " in line)
    report, _, action = tail.rpartition("PROPOSED_ACTION:")
    return {"time": datetime.now().isoformat(timespec="seconds"), "evidence": evidence,
            "findings": [f.strip().removeprefix("- ") for f in block.splitlines()],
            "report": report.strip(), "action": action.strip()}


def save(run):
    with HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps(run) + "\n")


def investigate(demo):
    if demo:
        return parse(SAMPLE) | {"demo": True}
    run = parse(remediate.investigate())
    save(run)
    return run


def series(query, normal, demo):
    end = time.time()
    if demo:
        points = [(end - 15 * (59 - i), normal * random.uniform(0.93, 1.07)) for i in range(60)]
    else:
        body = httpx.get(f"{PROM}/api/v1/query_range", timeout=5,
                         params={"query": query, "start": end - 900, "end": end, "step": 15}).json()
        points = body["data"]["result"][0]["values"]
    return pd.DataFrame({"value": [float(v) for _, v in points]},
                        index=[datetime.fromtimestamp(float(t)) for t, _ in points])


LIMITS = {"CPU (cores)": 0.45, "Latency (ms)": 28}  # above these is a problem
LABELS = {"cpu_cores": "CPU (cores)", "requests_per_s": "Requests per second",
          "latency_ms": "Latency (ms)", "errors_per_s": "Errors per second",
          "memory_mib": "Memory (MiB)"}
PROBLEMS = ("SATURATED", "SLOW", "ABOVE normal", "5xx", "close to", "No data")


def chart(data, limit):
    """SVG trend with value and time axes, and a dashed line at the limit."""
    values, times = data.tolist(), [t.timestamp() for t in data.index]
    top = max(values + [limit or 0]) * 1.2 or 1
    span = times[-1] - times[0] or 1
    x = lambda t: 80 + 490 * (t - times[0]) / span
    y = lambda v: 250 - 230 * v / top
    text = 'fill="#DCE8FF" font-family="sans-serif" font-size="22"'
    parts = []
    for i in range(4):
        v = top * i / 3
        label = f"{v:.2f}" if top < 5 else f"{v:.0f}"
        parts.append(f'<line x1="80" x2="570" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#3A5A9C"/>'
                     f'<text x="70" y="{y(v) + 7:.1f}" text-anchor="end" {text}>{label}</text>')
        t = times[0] + span * i / 3
        parts.append(f'<text x="{x(t):.1f}" y="285" text-anchor="middle" {text}>'
                     f'{datetime.fromtimestamp(t):%H:%M}</text>')
    pts = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in zip(times, values))
    color = "#FF7B7B" if limit and values[-1] > limit else "#5CC8FF"
    if limit:
        parts.append(f'<line x1="80" x2="570" y1="{y(limit):.1f}" y2="{y(limit):.1f}" '
                     'stroke="#FFC857" stroke-width="3" stroke-dasharray="10 7"/>')
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 300">' + "".join(parts)
            + f'<polygon points="{x(times[0]):.1f},250 {pts} {x(times[-1]):.1f},250" '
              f'fill="{color}" opacity="0.18"/>'
              f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="4"/></svg>')


@st.fragment(run_every="10s")
def live_metrics(demo):
    status = st.container()
    breached, missing = [], []
    for col, (title, (query, normal)) in zip(st.columns(3), CHARTS.items()):
        with col.container(border=True, key=f"card_{title[:3]}"):
            try:
                data = series(query, normal, demo)["value"].dropna()
                last, limit = data.iloc[-1], LIMITS.get(title)
                st.metric(title, f"{last:.2f}")
                st.image(chart(data, limit), width="stretch")
                st.caption(f"Last 15 minutes. Dashed line: limit of {limit}." if limit
                           else "Last 15 minutes.")
                if limit and last > limit:
                    breached.append(title)
            except (httpx.HTTPError, KeyError, IndexError, ValueError):
                missing.append(title)
                st.metric(title, "No data")
                st.caption("Waiting for Prometheus.")
    if breached:
        status.error(f"**demo-api is degraded.** Over the limit: {', '.join(breached)}.")
    elif missing:
        status.warning(f"**Status unknown.** No data from {PROM}. Check the port-forward.")
    else:
        status.success("**demo-api is healthy.** CPU and latency are within limits.")


def show(run):
    left, right = st.columns([3, 2], gap="large")
    with left.container(border=True, key="card_findings"):
        st.subheader("What the agent found")
        for finding in run["findings"]:
            badge = (":red-badge[Problem]" if any(w in finding for w in PROBLEMS)
                     else ":gray-badge[Info]")
            st.markdown(f"{badge} {finding}")
    with right.container(border=True, key="card_values"):
        st.subheader("Measurements")
        for key, value in run["evidence"].items():
            name, number = st.columns([3, 2])
            name.write(LABELS.get(key, key))
            number.markdown(f"**{value}**")
    with st.container(border=True, key="card_report"):
        st.subheader("Explanation")
        st.markdown(run["report"])
        st.caption("Written by the local model. The findings come from fixed rules in code.")


def restart(run):
    """Apply the approved fix, then investigate again to verify it."""
    if run.get("demo"):
        st.success("Sample mode: approval recorded, nothing was restarted.")
        return
    with st.status("Restarting demo-api", expanded=True) as status:
        remediate.kubectl("rollout", "restart", "deployment/demo-api")
        remediate.kubectl("rollout", "status", "deployment/demo-api", "--timeout=180s")
        st.write("Restarted. Waiting 90 seconds for fresh metrics.")
        time.sleep(90)
        after = investigate(False)
        ok = ("CPU is within limits." in str(after["findings"])
              and "(acceptable)" in str(after["findings"]))
        status.update(label="Recovery verified" if ok else "Not verified, check the findings",
                      state="complete" if ok else "error")
    st.session_state.run = after
    show(after)


st.set_page_config(page_title="AI SRE Agent", layout="wide")
st.html("""<style>
.stApp { background: linear-gradient(160deg, #06163A 0%, #0D2C6B 60%, #12408F 100%); }
[data-testid="stHeader"] { background: transparent; }
[data-testid="stSidebar"] { background: #081B45; }
[class*="st-key-card"] { background: rgba(255,255,255,0.07); border-radius: 18px;
                         border-color: rgba(150,190,255,0.35); }
[data-testid="stMetricValue"] { font-size: 2.8rem; font-weight: 700; }
[data-testid="stCaptionContainer"] p { font-size: 1rem; color: #C3D5F7; }
h1 { font-size: 3rem !important; }
</style>""")
st.title("AI SRE Agent")
st.caption("Incident investigation for demo-api. The agent reads, and a person approves changes.")
st.sidebar.header("Settings")
demo = st.sidebar.toggle("Sample data", value=True, help="Try the dashboard without a cluster.")
if st.session_state.get("demo") != demo:
    st.session_state.demo = demo
    st.session_state.pop("run", None)
if demo:
    st.info("Showing sample data. Turn it off in the sidebar to use your cluster.")

st.header("Live health")
live_metrics(demo)

st.header("Investigation")
try:
    if st.button("Run investigation", type="primary"):
        with st.spinner("The agent is investigating. This can take a few minutes."):
            st.session_state.run = investigate(demo)

    run = st.session_state.get("run")
    if not run:
        st.caption("No investigation yet. Run one to see the findings here.")
    else:
        st.caption(f"Run at {run['time'].replace('T', ' ')}")
        show(run)
        if run["action"] == "restart" and not run.get("decided"):
            st.warning("Proposed action: restart deployment demo-api in namespace ai-sre.")
            yes, no = st.columns(2)
            approve = yes.button("Approve restart", width="stretch")
            reject = no.button("Reject", width="stretch")
            if approve or reject:
                age = datetime.now() - datetime.fromisoformat(run["time"])
                if approve and age.total_seconds() > 300:
                    st.error("This proposal is over 5 minutes old. Run a new investigation.")
                else:
                    run["decided"] = "approved" if approve else "rejected"
                    if not demo:
                        save(run)
                    if approve:
                        restart(run)
                    else:
                        st.info("Rejected. Nothing was changed.")
except (subprocess.CalledProcessError, FileNotFoundError) as e:
    st.error(f"A kubectl command failed: {e}. Check that the kind cluster is running.")

if HISTORY.exists():
    st.header("History")
    rows = [json.loads(line) for line in HISTORY.read_text(encoding="utf-8").splitlines()]
    st.dataframe([{"Time": r["time"], "Proposed": r["action"], "Decision": r.get("decided", "")}
                  for r in reversed(rows)], hide_index=True, width="stretch")