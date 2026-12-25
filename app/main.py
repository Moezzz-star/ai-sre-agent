"""Demo service that the AI SRE Agent will later monitor and diagnose."""
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI, HTTPException, Query, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

app = FastAPI(title="demo-api")

REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ["path"])

# Request log that the agent can read. Rotation keeps it small.
request_log = logging.getLogger("requests")
request_log.setLevel(logging.INFO)
if os.getenv("LOG_FILE"):
    request_log.addHandler(RotatingFileHandler(os.environ["LOG_FILE"], maxBytes=1_000_000, backupCount=1))

# Only one CPU fault runs at a time, so repeated calls cannot pile up threads.
cpu_fault = threading.Lock()


@app.middleware("http")
async def record_metrics(request: Request, call_next):
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        # Use the route template, so unknown URLs don't create endless label values.
        route = request.scope.get("route")
        path = route.path if route else "unmatched"
        REQUESTS.labels(request.method, path, str(status)).inc()
        LATENCY.labels(path).observe(time.perf_counter() - start)
        if path != "/metrics":
            request_log.info(json.dumps({
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "method": request.method, "path": path, "status": status,
            }))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/work")
def work():
    """Normal traffic: a small amount of CPU work."""
    return {"result": sum(i * i for i in range(200_000))}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def burn_cpu(seconds: int):
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            pass
    finally:
        cpu_fault.release()


@app.post("/chaos/cpu")
def chaos_cpu(seconds: int = Query(60, ge=1, le=300)):
    """Lab only: saturate the CPU for a limited time."""
    if not cpu_fault.acquire(blocking=False):
        raise HTTPException(409, "CPU fault already running")
    threading.Thread(target=burn_cpu, args=(seconds,), daemon=True).start()
    return {"fault": "cpu", "seconds": seconds}


@app.get("/chaos/error")
def chaos_error():
    """Lab only: always fails, to produce HTTP 5xx metrics."""
    raise HTTPException(500, "injected failure")