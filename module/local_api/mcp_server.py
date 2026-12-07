"""Zero-dependency stdio MCP server exposing AutoEpicSeven's full control surface.

Uses Python standard library only (no `mcp` SDK required, zero conflict with
AutoEpicSeven's pinned starlette==0.14.2) and exposes 7 coarse-grained,
data-driven tools backed by the in-process local control API.
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from module.local_api.client import LocalApiClient, LocalApiError

SERVER_NAME = "autoepicseven"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "aes_status",
        "description": (
            "Inspect AutoEpicSeven runtime status, active task, scheduler pending/waiting queue, "
            "dashboard resources (stamina/gold/skystone/arena flags), and remote access state."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "config": {
                    "type": "string",
                    "description": "Config instance name (defaults to e7_global).",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "aes_list_tasks",
        "description": (
            "Dynamically list all available AutoEpicSeven tasks and tools (Alas/Daily/Tool/Monthly) "
            "with optional config schemas. Automatically discovers newly added upstream or custom tasks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "config": {"type": "string", "description": "Config instance name."},
                "group": {
                    "type": "string",
                    "description": "Optional group filter: Alas, Daily, Tool, or Monthly.",
                },
                "include_schema": {
                    "type": "boolean",
                    "description": "Include editable config parameter schemas and current values.",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "aes_config",
        "description": (
            "Read or atomically update AutoEpicSeven task configuration (config/<instance>.json). "
            "Omit 'updates' to read; provide 'updates' as {'Task.Group.Arg': value} to modify."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "config": {"type": "string", "description": "Config instance name."},
                "task": {
                    "type": "string",
                    "description": "Optional task name when reading (e.g. Episode, Arena, SpecialActivity).",
                },
                "updates": {
                    "type": "object",
                    "description": "Key-value updates using 3-segment dot keys like {'Episode.Episode.Mode': 'Side'}.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "aes_run_task",
        "description": (
            "Start AutoEpicSeven via the running WebUI ProcessManager: pass task='alas' for the full "
            "scheduler, or any single task/tool name from aes_list_tasks (e.g. Episode, Arena, SpecialActivity)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Task name to run ('alas' for full scheduler, or any runnable task/tool).",
                },
                "config": {"type": "string", "description": "Config instance name."},
                "replace_running": {
                    "type": "boolean",
                    "description": "If true, stop any currently running task on this instance before starting.",
                    "default": False,
                },
                "updates": {
                    "type": "object",
                    "description": "Optional config updates ('Task.Group.Arg': value) applied atomically before launch.",
                },
            },
            "required": ["task"],
            "additionalProperties": False,
        },
    },
    {
        "name": "aes_stop",
        "description": "Stop the running AutoEpicSeven task/scheduler on an instance (or all instances).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "config": {"type": "string", "description": "Config instance name."},
                "all": {
                    "type": "boolean",
                    "description": "If true, stop all running instances.",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "aes_logs",
        "description": (
            "Fetch recent AutoEpicSeven log lines along with latest error directories "
            "and episode timeout screenshot paths for diagnostics."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "config": {"type": "string", "description": "Config instance name."},
                "lines": {
                    "type": "integer",
                    "description": "Number of tail log lines to return (1-500, default 50).",
                    "default": 50,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "aes_upstream",
        "description": (
            "Check upstream Rea1-ms/AutoEpicSeven for new commits, special/limited activity scripts, "
            "calendar updates, and overlap/conflict risk against local-dev."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "fetch": {
                    "type": "boolean",
                    "description": "Whether to run git fetch upstream master first (default true).",
                    "default": True,
                }
            },
            "additionalProperties": False,
        },
    },
]


class StdioMcpServer:
    def __init__(self, client: LocalApiClient | None = None) -> None:
        self.client = client or LocalApiClient()

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        args = arguments or {}
        if name == "aes_status":
            data = self.client.status(config=args.get("config"))
        elif name == "aes_list_tasks":
            data = self.client.list_tasks(
                config=args.get("config"),
                group=args.get("group"),
                include_schema=bool(args.get("include_schema", False)),
            )
        elif name == "aes_config":
            if args.get("updates") is not None:
                data = self.client.update_config(
                    updates=args["updates"],
                    config=args.get("config"),
                )
            else:
                data = self.client.get_config(
                    config=args.get("config"),
                    task=args.get("task"),
                )
        elif name == "aes_run_task":
            data = self.client.run_task(
                task=args["task"],
                config=args.get("config"),
                replace_running=bool(args.get("replace_running", False)),
                updates=args.get("updates"),
            )
        elif name == "aes_stop":
            data = self.client.stop(
                config=args.get("config"),
                stop_all=bool(args.get("all", False)),
            )
        elif name == "aes_logs":
            data = self.client.logs(
                config=args.get("config"),
                lines=int(args.get("lines", 50)),
            )
        elif name == "aes_upstream":
            data = self.client.upstream(fetch=bool(args.get("fetch", True)))
        else:
            raise ValueError(f"Unknown tool: {name}")
        return {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
            "isError": False,
        }

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no id and expect no reply.
        if msg_id is None:
            return None

        try:
            if method == "initialize":
                req_ver = str(params.get("protocolVersion", DEFAULT_PROTOCOL_VERSION))
                proto = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
                result: Any = {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                tool_name = params.get("name", "")
                tool_args = params.get("arguments") or {}
                try:
                    result = self._call_tool(tool_name, tool_args)
                except (LocalApiError, ValueError, KeyError) as exc:
                    result = {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        inp = stdin or sys.stdin
        out = stdout or sys.stdout
        for raw_line in inp:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out.write(json.dumps(err, ensure_ascii=False) + "\n")
                out.flush()
                continue
            if not isinstance(msg, dict):
                continue
            reply = self.handle_message(msg)
            if reply is not None:
                out.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out.flush()


def main() -> int:
    StdioMcpServer().serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
