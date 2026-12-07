"""Zero-dependency CLI client (`aesctl.py`) for AutoEpicSeven's local control API."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from typing import Any

from module.local_api.client import LocalApiClient, LocalApiError

_INT_RE = re.compile(r"^-?(?:0|[1-9]\d*)$")
_FLOAT_RE = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+(?:[eE][+-]?\d+)?|[eE][+-]?\d+)$")


def parse_kv_pairs(items: list[str]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE, got: {item!r}")
        key, raw_val = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Empty key in {item!r}")
        updates[key] = _parse_scalar(raw_val)
    return updates


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    if text == "":
        return ""
    if text.lower() in ("true", "false", "null"):
        return json.loads(text.lower())
    if text.startswith(("{", "[", '"')):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return raw
    if _INT_RE.fullmatch(text):
        return int(text)
    if _FLOAT_RE.fullmatch(text):
        parsed = float(text)
        return parsed if math.isfinite(parsed) else raw
    return raw


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aesctl",
        description="Control a running AutoEpicSeven WebUI instance via its local-only API.",
    )
    parser.add_argument("--url", help="Override local API URL (default http://127.0.0.1:22670)")
    parser.add_argument("--token", help="Override Bearer token")
    parser.add_argument("--config", "-c", help="Config instance name (default e7_global)")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show instance status, queue, dashboard and remote access")

    p_tasks = sub.add_parser("tasks", help="List all available tasks and tools")
    p_tasks.add_argument("--group", help="Filter by group (Alas / Daily / Tool / Monthly)")
    p_tasks.add_argument("--schema", action="store_true", help="Include parameter schema")

    p_cfg = sub.add_parser("config", help="Read or update task configuration")
    cfg_sub = p_cfg.add_subparsers(dest="cfg_action", required=True)
    p_cfg_get = cfg_sub.add_parser("get", help="Read configuration")
    p_cfg_get.add_argument("--task", help="Specific task name (e.g. Episode, Arena)")
    p_cfg_set = cfg_sub.add_parser("set", help="Update configuration via Task.Group.Arg=Val pairs")
    p_cfg_set.add_argument("pairs", nargs="+", help="One or more Task.Group.Arg=Value assignments")

    p_run = sub.add_parser("run", help="Run full scheduler ('alas') or any single task/tool")
    p_run.add_argument("task", help="Task name (e.g. alas, Episode, Arena, SpecialActivity)")
    p_run.add_argument("--replace", action="store_true", help="Stop currently running task before starting")
    p_run.add_argument(
        "--set",
        dest="sets",
        action="append",
        default=[],
        help="Optional Task.Group.Arg=Value override applied before run (repeatable)",
    )

    p_stop = sub.add_parser("stop", help="Stop running instance(s)")
    p_stop.add_argument("--all", dest="stop_all", action="store_true", help="Stop all running instances")

    p_logs = sub.add_parser("logs", help="Show recent log lines and error/timeout artifacts")
    p_logs.add_argument("--lines", "-n", type=int, default=50, help="Number of tail lines (default 50)")

    p_up = sub.add_parser("upstream", help="Check upstream repo for new updates and activity scripts")
    p_up.add_argument("--no-fetch", action="store_true", help="Inspect local git refs without fetching")

    return parser


def main(argv: list[str] | None = None, client: LocalApiClient | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    api = client or LocalApiClient(base_url=args.url, token=args.token)

    try:
        if args.command == "status":
            result = api.status(config=args.config)
        elif args.command == "tasks":
            result = api.list_tasks(config=args.config, group=args.group, include_schema=args.schema)
        elif args.command == "config":
            if args.cfg_action == "get":
                result = api.get_config(config=args.config, task=args.task)
            else:
                updates = parse_kv_pairs(args.pairs)
                result = api.update_config(updates=updates, config=args.config)
        elif args.command == "run":
            updates = parse_kv_pairs(args.sets) if args.sets else None
            result = api.run_task(
                args.task,
                config=args.config,
                replace_running=args.replace,
                updates=updates,
            )
        elif args.command == "stop":
            result = api.stop(config=args.config, stop_all=args.stop_all)
        elif args.command == "logs":
            result = api.logs(config=args.config, lines=args.lines)
        elif args.command == "upstream":
            result = api.upstream(fetch=not args.no_fetch)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2
    except (LocalApiError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
