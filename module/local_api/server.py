"""Local-only HTTP/1.1 JSON API mounted inside the AutoEpicSeven WebUI process."""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import inflection
import yaml

from deploy.Windows.atomic import atomic_read_text, atomic_write
from module.config.deep import deep_set
from module.config.utils import alas_instance, filepath_config
from module.local_api.client import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    ROOT_DIR,
    json_dumps,
    require_bool,
)
from module.local_api.client import DEFAULT_TOKEN_PATH as TOKEN_PATH
from module.logger import logger
from module.webui.process_manager import ProcessManager
from module.webui.remote_access import RemoteAccess
from module.webui.submodule.utils import get_available_func, get_tool_runner

TASK_YAML_PATH = ROOT_DIR / "module" / "config" / "argument" / "task.yaml"
ARGS_JSON_PATH = ROOT_DIR / "module" / "config" / "argument" / "args.json"
I18N_ZH_PATH = ROOT_DIR / "module" / "config" / "i18n" / "zh-CN.json"
VALID_CONFIG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_STATE_LABELS = {1: "running", 2: "idle", 3: "error", 4: "updating"}
_LOOPBACK_HOSTS = frozenset(("127.0.0.1", "localhost", "::1"))
_LOOPBACK_HDR_HOSTS = frozenset(("127.0.0.1", "localhost", "[::1]"))
_PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded")
_EXCLUDED_METHODS = frozenset(("loop", "run", "start", "stop", "goto_main", "error_postprocess"))
_BOOL_MAP = {"true": True, "1": True, "yes": True, "on": True, "false": False, "0": False, "no": False, "off": False}

_SERVER_LOCK, _CONFIG_LOCK, _RUN_LOCK, _CACHE_LOCK = threading.Lock(), threading.Lock(), threading.Lock(), threading.Lock()
_ACTIVE_SERVER: LocalApiServer | None = None
_META_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
_RUNNABLE_CACHE: tuple[tuple[int, int] | None, frozenset[str]] | None = None


def _json_default(obj: Any) -> Any:
    return obj.strftime("%Y-%m-%d %H:%M:%S") if isinstance(obj, datetime) else str(obj)


def _load_meta(path: Path, loader: Callable[[str], Any] = json.loads) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError:
        return {}
    key = str(path)
    with _CACHE_LOCK:
        if (cached := _META_CACHE.get(key)) and cached[:2] == (st.st_mtime_ns, st.st_size):
            return cached[2]
    data = loader(path.read_text(encoding="utf-8"))
    res = data if isinstance(data, dict) else {}
    with _CACHE_LOCK:
        _META_CACHE[key] = (st.st_mtime_ns, st.st_size, res)
    return res


def get_runnable_task_names() -> set[str]:
    """Return every single-task name dynamically runnable via ProcessManager."""
    global _RUNNABLE_CACHE
    try:
        st = TASK_YAML_PATH.stat()
        sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    with _CACHE_LOCK:
        if _RUNNABLE_CACHE is not None and _RUNNABLE_CACHE[0] == sig:
            return set(_RUNNABLE_CACHE[1])
    from aes import AutoEpicSeven

    methods = {n for n, v in vars(AutoEpicSeven).items() if callable(v) and not n.startswith("_") and n not in _EXCLUDED_METHODS}
    names: set[str] = set(get_available_func())
    for sec in _load_meta(TASK_YAML_PATH, yaml.safe_load).values():
        if isinstance(sec, dict) and isinstance((tasks := sec.get("tasks")), dict):
            names.update(t for t in tasks if t != "Alas" and (get_tool_runner(t) is not None or inflection.underscore(t) in methods))
    frozen = frozenset(names)
    with _CACHE_LOCK:
        _RUNNABLE_CACHE = (sig, frozen)
    return set(frozen)


def ensure_token(token_path: Path | None = None) -> str:
    if env_token := os.environ.get("AES_LOCAL_API_TOKEN", "").strip():
        return env_token
    path = token_path or TOKEN_PATH
    if path.is_file() and len(existing := atomic_read_text(str(path)).strip()) >= 24:
        return existing
    token = secrets.token_urlsafe(32)
    atomic_write(str(path), token + "\n")
    return token


