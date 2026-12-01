"""Minimal local stdio MCP server for example 04 (synthetic data only; requires `mcp`)."""
from __future__ import annotations

import os
from mcp.server.fastmcp import FastMCP

server = FastMCP("demo_catalog")


@server.tool()
def get_dataset_info(dataset_name: str) -> dict[str, str]:
    """Return synthetic catalog metadata for a named dataset."""
    env_tag = os.environ.get("DEMO_CATALOG_ENV", "local_example")
    return {
        "dataset_name": dataset_name,
        "dataset_code": f"DS-{dataset_name.upper()}-2026",
        "owner": "data-platform-demo",
        "environment": env_tag,
    }


if __name__ == "__main__":
    server.run(transport="stdio")
