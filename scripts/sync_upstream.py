"""Check and safely sync upstream AutoEpicSeven updates & new activity scripts.

- upstream = https://github.com/Rea1-ms/AutoEpicSeven.git (branch: master)
- origin   = https://github.com/Weicoz/AutoEpicSeven-plus.git (branches: master, plus, local-dev)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_TEST_MODULES: tuple[str, ...] = (
    "tests.webui.test_local_api",
    "tests.webui.test_sync_upstream",
    "tests.test_local_properties",
    "tests.combat.test_story_push",
    "tests.combat.test_episode",
    "tests.activity.test_alencia_handbook",
)
ACTIVITY_PREFIXES = (
    "tasks/activity/",
    "assets/global_cn/activity/",
    "assets/cn/activity/",
    "assets/share/activity/",
)


def _run_git(args: list[str], *, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        return subprocess.run(
            ["git", *args], cwd=str(ROOT_DIR), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=check,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"git {' '.join(args)} failed (exit {exc.returncode}): {(exc.stderr or exc.stdout or '').strip()}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {' '.join(args)} timed out after {timeout}s") from exc


def check_upstream(*, fetch: bool = True, upstream: str = "upstream", branch: str = "master") -> dict[str, Any]:
    remote_ref = f"{upstream}/{branch}"
    if fetch:
        _run_git(["fetch", upstream, branch], timeout=60)
    cmds = {
        "branch": ["rev-parse", "--abbrev-ref", "HEAD"],
        "head": ["rev-parse", "--short", "HEAD"],
        "upstream": ["rev-parse", "--short", remote_ref],
        "status": ["status", "--porcelain"],
        "log": ["log", "--left-right", "--date=short", "--pretty=format:%m|%h|%ad|%an|%s", f"HEAD...{remote_ref}"],
        "up_files": ["diff", "--name-only", f"HEAD...{remote_ref}"],
        "loc_files": ["diff", "--name-only", f"{remote_ref}...HEAD"],
    }
    with ThreadPoolExecutor(max_workers=len(cmds)) as pool:
        out = {k: fut.result().stdout for k, fut in {k: pool.submit(_run_git, v) for k, v in cmds.items()}.items()}

    incoming: list[dict[str, str]] = []
    local: list[dict[str, str]] = []
    for line in out["log"].splitlines():
        if len(parts := line.split("|", 4)) != 5:
            continue
        side, sha, date, author, subject = parts
        if side == ">":
            incoming.append({"sha": sha, "date": date, "author": author, "subject": subject})
        elif side == "<":
            local.append({"sha": sha, "date": date, "subject": subject})

    up_files = sorted(f for f in out["up_files"].splitlines() if f.strip())
    loc_files = sorted(f for f in out["loc_files"].splitlines() if f.strip())
    overlap = sorted(set(up_files) & set(loc_files))
    return {
        "repo": str(ROOT_DIR),
        "branch": out["branch"].strip(),
        "head": out["head"].strip(),
        "upstream_ref": remote_ref,
        "upstream_head": out["upstream"].strip(),
        "working_tree_dirty": bool(out["status"].strip()),
        "has_updates": bool(incoming),
        "behind_count": len(incoming),
        "ahead_count": len(local),
        "incoming_commits": incoming,
        "local_commits": local,
        "upstream_changed_files_count": len(up_files),
        "activity_script_updates": [f for f in up_files if f.startswith(ACTIVITY_PREFIXES)],
        "calendar_updated": "tasks/activity/calendar.md" in up_files,
        "conflict_risk": "overlap" if overlap else "none",
        "overlap_files": overlap,
    }


def sync_upstream(
    *, upstream: str = "upstream", origin: str = "origin", branch: str = "master",
    push: bool = False, run_tests: bool = True, test_modules: Sequence[str] | None = None,
) -> dict[str, Any]:
    info = check_upstream(fetch=True, upstream=upstream, branch=branch)
    if info["working_tree_dirty"]:
        raise RuntimeError("Working tree has uncommitted changes. Commit or stash before syncing.")
    if not info["has_updates"]:
        return {"status": "up_to_date", "synced": False, "details": info}

    prev_head, remote_ref = _run_git(["rev-parse", "HEAD"]).stdout.strip(), f"{upstream}/{branch}"
    if _run_git(["rebase", remote_ref], check=False, timeout=90).returncode != 0:
        conflicts = _run_git(["diff", "--name-only", "--diff-filter=U"], check=False).stdout.splitlines()
        _run_git(["rebase", "--abort"], check=False)
        raise RuntimeError(f"Rebase onto {remote_ref} hit conflicts and was aborted cleanly. Conflicting files: {conflicts or info['overlap_files']}")

    if info["branch"] != branch:
        _run_git(["fetch", upstream, f"{branch}:{branch}"], check=False)

    test_summary = "skipped"
    if run_tests:
        modules = tuple(test_modules) if test_modules is not None else DEFAULT_TEST_MODULES
        py = ROOT_DIR / ".venv" / "Scripts" / "python.exe"
        proc = subprocess.run(
            [str(py) if py.is_file() else sys.executable, "-m", "unittest", *modules],
            cwd=str(ROOT_DIR), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=360, check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Post-rebase tests failed (exit {proc.returncode}); pre-rebase HEAD was {prev_head[:8]} "
                f"(recover with: git reset --hard {prev_head[:8]}):\n{proc.stderr[-800:]}"
            )
        test_summary = f"passed ({', '.join(modules)})"

    pushed_refs: list[str] = []
    if push:
        if info["branch"] != branch and _run_git(["push", origin, f"{remote_ref}:refs/heads/{branch}"], check=False).returncode == 0:
            pushed_refs.append(f"{origin}/{branch}")
        _run_git(["push", "--force-with-lease", origin, info["branch"]])
        pushed_refs.append(f"{origin}/{info['branch']}")

    return {
        "status": "synced",
        "synced": True,
        "new_head": _run_git(["rev-parse", "--short", "HEAD"]).stdout.strip(),
        "upstream_head": info["upstream_head"],
        "applied_upstream_commits": info["behind_count"],
        "activity_script_updates": info["activity_script_updates"],
        "tests": test_summary,
        "pushed_refs": pushed_refs,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Check and safely sync upstream AutoEpicSeven updates.")
    sub = p.add_subparsers(dest="cmd", required=True)
    p_chk = sub.add_parser("check", help="Check upstream for new commits and activity scripts")
    p_chk.add_argument("--no-fetch", action="store_true")
    p_chk.add_argument("--json", dest="as_json", action="store_true")
    p_syn = sub.add_parser("sync", help="Safely rebase onto upstream/master (auto-aborts on conflict)")
    p_syn.add_argument("--push", action="store_true")
    p_syn.add_argument("--skip-tests", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.cmd == "check":
            res = check_upstream(fetch=not args.no_fetch)
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(f"Branch: {res['branch']} ({res['head']}) vs {res['upstream_ref']} ({res['upstream_head']})")
                print(f"Behind upstream: {res['behind_count']} | Local commits ahead: {res['ahead_count']}")
                for c in res["incoming_commits"][:20]:
                    print(f"  - {c['sha']} ({c['date']}) {c['subject']}")
                for f in res["activity_script_updates"][:20]:
                    print(f"  * {f}")
                if res["overlap_files"]:
                    print(f"WARNING: Overlaps with local changes: {res['overlap_files']}")
                elif not res["has_updates"]:
                    print("Already up to date with upstream.")
        else:
            print(json.dumps(sync_upstream(push=args.push, run_tests=not args.skip_tests), ensure_ascii=False, indent=2))
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
