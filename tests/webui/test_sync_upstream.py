"""Integration tests for scripts/sync_upstream.py using isolated temp git repos."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import sync_upstream


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


class SyncUpstreamTests(unittest.TestCase):
    def _create_repo_pair(self, tmpdir: Path) -> tuple[Path, Path]:
        upstream_bare = tmpdir / "upstream.git"
        upstream_work = tmpdir / "upstream_work"
        local_work = tmpdir / "local_work"

        _git(tmpdir, "init", "--bare", str(upstream_bare))
        _git(tmpdir, "clone", str(upstream_bare), str(upstream_work))
        _git(upstream_work, "config", "user.name", "Test User")
        _git(upstream_work, "config", "user.email", "test@example.com")
        _git(upstream_work, "checkout", "-b", "master")

        (upstream_work / "shared.txt").write_text("base\n", encoding="utf-8")
        (upstream_work / "tasks" / "activity").mkdir(parents=True, exist_ok=True)
        (upstream_work / "tasks" / "activity" / "calendar.md").write_text("# cal\n", encoding="utf-8")
        _git(upstream_work, "add", ".")
        _git(upstream_work, "commit", "-m", "init upstream")
        _git(upstream_work, "push", "-u", "origin", "master")

        _git(tmpdir, "clone", str(upstream_bare), str(local_work))
        _git(local_work, "config", "user.name", "Local User")
        _git(local_work, "config", "user.email", "local@example.com")
        _git(local_work, "remote", "rename", "origin", "upstream")
        _git(local_work, "checkout", "-b", "local-dev")

        (local_work / "local_only.txt").write_text("custom\n", encoding="utf-8")
        _git(local_work, "add", "local_only.txt")
        _git(local_work, "commit", "-m", "local feature")
        return upstream_work, local_work

    def test_check_detects_activity_scripts_calendar_and_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            upstream_work, local_work = self._create_repo_pair(Path(tmp))

            # Local modifies shared.txt too
            (local_work / "shared.txt").write_text("local change\n", encoding="utf-8")
            _git(local_work, "add", "shared.txt")
            _git(local_work, "commit", "-m", "local edit shared")

            # Upstream adds new activity script, updates calendar, and edits shared.txt
            (upstream_work / "tasks" / "activity" / "new_event.py").write_text("# event\n", encoding="utf-8")
            (upstream_work / "tasks" / "activity" / "calendar.md").write_text("# cal v2\n", encoding="utf-8")
            (upstream_work / "shared.txt").write_text("upstream change\n", encoding="utf-8")
            _git(upstream_work, "add", ".")
            _git(upstream_work, "commit", "-m", "upstream activity update")
            _git(upstream_work, "push", "origin", "master")

            with patch.object(sync_upstream, "ROOT_DIR", local_work):
                info = sync_upstream.check_upstream(fetch=True)

            self.assertTrue(info["has_updates"])
            self.assertEqual(info["behind_count"], 1)
            self.assertEqual(info["ahead_count"], 2)
            self.assertTrue(info["calendar_updated"])
            self.assertIn("tasks/activity/new_event.py", info["activity_script_updates"])
            self.assertEqual(info["conflict_risk"], "overlap")
            self.assertEqual(info["overlap_files"], ["shared.txt"])

    def test_sync_clean_rebase_and_up_to_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            upstream_work, local_work = self._create_repo_pair(Path(tmp))

            (upstream_work / "tasks" / "activity" / "clean_event.py").write_text("# clean\n", encoding="utf-8")
            _git(upstream_work, "add", ".")
            _git(upstream_work, "commit", "-m", "add clean event")
            _git(upstream_work, "push", "origin", "master")

            with patch.object(sync_upstream, "ROOT_DIR", local_work):
                res = sync_upstream.sync_upstream(push=False, run_tests=False)
                self.assertEqual(res["status"], "synced")
                self.assertTrue(res["synced"])
                self.assertEqual(res["applied_upstream_commits"], 1)
                self.assertTrue((local_work / "tasks" / "activity" / "clean_event.py").is_file())
                self.assertTrue((local_work / "local_only.txt").is_file())

                res2 = sync_upstream.sync_upstream(push=False, run_tests=False)
                self.assertEqual(res2["status"], "up_to_date")
                self.assertFalse(res2["synced"])

    def test_sync_conflict_aborts_cleanly_preserving_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            upstream_work, local_work = self._create_repo_pair(Path(tmp))

            (local_work / "shared.txt").write_text("local conflict\n", encoding="utf-8")
            _git(local_work, "add", "shared.txt")
            _git(local_work, "commit", "-m", "local conflict edit")
            orig_head = _git(local_work, "rev-parse", "HEAD")

            (upstream_work / "shared.txt").write_text("upstream conflict\n", encoding="utf-8")
            _git(upstream_work, "add", "shared.txt")
            _git(upstream_work, "commit", "-m", "upstream conflict edit")
            _git(upstream_work, "push", "origin", "master")

            with patch.object(sync_upstream, "ROOT_DIR", local_work):
                with self.assertRaises(RuntimeError) as ctx:
                    sync_upstream.sync_upstream(push=False, run_tests=False)
                self.assertIn("aborted cleanly", str(ctx.exception))
                self.assertIn("shared.txt", str(ctx.exception))

            self.assertEqual(_git(local_work, "rev-parse", "HEAD"), orig_head)
            self.assertEqual(_git(local_work, "status", "--porcelain"), "")

    def test_sync_rejects_dirty_working_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, local_work = self._create_repo_pair(Path(tmp))
            (local_work / "untracked.txt").write_text("dirty\n", encoding="utf-8")

            with patch.object(sync_upstream, "ROOT_DIR", local_work):
                with self.assertRaises(RuntimeError) as ctx:
                    sync_upstream.sync_upstream(push=False, run_tests=False)
                self.assertIn("uncommitted changes", str(ctx.exception))

    def test_sync_post_rebase_test_failure_reports_recovery_sha(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            upstream_work, local_work = self._create_repo_pair(Path(tmp))
            orig_short = _git(local_work, "rev-parse", "--short=8", "HEAD")

            (upstream_work / "upstream_only.txt").write_text("hi\n", encoding="utf-8")
            _git(upstream_work, "add", "upstream_only.txt")
            _git(upstream_work, "commit", "-m", "upstream add")
            _git(upstream_work, "push", "origin", "master")

            with patch.object(sync_upstream, "ROOT_DIR", local_work):
                with self.assertRaises(RuntimeError) as ctx:
                    sync_upstream.sync_upstream(
                        push=False,
                        run_tests=True,
                        test_modules=("nonexistent_test_module_for_verify",),
                    )
                self.assertIn(f"git reset --hard {orig_short}", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
