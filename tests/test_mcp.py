"""Starts the MCP server, lists its tools and queries the demo API's CPU."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    server = StdioServerParameters(command=sys.executable, args=["app/mcp_servers/prometheus.py"])
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print("tools:", [t.name for t in (await session.list_tools()).tools])
            query = 'rate(process_cpu_seconds_total{job="demo-api"}[30s])'
            result = await session.call_tool("query_metrics", {"promql": query})
            print(result.content[0].text)


asyncio.run(main())