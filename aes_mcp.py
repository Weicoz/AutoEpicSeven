"""Zero-dependency stdio MCP server entry point for AutoEpicSeven."""

from module.local_api.mcp_server import main

if __name__ == "__main__":
    raise SystemExit(main())