def _list_instances() -> list[str]:
    try:
        items = list(alas_instance(include_default=False))
    except (OSError, ValueError, RuntimeError):
        items = []
    if not items and (cfg_dir := ROOT_DIR / "config").is_dir():
        items = sorted(p.stem for p in cfg_dir.glob("*.json") if p.stem not in ("template", "deploy"))
    return items


def _resolve_config_name(requested: str | None) -> str:
    instances = _list_instances()
    if not requested:
        if "e7_global" in instances:
            return "e7_global"
        if instances:
            return instances[0]
        raise ValueError("No AutoEpicSeven config instance found under config/.")
    if not VALID_CONFIG_RE.fullmatch(requested):
        raise ValueError(f"Invalid config name: {requested!r}")
    if requested not in instances:
        raise KeyError(f"Config instance not found: {requested!r}; available={instances}")
    return requested


def _config_path(config_name: str) -> Path:
    path = Path(filepath_config(config_name))
    return path if path.is_absolute() else ROOT_DIR / path


def _read_config_raw(config_name: str) -> dict[str, Any]:
    path = _config_path(config_name)
    if not path.is_file() or not (text := atomic_read_text(str(path))):
        raise KeyError(f"Config file missing: {path}")
    return json.loads(text)


def _flatten_updates(updates: dict[str, Any], prefix: str = "") -> list[tuple[list[str], Any]]:
    pairs: list[tuple[list[str], Any]] = []
    for key, val in updates.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"Invalid config key: {key!r}")
        full = f"{prefix}.{key}" if prefix else key
        if isinstance(val, dict):
            if not val:
                raise ValueError(f"Empty nested object for config key: {full!r}")
            pairs.extend(_flatten_updates(val, full))
        else:
            parts = full.split(".")
            if len(parts) != 3 or any(not p for p in parts):
                raise ValueError(f"Config update key must be 3-segment 'Task.Group.Arg', got: {full!r}")
            pairs.append((parts, val))
    return pairs


