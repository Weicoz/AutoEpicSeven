"""Zero-dependency HTTP client for AutoEpicSeven's local-only control API."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_API_URL = "http://127.0.0.1:22670"
ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_TOKEN_PATH = ROOT_DIR / "config" / "backup" / "local_api.token"


class LocalApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


def resolve_api_url(url: str | None = None) -> str:
    if url:
        return url.rstrip("/")
    env_url = os.environ.get("AES_LOCAL_API_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    port = os.environ.get("AES_LOCAL_API_PORT", "").strip()
    if port:
        return f"http://127.0.0.1:{port}"
    return DEFAULT_API_URL


def resolve_api_token(token: str | None = None, token_path: Path | None = None) -> str:
    if token:
        return token.strip()
    env_token = os.environ.get("AES_LOCAL_API_TOKEN", "").strip()
    if env_token:
        return env_token
    path = token_path or DEFAULT_TOKEN_PATH
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    raise LocalApiError(
        f"Local API token not found at {path}. Start AutoEpicSeven WebUI (gui.py) first or set AES_LOCAL_API_TOKEN."
    )


class LocalApiClient:
    """Thin loopback HTTP client (bypasses system HTTP_PROXY for 127.0.0.1)."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        token_path: Path | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = resolve_api_url(base_url)
        self._explicit_token = token
        self._token_path = token_path
        self.timeout = timeout
        # Explicitly disable proxies so system HTTP_PROXY (e.g. Bettbox 7897)
        # never intercepts loopback calls to 127.0.0.1.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _get_token(self) -> str:
        return resolve_api_token(self._explicit_token, self._token_path)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if params:
            filtered = {k: str(v) for k, v in params.items() if v is not None}
            if filtered:
                url = f"{url}?{urllib.parse.urlencode(filtered)}"

        headers = {
            "Authorization": f"Bearer {self._get_token()}",
            "Accept": "application/json",
        }
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        req_timeout = self.timeout if timeout is None else timeout
        try:
            with self._opener.open(req, timeout=req_timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
                msg = payload.get("error", raw) if isinstance(payload, dict) else raw
            except (json.JSONDecodeError, ValueError):
                payload = raw
                msg = raw
            raise LocalApiError(f"HTTP {exc.code}: {msg}", status=exc.code, payload=payload) from exc
        except urllib.error.URLError as exc:
            raise LocalApiError(
                f"Cannot reach AutoEpicSeven Local API at {self.base_url} ({exc.reason}). "
                "Ensure AutoEpicSeven WebUI (gui.py) is running."
            ) from exc

    def status(self, config: str | None = None) -> dict[str, Any]:
        return self.request("GET", "/api/v1/status", params={"config": config})

    def list_tasks(
        self,
        config: str | None = None,
        group: str | None = None,
        include_schema: bool = False,
    ) -> dict[str, Any]:
        return self.request(
            "GET",
            "/api/v1/tasks",
            params={"config": config, "group": group, "schema": "1" if include_schema else None},
        )

    def get_config(self, config: str | None = None, task: str | None = None) -> dict[str, Any]:
        return self.request("GET", "/api/v1/config", params={"config": config, "task": task})

    def update_config(self, updates: dict[str, Any], config: str | None = None) -> dict[str, Any]:
        return self.request("PATCH", "/api/v1/config", body={"config": config, "updates": updates})

    def run_task(
        self,
        task: str,
        *,
        config: str | None = None,
        replace_running: bool = False,
        updates: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "config": config,
            "task": task,
            "replace_running": replace_running,
        }
        if updates:
            payload["updates"] = updates
        return self.request("POST", "/api/v1/run", body=payload)

    def stop(self, config: str | None = None, stop_all: bool = False) -> dict[str, Any]:
        return self.request("POST", "/api/v1/stop", body={"config": config, "all": stop_all})

    def logs(self, config: str | None = None, lines: int = 50) -> dict[str, Any]:
        return self.request("GET", "/api/v1/logs", params={"config": config, "lines": lines})

    def upstream(self, fetch: bool = True) -> dict[str, Any]:
        req_timeout = max(self.timeout, 70.0) if fetch else self.timeout
        return self.request(
            "GET",
            "/api/v1/upstream",
            params={"fetch": "1" if fetch else "0"},
            timeout=req_timeout,
        )
