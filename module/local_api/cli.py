"""Zero-dependency CLI client (`aesctl.py`) for AutoEpicSeven's local control API."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from module.local_api.client import (
    UNSET,
    LocalApiClient,
    LocalApiError,
    json_dumps,
    parse_kv_pairs,
)

__all__ = ["build_parser", "main", "parse_kv_pairs"]

_BOOL_STR = {"true": True, "1": True, "yes": True, "on": True, "false": False, "0": False, "no": False, "off": False}


def _parse_bool_flag(raw: str, flag: str) -> bool:
    if (val := _BOOL_STR.get(raw.strip().lower())) is None:
        raise ValueError(f"Invalid boolean value for {flag}: {raw!r} (expected true/false)")
    return val


def _extract_tower_updates(args: argparse.Namespace) -> dict[str, Any]:
    stamina: dict[str, Any] = {}
    active_profile: Any = UNSET
    debug_enabled: Any = UNSET

    if args.pairs:
        for key, val in parse_kv_pairs(args.pairs).items():
            if key == "stamina.enabled":
                stamina["enabled"] = val
            elif key == "stamina.reserve_leaves":
                stamina["reserve_leaves"] = val
            elif key == "active_profile":
                active_profile = val
            elif key == "debug_enabled":
                debug_enabled = val
            else:
                raise ValueError(
                    f"Unknown tower-config key {key!r}; allowed: "
                    "stamina.enabled, stamina.reserve_leaves, active_profile, debug_enabled"
                )

    if args.stamina_enabled is not None:
        stamina["enabled"] = _parse_bool_flag(args.stamina_enabled, "--stamina-enabled")
    if args.reserve_leaves is not None:
        stamina["reserve_leaves"] = args.reserve_leaves
    if args.active_profile is not None and args.clear_active_profile:
        raise ValueError("Cannot specify both --active-profile and --clear-active-profile")
    if args.clear_active_profile:
        active_profile = None
    elif args.active_profile is not None:
        active_profile = None if args.active_profile.strip().lower() in ("none", "null") else args.active_profile
    if args.debug_enabled is not None:
        debug_enabled = _parse_bool_flag(args.debug_enabled, "--debug-enabled")

    if not stamina and active_profile is UNSET and debug_enabled is UNSET:
        raise ValueError("tower-config set requires at least one setting flag or key=value pair")
    return {
        "stamina": stamina if stamina else UNSET,
        "active_profile": active_profile,
        "debug_enabled": debug_enabled,
    }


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

    tcfg = sub.add_parser("tower-config", help="Read or update Automaton Tower standalone settings").add_subparsers(
        dest="tower_action", required=True
    )
    tcfg.add_parser("get", help="Read Automaton Tower settings and available profiles")
    tcfg_set = tcfg.add_parser("set", help="Update Automaton Tower standalone settings")
    tcfg_set.add_argument("--stamina-enabled", help="Enable/disable leaf refill (true/false)")
    tcfg_set.add_argument("--reserve-leaves", type=int, help="Minimum leaves to keep (>= 0)")
    tcfg_set.add_argument("--active-profile", help="Active device profile id (e.g. builtin:default or null)")
    tcfg_set.add_argument("--clear-active-profile", action="store_true", help="Clear active device profile")
    tcfg_set.add_argument("--debug-enabled", help="Enable/disable tower debug captures (true/false)")
    tcfg_set.add_argument("pairs", nargs="*", help="Optional key=value pairs (stamina.enabled, stamina.reserve_leaves, active_profile, debug_enabled)")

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
        "tower-config": lambda: (
            api.get_tower_settings(config=args.config)
            if args.tower_action == "get"
            else api.update_tower_settings(config=args.config, **_extract_tower_updates(args))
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
