"""Local-only HTTP JSON API mounted inside the AutoEpicSeven WebUI process.

Design invariants:
- Binds strictly to 127.0.0.1 on an isolated port (default 22670) so PyWebIO's
  SSH RemoteAccess tunnel on the WebUI port (e.g. 22669) can never expose this
  control plane to the public internet.
- Requires Bearer token authentication (stored in config/backup/local_api.token,
  which is gitignored) and rejects forwarded proxy headers.
- Zero extra third-party dependencies: uses Python stdlib http.server so
  upstream starlette==0.14.2 and uv.lock stay untouched.
- Shares in-process ProcessManager state with WebUI so AI-triggered runs and
  manual WebUI operations stay synchronized and mutually exclusive.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import inflection
import yaml

from deploy.Windows.atomic import atomic_write
from module.config.deep import deep_set
from module.config.utils import alas_instance, filepath_config
from module.logger import logger
from module.webui.process_manager import ProcessManager
from module.webui.remote_access import RemoteAccess
from module.webui.submodule.utils import get_available_func, get_tool_runner

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 22670
ROOT_DIR = Path(__file__).resolve().parents[2]
TOKEN_PATH = ROOT_DIR / "config" / "backup" / "local_api.token"
TASK_YAML_PATH = ROOT_DIR / "module" / "config" / "argument" / "task.yaml"
ARGS_JSON_PATH = ROOT_DIR / "module" / "config" / "argument" / "args.json"
I18N_ZH_PATH = ROOT_DIR / "module" / "config" / "i18n" / "zh-CN.json"
VALID_CONFIG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_STATE_LABELS = {
    1: "running",
    2: "idle",
    3: "error",
    4: "updating",
}

_SERVER_LOCK = threading.Lock()
_CONFIG_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_ACTIVE_SERVER: LocalApiServer | None = None


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _auto_epic_seven_methods() -> set[str]:
    from aes import AutoEpicSeven

    excluded = {"loop", "run", "start", "stop", "goto_main", "error_postprocess"}
    return {
        name
        for name, value in vars(AutoEpicSeven).items()
        if callable(value) and not name.startswith("_") and name not in excluded
    }


def get_runnable_task_names() -> set[str]:
    """Return every single-task name dynamically runnable via ProcessManager."""
    names: set[str] = set(get_available_func())
    task_yaml = _load_yaml_dict(TASK_YAML_PATH)
    methods = _auto_epic_seven_methods()
    for section in task_yaml.values():
        if not isinstance(section, dict):
            continue
        tasks = section.get("tasks")
        if not isinstance(tasks, dict):
            continue
        for task_name in tasks:
            if task_name == "Alas":
                continue
            if get_tool_runner(task_name) is not None or inflection.underscore(task_name) in methods:
                names.add(task_name)
    return names


def ensure_token(token_path: Path | None = None) -> str:
    env_token = os.environ.get("AES_LOCAL_API_TOKEN", "").strip()
    if env_token:
        return env_token
    path = token_path or TOKEN_PATH
    if path.is_file():
        existing = path.read_text(encoding="utf-8").strip()
        if len(existing) >= 24:
            return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    return token


def _list_instances() -> list[str]:
    try:
        items = list(alas_instance(include_default=False))
    except (OSError, ValueError, RuntimeError):
        items = []
    if not items:
        cfg_dir = ROOT_DIR / "config"
        if cfg_dir.is_dir():
            items = sorted(
                p.stem
                for p in cfg_dir.glob("*.json")
                if p.stem not in ("template", "deploy")
            )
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


def _resolve_config_path(config_name: str) -> Path:
    path = Path(filepath_config(config_name))
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path


def _read_config_raw(config_name: str) -> dict[str, Any]:
    path = _resolve_config_path(config_name)
    if not path.is_file():
        raise KeyError(f"Config file missing: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _flatten_updates(updates: dict[str, Any], prefix: str = "") -> list[tuple[list[str], Any]]:
    pairs: list[tuple[list[str], Any]] = []
    for key, value in updates.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"Invalid config key: {key!r}")
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            pairs.extend(_flatten_updates(value, full_key))
        else:
            parts = full_key.split(".")
            if len(parts) != 3 or any(not part for part in parts):
                raise ValueError(
                    f"Config update key must be 3-segment 'Task.Group.Arg', got: {full_key!r}"
                )
            pairs.append((parts, value))
    return pairs


def _coerce_value(value: Any, spec: dict[str, Any], key: str = "") -> Any:
    label = f" for {key!r}" if key else ""
    default = spec.get("value")
    arg_type = spec.get("type")
    value_type = spec.get("valuetype")
    options = spec.get("option")

    if isinstance(default, bool) or arg_type == "checkbox":
        if isinstance(value, bool):
            coerced: Any = value
        elif isinstance(value, int) and value in (0, 1):
            coerced = bool(value)
        elif isinstance(value, str):
            low = value.strip().lower()
            if low in ("true", "1", "yes", "on"):
                coerced = True
            elif low in ("false", "0", "no", "off"):
                coerced = False
            else:
                raise ValueError(f"Invalid boolean value {value!r}{label}")
        else:
            raise ValueError(f"Invalid boolean value {value!r}{label}")
    elif isinstance(default, int) and not isinstance(default, bool):
        if isinstance(value, bool):
            raise ValueError(f"Invalid integer value {value!r}{label}")
        if isinstance(value, int):
            coerced = value
        elif isinstance(value, str):
            try:
                coerced = int(value.strip())
            except ValueError as exc:
                raise ValueError(f"Invalid integer value {value!r}{label}") from exc
        else:
            raise ValueError(f"Invalid integer value {value!r}{label}")
    elif isinstance(default, float):
        if isinstance(value, bool):
            raise ValueError(f"Invalid float value {value!r}{label}")
        try:
            parsed = float(value.strip()) if isinstance(value, str) else float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid float value {value!r}{label}") from exc
        if not math.isfinite(parsed):
            raise ValueError(f"Non-finite float value {value!r}{label}")
        coerced = parsed
    elif isinstance(default, str) or value_type == "str":
        if isinstance(value, str):
            coerced = value
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"Non-finite value {value!r}{label}")
            coerced = str(value)
        else:
            raise ValueError(f"Invalid string value {value!r}{label}")
    else:
        coerced = value

    if isinstance(options, list) and options and coerced not in options:
        raise ValueError(f"Value {coerced!r} not in allowed options {options}{label}")
    return coerced


def _prepare_config_updates(
    updates: Any,
    args_json: dict[str, Any],
) -> list[tuple[list[str], Any]]:
    if not isinstance(updates, dict) or not updates:
        raise ValueError("updates must be a non-empty JSON object")
    pairs = _flatten_updates(updates)
    prepared: list[tuple[list[str], Any]] = []
    for parts, raw_val in pairs:
        task_name, grp_name, arg_name = parts
        key = ".".join(parts)
        task_spec = args_json.get(task_name)
        grp_spec = task_spec.get(grp_name) if isinstance(task_spec, dict) else None
        spec = grp_spec.get(arg_name) if isinstance(grp_spec, dict) else None
        if spec is None or type(spec) is not dict:
            raise ValueError(f"Unknown config key: {key!r}")
        coerced = _coerce_value(raw_val, spec, key=key)
        prepared.append((parts, coerced))
    return prepared


def build_status(config_name: str | None = None) -> dict[str, Any]:
    instances = _list_instances()
    selected = _resolve_config_name(config_name)
    mgr = ProcessManager.get_manager(selected)
    raw = _read_config_raw(selected)

    running_list = []
    for name in instances:
        m = ProcessManager.get_manager(name)
        running_list.append(
            {
                "config": name,
                "alive": m.alive,
                "state": _STATE_LABELS.get(m.state, str(m.state)),
                "current_task": getattr(m, "current_func", "") if m.alive else "",
            }
        )

    pending_tasks: list[dict[str, Any]] = []
    waiting_tasks: list[dict[str, Any]] = []
    now = datetime.now()
    for task_name, task_data in raw.items():
        if not isinstance(task_data, dict):
            continue
        sched = task_data.get("Scheduler")
        if not isinstance(sched, dict) or not sched.get("Enable"):
            continue
        next_run_str = str(sched.get("NextRun", ""))
        item = {"task": task_name, "next_run": next_run_str}
        try:
            next_dt = datetime.strptime(next_run_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            waiting_tasks.append(item)
            continue
        if next_dt <= now:
            pending_tasks.append(item)
        else:
            waiting_tasks.append(item)
    pending_tasks.sort(key=lambda x: x["next_run"])
    waiting_tasks.sort(key=lambda x: x["next_run"])

    dashboard = raw.get("DataUpdate", {}).get("Dashboard", {})
    remote_url = None
    try:
        if RemoteAccess.is_alive():
            remote_url = RemoteAccess.get_entry_point()
    except (OSError, RuntimeError, AttributeError):
        remote_url = None

    return {
        "config": selected,
        "alive": mgr.alive,
        "state": _STATE_LABELS.get(mgr.state, str(mgr.state)),
        "current_task": getattr(mgr, "current_func", "") if mgr.alive else "",
        "instances": running_list,
        "scheduler": {
            "pending": pending_tasks,
            "waiting": waiting_tasks,
        },
        "dashboard": dashboard,
        "remote_access": {
            "alive": bool(remote_url),
            "url": remote_url,
        },
    }


def build_task_catalog(
    config_name: str | None = None,
    group_filter: str | None = None,
    include_schema: bool = False,
) -> dict[str, Any]:
    selected = _resolve_config_name(config_name)
    raw = _read_config_raw(selected)
    task_yaml = _load_yaml_dict(TASK_YAML_PATH)
    args_json = _load_json_dict(ARGS_JSON_PATH)
    i18n_zh = _load_json_dict(I18N_ZH_PATH)
    runnable = get_runnable_task_names()
    tool_names = set(get_available_func())

    groups: dict[str, list[dict[str, Any]]] = {}
    for group_name, section in task_yaml.items():
        if group_filter and group_name.lower() != group_filter.lower():
            continue
        if not isinstance(section, dict):
            continue
        tasks = section.get("tasks")
        if not isinstance(tasks, dict):
            continue
        entries: list[dict[str, Any]] = []
        for task_name, arg_groups in tasks.items():
            zh_meta = i18n_zh.get("Menu", {}).get(task_name, {})
            label = zh_meta.get("name", task_name) if isinstance(zh_meta, dict) else task_name
            help_text = zh_meta.get("help", "") if isinstance(zh_meta, dict) else ""
            sched = raw.get(task_name, {}).get("Scheduler", {}) if isinstance(raw.get(task_name), dict) else {}
            is_tool = get_tool_runner(task_name) is not None or task_name in tool_names
            entry: dict[str, Any] = {
                "task": task_name,
                "label": label,
                "help": help_text,
                "group": group_name,
                "runnable": task_name in runnable,
                "kind": "tool" if is_tool else "scheduled_task",
                "scheduler_enabled": bool(sched.get("Enable", False)) if sched else None,
                "next_run": sched.get("NextRun") if sched else None,
            }
            if include_schema:
                schema: dict[str, Any] = {}
                task_args = args_json.get(task_name, {})
                for grp in arg_groups or []:
                    if grp.endswith("Runtime"):
                        continue
                    grp_spec = task_args.get(grp, {})
                    if not isinstance(grp_spec, dict):
                        continue
                    cur_grp = raw.get(task_name, {}).get(grp, {})
                    schema[grp] = {
                        arg_name: {
                            "type": spec.get("type"),
                            "value": cur_grp.get(arg_name, spec.get("value")),
                            "default": spec.get("value"),
                            **({"option": spec["option"]} if "option" in spec else {}),
                        }
                        for arg_name, spec in grp_spec.items()
                        if isinstance(spec, dict) and spec.get("display") != "hide"
                    }
                entry["schema"] = schema
            entries.append(entry)
        groups[group_name] = entries

    return {
        "config": selected,
        "scheduler_entry": "alas",
        "groups": groups,
    }


def get_config_data(config_name: str | None = None, task: str | None = None) -> dict[str, Any]:
    selected = _resolve_config_name(config_name)
    raw = _read_config_raw(selected)
    if task:
        if task not in raw:
            raise KeyError(f"Task {task!r} not found in config {selected!r}")
        return {"config": selected, "task": task, "data": raw[task]}
    return {"config": selected, "data": raw}


def update_config_data(config_name: str | None, updates: Any) -> dict[str, Any]:
    selected = _resolve_config_name(config_name)
    args_json = _load_json_dict(ARGS_JSON_PATH)
    prepared = _prepare_config_updates(updates, args_json)

    cfg_path = _resolve_config_path(selected)
    with _CONFIG_LOCK:
        data = _read_config_raw(selected)
        applied: dict[str, Any] = {}
        for parts, coerced in prepared:
            deep_set(data, keys=parts, value=coerced)
            applied[".".join(parts)] = coerced
        atomic_write(str(cfg_path), json.dumps(data, ensure_ascii=False, indent=2))
    logger.info(f"[LocalAPI] Save config {cfg_path}, updated={applied}")
    return {"config": selected, "updated": applied}


def run_task_action(
    config_name: str | None,
    task: str,
    replace_running: bool = False,
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task is required (use 'alas' for full scheduler or a task name)")
    task = task.strip()
    selected = _resolve_config_name(config_name)
    runnable = get_runnable_task_names()
    if task != "alas" and task not in runnable:
        raise ValueError(
            f"Unsupported task {task!r}. Use 'alas' or one of: {sorted(runnable)}"
        )

    # Validate updates before stopping any currently running task.
    if updates is not None:
        _prepare_config_updates(updates, _load_json_dict(ARGS_JSON_PATH))

    with _RUN_LOCK:
        mgr = ProcessManager.get_manager(selected)
        stopped_previous = False
        if mgr.alive:
            if not replace_running:
                raise RuntimeError(
                    f"Instance {selected!r} is already running ({getattr(mgr, 'current_func', '') or 'alas'}). "
                    "Pass replace_running=true or stop it first."
                )
            mgr.stop()
            stopped_previous = True
            deadline = time.monotonic() + 5.0
            while mgr.alive and time.monotonic() < deadline:
                time.sleep(0.1)
            if mgr.alive:
                raise RuntimeError(
                    f"Timed out waiting for previous task on {selected!r} to stop; new task {task!r} was not started."
                )

        updated_fields: dict[str, Any] = {}
        if updates is not None:
            updated_fields = update_config_data(selected, updates)["updated"]

        mgr.start(task)
        return {
            "config": selected,
            "task": task,
            "started": True,
            "stopped_previous": stopped_previous,
            "updated": updated_fields,
            "state": _STATE_LABELS.get(mgr.state, str(mgr.state)),
        }


def stop_task_action(config_name: str | None = None, stop_all: bool = False) -> dict[str, Any]:
    stopped: list[str] = []
    if stop_all:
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
        stopped.append(selected)
    return {"config": selected, "was_running": was_alive, "stopped": stopped}


def get_logs_data(config_name: str | None = None, lines: int = 50) -> dict[str, Any]:
    selected = _resolve_config_name(config_name)
    lines = max(1, min(int(lines), 500))
    log_dir = ROOT_DIR / "log"
    candidates: list[Path] = []
    if log_dir.is_dir():
        for suffix in (f"*_{selected}.txt", "*_e7.txt", "*_alas.txt"):
            candidates.extend(log_dir.glob(suffix))
    candidates = sorted(set(candidates), key=lambda p: p.stat().st_mtime, reverse=True)

    log_file: str | None = None
    tail_lines: list[str] = []
    if candidates:
        newest = candidates[0]
        log_file = str(newest)
        text = newest.read_text(encoding="utf-8", errors="replace")
        tail_lines = text.splitlines()[-lines:]

    error_dir = log_dir / "error"
    recent_errors: list[dict[str, str]] = []
    if error_dir.is_dir():
        err_folders = sorted(
            (p for p in error_dir.iterdir() if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:5]
        for folder in err_folders:
            recent_errors.append(
                {
                    "id": folder.name,
                    "path": str(folder),
                    "mtime": datetime.fromtimestamp(folder.stat().st_mtime).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                }
            )

    timeout_dir = ROOT_DIR / "screenshots" / "episode_timeout"
    recent_timeouts: list[str] = []
    if timeout_dir.is_dir():
        recent_timeouts = [
            str(p)
            for p in sorted(
                timeout_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True
            )[:5]
        ]

    return {
        "config": selected,
        "log_file": log_file,
        "lines": tail_lines,
        "recent_errors": recent_errors,
        "recent_episode_timeouts": recent_timeouts,
    }


def _extract_host(host_header: str) -> str:
    raw = host_header.strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[: end + 1] if end != -1 else raw
    return raw.split(":", 1)[0]


class LocalApiServer:
    """Thread-backed local HTTP server wrapping ProcessManager & config APIs."""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        token: str | None = None,
    ) -> None:
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"Refusing to bind local control API to non-loopback host: {host!r}")
        self.host = host
        self.port = port
        self.token = token or ensure_token()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        if self._httpd is not None:
            raw_host, raw_port = self._httpd.server_address[:2]
            host = raw_host.decode("ascii") if isinstance(raw_host, (bytes, bytearray)) else str(raw_host)
            return (host, int(raw_port))
        return (self.host, self.port)

    @property
    def url(self) -> str:
        host, port = self.address
        formatted = f"[{host}]" if ":" in host and not host.startswith("[") else host
        return f"http://{formatted}:{port}"

    def start(self) -> None:
        if self._httpd is not None:
            return
        expected_token = self.token

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                logger.debug(f"[LocalAPI] {self.address_string()} - {format % args}")

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _check_auth(self) -> bool:
                # Reject reverse-proxied requests even if someone misconfigures a tunnel.
                if self.headers.get("X-Forwarded-For") or self.headers.get("Forwarded"):
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forwarded requests rejected"})
                    return False
                host_hdr = _extract_host(self.headers.get("Host") or "")
                if host_hdr and host_hdr not in ("127.0.0.1", "localhost", "[::1]"):
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": f"Forbidden Host header: {host_hdr}"})
                    return False
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Missing Bearer token"})
                    return False
                provided = auth[7:].strip()
                if not hmac.compare_digest(provided, expected_token):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid Bearer token"})
                    return False
                return True

            def _read_json_body(self) -> dict[str, Any]:
                length_str = self.headers.get("Content-Length", "0")
                try:
                    length = int(length_str)
                except ValueError as exc:
                    raise ValueError("Invalid Content-Length") from exc
                if length <= 0:
                    return {}
                if length > 1024 * 1024:
                    raise ValueError("Payload too large")
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise TypeError("JSON body must be an object")
                return data

            def _dispatch(self, method: str) -> None:
                if not self._check_auth():
                    return
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/")
                qs = parse_qs(parsed.query)
                cfg_q = qs.get("config", [None])[0]
                try:
                    if method == "GET" and path == "/api/v1/health":
                        self._send_json(HTTPStatus.OK, {"ok": True})
                    elif method == "GET" and path == "/api/v1/status":
                        self._send_json(HTTPStatus.OK, build_status(cfg_q))
                    elif method == "GET" and path == "/api/v1/tasks":
                        group_q = qs.get("group", [None])[0]
                        schema_q = (qs.get("schema", ["0"])[0] or "").lower() in ("1", "true", "yes")
                        self._send_json(HTTPStatus.OK, build_task_catalog(cfg_q, group_q, schema_q))
                    elif method == "GET" and path == "/api/v1/config":
                        task_q = qs.get("task", [None])[0]
                        self._send_json(HTTPStatus.OK, get_config_data(cfg_q, task_q))
                    elif method == "GET" and path == "/api/v1/logs":
                        lines_q = int(qs.get("lines", ["50"])[0])
                        self._send_json(HTTPStatus.OK, get_logs_data(cfg_q, lines_q))
                    elif method == "GET" and path == "/api/v1/upstream":
                        fetch_q = (qs.get("fetch", ["1"])[0] or "1").lower() not in ("0", "false", "no")
                        from scripts.sync_upstream import check_upstream

                        try:
                            self._send_json(HTTPStatus.OK, check_upstream(fetch=fetch_q))
                        except RuntimeError as exc:
                            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                    elif method == "PATCH" and path == "/api/v1/config":
                        body = self._read_json_body()
                        result = update_config_data(body.get("config") or cfg_q, body.get("updates"))
                        self._send_json(HTTPStatus.OK, result)
                    elif method == "POST" and path == "/api/v1/run":
                        body = self._read_json_body()
                        result = run_task_action(
                            config_name=body.get("config") or cfg_q,
                            task=body.get("task", ""),
                            replace_running=bool(body.get("replace_running", False)),
                            updates=body.get("updates"),
                        )
                        self._send_json(HTTPStatus.OK, result)
                    elif method == "POST" and path == "/api/v1/stop":
                        body = self._read_json_body()
                        result = stop_task_action(
                            config_name=body.get("config") or cfg_q,
                            stop_all=bool(body.get("all", False)),
                        )
                        self._send_json(HTTPStatus.OK, result)
                    else:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {method} {path}"})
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

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="aes-local-api",
            daemon=True,
        )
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
