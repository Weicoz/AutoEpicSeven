"""Zero-dependency stdlib client & shared primitives for AutoEpicSeven's local API."""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import threading
import urllib.parse
from pathlib import Path
from typing import Any

DEFAULT_HOST, DEFAULT_PORT = "127.0.0.1", 22670
DEFAULT_API_URL = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_TOKEN_PATH = ROOT_DIR / "config" / "backup" / "local_api.token"

_INT_RE = re.compile(r"^-?(?:0|[1-9]\d*)$")
_FLOAT_RE = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+(?:[eE][+-]?\d+)?|[eE][+-]?\d+)$")
_TOKEN_CACHE: dict[str, tuple[int, int, str]] = {}
UNSET: Any = object()
_RETRYABLE = (
    http.client.RemoteDisconnected, http.client.BadStatusLine, http.client.CannotSendRequest,
    ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
)


class LocalApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status, self.payload = status, payload


def json_dumps(obj: Any, *, indent: int | None = None, default: Any = None) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=indent, default=default)


def require_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    if key not in args or args[key] is None:
        return default
    if not isinstance((val := args[key]), bool):
        raise TypeError(f"Parameter {key!r} must be a boolean, got {val!r}")
    return val


def resolve_api_url(url: str | None = None) -> str:
    if url:
        return url.rstrip("/")
    if env_url := os.environ.get("AES_LOCAL_API_URL", "").strip():
        return env_url.rstrip("/")
    if port := os.environ.get("AES_LOCAL_API_PORT", "").strip():
        return f"http://{DEFAULT_HOST}:{port}"
    return DEFAULT_API_URL


def resolve_api_token(token: str | None = None, token_path: Path | None = None) -> str:
    if token:
        return token.strip()
    if env_token := os.environ.get("AES_LOCAL_API_TOKEN", "").strip():
        return env_token
    path = token_path or DEFAULT_TOKEN_PATH
    try:
        st = path.stat()
    except OSError as exc:
        raise LocalApiError(f"Local API token not found at {path}. Start WebUI (gui.py) or set AES_LOCAL_API_TOKEN.") from exc
    key = str(path)
    if (cached := _TOKEN_CACHE.get(key)) and cached[:2] == (st.st_mtime_ns, st.st_size):
        return cached[2]
    text = path.read_text(encoding="utf-8").strip()
    _TOKEN_CACHE[key] = (st.st_mtime_ns, st.st_size, text)
    return text