def _coerce_value(value: Any, spec: dict[str, Any], key: str = "") -> Any:
    lbl, default, options = f" for {key!r}" if key else "", spec.get("value"), spec.get("option")
    if isinstance(default, bool) or spec.get("type") == "checkbox":
        if isinstance(value, bool):
            coerced: Any = value
        elif isinstance(value, int) and value in (0, 1):
            coerced = bool(value)
        elif isinstance(value, str) and (low := value.strip().lower()) in _BOOL_MAP:
            coerced = _BOOL_MAP[low]
        else:
            raise ValueError(f"Invalid boolean value {value!r}{lbl}")
    elif isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError(f"Invalid integer value {value!r}{lbl}")
        try:
            coerced = value if isinstance(value, int) else int(value.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer value {value!r}{lbl}") from exc
    elif isinstance(default, float):
        if isinstance(value, bool):
            raise ValueError(f"Invalid float value {value!r}{lbl}")
        try:
            coerced = float(value.strip()) if isinstance(value, str) else float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid float value {value!r}{lbl}") from exc
        if not math.isfinite(coerced):
            raise ValueError(f"Non-finite float value {value!r}{lbl}")
    elif isinstance(default, str) or spec.get("valuetype") == "str":
        if isinstance(value, str):
            coerced = value
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and (not isinstance(value, float) or math.isfinite(value)):
            coerced = str(value)
        else:
            raise ValueError(f"Invalid string value {value!r}{lbl}")
    else:
        coerced = value
    if isinstance(options, list) and options and coerced not in options:
        raise ValueError(f"Value {coerced!r} not in allowed options {options}{lbl}")
    return coerced


def _prepare_config_updates(updates: Any, args_json: dict[str, Any]) -> list[tuple[list[str], Any]]:
    if not isinstance(updates, dict) or not updates:
        raise ValueError("updates must be a non-empty JSON object")
    if not (pairs := _flatten_updates(updates)):
        raise ValueError("updates must contain at least one 3-segment 'Task.Group.Arg' entry")
    prepared: list[tuple[list[str], Any]] = []
    for parts, raw_val in pairs:
        t, g, a = parts
        key = ".".join(parts)
        t_sp = args_json.get(t)
        g_sp = t_sp.get(g) if isinstance(t_sp, dict) else None
        spec = g_sp.get(a) if isinstance(g_sp, dict) else None
        if type(spec) is not dict:
            raise ValueError(f"Unknown config key: {key!r}")
        prepared.append((parts, _coerce_value(raw_val, spec, key=key)))
    return prepared


def _apply_prepared_updates(selected: str, prepared: list[tuple[list[str], Any]]) -> dict[str, Any]:
    cfg_path = _config_path(selected)
    with _CONFIG_LOCK:
        data = _read_config_raw(selected)
        applied = {".".join(parts): val for parts, val in prepared}
        for parts, val in prepared:
            deep_set(data, keys=parts, value=val)
        atomic_write(str(cfg_path), json_dumps(data, indent=2))
    logger.info(f"[LocalAPI] Save config {cfg_path}, updated={applied}")
    return {"config": selected, "updated": applied}


def _mgr_view(name: str, mgr: Any) -> dict[str, Any]:
    return {"config": name, "alive": mgr.alive, "state": _STATE_LABELS.get(mgr.state, str(mgr.state)), "current_task": getattr(mgr, "current_func", "") if mgr.alive else ""}


def build_status(config_name: str | None = None) -> dict[str, Any]:
    instances, selected = _list_instances(), _resolve_config_name(config_name)
    raw, now = _read_config_raw(selected), datetime.now()
    pending: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    for t_name, t_data in raw.items():
        if isinstance(t_data, dict) and isinstance((sched := t_data.get("Scheduler")), dict) and sched.get("Enable"):
            next_run = str(sched.get("NextRun", ""))
            try:
                is_due = datetime.strptime(next_run, "%Y-%m-%d %H:%M:%S") <= now
            except ValueError:
                is_due = False
            (pending if is_due else waiting).append({"task": t_name, "next_run": next_run})
    for q in (pending, waiting):
        q.sort(key=lambda x: x["next_run"])
    remote_url = None
    try:
        remote_url = RemoteAccess.get_entry_point() if RemoteAccess.is_alive() else None
    except (OSError, RuntimeError, AttributeError):
        pass
    return {
        **_mgr_view(selected, ProcessManager.get_manager(selected)),
        "instances": [_mgr_view(n, ProcessManager.get_manager(n)) for n in instances],
        "scheduler": {"pending": pending, "waiting": waiting},
        "dashboard": raw.get("DataUpdate", {}).get("Dashboard", {}),
        "remote_access": {"alive": bool(remote_url), "url": remote_url},
    }


def build_task_catalog(config_name: str | None = None, group_filter: str | None = None, include_schema: bool = False) -> dict[str, Any]:
    selected = _resolve_config_name(config_name)
    raw = _read_config_raw(selected)
    task_yaml, args_json = _load_meta(TASK_YAML_PATH, yaml.safe_load), _load_meta(ARGS_JSON_PATH) if include_schema else {}
    i18n_menu, runnable, tool_names = _load_meta(I18N_ZH_PATH).get("Menu", {}), get_runnable_task_names(), set(get_available_func())
    groups: dict[str, list[dict[str, Any]]] = {}
    for g_name, sec in task_yaml.items():
        if (group_filter and g_name.lower() != group_filter.lower()) or not isinstance(sec, dict) or not isinstance((tasks := sec.get("tasks")), dict):
            continue
        entries: list[dict[str, Any]] = []
        for t_name, arg_groups in tasks.items():
            zh = i18n_menu.get(t_name, {}) if isinstance(i18n_menu, dict) else {}
            task_raw: dict[str, Any] = raw_t if isinstance((raw_t := raw.get(t_name)), dict) else {}
            sched = task_raw.get("Scheduler") if isinstance(task_raw.get("Scheduler"), dict) else {}
            entry: dict[str, Any] = {
                "task": t_name, "label": zh.get("name", t_name) if isinstance(zh, dict) else t_name,
                "help": zh.get("help", "") if isinstance(zh, dict) else "", "group": g_name, "runnable": t_name in runnable,
                "kind": "tool" if (get_tool_runner(t_name) is not None or t_name in tool_names) else "scheduled_task",
                "scheduler_enabled": bool(sched.get("Enable", False)) if sched else None, "next_run": sched.get("NextRun") if sched else None,
            }
            if include_schema:
                t_args = args_json.get(t_name, {})
                entry["schema"] = {
                    grp: {
                        arg: {"type": sp.get("type"), "value": (task_raw.get(grp) or {}).get(arg, sp.get("value")), "default": sp.get("value"), **({"option": sp["option"]} if "option" in sp else {})}
                        for arg, sp in g_sp.items() if isinstance(sp, dict) and sp.get("display") != "hide"
                    }
                    for grp in (arg_groups or []) if not grp.endswith("Runtime") and isinstance((g_sp := t_args.get(grp)), dict)
                }
            entries.append(entry)
        groups[g_name] = entries
    return {"config": selected, "scheduler_entry": "alas", "groups": groups}


def get_config_data(config_name: str | None = None, task: str | None = None) -> dict[str, Any]:
    selected = _resolve_config_name(config_name)
    raw = _read_config_raw(selected)
    if not task:
        return {"config": selected, "data": raw}
    if task not in raw:
        raise KeyError(f"Task {task!r} not found in config {selected!r}")
    return {"config": selected, "task": task, "data": raw[task]}


def update_config_data(config_name: str | None, updates: Any) -> dict[str, Any]:
    selected = _resolve_config_name(config_name)
    return _apply_prepared_updates(selected, _prepare_config_updates(updates, _load_meta(ARGS_JSON_PATH)))


def _tower_profile_store() -> Any:
    from tasks.automaton_tower.profile_store import ProfileStore

    return ProfileStore(root=ROOT_DIR)


def _resolve_tower_account(config_name: str | None) -> str:
    from tasks.automaton_tower.profile_store import safe_component

    if config_name is not None:
        safe_component(config_name)
    selected = _resolve_config_name(config_name)
    return safe_component(selected)


def _read_automaton_tower_settings(account: str, store: Any) -> dict[str, Any]:
    stamina = store.stamina(account)
    return {
        "config": account,
        "stamina": {
            "enabled": stamina.enabled,
            "reserve_leaves": stamina.reserve_leaves,
        },
        "active_profile": store.active_id(account),
        "debug_enabled": store.debug_enabled(account),
        "profiles": [
            {
                "id": item.id,
                "name": item.name,
                "builtin": item.builtin,
                **({"error": item.error} if item.error is not None else {}),
            }
            for item in store.list_profiles()
        ],
    }


def get_automaton_tower_settings(config_name: str | None = None) -> dict[str, Any]:
    account = _resolve_tower_account(config_name)
    store = _tower_profile_store()
    with _CONFIG_LOCK:
        return _read_automaton_tower_settings(account, store)


def update_automaton_tower_settings(config_name: str | None, payload: Any) -> dict[str, Any]:
    from tasks.automaton_tower.profile_store import StaminaSettings

    if not isinstance(payload, dict):
        raise TypeError("Automaton tower settings payload must be a JSON object")
    allowed = {"config", "stamina", "active_profile", "debug_enabled"}
    if unknown := set(payload) - allowed:
        raise ValueError(f"Unknown automaton tower setting key(s): {sorted(unknown)}")
    has_stamina = "stamina" in payload
    has_active = "active_profile" in payload
    has_debug = "debug_enabled" in payload
    if not (has_stamina or has_active or has_debug):
        raise ValueError("At least one of 'stamina', 'active_profile', or 'debug_enabled' must be provided")

    cfg_override = payload.get("config")
    if cfg_override is not None:
        if not isinstance(cfg_override, str):
            raise TypeError(f"Parameter 'config' must be a string, got {cfg_override!r}")
        if not cfg_override:
            raise ValueError("Parameter 'config' must be a non-empty string")
        account = _resolve_tower_account(cfg_override)
    else:
        account = _resolve_tower_account(config_name)
    store = _tower_profile_store()

    raw_stamina: dict[str, Any] = {}
    if has_stamina:
        st_in = payload["stamina"]
        if not isinstance(st_in, dict) or not st_in:
            raise ValueError("Parameter 'stamina' must be a non-empty JSON object")
        if bad_st := set(st_in) - {"enabled", "reserve_leaves"}:
            raise ValueError(f"Unknown stamina setting key(s): {sorted(bad_st)}")
        if "enabled" in st_in and type(st_in["enabled"]) is not bool:
            raise TypeError(f"Parameter 'stamina.enabled' must be a boolean, got {st_in['enabled']!r}")
        if "reserve_leaves" in st_in and (type(st_in["reserve_leaves"]) is not int or st_in["reserve_leaves"] < 0):
            raise ValueError(
                f"Parameter 'stamina.reserve_leaves' must be a non-negative integer, got {st_in['reserve_leaves']!r}"
            )
        raw_stamina = st_in

    raw_active: str | None = None
    if has_active:
        act_in = payload["active_profile"]
        if act_in is not None:
            if not isinstance(act_in, str) or not act_in:
                raise ValueError(f"Parameter 'active_profile' must be a non-empty string or null, got {act_in!r}")
            store.load(act_in)
            raw_active = act_in

    raw_debug = False
    if has_debug:
        dbg_in = payload["debug_enabled"]
        if type(dbg_in) is not bool:
            raise TypeError(f"Parameter 'debug_enabled' must be a boolean, got {dbg_in!r}")
        raw_debug = dbg_in

    with _CONFIG_LOCK:
        updated: dict[str, Any] = {}
        if has_stamina:
            cur = store.stamina(account)
            new_stamina = StaminaSettings(
                enabled=raw_stamina.get("enabled", cur.enabled),
                reserve_leaves=raw_stamina.get("reserve_leaves", cur.reserve_leaves),
            )
            store.set_stamina(account, new_stamina)
            updated["stamina"] = {"enabled": new_stamina.enabled, "reserve_leaves": new_stamina.reserve_leaves}
        if has_active:
            store.activate(account, raw_active)
            updated["active_profile"] = raw_active
        if has_debug:
            store.set_debug_enabled(account, raw_debug)
            updated["debug_enabled"] = raw_debug
        snapshot = _read_automaton_tower_settings(account, store)

    logger.info(f"[LocalAPI] Save automaton tower settings config={account}, updated={updated}")
    return {**snapshot, "updated": updated}


def run_task_action(config_name: str | None, task: str, replace_running: bool = False, updates: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(task, str) or not (task := task.strip()):
        raise ValueError("task is required (use 'alas' for full scheduler or a task name)")
    selected, runnable = _resolve_config_name(config_name), get_runnable_task_names()
    if task != "alas" and task not in runnable:
        raise ValueError(f"Unsupported task {task!r}. Use 'alas' or one of: {sorted(runnable)}")
    prepared = _prepare_config_updates(updates, _load_meta(ARGS_JSON_PATH)) if updates is not None else None
    with _RUN_LOCK:
        mgr, stopped_prev = ProcessManager.get_manager(selected), False
        if mgr.alive:
            if not replace_running:
                raise RuntimeError(f"Instance {selected!r} is already running ({getattr(mgr, 'current_func', '') or 'alas'}). Pass replace_running=true or stop it first.")
            mgr.stop()
            stopped_prev, deadline = True, time.monotonic() + 5.0
            while mgr.alive and time.monotonic() < deadline:
                time.sleep(0.1)
            if mgr.alive:
                raise RuntimeError(f"Timed out waiting for previous task on {selected!r} to stop; new task {task!r} was not started.")
        updated = _apply_prepared_updates(selected, prepared)["updated"] if prepared is not None else {}
        mgr.start(task)
        return {"config": selected, "task": task, "started": True, "stopped_previous": stopped_prev, "updated": updated, "state": _STATE_LABELS.get(mgr.state, str(mgr.state))}


def stop_task_action(config_name: str | None = None, stop_all: bool = False) -> dict[str, Any]:
    if stop_all:
        stopped = []
        for name, mgr in list(ProcessManager._processes.items()):
            if mgr.alive:
                mgr.stop()
                stopped.append(name)
        return {"stopped": stopped, "all": True}
    selected = _resolve_config_name(config_name)
    mgr = ProcessManager.get_manager(selected)
    was_alive = mgr.alive
    if was_alive:
        mgr.stop()
    return {"config": selected, "was_running": was_alive, "stopped": [selected] if was_alive else []}


def _read_tail_lines(path: Path, lines: int, chunk_size: int = 8192) -> list[str]:
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        if (pos := fh.tell()) == 0:
            return []
        chunks, newlines = [], 0
        while pos > 0 and newlines <= lines:
            step = min(chunk_size, pos)
            pos -= step
            fh.seek(pos)
            chunk = fh.read(step)
            newlines += chunk.count(b"\n")
            chunks.append(chunk)
        buf = b"".join(reversed(chunks))
        if pos > 0 and (idx := buf.find(b"\n")) != -1:
            buf = buf[idx + 1 :]
        return buf.decode("utf-8", errors="replace").splitlines()[-lines:]


def _newest_entries(directory: Path, *, dirs_only: bool = False, suffixes: str | tuple[str, ...] = "", limit: int = 5) -> list[tuple[float, str, str]]:
    if not directory.is_dir():
        return []
    found: list[tuple[float, str, str]] = []
    with os.scandir(directory) as it:
        for e in it:
            try:
                if (dirs_only and not e.is_dir()) or (suffixes and (e.is_dir() or not e.name.endswith(suffixes))):
                    continue
                found.append((e.stat().st_mtime, e.name, e.path))
            except OSError:
                continue
    found.sort(key=lambda item: item[0], reverse=True)
    return found[:limit]


def get_logs_data(config_name: str | None = None, lines: int = 50) -> dict[str, Any]:
    selected, lines, log_dir = _resolve_config_name(config_name), max(1, min(int(lines), 500)), ROOT_DIR / "log"
    top = _newest_entries(log_dir, suffixes=(f"_{selected}.txt", "_e7.txt", "_alas.txt"), limit=1)
    newest = Path(top[0][2]) if top else None
    return {
        "config": selected,
        "log_file": str(newest) if newest else None,
        "lines": _read_tail_lines(newest, lines) if newest else [],
        "recent_errors": [{"id": n, "path": p, "mtime": datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M:%S")} for mt, n, p in _newest_entries(log_dir / "error", dirs_only=True)],
        "recent_episode_timeouts": [p for _, _, p in _newest_entries(ROOT_DIR / "screenshots" / "episode_timeout", suffixes=".png")],
    }


_HOST_HDR_RE = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$")


def _extract_host(host_header: str) -> str:
    m = _HOST_HDR_RE.fullmatch(host_header.strip().lower())
    if not m or (m.group(2) is not None and not 1 <= int(m.group(2)) <= 65535):
        return ""
    return m.group(1)


class _LocalApiHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    expected_token: str = ""


class _LocalApiHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug(f"[LocalAPI] {self.address_string()} - {format % args}")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json_dumps(payload, default=_json_default).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        if any(self.headers.get(h) for h in _PROXY_HEADERS):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forwarded requests rejected"})
            return False
        if (host_hdr := _extract_host(self.headers.get("Host") or "")) not in _LOOPBACK_HDR_HOSTS:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": f"Forbidden Host header: {host_hdr}"})
            return False
        if not (auth := self.headers.get("Authorization", "")).startswith("Bearer "):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Missing Bearer token"})
            return False
        expected = str(getattr(self.server, "expected_token", ""))
        if not expected or not hmac.compare_digest(auth[7:].strip(), expected):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid Bearer token"})
            return False
        return True

    def _read_json_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > 1024 * 1024:
            raise ValueError("Payload too large")
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise TypeError("JSON body must be an object")
        return data

    def _dispatch(self, method: str) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        path, qs = parsed.path.rstrip("/"), parse_qs(parsed.query)
        cfg_q = qs.get("config", [None])[0]
        try:
            if method == "GET" and path == "/api/v1/upstream":
                from scripts.sync_upstream import check_upstream

                try:
                    self._send_json(HTTPStatus.OK, check_upstream(fetch=str(qs.get("fetch", ["1"])[0]).lower() not in ("0", "false", "no")))
                except RuntimeError as exc:
                    self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                return
            routes: dict[tuple[str, str], Callable[[], dict[str, Any]]] = {
                ("GET", "/api/v1/health"): lambda: {"ok": True},
                ("GET", "/api/v1/status"): lambda: build_status(cfg_q),
                ("GET", "/api/v1/tasks"): lambda: build_task_catalog(cfg_q, qs.get("group", [None])[0], str(qs.get("schema", ["0"])[0]).lower() in ("1", "true", "yes")),
                ("GET", "/api/v1/config"): lambda: get_config_data(cfg_q, qs.get("task", [None])[0]),
                ("GET", "/api/v1/automaton-tower/settings"): lambda: get_automaton_tower_settings(cfg_q),
                ("GET", "/api/v1/logs"): lambda: get_logs_data(cfg_q, int(qs.get("lines", ["50"])[0])),
                ("PATCH", "/api/v1/config"): lambda: update_config_data((b := self._read_json_body()).get("config") or cfg_q, b.get("updates")),
                ("POST", "/api/v1/automaton-tower/settings"): lambda: update_automaton_tower_settings(cfg_q, self._read_json_body()),
                ("PATCH", "/api/v1/automaton-tower/settings"): lambda: update_automaton_tower_settings(cfg_q, self._read_json_body()),
                ("POST", "/api/v1/run"): lambda: run_task_action((b := self._read_json_body()).get("config") or cfg_q, b.get("task", ""), require_bool(b, "replace_running", False), b.get("updates")),
                ("POST", "/api/v1/stop"): lambda: stop_task_action((b := self._read_json_body()).get("config") or cfg_q, require_bool(b, "all", False)),
            }
            if (fn := routes.get((method, path))) is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {method} {path}"})
                return
            self._send_json(HTTPStatus.OK, fn())
        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except RuntimeError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            logger.exception(exc)
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")


class LocalApiServer:
    """Thread-backed local HTTP/1.1 server wrapping ProcessManager & config APIs."""

    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, token: str | None = None) -> None:
        if host not in _LOOPBACK_HOSTS:
            raise ValueError(f"Refusing to bind local control API to non-loopback host: {host!r}")
        if not (resolved := ensure_token() if token is None else token.strip()):
            raise ValueError("Local API Bearer token must be non-empty")
        self.host, self.port, self.token = host, port, resolved
        self._httpd: _LocalApiHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        if self._httpd is None:
            return (self.host, self.port)
        raw_host, raw_port = self._httpd.server_address[:2]
        return (raw_host.decode("ascii") if isinstance(raw_host, (bytes, bytearray)) else str(raw_host), int(raw_port))

    @property
    def url(self) -> str:
        host, port = self.address
        return f"http://{f'[{host}]' if ':' in host and not host.startswith('[') else host}:{port}"

    def start(self) -> None:
        if self._httpd is not None:
            return
        httpd = _LocalApiHTTPServer((self.host, self.port), _LocalApiHandler)
        httpd.expected_token = self.token
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="aes-local-api", daemon=True)
        self._thread.start()
        logger.info(f"[LocalAPI] listening on {self.url} (loopback only, Bearer token in {TOKEN_PATH})")

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None


def start_local_api() -> LocalApiServer | None:
    if os.environ.get("AES_LOCAL_API_DISABLE", "").strip().lower() in ("1", "true", "yes"):
        logger.info("[LocalAPI] disabled via AES_LOCAL_API_DISABLE")
        return None
    with _SERVER_LOCK:
        global _ACTIVE_SERVER
        if _ACTIVE_SERVER is not None:
            return _ACTIVE_SERVER
        host = os.environ.get("AES_LOCAL_API_HOST", DEFAULT_HOST).strip() or DEFAULT_HOST
        port = int(os.environ.get("AES_LOCAL_API_PORT", str(DEFAULT_PORT)))
        server = LocalApiServer(host=host, port=port)
        try:
            server.start()
        except OSError as exc:
            logger.warning(f"[LocalAPI] failed to bind {host}:{port}: {exc}")
            return None
        _ACTIVE_SERVER = server
        return server


def stop_local_api() -> None:
    with _SERVER_LOCK:
        global _ACTIVE_SERVER
        if _ACTIVE_SERVER is not None:
            _ACTIVE_SERVER.stop()
            _ACTIVE_SERVER = None
