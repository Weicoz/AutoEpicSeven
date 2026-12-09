"""Zero-dependency stdio MCP server exposing AutoEpicSeven's full control surface."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from module.local_api.client import (
    UNSET,
    LocalApiClient,
    LocalApiError,
    json_dumps,
    require_bool,
)

SERVER_NAME, SERVER_VERSION = "autoepicseven", "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}

_CFG = {"type": "string", "description": "Config instance name (defaults to e7_global)."}
_TOOL_SPECS: tuple[tuple[str, str, dict[str, dict[str, Any]], tuple[str, ...]], ...] = (
    ("aes_status", "Inspect runtime status, active task, scheduler queue, dashboard, and remote access.", {"config": _CFG}, ()),
    ("aes_list_tasks", "List available tasks/tools with optional schemas.", {
        "config": _CFG, "group": {"type": "string", "description": "Group filter."},
        "include_schema": {"type": "boolean", "default": False},
    }, ()),
    ("aes_config", "Read or atomically update config/<instance>.json.", {
        "config": _CFG, "task": {"type": "string", "description": "Optional task name when reading."},
        "updates": {"type": "object", "description": "3-segment dot keys like {'Combat.Combat.RepeatCombatGearMode': 'Extract'}."},
    }, ()),
    ("aes_run_task", "Start scheduler ('alas') or any runnable task/tool via ProcessManager.", {
        "task": {"type": "string"}, "config": _CFG,
        "replace_running": {"type": "boolean", "default": False}, "updates": {"type": "object"},
    }, ("task",)),
    ("aes_stop", "Stop running task/scheduler on an instance (or all).", {"config": _CFG, "all": {"type": "boolean", "default": False}}, ()),
    ("aes_logs", "Fetch recent log lines, latest error dirs, and episode timeout screenshots.", {
        "config": _CFG, "lines": {"type": "integer", "default": 50},
    }, ()),
    ("aes_upstream", "Check upstream Rea1-ms/AutoEpicSeven commits, activity scripts, calendar, and conflicts.", {
        "fetch": {"type": "boolean", "default": True},
    }, ()),
    ("aes_tower_config", "Read or update Automaton Tower standalone settings (stamina, active_profile, debug_enabled) and list profiles.", {
        "config": _CFG,
        "stamina": {
            "type": "object",
            "description": "Optional stamina refill settings: {'enabled': bool, 'reserve_leaves': int >= 0}.",
            "properties": {
                "enabled": {"type": "boolean"},
                "reserve_leaves": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
        "active_profile": {
            "type": ["string", "null"],
            "description": "Optional active profile id (e.g. 'builtin:...') or null to clear.",
        },
        "debug_enabled": {
            "type": "boolean",
            "description": "Optional toggle for Automaton Tower debug captures.",
        },
    }, ()),
)
TOOLS: list[dict[str, Any]] = [
    {"name": n, "description": d, "inputSchema": {"type": "object", "properties": p, **({"required": list(r)} if r else {}), "additionalProperties": False}}
    for n, d, p, r in _TOOL_SPECS
]


def _rpc_err(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _parse_lines(args: dict[str, Any]) -> int:
    if "lines" not in args:
        return 50
    val = args["lines"]
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Parameter 'lines' must be an integer, got {val!r}")
    return val


def _call_tower_config(client: LocalApiClient, args: dict[str, Any]) -> dict[str, Any]:
    if unknown := set(args) - {"config", "stamina", "active_profile", "debug_enabled"}:
        raise ValueError(f"Unknown aes_tower_config parameter(s): {sorted(unknown)}")
    has_stamina = "stamina" in args
    has_active = "active_profile" in args
    has_debug = "debug_enabled" in args
    if not (has_stamina or has_active or has_debug):
        return client.get_tower_settings(args.get("config"))
    if has_debug and type(args["debug_enabled"]) is not bool:
        raise TypeError(f"Parameter 'debug_enabled' must be a boolean, got {args['debug_enabled']!r}")
    return client.update_tower_settings(
        config=args.get("config"),
        stamina=args["stamina"] if has_stamina else UNSET,
        active_profile=args["active_profile"] if has_active else UNSET,
        debug_enabled=args["debug_enabled"] if has_debug else UNSET,
    )


class StdioMcpServer:
    def __init__(self, client: LocalApiClient | None = None) -> None:
        self.client = client or LocalApiClient()

    def _call_tool(self, name: str, arguments: Any) -> dict[str, Any]:
        args: dict[str, Any] = {} if arguments is None else arguments
        if not isinstance(args, dict):
            raise TypeError("Tool arguments must be a JSON object")
        c = self.client
        handlers = {
            "aes_status": lambda: c.status(args.get("config")),
            "aes_list_tasks": lambda: c.list_tasks(args.get("config"), args.get("group"), require_bool(args, "include_schema", False)),
            "aes_config": lambda: c.update_config(args["updates"], args.get("config")) if args.get("updates") is not None else c.get_config(args.get("config"), args.get("task")),
            "aes_run_task": lambda: c.run_task(args["task"], config=args.get("config"), replace_running=require_bool(args, "replace_running", False), updates=args.get("updates")),
            "aes_stop": lambda: c.stop(args.get("config"), require_bool(args, "all", False)),
            "aes_logs": lambda: c.logs(args.get("config"), _parse_lines(args)),
            "aes_upstream": lambda: c.upstream(require_bool(args, "fetch", True)),
            "aes_tower_config": lambda: _call_tower_config(c, args),
        }
        if name not in handlers:
            raise ValueError(f"Unknown tool: {name}")
        return {"content": [{"type": "text", "text": json_dumps(handlers[name](), indent=2)}], "isError": False}

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method, msg_id = msg.get("method"), msg.get("id")
        if msg_id is None:
            return None
        params = {} if msg.get("params") is None else msg.get("params")
        if not isinstance(params, dict):
            return _rpc_err(msg_id, -32602, "Invalid params")
        try:
            if method == "initialize":
                ver = str(params.get("protocolVersion", DEFAULT_PROTOCOL_VERSION))
                result: Any = {
                    "protocolVersion": ver if ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    result = self._call_tool(str(params.get("name", "")), params.get("arguments"))
                except (LocalApiError, ValueError, KeyError, TypeError) as exc:
                    result = {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
            else:
                return _rpc_err(msg_id, -32601, f"Method not found: {method}")
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except Exception as exc:  # noqa: BLE001
            return _rpc_err(msg_id, -32603, str(exc))

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        inp, out = stdin or sys.stdin, stdout or sys.stdout
        for raw in inp:
            if not (line := raw.strip()):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                out.write(json_dumps(_rpc_err(None, -32700, f"Parse error: {exc}")) + "\n")
                out.flush()
                continue
            if isinstance(msg, dict) and (reply := self.handle_message(msg)) is not None:
                out.write(json_dumps(reply) + "\n")
                out.flush()


def main() -> int:
    StdioMcpServer().serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
