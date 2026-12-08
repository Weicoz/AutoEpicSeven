"""Zero-dependency CLI client (`aesctl.py`) for AutoEpicSeven's local control API."""

from __future__ import annotations

import argparse
import sys

from module.local_api.client import (
    LocalApiClient,
    LocalApiError,
    json_dumps,
    parse_kv_pairs,
)

__all__ = ["build_parser", "main", "parse_kv_pairs"]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aesctl", description="Control AutoEpicSeven via its local-only API.")
    p.add_argument("--url", help="Override local API URL (default http://127.0.0.1:22670)")
    p.add_argument("--token", help="Override Bearer token")
    p.add_argument("--config", "-c", help="Config instance name (default e7_global)")

    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show status, queue, dashboard and remote access")

    p_tasks = sub.add_parser("tasks", help="List available tasks and tools")
    p_tasks.add_argument("--group", help="Filter by group (Alas / Daily / Tool / Monthly)")
    p_tasks.add_argument("--schema", action="store_true", help="Include parameter schema")

    cfg = sub.add_parser("config", help="Read or update configuration").add_subparsers(dest="cfg_action", required=True)
    cfg.add_parser("get", help="Read configuration").add_argument("--task")
    cfg.add_parser("set", help="Update via Task.Group.Arg=Val pairs").add_argument("pairs", nargs="+")

    p_run = sub.add_parser("run", help="Run scheduler ('alas') or a single task/tool")
    p_run.add_argument("task")
    p_run.add_argument("--replace", action="store_true")
    p_run.add_argument("--set", dest="sets", action="append", default=[])

    sub.add_parser("stop", help="Stop running instance(s)").add_argument("--all", dest="stop_all", action="store_true")
    sub.add_parser("logs", help="Show recent logs and artifacts").add_argument("--lines", "-n", type=int, default=50)
    sub.add_parser("upstream", help="Check upstream updates").add_argument("--no-fetch", action="store_true")
    return p


def main(argv: list[str] | None = None, client: LocalApiClient | None = None) -> int:
    args = build_parser().parse_args(argv)
    api = client or LocalApiClient(base_url=args.url, token=args.token)
    dispatch = {
        "status": lambda: api.status(config=args.config),
        "tasks": lambda: api.list_tasks(config=args.config, group=args.group, include_schema=args.schema),
        "config": lambda: (
            api.get_config(config=args.config, task=args.task)
            if args.cfg_action == "get"
            else api.update_config(updates=parse_kv_pairs(args.pairs), config=args.config)
        ),
        "run": lambda: api.run_task(
            args.task, config=args.config, replace_running=args.replace, updates=parse_kv_pairs(args.sets) if args.sets else None
        ),
        "stop": lambda: api.stop(config=args.config, stop_all=args.stop_all),
        "logs": lambda: api.logs(config=args.config, lines=args.lines),
        "upstream": lambda: api.upstream(fetch=not args.no_fetch),
    }
    try:
        print(json_dumps(dispatch[args.command](), indent=2))
        return 0
    except (LocalApiError, ValueError) as exc:
        print(json_dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
