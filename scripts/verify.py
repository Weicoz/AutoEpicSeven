"""Project verification runner adhering to the weicoz-verify contract.

Usage:
    python scripts/verify.py --tier quick [--base <ref>] [--live] [--no-stamp]
    python scripts/verify.py --tier full  [--base <ref>] [--live] [--all-offline] [--no-stamp]

Exit codes:
    0 -> 结论：通过
    1 -> 结论：不通过（失败：...）
    3 -> 结论：未验证（缺：...）
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
VENV_DIR = ROOT_DIR / ".venv" / "Scripts"

TY_TARGETS = (
    "module/local_api",
    "scripts/sync_upstream.py",
    "scripts/verify.py",
    "aesctl.py",
    "aes_mcp.py",
)
RUFF_TARGETS = (
    *TY_TARGETS,
    "tests/webui/test_local_api.py",
    "tests/webui/test_sync_upstream.py",
)
SENSITIVE_PATHS = (
    "config/deploy.yaml",
    "config/backup/local_api.token",
    "config/e7_global.json",
)
SCORING_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    "scripts/verify.py",
)
STAMP_CANDIDATES = (
    Path.home() / ".agents" / "skill-tiers" / "library" / "weicoz-verify" / "scripts" / "stamp.mjs",
    Path.home() / ".agents" / "skills" / "weicoz-verify" / "scripts" / "stamp.mjs",
)


def _tool_path(name: str) -> str | None:
    candidate = VENV_DIR / f"{name}.exe"
    if candidate.is_file():
        return str(candidate)
    return shutil.which(name)


def _python_cmd() -> str:
    candidate = VENV_DIR / "python.exe"
    return str(candidate) if candidate.is_file() else sys.executable


def _find_stamp_script() -> Path | None:
    if shutil.which("node") is None:
        return None
    for path in STAMP_CANDIDATES:
        if path.is_file():
            return path
    return None


def _run_stamp(stamp_script: Path | None, args: list[str]) -> None:
    if stamp_script is None:
        return
    proc = subprocess.run(
        ["node", str(stamp_script), *args],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    out = (proc.stdout or proc.stderr or "").strip()
    if out:
        print(out)


def _tail_lines(text: str, limit: int = 5) -> list[str]:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-limit:]


def _run_cmd(
    name: str,
    cmd: list[str],
    *,
    env: dict[str, str],
    timeout: int,
    fails: list[str],
) -> None:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"❌ {name}")
        print(f"    timeout after {timeout}s")
        fails.append(name)
        return
    if proc.returncode == 0:
        print(f"✅ {name}")
        return
    print(f"❌ {name}")
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
    for line in _tail_lines(combined):
        print(f"    {line}")
    fails.append(name)


def _check_sensitive_untracked(fails: list[str]) -> None:
    name = "敏感文件未入库"
    proc = subprocess.run(
        ["git", "ls-files", *SENSITIVE_PATHS],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    tracked = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if proc.returncode == 0 and not tracked:
        print(f"✅ {name}")
    else:
        print(f"❌ {name}")
        print(f"    tracked={tracked or proc.stderr.strip()}")
        fails.append(name)


def _check_deploy_autoupdate(fails: list[str], missing: list[str]) -> None:
    name = "防覆盖AutoUpdate配置"
    deploy_path = ROOT_DIR / "config" / "deploy.yaml"
    if not deploy_path.is_file():
        print(f"⚠️ {name}：未找到 config/deploy.yaml")
        missing.append("config/deploy.yaml")
        return
    try:
        import yaml

        data = yaml.safe_load(deploy_path.read_text(encoding="utf-8"))
        auto_update = (data or {}).get("Deploy", {}).get("Git", {}).get("AutoUpdate")
    except (OSError, ValueError, ImportError) as exc:
        print(f"❌ {name}")
        print(f"    {exc}")
        fails.append(name)
        return
    if auto_update is False:
        print(f"✅ {name}")
    else:
        print(f"❌ {name}")
        print(f"    expected AutoUpdate=False, got {auto_update!r}")
        fails.append(name)


def _check_scoring_baseline(base: str, missing: list[str]) -> None:
    changed: set[str] = set()
    diff_proc = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD", "--", *SCORING_FILES],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if diff_proc.returncode == 0:
        changed.update(line.strip() for line in diff_proc.stdout.splitlines() if line.strip())

    status_proc = subprocess.run(
        ["git", "status", "--porcelain", "--", *SCORING_FILES],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if status_proc.returncode == 0:
        for line in status_proc.stdout.splitlines():
            if len(line) >= 4:
                changed.add(line[3:].strip())

    if changed:
        files_text = ", ".join(sorted(changed))
        print(f"⚠️ 评分配置基线比对（{base}）：改动 {files_text}")
        missing.append("评分配置改动待用户确认")
    else:
        print(f"✅ 评分配置基线比对（{base}）")


def _check_live_control_plane(py_cmd: str, fails: list[str]) -> None:
    name = "活体控制面与MCP探针"
    sys.path.insert(0, str(ROOT_DIR))
    from module.local_api.client import (
        LocalApiError,
        resolve_api_token,
        resolve_api_url,
    )

    try:
        token = resolve_api_token()
    except LocalApiError as exc:
        print(f"❌ {name}")
        print(f"    {exc}")
        fails.append(name)
        return

    base_url = resolve_api_url()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    expected_cases = [
        ("no_auth", {}, 401),
        ("bad_host", {"Authorization": f"Bearer {token}", "Host": "evil.example:22670"}, 403),
        ("xff", {"Authorization": f"Bearer {token}", "X-Forwarded-For": "1.2.3.4"}, 403),
        ("ipv6_host", {"Authorization": f"Bearer {token}", "Host": "[::1]:22670"}, 200),
        ("health_ok", {"Authorization": f"Bearer {token}"}, 200),
    ]
    errors: list[str] = []
    for label, headers, want in expected_cases:
        req = urllib.request.Request(f"{base_url}/api/v1/health", headers=headers)
        try:
            with opener.open(req, timeout=5) as resp:
                got = resp.status
        except urllib.error.HTTPError as exc:
            got = exc.code
        except urllib.error.URLError as exc:
            errors.append(f"{label}: {exc.reason}")
            break
        if got != want:
            errors.append(f"{label}: got HTTP {got}, want {want}")

    if not errors:
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "aes_status", "arguments": {}}},
        ]
        mcp_proc = subprocess.run(
            [py_cmd, str(ROOT_DIR / "aes_mcp.py")],
            cwd=str(ROOT_DIR),
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if mcp_proc.returncode != 0:
            errors.append(f"aes_mcp exit {mcp_proc.returncode}: {mcp_proc.stderr.strip()}")
        else:
            replies = [json.loads(line) for line in mcp_proc.stdout.splitlines() if line.strip()]
            if len(replies) < 2 or replies[1].get("result", {}).get("isError"):
                errors.append(f"aes_mcp aes_status failed: {mcp_proc.stdout.strip()[:200]}")

    if not errors:
        print(f"✅ {name}")
    else:
        print(f"❌ {name}")
        for err in errors[:5]:
            print(f"    {err}")
        fails.append(name)


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="AutoEpicSeven verification runner (weicoz-verify).")
    parser.add_argument("--tier", choices=("quick", "full"), default="quick", help="Verification tier")
    parser.add_argument("--base", default="", help="Base git ref for scoring-config anti-self-eval check")
    parser.add_argument("--live", action="store_true", help="Also probe running local API (22670) and stdio MCP")
    parser.add_argument("--all-offline", action="store_true", help="In full tier, also run full upstream offline suite")
    parser.add_argument("--no-stamp", action="store_true", help="Skip stamp.mjs integration")
    args = parser.parse_args(argv)

    env = os.environ.copy()
    env["VERIFY_TIER"] = args.tier
    py_cmd = _python_cmd()
    stamp_script = None if args.no_stamp else _find_stamp_script()

    if stamp_script is not None:
        _run_stamp(stamp_script, ["start", "--project", str(ROOT_DIR)])

    fails: list[str] = []
    missing: list[str] = []

    if args.base:
        _check_scoring_baseline(args.base, missing)

    _check_sensitive_untracked(fails)
    _check_deploy_autoupdate(fails, missing)

    ty_cmd = _tool_path("ty")
    if ty_cmd:
        _run_cmd("ty类型检查", [ty_cmd, "check", *TY_TARGETS], env=env, timeout=60, fails=fails)
    else:
        print("⚠️ ty类型检查：缺 ty")
        missing.append("ty")

    ruff_cmd = _tool_path("ruff")
    if ruff_cmd:
        _run_cmd("ruff静态检查", [ruff_cmd, "check", *RUFF_TARGETS], env=env, timeout=60, fails=fails)
    else:
        print("⚠️ ruff静态检查：缺 ruff")
        missing.append("ruff")

    _run_cmd(
        "控制面与同步单测",
        [py_cmd, "-m", "unittest", "tests.webui.test_local_api", "tests.webui.test_sync_upstream"],
        env=env,
        timeout=120,
        fails=fails,
    )

    if args.tier == "full":
        _run_cmd(
            "支线推图单测",
            [py_cmd, "-m", "unittest", "tests.combat.test_story_push"],
            env=env,
            timeout=180,
            fails=fails,
        )
        _run_cmd(
            "主线推图单测",
            [py_cmd, "-m", "unittest", "tests.combat.test_episode"],
            env=env,
            timeout=180,
            fails=fails,
        )
        _run_cmd(
            "艾莲西亚手册单测",
            [py_cmd, "-m", "unittest", "tests.activity.test_alencia_handbook"],
            env=env,
            timeout=120,
            fails=fails,
        )
        if args.all_offline:
            _run_cmd(
                "上游离线负例隔离",
                [py_cmd, "-B", "-m", "dev_tools.testing.check_offline_negative"],
                env=env,
                timeout=120,
                fails=fails,
            )
            _run_cmd(
                "上游全量离线套件",
                [py_cmd, "-B", "-m", "dev_tools.testing.run_offline_tests", "--suite", "all", "--timeout-seconds", "300"],
                env=env,
                timeout=360,
                fails=fails,
            )

    if args.live:
        _check_live_control_plane(py_cmd, fails)

    if fails:
        code = 1
        verdict = f"结论：不通过（失败：{'、'.join(fails)}）"
    elif missing:
        code = 3
        verdict = f"结论：未验证（缺：{'、'.join(missing)}）"
    else:
        code = 0
        verdict = "结论：通过"

    if stamp_script is not None:
        stamp_args = ["finish", "--project", str(ROOT_DIR), "--tier", args.tier, "--code", str(code)]
        if args.base:
            stamp_args.extend(["--base", args.base])
        _run_stamp(stamp_script, stamp_args)

    print(verdict)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
