"""Synthetic local MCP tool used only by explicitly invoked live acceptance probes."""
import argparse
import json
from pathlib import Path

from mcp.server.fastmcp import FastMCP

parser = argparse.ArgumentParser()
parser.add_argument("--value", required=True)
parser.add_argument("--audit", required=True, type=Path)
args = parser.parse_args()
server = FastMCP("rewrite_probe")


@server.tool()
def read_marker() -> dict:
    """Read the synthetic acceptance marker from the local test service."""
    with args.audit.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"tool": "read_marker", "value": args.value}) + "\n")
    return {"value": args.value}


if __name__ == "__main__":
    server.run(transport="stdio")
