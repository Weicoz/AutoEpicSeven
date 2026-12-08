"""Project verification runner adhering to the weicoz-verify contract."""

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
TY_TARGETS = ("module/local_api", "scripts/sync_upstream.py", "scripts/verify.py", "aesctl.py", "aes_mcp.py")
RUFF_TARGETS = (*TY_TARGETS, "tests/webui/test_local_api.py", "tests/webui/test_sync_upstream.py")
SENSITIVE_PATHS = ("config/deploy.yaml", "config/backup/local_api.token", "config/e7_global.json")
SCORING_FILES = ("AGENTS.md", "CLAUDE.md", "scripts/verify.py")
STAMP_CANDIDATES = (
    Path.home() / ".agents" / "skill-tiers" / "library" / "weicoz-verify" / "scripts" / "stamp.mjs",
    Path.home() / ".agents" / "skills" / "weicoz-verify" / "scripts" / "stamp.mjs",
)


def _tool_path(name: str) -> str | None:
    return str(p) if (p := VENV_DIR / f"{name}.exe").is_file() else shutil.which(name)


def _run_proc(cmd: list[str], *, env: dict[str, str] | None = None, timeout: int | None = None, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=str(ROOT_DIR), env=env, input=stdin, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )


def _run_cmd(name: str, cmd: list[str], *, env: dict[str, str], timeout: int, fails: list[str]) -> None:
    try:
        proc = _run_proc(cmd, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"❌ {name}\n    timeout after {timeout}s", flush=True)
        fails.append(name)
        return
    if proc.returncode == 0:
        print(f"✅ {name}", flush=True)
        return
    lines = [ln for ln in f"{proc.stdout}\n{proc.stderr}".splitlines() if ln.strip()][-5:]
    print(f"❌ {name}\n" + "\n".join(f"    {ln}" for ln in lines), flush=True)
    fails.append(name)


def _check_sensitive_untracked(fails: list[str]) -> None:
    proc = _run_proc(["git", "ls-files", *SENSITIVE_PATHS])
    tracked = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if proc.returncode == 0 and not tracked:
        print("✅ 敏感文件未入库", flush=True)
        return
    print(f"❌ 敏感文件未入库\n    tracked={tracked or proc.stderr.strip()}", flush=True)
    fails.append("敏感文件未入库")


def _check_deploy_autoupdate(fails: list[str], missing: list[str]) -> None:
    deploy_path = ROOT_DIR / "config" / "deploy.yaml"
    if not deploy_path.is_file():
        print("⚠️ 防覆盖AutoUpdate配置：未找到 config/deploy.yaml", flush=True)
        missing.append("config/deploy.yaml")
        return
    try:
        import yaml

        auto_update = (yaml.safe_load(deploy_path.read_text(encoding="utf-8")) or {}).get("Deploy", {}).get("Git", {}).get("AutoUpdate")
    except (OSError, ValueError, ImportError) as exc:
        print(f"❌ 防覆盖AutoUpdate配置\n    {exc}", flush=True)
        fails.append("防覆盖AutoUpdate配置")
        return
    if auto_update is False:
        print("✅ 防覆盖AutoUpdate配置", flush=True)
    else:
        print(f"❌ 防覆盖AutoUpdate配置\n    expected AutoUpdate=False, got {auto_update!r}", flush=True)
        fails.append("防覆盖AutoUpdate配置")


def _check_scoring_baseline(base: str, missing: list[str]) -> None:
    diff_p = _run_proc(["git", "diff", "--name-only", f"{base}...HEAD", "--", *SCORING_FILES])
    stat_p = _run_proc(["git", "status", "--porcelain", "--", *SCORING_FILES])
    changed = {ln.strip() for ln in diff_p.stdout.splitlines() if diff_p.returncode == 0 and ln.strip()}
    changed.update(ln[3:].strip() for ln in stat_p.stdout.splitlines() if stat_p.returncode == 0 and len(ln) >= 4)
    if changed:
        print(f"⚠️ 评分配置基线比对（{base}）：改动 {', '.join(sorted(changed))}", flush=True)
        missing.append("评分配置改动待用户确认")
    else:
        print(f"✅ 评分配置基线比对（{base}）", flush=True)


