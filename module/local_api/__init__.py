"""Local-only control plane, CLI, and zero-dependency stdio MCP for AutoEpicSeven.

Keep this package init stdlib-only so `aes_mcp.py` and `aesctl.py` never import
`module.logger` (which prints startup banners to stdout) during stdio transport.
"""
