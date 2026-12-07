"""Tests for AutoEpicSeven local-only control API, CLI, and zero-dependency stdio MCP."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from module.local_api.cli import main as cli_main
from module.local_api.cli import parse_kv_pairs
from module.local_api.client import LocalApiClient, LocalApiError
from module.local_api.mcp_server import TOOLS, StdioMcpServer
from module.local_api.server import LocalApiServer, get_runnable_task_names
from module.webui.process_manager import ProcessManager

ROOT = Path(__file__).resolve().parents[2]


class _FakeManager:
    def __init__(self, config_name: str = "e7_global") -> None:
        self.config_name = config_name
        self.alive = False
        self.state = 2
        self.current_func = ""
        self.started_funcs: list[str] = []
        self.stop_calls = 0

    def start(self, func, ev=None) -> None:
        self.alive = True
        self.state = 1
        self.current_func = func
        self.started_funcs.append(func)

    def stop(self) -> None:
        self.stop_calls += 1
        self.alive = False
        self.state = 2
        self.current_func = ""


class LocalApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.token = "test-secret-token-0123456789abcdef"
        self.server = LocalApiServer(host="127.0.0.1", port=0, token=self.token)
        self.server.start()
        self.client = LocalApiClient(base_url=self.server.url, token=self.token)
        self.fake_mgr = _FakeManager("e7_global")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self) -> None:
        self.server.stop()

    def test_refuses_non_loopback_bind(self) -> None:
        with self.assertRaises(ValueError):
            LocalApiServer(host="0.0.0.0", port=0, token=self.token)

    def test_auth_and_proxy_header_guards(self) -> None:
        # Missing Bearer token -> 401
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(f"{self.server.url}/api/v1/health")
        self.assertEqual(ctx.exception.code, 401)

        # Invalid Bearer token -> 401
        bad_client = LocalApiClient(base_url=self.server.url, token="wrong-token")
        with self.assertRaises(LocalApiError) as ctx2:
            bad_client.status()
        self.assertEqual(ctx2.exception.status, 401)

        # Forwarded header -> 403 even with valid token
        for fwd_hdr in ({"X-Forwarded-For": "1.2.3.4"}, {"Forwarded": "for=1.2.3.4"}):
            req = urllib.request.Request(
                f"{self.server.url}/api/v1/health",
                headers={"Authorization": f"Bearer {self.token}", **fwd_hdr},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx3:
                self.opener.open(req)
            self.assertEqual(ctx3.exception.code, 403)

        # Spoofed Host header -> 403
        bad_host_req = urllib.request.Request(
            f"{self.server.url}/api/v1/health",
            headers={"Authorization": f"Bearer {self.token}", "Host": "evil.example:22670"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx4:
            self.opener.open(bad_host_req)
        self.assertEqual(ctx4.exception.code, 403)

        # IPv6 loopback Host header with port -> 200 OK
        ipv6_req = urllib.request.Request(
            f"{self.server.url}/api/v1/health",
            headers={"Authorization": f"Bearer {self.token}", "Host": "[::1]:22670"},
        )
        with self.opener.open(ipv6_req) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(json.loads(resp.read().decode("utf-8")), {"ok": True})

        # IPv6 URL formatting wraps address in brackets
        ipv6_server = LocalApiServer(host="::1", port=22670, token=self.token)
        self.assertEqual(ipv6_server.url, "http://[::1]:22670")

    def test_path_traversal_config_rejected(self) -> None:
        with self.assertRaises(LocalApiError) as ctx:
            self.client.get_config(config="../deploy")
        self.assertEqual(ctx.exception.status, 400)

    def test_dynamic_runnable_task_discovery(self) -> None:
        runnable = get_runnable_task_names()
        for expected in ("Episode", "Arena", "SpecialActivity", "SecretShop", "DataUpdate", "BuyPenguins"):
            self.assertIn(expected, runnable)
        self.assertNotIn("Alas", runnable)

    def test_status_tasks_logs_and_run_stop_lifecycle(self) -> None:
        with (
            patch.object(ProcessManager, "get_manager", return_value=self.fake_mgr),
            patch.dict(ProcessManager._processes, {"e7_global": self.fake_mgr}, clear=True),
        ):
            st = self.client.status(config="e7_global")
            self.assertEqual(st["config"], "e7_global")
            self.assertEqual(st["state"], "idle")
            self.assertIn("scheduler", st)

            catalog = self.client.list_tasks(config="e7_global", group="Tool", include_schema=True)
            self.assertIn("Tool", catalog["groups"])
            tool_names = {item["task"] for item in catalog["groups"]["Tool"]}
            self.assertIn("Episode", tool_names)
            ep_entry = next(i for i in catalog["groups"]["Tool"] if i["task"] == "Episode")
            self.assertTrue(ep_entry["runnable"])
            self.assertIn("Episode", ep_entry["schema"])

            # Start Episode
            started = self.client.run_task("Episode", config="e7_global")
            self.assertTrue(started["started"])
            self.assertEqual(self.fake_mgr.started_funcs, ["Episode"])
            self.assertEqual(self.client.status(config="e7_global")["current_task"], "Episode")

            # Starting another task without replace_running -> 409 Conflict
            with self.assertRaises(LocalApiError) as conflict:
                self.client.run_task("Arena", config="e7_global")
            self.assertEqual(conflict.exception.status, 409)

            # With replace_running=True -> stops previous and starts Arena
            replaced = self.client.run_task("Arena", config="e7_global", replace_running=True)
            self.assertTrue(replaced["stopped_previous"])
            self.assertEqual(self.fake_mgr.stop_calls, 1)
            self.assertEqual(self.fake_mgr.started_funcs, ["Episode", "Arena"])

            # Unknown task -> 400
            with self.assertRaises(LocalApiError) as bad_task:
                self.client.run_task("NonExistentTask", config="e7_global", replace_running=True)
            self.assertEqual(bad_task.exception.status, 400)

            # Stop
            stopped = self.client.stop(config="e7_global")
            self.assertTrue(stopped["was_running"])
            self.assertEqual(stopped["stopped"], ["e7_global"])
            self.assertFalse(self.fake_mgr.alive)

            # Logs
            logs = self.client.logs(config="e7_global", lines=10)
            self.assertEqual(logs["config"], "e7_global")
            self.assertIsInstance(logs["lines"], list)

    def test_config_update_on_isolated_temp_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "tmp_unit_cfg.json"
            sample = json.loads((ROOT / "config" / "template.json").read_text(encoding="utf-8"))
            cfg_path.write_text(json.dumps(sample), encoding="utf-8")

            with (
                patch("module.local_api.server._list_instances", return_value=["tmp_unit_cfg"]),
                patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
            ):
                res = self.client.update_config(
                    {"Episode.Episode.Mode": "Side", "Episode.Episode.MaxStages": "5"},
                    config="tmp_unit_cfg",
                )
                self.assertEqual(res["updated"]["Episode.Episode.Mode"], "Side")
                self.assertEqual(res["updated"]["Episode.Episode.MaxStages"], 5)

                got = self.client.get_config(config="tmp_unit_cfg", task="Episode")
                self.assertEqual(got["data"]["Episode"]["Mode"], "Side")
                self.assertEqual(got["data"]["Episode"]["MaxStages"], 5)

                # Invalid option rejected
                with self.assertRaises(LocalApiError) as bad_opt:
                    self.client.update_config({"Episode.Episode.Mode": "InvalidMode"}, config="tmp_unit_cfg")
                self.assertEqual(bad_opt.exception.status, 400)

                # Unknown key rejected without polluting config file
                with self.assertRaises(LocalApiError) as bad_key:
                    self.client.update_config({"Episode.Episode.MaxStage": 5}, config="tmp_unit_cfg")
                self.assertEqual(bad_key.exception.status, 400)
                after_bad = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertNotIn("MaxStage", after_bad["Episode"]["Episode"])

                # Invalid int / bool rejected
                for bad_update in (
                    {"Episode.Episode.MaxStages": "not-an-int"},
                    {"Episode.Episode.MaxStages": True},
                    {"Alas.Emulator.AdbRestart": "maybe"},
                    {},
                ):
                    with self.assertRaises(LocalApiError) as bad_val:
                        self.client.update_config(bad_update, config="tmp_unit_cfg")
                    self.assertEqual(bad_val.exception.status, 400)

                # String fields coerce int cleanly; bool accepts "yes"
                coerced = self.client.update_config(
                    {"Alas.Emulator.Serial": 12345, "Alas.Emulator.AdbRestart": "yes"},
                    config="tmp_unit_cfg",
                )
                self.assertEqual(coerced["updated"]["Alas.Emulator.Serial"], "12345")
                self.assertIs(coerced["updated"]["Alas.Emulator.AdbRestart"], True)

                # Non-object JSON body rejected with 400
                bad_body_req = urllib.request.Request(
                    f"{self.server.url}/api/v1/config",
                    data=b"[1, 2, 3]",
                    headers={
                        "Authorization": f"Bearer {self.token}",
                        "Content-Type": "application/json",
                    },
                    method="PATCH",
                )
                with self.assertRaises(urllib.error.HTTPError) as non_obj:
                    self.opener.open(bad_body_req)
                self.assertEqual(non_obj.exception.code, 400)

    def test_run_validates_updates_before_stopping_and_handles_stop_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "tmp_run_cfg.json"
            sample = json.loads((ROOT / "config" / "template.json").read_text(encoding="utf-8"))
            cfg_path.write_text(json.dumps(sample), encoding="utf-8")

            self.fake_mgr.start("Episode")
            with (
                patch("module.local_api.server._list_instances", return_value=["tmp_run_cfg"]),
                patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
                patch.object(ProcessManager, "get_manager", return_value=self.fake_mgr),
                patch.dict(ProcessManager._processes, {"tmp_run_cfg": self.fake_mgr}, clear=True),
            ):
                # Invalid updates must fail 400 WITHOUT stopping the running task
                with self.assertRaises(LocalApiError) as bad_upd:
                    self.client.run_task(
                        "Arena",
                        config="tmp_run_cfg",
                        replace_running=True,
                        updates={"NoSuchTask.NoGroup.NoArg": 1},
                    )
                self.assertEqual(bad_upd.exception.status, 400)
                self.assertTrue(self.fake_mgr.alive)
                self.assertEqual(self.fake_mgr.stop_calls, 0)

                # Valid updates stop previous, persist config, and start new task
                res = self.client.run_task(
                    "Arena",
                    config="tmp_run_cfg",
                    replace_running=True,
                    updates={"Episode.Episode.Mode": "Side"},
                )
                self.assertTrue(res["started"])
                self.assertTrue(res["stopped_previous"])
                self.assertEqual(res["updated"], {"Episode.Episode.Mode": "Side"})
                self.assertEqual(self.fake_mgr.current_func, "Arena")

        # Stuck process that stays alive past stop timeout -> 409 instead of false started=True
        class _StuckManager(_FakeManager):
            def stop(self) -> None:
                self.stop_calls += 1

        stuck = _StuckManager("e7_global")
        stuck.start("Episode")
        ticks = iter([0.0, 6.0, 7.0])
        with (
            patch.object(ProcessManager, "get_manager", return_value=stuck),
            patch.dict(ProcessManager._processes, {"e7_global": stuck}, clear=True),
            patch("module.local_api.server.time.monotonic", side_effect=lambda: next(ticks, 10.0)),
        ):
            with self.assertRaises(LocalApiError) as timeout_err:
                self.client.run_task("Arena", config="e7_global", replace_running=True)
            self.assertEqual(timeout_err.exception.status, 409)
            self.assertEqual(stuck.started_funcs, ["Episode"])

    def test_stop_all_and_logs_parameter_validation(self) -> None:
        mgr_a = _FakeManager("cfg_a")
        mgr_b = _FakeManager("cfg_b")
        mgr_a.start("Episode")
        mgr_b.start("Arena")
        with patch.dict(ProcessManager._processes, {"cfg_a": mgr_a, "cfg_b": mgr_b}, clear=True):
            res = self.client.stop(stop_all=True)
            self.assertTrue(res["all"])
            self.assertEqual(sorted(res["stopped"]), ["cfg_a", "cfg_b"])
            self.assertFalse(mgr_a.alive)
            self.assertFalse(mgr_b.alive)

        bad_lines_req = urllib.request.Request(
            f"{self.server.url}/api/v1/logs?config=e7_global&lines=abc",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with self.assertRaises(urllib.error.HTTPError) as bad_lines:
            self.opener.open(bad_lines_req)
        self.assertEqual(bad_lines.exception.code, 400)

        clamped = self.client.logs(config="e7_global", lines=9999)
        self.assertLessEqual(len(clamped["lines"]), 500)

    def test_cli_parse_and_commands(self) -> None:
        parsed = parse_kv_pairs(
            [
                "Episode.Episode.Mode=Side",
                "Episode.Episode.MaxStages=0",
                "Flag.A.B=true",
                "Edge.Int.Neg=-5",
                "Edge.Float.Val=1.5",
                "Edge.Str.LeadingZero=007",
                "Edge.Str.DoubleDash=--1",
                "Edge.Str.NaN=nan",
                "Edge.Str.Inf=inf",
            ]
        )
        self.assertEqual(
            parsed,
            {
                "Episode.Episode.Mode": "Side",
                "Episode.Episode.MaxStages": 0,
                "Flag.A.B": True,
                "Edge.Int.Neg": -5,
                "Edge.Float.Val": 1.5,
                "Edge.Str.LeadingZero": "007",
                "Edge.Str.DoubleDash": "--1",
                "Edge.Str.NaN": "nan",
                "Edge.Str.Inf": "inf",
            },
        )
        with (
            patch.object(ProcessManager, "get_manager", return_value=self.fake_mgr),
            patch.dict(ProcessManager._processes, {"e7_global": self.fake_mgr}, clear=True),
        ):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli_main(["--config", "e7_global", "run", "Episode"], client=self.client)
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["task"], "Episode")
            self.assertEqual(self.fake_mgr.started_funcs, ["Episode"])

    def test_stdio_mcp_end_to_end_protocol(self) -> None:
        with (
            patch.object(ProcessManager, "get_manager", return_value=self.fake_mgr),
            patch.dict(ProcessManager._processes, {"e7_global": self.fake_mgr}, clear=True),
        ):
            server = StdioMcpServer(client=self.client)
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "aes_status", "arguments": {}}},
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "aes_run_task", "arguments": {"task": "SpecialActivity"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "aes_run_task", "arguments": {"task": "Arena"}},
                },
                {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "aes_stop", "arguments": {}}},
            ]
            stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
            stdout = io.StringIO()
            server.serve(stdin=stdin, stdout=stdout)

            replies = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
            self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4, 5, 6, 7])
            self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-03-26")
            self.assertEqual(len(replies[2]["result"]["tools"]), len(TOOLS))
            self.assertEqual(len(TOOLS), 7)

            st_payload = json.loads(replies[3]["result"]["content"][0]["text"])
            self.assertEqual(st_payload["state"], "idle")

            run_ok = json.loads(replies[4]["result"]["content"][0]["text"])
            self.assertEqual(run_ok["task"], "SpecialActivity")
            self.assertFalse(replies[4]["result"]["isError"])

            # Second run without replace_running returns structured MCP isError=True (HTTP 409)
            self.assertTrue(replies[5]["result"]["isError"])
            self.assertIn("409", replies[5]["result"]["content"][0]["text"])

            stop_ok = json.loads(replies[6]["result"]["content"][0]["text"])
            self.assertEqual(stop_ok["stopped"], ["e7_global"])

    def test_mcp_entrypoint_subprocess_handshake(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "aes_mcp.py")],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            timeout=15,
            check=True,
        )
        reply = json.loads(proc.stdout.strip())
        self.assertEqual(reply["id"], 1)
        self.assertEqual(len(reply["result"]["tools"]), 7)

    def test_upstream_check_endpoint(self) -> None:
        res = self.client.upstream(fetch=False)
        self.assertEqual(res["upstream_ref"], "upstream/master")
        self.assertIn("has_updates", res)
        self.assertIn("activity_script_updates", res)
        self.assertIn("conflict_risk", res)


if __name__ == "__main__":
    unittest.main()