def _check_live_control_plane(py_cmd: str, fails: list[str]) -> None:
    sys.path.insert(0, str(ROOT_DIR))
    from module.local_api.client import (
        LocalApiError,
        resolve_api_token,
        resolve_api_url,
    )

    try:
        token = resolve_api_token()
    except LocalApiError as exc:
        print(f"❌ 活体控制面与MCP探针\n    {exc}", flush=True)
        fails.append("活体控制面与MCP探针")
        return
    base_url = resolve_api_url()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    auth = {"Authorization": f"Bearer {token}"}
    errors: list[str] = []
    for label, hdrs, want in (
        ("no_auth", {}, 401),
        ("bad_host", {**auth, "Host": "evil.example:22670"}, 403),
        ("xff", {**auth, "X-Forwarded-For": "1.2.3.4"}, 403),
        ("ipv6_host", {**auth, "Host": "[::1]:22670"}, 200),
        ("health_ok", auth, 200),
    ):
        try:
            with opener.open(urllib.request.Request(f"{base_url}/api/v1/health", headers=hdrs), timeout=5) as resp:
                got = resp.status
        except urllib.error.HTTPError as exc:
            got = exc.code
        except urllib.error.URLError as exc:
            errors.append(f"{label}: {exc.reason}")
            break
        if got != want:
            errors.append(f"{label}: got HTTP {got}, want {want}")

    if not errors:
        reqs = (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "aes_status", "arguments": {}}},
        )
        mcp = _run_proc([py_cmd, str(ROOT_DIR / "aes_mcp.py")], timeout=15, stdin="\n".join(json.dumps(r) for r in reqs) + "\n")
        if mcp.returncode != 0:
            errors.append(f"aes_mcp exit {mcp.returncode}: {mcp.stderr.strip()}")
        else:
            replies = [json.loads(ln) for ln in mcp.stdout.splitlines() if ln.strip()]
            if len(replies) < 2 or replies[1].get("result", {}).get("isError"):
                errors.append(f"aes_mcp aes_status failed: {mcp.stdout.strip()[:200]}")

    if not errors:
        print("✅ 活体控制面与MCP探针", flush=True)
    else:
        print("❌ 活体控制面与MCP探针\n" + "\n".join(f"    {e}" for e in errors[:5]), flush=True)
        fails.append("活体控制面与MCP探针")


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        if isinstance(s, io.TextIOWrapper):
            s.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="AutoEpicSeven verification runner (weicoz-verify).")
    p.add_argument("--tier", choices=("quick", "full"), default="quick")
    p.add_argument("--base", default="")
    p.add_argument("--live", action="store_true")
    p.add_argument("--all-offline", action="store_true")
    p.add_argument("--no-stamp", action="store_true")
    args = p.parse_args(argv)

    env = {**os.environ, "VERIFY_TIER": args.tier}
    py_cmd = str(py) if (py := VENV_DIR / "python.exe").is_file() else sys.executable
    stamp = None if (args.no_stamp or not shutil.which("node")) else next((c for c in STAMP_CANDIDATES if c.is_file()), None)
    if stamp and (out := (_run_proc(["node", str(stamp), "start", "--project", str(ROOT_DIR)]).stdout or "").strip()):
        print(out, flush=True)

    fails: list[str] = []
    missing: list[str] = []
    if args.base:
        _check_scoring_baseline(args.base, missing)
    _check_sensitive_untracked(fails)
    _check_deploy_autoupdate(fails, missing)

    ruff_targets = list(RUFF_TARGETS)
    for extra in ("tests/test_local_properties.py", "scripts/verify_invariants.py"):
        if (ROOT_DIR / extra).is_file():
            ruff_targets.append(extra)
    for label, tool, targets in (("ty类型检查", "ty", TY_TARGETS), ("ruff静态检查", "ruff", tuple(ruff_targets))):
        if cmd := _tool_path(tool):
            _run_cmd(label, [cmd, "check", *targets], env=env, timeout=60, fails=fails)
        else:
            print(f"⚠️ {label}：缺 {tool}", flush=True)
            missing.append(tool)

    quick_tests = ["tests.webui.test_local_api", "tests.webui.test_sync_upstream"]
    if (ROOT_DIR / "tests" / "test_local_properties.py").is_file():
        quick_tests.append("tests.test_local_properties")
    _run_cmd("控制面与同步单测", [py_cmd, "-m", "unittest", *quick_tests], env=env, timeout=120, fails=fails)
    if (ROOT_DIR / "scripts" / "verify_invariants.py").is_file():
        _run_cmd("不变量形式化验证", [py_cmd, str(ROOT_DIR / "scripts" / "verify_invariants.py"), "--strict"], env=env, timeout=60, fails=fails)

    if args.tier == "full":
        for label, mod, timeout in (
            ("支线推图单测", "tests.combat.test_story_push", 180),
            ("主线推图单测", "tests.combat.test_episode", 180),
            ("艾莲西亚手册单测", "tests.activity.test_alencia_handbook", 120),
            ("讨伐托管步长单测", "tests.combat.test_repeat_leif_count", 180),
        ):
            _run_cmd(label, [py_cmd, "-m", "unittest", mod], env=env, timeout=timeout, fails=fails)
        if args.all_offline:
            _run_cmd("上游离线负例隔离", [py_cmd, "-B", "-m", "dev_tools.testing.check_offline_negative"], env=env, timeout=120, fails=fails)
            _run_cmd("上游全量离线套件", [py_cmd, "-B", "-m", "dev_tools.testing.run_offline_tests", "--suite", "all", "--timeout-seconds", "300"], env=env, timeout=360, fails=fails)
    if args.live:
        _check_live_control_plane(py_cmd, fails)

    code, verdict = (
        (1, f"结论：不通过（失败：{'、'.join(fails)}）") if fails
        else (3, f"结论：未验证（缺：{'、'.join(missing)}）") if missing
        else (0, "结论：通过")
    )
    if stamp:
        st_args = ["node", str(stamp), "finish", "--project", str(ROOT_DIR), "--tier", args.tier, "--code", str(code)]
        if args.base:
            st_args.extend(["--base", args.base])
        if out := (_run_proc(st_args).stdout or "").strip():
            print(out, flush=True)
    print(verdict, flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
