"""Check and safely sync upstream AutoEpicSeven updates & new activity scripts.

Designed for the forked personal-development workflow:
- upstream = https://github.com/Rea1-ms/AutoEpicSeven.git (branch: master)
- origin   = https://github.com/Weicoz/AutoEpicSeven.git (branches: master, local-dev)

Usage:
    python scripts/sync_upstream.py check [--json] [--no-fetch]
    python scripts/sync_upstream.py sync [--push] [--skip-tests]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_TEST_MODULES: tuple[str, ...] = (
    "tests.webui.test_local_api",
    "tests.webui.test_sync_upstream",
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


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    return env


def _run_git(args: list[str], *, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(ROOT_DIR),
            env=_git_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=check,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(f"git {' '.join(args)} failed (exit {exc.returncode}): {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {' '.join(args)} timed out after {timeout}s") from exc


def check_upstream(*, fetch: bool = True, upstream: str = "upstream", branch: str = "master") -> dict[str, Any]:
    remote_ref = f"{upstream}/{branch}"
    if fetch:
        _run_git(["fetch", upstream, branch], timeout=60)

    current_branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    head_sha = _run_git(["rev-parse", "--short", "HEAD"]).stdout.strip()
    upstream_sha = _run_git(["rev-parse", "--short", remote_ref]).stdout.strip()
    dirty = bool(_run_git(["status", "--porcelain"]).stdout.strip())

    # Commits present in upstream/master but not yet in HEAD
    log_out = _run_git(
        ["log", f"HEAD..{remote_ref}", "--date=short", "--pretty=format:%h|%ad|%an|%s"]
    ).stdout.strip()
    incoming_commits: list[dict[str, str]] = []
    for line in log_out.splitlines():
        if not line.strip():
            continue
        parts = line.split("|", 3)
        if len(parts) == 4:
            incoming_commits.append(
                {"sha": parts[0], "date": parts[1], "author": parts[2], "subject": parts[3]}
            )

    # Commits only on local branch (not in upstream/master)
    local_log = _run_git(
        ["log", f"{remote_ref}..HEAD", "--date=short", "--pretty=format:%h|%ad|%s"]
    ).stdout.strip()
    local_commits = []
    for line in local_log.splitlines():
        if not line.strip():
            continue
        parts = line.split("|", 2)
        if len(parts) == 3:
            local_commits.append({"sha": parts[0], "date": parts[1], "subject": parts[2]})

    # Files changed upstream vs files changed locally since merge-base
    upstream_files_out = _run_git(["diff", "--name-only", f"HEAD...{remote_ref}"]).stdout.strip()
    local_files_out = _run_git(["diff", "--name-only", f"{remote_ref}...HEAD"]).stdout.strip()
    upstream_files = sorted(f for f in upstream_files_out.splitlines() if f.strip())
    local_files = sorted(f for f in local_files_out.splitlines() if f.strip())

    activity_changes = [
        f for f in upstream_files if any(f.startswith(prefix) for prefix in ACTIVITY_PREFIXES)
    ]
    calendar_changed = "tasks/activity/calendar.md" in upstream_files
    overlap_files = sorted(set(upstream_files) & set(local_files))

    return {
        "repo": str(ROOT_DIR),
        "branch": current_branch,
        "head": head_sha,
        "upstream_ref": remote_ref,
        "upstream_head": upstream_sha,
        "working_tree_dirty": dirty,
        "has_updates": len(incoming_commits) > 0,
        "behind_count": len(incoming_commits),
        "ahead_count": len(local_commits),
        "incoming_commits": incoming_commits,
        "local_commits": local_commits,
        "upstream_changed_files_count": len(upstream_files),
        "activity_script_updates": activity_changes,
        "calendar_updated": calendar_changed,
        "conflict_risk": "overlap" if overlap_files else "none",
        "overlap_files": overlap_files,
    }


def sync_upstream(
    *,
    upstream: str = "upstream",
    origin: str = "origin",
    branch: str = "master",
    push: bool = False,
    run_tests: bool = True,
    test_modules: Sequence[str] | None = None,
) -> dict[str, Any]:
    info = check_upstream(fetch=True, upstream=upstream, branch=branch)
    if info["working_tree_dirty"]:
        raise RuntimeError("Working tree has uncommitted changes. Commit or stash before syncing.")
    if not info["has_updates"]:
        return {"status": "up_to_date", "synced": False, "details": info}

    prev_head = _run_git(["rev-parse", "HEAD"]).stdout.strip()
    remote_ref = f"{upstream}/{branch}"
    # 1. Rebase current local branch onto upstream/master safely
    rebase = _run_git(["rebase", remote_ref], check=False, timeout=90)
    if rebase.returncode != 0:
        conflict_files = _run_git(["diff", "--name-only", "--diff-filter=U"], check=False).stdout.splitlines()
        _run_git(["rebase", "--abort"], check=False)
        raise RuntimeError(
            f"Rebase onto {remote_ref} hit conflicts and was aborted cleanly. "
            f"Conflicting files: {conflict_files or info['overlap_files']}"
        )

    # 2. Fast-forward local mirror branch (master) if it exists and is not checked out
    if info["branch"] != branch:
        _run_git(["fetch", upstream, f"{branch}:{branch}"], check=False)

    # 3. Run offline regression tests covering local customizations before pushing
    test_summary = "skipped"
    if run_tests:
        modules = tuple(test_modules) if test_modules is not None else DEFAULT_TEST_MODULES
        py = ROOT_DIR / ".venv" / "Scripts" / "python.exe"
        py_cmd = str(py) if py.is_file() else sys.executable
        test_proc = subprocess.run(
            [py_cmd, "-m", "unittest", *modules],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=360,
            check=False,
        )
        if test_proc.returncode != 0:
            raise RuntimeError(
                f"Post-rebase tests failed (exit {test_proc.returncode}); "
                f"pre-rebase HEAD was {prev_head[:8]} (recover with: git reset --hard {prev_head[:8]}):\n"
                f"{test_proc.stderr[-800:]}"
            )
        test_summary = f"passed ({', '.join(modules)})"

    pushed_refs: list[str] = []
    if push:
        if info["branch"] != branch:
            res_m = _run_git(["push", origin, f"{remote_ref}:refs/heads/{branch}"], check=False)
            if res_m.returncode == 0:
                pushed_refs.append(f"{origin}/{branch}")
        _run_git(["push", "--force-with-lease", origin, info["branch"]])
        pushed_refs.append(f"{origin}/{info['branch']}")

    new_head = _run_git(["rev-parse", "--short", "HEAD"]).stdout.strip()
    return {
        "status": "synced",
        "synced": True,
        "new_head": new_head,
        "upstream_head": info["upstream_head"],
        "applied_upstream_commits": info["behind_count"],
        "activity_script_updates": info["activity_script_updates"],
        "tests": test_summary,
        "pushed_refs": pushed_refs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check and safely sync upstream AutoEpicSeven updates.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Check upstream for new commits and special-activity scripts")
    p_check.add_argument("--no-fetch", action="store_true", help="Skip git fetch (inspect local refs only)")
    p_check.add_argument("--json", dest="as_json", action="store_true", help="Print JSON output")

    p_sync = sub.add_parser("sync", help="Safely rebase local branch onto upstream/master (auto-aborts on conflict)")
    p_sync.add_argument("--push", action="store_true", help="Push updated master and local branch to origin")
    p_sync.add_argument("--skip-tests", action="store_true", help="Skip post-rebase unit tests")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "check":
            res = check_upstream(fetch=not args.no_fetch)
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(f"Branch: {res['branch']} ({res['head']}) vs {res['upstream_ref']} ({res['upstream_head']})")
                print(f"Behind upstream: {res['behind_count']} | Local commits ahead: {res['ahead_count']}")
                if res["incoming_commits"]:
                    print("Incoming upstream commits:")
                    for c in res["incoming_commits"][:20]:
                        print(f"  - {c['sha']} ({c['date']}) {c['subject']}")
                if res["activity_script_updates"]:
                    print(f"Activity script updates ({len(res['activity_script_updates'])} files):")
                    for f in res["activity_script_updates"][:20]:
                        print(f"  * {f}")
                if res["overlap_files"]:
                    print(f"WARNING: Overlaps with local changes: {res['overlap_files']}")
                elif not res["has_updates"]:
                    print("Already up to date with upstream.")
        else:
            res = sync_upstream(push=args.push, run_tests=not args.skip_tests)
            print(json.dumps(res, ensure_ascii=False, indent=2))
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