def parse_kv_pairs(items: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE, got: {item!r}")
        k, raw = item.split("=", 1)
        if not (k := k.strip()):
            raise ValueError(f"Empty key in {item!r}")
        t = raw.strip()
        if not t:
            v: Any = ""
        elif (low := t.lower()) in ("true", "false", "null"):
            v = json.loads(low)
        elif t[0] in '{["':
            try:
                v = json.loads(t)
            except json.JSONDecodeError:
                v = raw
        elif _INT_RE.fullmatch(t):
            v = int(t)
        elif _FLOAT_RE.fullmatch(t) and math.isfinite(fv := float(t)):
            v = fv
        else:
            v = raw
        out[k] = v
    return out


class LocalApiClient:
    """Loopback HTTP/1.1 client with persistent connection reuse (bypasses HTTP_PROXY)."""

    def __init__(self, base_url: str | None = None, token: str | None = None, token_path: Path | None = None, timeout: float = 15.0) -> None:
        self.base_url = resolve_api_url(base_url)
        parts = urllib.parse.urlsplit(self.base_url)
        self._scheme = parts.scheme or "http"
        self._host = parts.hostname or DEFAULT_HOST
        self._port = parts.port or (443 if self._scheme == "https" else 80)
        self._base_path = parts.path.rstrip("/")
        self._explicit_token, self._token_path, self.timeout = token, token_path, timeout
        self._lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def __del__(self) -> None:
        self.close()

    def request(
        self, method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, timeout: float | None = None
    ) -> dict[str, Any]:
        target = f"{self._base_path}{path}"
        if params and (qs := {k: str(v) for k, v in params.items() if v is not None}):
            target = f"{target}?{urllib.parse.urlencode(qs)}"
        headers = {
            "Authorization": f"Bearer {resolve_api_token(self._explicit_token, self._token_path)}",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        data = json_dumps(body).encode("utf-8") if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"

        req_t, upper = self.timeout if timeout is None else timeout, method.upper()
        cls = http.client.HTTPSConnection if self._scheme == "https" else http.client.HTTPConnection
        with self._lock:
            for attempt in range(2):
                reused = self._conn is not None
                try:
                    if self._conn is None:
                        self._conn = cls(self._host, self._port, timeout=req_t)
                    elif self._conn.sock is not None:
                        self._conn.sock.settimeout(req_t)
                    else:
                        self._conn.timeout = req_t
                    self._conn.request(upper, target, body=data, headers=headers)
                    resp = self._conn.getresponse()
                    status, raw = resp.status, resp.read()
                    if resp.will_close:
                        self.close()
                    break
                except (*_RETRYABLE, OSError, http.client.HTTPException) as exc:
                    self.close()
                    if attempt == 0 and reused and isinstance(exc, _RETRYABLE):
                        continue
                    raise LocalApiError(f"Cannot reach AutoEpicSeven Local API at {self.base_url} ({exc}). Ensure WebUI (gui.py) is running.") from exc
            else:
                raise LocalApiError(f"Cannot reach AutoEpicSeven Local API at {self.base_url}.")

        text = raw.decode("utf-8", errors="replace")
        if status >= 400:
            try:
                payload: Any = json.loads(text)
                msg = payload.get("error", text) if isinstance(payload, dict) else text
            except (json.JSONDecodeError, ValueError):
                payload, msg = text, text
            raise LocalApiError(f"HTTP {status}: {msg}", status=status, payload=payload)
        return json.loads(text) if text else {}

    def status(self, config: str | None = None) -> dict[str, Any]:
        return self.request("GET", "/api/v1/status", params={"config": config})

    def list_tasks(self, config: str | None = None, group: str | None = None, include_schema: bool = False) -> dict[str, Any]:
        return self.request("GET", "/api/v1/tasks", params={"config": config, "group": group, "schema": "1" if include_schema else None})

    def get_config(self, config: str | None = None, task: str | None = None) -> dict[str, Any]:
        return self.request("GET", "/api/v1/config", params={"config": config, "task": task})

    def update_config(self, updates: dict[str, Any], config: str | None = None) -> dict[str, Any]:
        return self.request("PATCH", "/api/v1/config", body={"config": config, "updates": updates})

    def get_tower_settings(self, config: str | None = None) -> dict[str, Any]:
        return self.request("GET", "/api/v1/automaton-tower/settings", params={"config": config})

    def update_tower_settings(
        self,
        *,
        config: str | None = None,
        stamina: Any = UNSET,
        active_profile: Any = UNSET,
        debug_enabled: Any = UNSET,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if config is not None:
            body["config"] = config
        if stamina is not UNSET:
            body["stamina"] = stamina
        if active_profile is not UNSET:
            body["active_profile"] = active_profile
        if debug_enabled is not UNSET:
            body["debug_enabled"] = debug_enabled
        return self.request("POST", "/api/v1/automaton-tower/settings", body=body)

    def run_task(self, task: str, *, config: str | None = None, replace_running: bool = False, updates: dict[str, Any] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"config": config, "task": task, "replace_running": replace_running}
        if updates is not None:
            body["updates"] = updates
        return self.request("POST", "/api/v1/run", body=body)

    def stop(self, config: str | None = None, stop_all: bool = False) -> dict[str, Any]:
        return self.request("POST", "/api/v1/stop", body={"config": config, "all": stop_all})

    def logs(self, config: str | None = None, lines: int = 50) -> dict[str, Any]:
        return self.request("GET", "/api/v1/logs", params={"config": config, "lines": lines})

    def upstream(self, fetch: bool = True) -> dict[str, Any]:
        return self.request("GET", "/api/v1/upstream", params={"fetch": "1" if fetch else "0"}, timeout=max(self.timeout, 70.0) if fetch else self.timeout)
