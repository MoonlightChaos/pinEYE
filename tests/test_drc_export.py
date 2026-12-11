"""测试 EDA 返回缺失、失败或有效的 DRC 证据时快照的发布行为。"""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from pineye.exporter import export_live_session

BASE = Path(__file__).resolve().parents[1] / "examples/cube/baseline"


class TestDrcExport(unittest.TestCase):
    def test_complete_or_no_snapshot(self):
        inline = {
            "netlistText": (BASE / "netlist.json").read_text(),
            "bomBase64": base64.b64encode((BASE / "bom.csv").read_bytes()).decode(),
            "pcbSnapshot": json.loads((BASE / "pcb_layout.json").read_text()),
        }
        for state in ("failed", "incomplete", None):
            result = {"inlineData": inline, "pcbExported": True, "schDrc": []}
            if state:
                result["pcbDrc"] = {"state": state, "violations": ["test rule"], "totalCount": 1}

            def run_eda(binary, args, timeout):
                if args[:2] == ["session", "list"]:
                    return {"value": [{"sessionId": "demo", "status": "alive", "origin": "user"}]}
                payload = json.loads(args[args.index("--args") + 1])
                self.assertTrue(payload["includeDrc"] and payload["includePcb"])
                return {"value": result}

            with self.subTest(state=state), tempfile.TemporaryDirectory() as out, patch(
                "pineye.exporter._run_lceda", side_effect=run_eda
            ):
                if state != "failed":
                    with self.assertRaises(ValueError):
                        export_live_session(out, "demo", sys.executable, include_drc=True)
                    self.assertEqual(list(Path(out).iterdir()), [])
                    continue
                artifacts = export_live_session(out, "demo", sys.executable, include_drc=True)
                self.assertEqual(json.loads(artifacts.pcb_drc_path.read_text()), result["pcbDrc"])
                self.assertEqual(json.loads(artifacts.sch_drc_path.read_text()), [])
                self.assertTrue(artifacts.pcb_layout_path.is_file())
