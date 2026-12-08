"""直连活动 EDA 窗口 (--live / --session / sessions) 单元测试。"""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pineye.cli import main
from pineye.exporter import ExportError, export_live_session, list_live_sessions

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "examples/cube/baseline"
RULES = ROOT / "rules/cube.pineye.yaml"


class TestLiveSession(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def _cli(self, *args: object) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stderr(buf), redirect_stdout(buf):
            code = main([str(a) for a in args])
        return code, buf.getvalue()

    def test_list_live_sessions_filters_alive_only(self) -> None:
        fake_sessions = {
            "ok": True,
            "value": [
                {"sessionId": "closed-1", "status": "closed", "origin": "cli", "headless": True, "title": "Old", "path": ""},
                {"sessionId": "user-1", "status": "alive", "origin": "user", "headless": False, "title": "CUBE", "path": "/a/cube.eprj2"},
            ],
        }
        with patch("pineye.exporter._resolve_lceda_bin", return_value=sys.executable), patch(
            "pineye.exporter._run_lceda", return_value=fake_sessions
        ):
            sessions = list_live_sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].session_id, "user-1")
        self.assertEqual(sessions[0].origin, "user")

    def test_live_session_rejects_zero_or_multiple_user_windows(self) -> None:
        with patch("pineye.exporter._resolve_lceda_bin", return_value=sys.executable), patch(
            "pineye.exporter._run_lceda", return_value={"ok": True, "value": []}
        ):
            with self.assertRaisesRegex(ExportError, "未检测到已打开"):
                export_live_session(self.tmp / "out1")

        multi = {
            "ok": True,
            "value": [
                {"sessionId": "u1", "status": "alive", "origin": "user", "headless": False, "title": "A", "path": "/a"},
                {"sessionId": "u2", "status": "alive", "origin": "user", "headless": False, "title": "B", "path": "/b"},
            ],
        }
        with patch("pineye.exporter._resolve_lceda_bin", return_value=sys.executable), patch(
            "pineye.exporter._run_lceda", return_value=multi
        ):
            with self.assertRaisesRegex(ExportError, "多个活动 EDA 窗口"):
                export_live_session(self.tmp / "out2")

    def test_live_run_and_optimize_never_close_user_window(self) -> None:
        net_text = (BASE / "netlist.json").read_text(encoding="utf-8")
        bom_b64 = base64.b64encode((BASE / "bom.csv").read_bytes()).decode("ascii")
        pcb_snapshot = json.loads((BASE / "pcb_layout.json").read_text(encoding="utf-8"))

        calls: list[list[str]] = []

        def fake_run(binary: str, args: list[str], timeout: int = 120) -> dict:
            calls.append(args)
            if args[:2] == ["session", "list"]:
                return {
                    "ok": True,
                    "value": [
                        {"sessionId": "gui-user-1", "status": "alive", "origin": "user", "headless": False, "title": "CUBE", "path": "/tmp/cube"},
                        {"sessionId": "cli-bg-1", "status": "alive", "origin": "cli", "headless": True, "title": "BG", "path": ""},
                    ],
                }
            if args[0] == "invoke":
                payload = json.loads(args[args.index("--args") + 1])
                self.assertTrue(payload.get("inlineReturn"))
                include_pcb = bool(payload.get("includePcb"))
                return {
                    "ok": True,
                    "value": {
                        "projectName": "CUBE_LIVE",
                        "pcbExported": include_pcb,
                        "inlineData": {
                            "netlistText": net_text,
                            "bomBase64": bom_b64,
                            "pcbSnapshot": pcb_snapshot if include_pcb else None,
                        },
                    },
                }
            raise AssertionError(f"Unexpected lceda-pro call on live session: {args}")

        with patch("pineye.exporter._resolve_lceda_bin", return_value=sys.executable), patch(
            "pineye.exporter._run_lceda", side_effect=fake_run
        ):
            code_run, out_run = self._cli("run", "--live", "--rules", RULES)
            self.assertEqual(code_run, 0)
            self.assertIn("**PASS**", out_run)

            code_opt, out_opt = self._cli("optimize-pins", "--live", "--rules", RULES)
            self.assertEqual(code_opt, 0)
            self.assertIn("发现更优引脚分配方案", out_opt)

        # 绝不允许对用户的活动窗口调用 open / session close / stop
        for args in calls:
            self.assertNotIn(args[0], ("open", "stop"))
            self.assertNotEqual(args[:2], ["session", "close"])

    def test_cannot_mix_project_and_live(self) -> None:
        code, out = self._cli("run", "--project", "/tmp/a.epro2", "--live", "--rules", RULES)
        self.assertEqual(code, 2)
        self.assertIn("不能同时使用", out)


if __name__ == "__main__":
    unittest.main()
