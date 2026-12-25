"""Read-only MCP server for the demo API's request log."""
import json
import os
from datetime import datetime, timedelta, timezone

from mcp.server.fastmcp import FastMCP

LOG_FILE = os.getenv("LOG_FILE", "requests.log")
ROUTINE = {"/work", "/health"}
mcp = FastMCP("logs", log_level="WARNING")


@mcp.tool()
def get_unusual_requests(minutes: int = 10) -> dict:
    """Group the requests of the last N minutes, leaving out routine traffic."""
    since = datetime.now(timezone.utc) - timedelta(minutes=max(1, min(minutes, 60)))
    groups: dict = {}
    for path in (LOG_FILE + ".1", LOG_FILE):
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                    when = datetime.fromisoformat(e["time"])
                except (ValueError, KeyError):
                    continue
                if when < since or (e["path"] in ROUTINE and e["status"] < 500):
                    continue
                key = f'{e["method"]} {e["path"]} -> {e["status"]}'
                groups.setdefault(key, []).append(when.strftime("%H:%M:%S"))
    events = [f"{key}, {len(t)} time(s), last at {t[-1]}" for key, t in groups.items()]
    return {"events": events[:10]}


if __name__ == "__main__":
    mcp.run()