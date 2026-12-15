import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from pineye.ai_client import AIConfig
from pineye.cli import main
from pineye.exporter import LiveSessionInfo
from pineye.http_bridge import _allowed_origin, handle_api_request
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.scoring import pre_fab_signoff, review_placement

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "examples/cube/baseline"


class TestSignoffBoundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = parse_netlist_json(BASE / "netlist.json")
        cls.bom = parse_bom_csv(BASE / "bom.csv")
        cls.pcb = json.loads((BASE / "pcb_layout.json").read_text())

    def test_missing_evidence_cannot_be_acknowledged(self):
        first = pre_fab_signoff(self.net, self.bom)
        ignored = {item.finding_key: {} for item in first.findings}
        result = pre_fab_signoff(self.net, self.bom, ignores=ignored)
        self.assertEqual(result.verdict, "CONDITIONAL_GO")
        self.assertEqual(result.summary.warning_count, 4)
        self.assertEqual(result.dimensions["evidence"]["missing"], ["pcb", "schDrc", "pcbDrc"])

    def test_invalid_drc_and_failed_gate(self):
        for bad in ({}, {"violations": "invalid"}, [3]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pre_fab_signoff(self.net, self.bom, pcb_layout=self.pcb, pcb_drc=bad)
        result = pre_fab_signoff(self.net, self.bom, pcb_layout=self.pcb,
                                 sch_drc=[], pcb_drc={"passed": False, "violations": []})
        self.assertEqual(result.verdict, "NO_GO")

    def test_layout_validation_without_pinmux(self):
        with self.assertRaisesRegex(ValueError, "components"):
            review_placement(self.net, {})
        with self.assertRaisesRegex(ValueError, "BOM"):
            pre_fab_signoff(self.net, {})

    def test_stage_report_cannot_overwrite_project_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "demo.eprj3"
            project.write_text("{}")
            for command in ("review-schematic", "review-placement", "signoff", "optimize-cost", "optimize-pins"):
                with self.subTest(command=command), redirect_stderr(io.StringIO()), patch("pineye.cli.export_project") as export:
                    args = ["--rules", str(ROOT / "rules/cube.pineye.yaml")] if command == "optimize-pins" else []
                    self.assertEqual(main([command, "--project", str(project), "--report", str(Path(tmp) / "sch"), *args]), 2)
                    export.assert_not_called()

    def test_live_report_respects_reported_project_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "demo.eprj3"
            manifest.write_text("{}")
            session = LiveSessionInfo(session_id="active", origin="user", headless=False,
                                      title="demo", path=str(manifest))
            with redirect_stderr(io.StringIO()), patch("pineye.cli.select_live_session", return_value=session):
                rc = main(["signoff", "--live", "--report", str(Path(tmp) / "report.md")])
            self.assertEqual(rc, 2)
            self.assertFalse((Path(tmp) / "report.md").exists())

    def test_panel_ignores_are_project_scoped(self):
        body = {"netlist": (BASE / "netlist.json").read_text(), "bomCsv": (BASE / "bom.csv").read_text(encoding="utf-16"),
                "ignores": {}}
        with patch("pineye.http_bridge.load_ignores", return_value={}) as load:
            handle_api_request("/api/review-schematic", body)
            load.assert_called_with(None)
            handle_api_request("/api/review-schematic", body, Path("board-policy.json"))
            load.assert_called_with(Path("board-policy.json"))

    def test_bridge_uses_service_owned_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ignore.json"
            with self.assertRaisesRegex(ValueError, "ignores-file"):
                handle_api_request("/api/ignore-warning", {"ignoresPath": str(target), "findingKey": "key"})
            self.assertFalse(target.exists())
        with patch.dict(os.environ, {"PINEYE_API_KEY": "test-only", "PINEYE_BASE_URL": "https://service.invalid"}):
            cfg = AIConfig.from_env_or_dict({"baseUrl": "https://panel.invalid"})
            self.assertEqual(cfg.base_url, "https://service.invalid")
        self.assertTrue(_allowed_origin("null"))
        self.assertFalse(_allowed_origin("https://invalid.example"))
