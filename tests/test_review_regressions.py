"""审查中发现的误通过、输入覆盖及不完整快照回归用例。"""
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pineye.cli import main
from pineye.exporter import ExportError, export_project
from pineye.optimizer import explore_pin_optimizations
from pineye.parsers import parse_netlist_json
from pineye.rules import load_rules

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "examples/cube/baseline"
RULES = ROOT / "rules/cube.pineye.yaml"


class TestReviewRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            status = main(list(map(str, args)))
        return status, output.getvalue()

    def check(self, rules=RULES, bom=BASE / "bom.csv"):
        return self.cli("check", "--netlist", BASE / "netlist.json", "--bom", bom, "--rules", rules)

    def test_bom_missing_required_field(self):
        for field in ("Manufacturer Part", "Supplier Part", "Footprint"):
            with self.subTest(field=field):
                with (BASE / "bom.csv").open(encoding="utf-16", newline="") as f:
                    rows = list(csv.DictReader(f, delimiter="\t"))
                next(r for r in rows if r["Designator"] == "U14")[field] = ""
                bom = self.tmp / "bom.csv"
                with bom.open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=rows[0].keys())
                    writer.writeheader()
                    writer.writerows(rows)
                code, report = self.check(bom=bom)
                self.assertEqual(code, 1)
                self.assertIn("U14", report)
                self.assertIn("<空>", report)

    def test_unknown_nested_top_level_and_empty_rules(self):
        rules = self.tmp / "rules.yaml"
        for text in ("version: 1\n", RULES.read_text() + "\nconnections: []\n", RULES.read_text().replace("connections:", "connecitons:"),
                     RULES.read_text().replace("expected_net:", "expcted_net:"),
                     "version: 1\npinmux_constraints: [{id: g, designator: U1, swappable_pins: [1, 2]}]"):
            rules.write_text(text)
            self.assertEqual(self.check(rules=rules)[0], 2)

    def test_report_cannot_overwrite_project_or_hardlink(self):
        project = self.tmp / "cube.epro2"
        project.write_bytes(b"original")
        alias = self.tmp / "alias"
        os.link(project, alias)
        for report in (project, alias):
            with patch("pineye.cli.export_project") as export:
                self.assertEqual(self.cli("run", "--project", project, "--rules", RULES,
                                          "--report", report)[0], 2)
                export.assert_not_called()
        self.assertEqual(project.read_bytes(), b"original")

    def test_manifest_report_cannot_overwrite_schematic(self):
        manifest = self.tmp / "cube.eprj3"
        manifest.write_text("{}")
        schematic = self.tmp / "sch" / "p1.esch2"
        with patch("pineye.cli.export_project") as export:
            code, _ = self.cli("run", "--project", manifest, "--rules", RULES, "--report", schematic)
            self.assertEqual(code, 2)
            export.assert_not_called()
        self.assertFalse(schematic.parent.exists())

    def test_output_inside_project_rejected_before_creation(self):
        source = self.tmp / "test.eprj3"
        source.mkdir()
        out = source / "nested"
        with self.assertRaises(ExportError):
            export_project(source, out, sys.executable)
        self.assertFalse(out.exists())

    def test_requested_pcb_failure_cleans_stage_and_only_closes_own_session(self):
        source = self.tmp / "test.epro2"
        source.write_bytes(b"project")
        out = self.tmp / "export"
        def respond(binary, args, timeout):
            if args[0] == "open":
                return {"value": {"sessionId": "owned"}}
            if args[0] == "invoke":
                stage = Path(json.loads(args[args.index("--args") + 1])["outDir"])
                for name in ("netlist.json", "bom.csv"):
                    (stage / name).write_text("sample")
                return {"value": {"pcbExported": False}}
            self.assertEqual(args, ["session", "close", "--session", "owned", "--destroy"])
            return {"value": True}

        with patch("pineye.exporter._run_lceda", side_effect=respond) as runner:
            with self.assertRaises(ExportError):
                export_project(source, out, sys.executable, include_pcb=True)
            self.assertEqual(runner.call_count, 3)
        self.assertEqual(list(out.iterdir()), [])

    def test_invalid_layout_and_stale_pin(self):
        empty = self.tmp / "empty.json"
        empty.write_text("{}")
        code, _ = self.cli("optimize-pins", "--pcb", empty, "--rules", RULES,
                           "--netlist", BASE / "netlist.json")
        self.assertEqual(code, 2)
        layout = json.loads((BASE / "pcb_layout.json").read_text())
        comp = next(c for c in layout["components"] if c["designator"] == "U1")
        next(p for p in comp["pads"] if p["padNumber"] == "1")["net"] = ""
        with self.assertRaisesRegex(ValueError, "U1.1"):
            explore_pin_optimizations(load_rules(RULES), parse_netlist_json(BASE / "netlist.json"), layout)

    def test_no_external_target_locks_occupied_pin(self):
        layout = json.loads((BASE / "pcb_layout.json").read_text())
        for comp in layout["components"]:
            if comp["designator"] != "U1":
                for pad in comp["pads"]:
                    if pad["net"] == "ESP_EN":
                        pad["net"] = ""
        report = explore_pin_optimizations(load_rules(RULES), parse_netlist_json(BASE / "netlist.json"), layout)
        assignments = report.groups[0].assignments
        self.assertEqual(len(assignments), 4)
        self.assertNotIn("1", [a.suggested_pin for a in assignments])
