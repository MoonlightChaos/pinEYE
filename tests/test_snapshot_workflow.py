"""从导出到两种签核入口，以及草稿、比较、覆盖率回归。"""
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from pineye import __version__
from pineye.cli import main
from pineye.exporter import ExportArtifacts
from pineye.http_bridge import handle_api_request
from pineye.mcp_server import handle_tool_call
from pineye.optimizer import explore_pin_optimizations
from pineye.parsers import parse_netlist_json, parse_bom_csv
from pineye.rules import load_rules
from pineye.snapshots import FILES, MANIFEST, verify_snapshot, write_manifest

ROOT = Path(__file__).resolve().parents[1]
PULSE = ROOT / "examples/pulse_link/baseline"
CUBE = ROOT / "examples/cube/baseline"
RULES = ROOT / "rules/cube.pineye.yaml"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.folder = self.work / "board"
        shutil.copytree(PULSE, self.folder)
        self.metadata = dict(projectName="Link", projectUuid="abc", edaVersion="test")
        write_manifest(self.folder, list(FILES.values()), self.metadata, "lceda", None)

    def cli(self, code, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = main(list(map(str, args)))
        self.assertEqual(rc, code, err.getvalue() + out.getvalue()[:500])
        return err.getvalue() if code == 2 else out.getvalue()

    def test_manifest_and_both_signoff_interfaces(self):
        self.assertIn("5 个", self.cli(0, "verify-snapshot", self.folder))
        header = verify_snapshot(self.folder)
        self.assertEqual(header["pineyeVersion"], __version__)
        self.assertEqual((header["edaVersion"], header["project"], header["board"]), ("test", "Link", "Pulse Link"))
        data = json.loads(self.cli(0, "signoff", "--snapshot", self.folder, "--rules", PULSE.parent / "rules.yaml",
                                   "--require-go", "--json"))
        mcp = handle_tool_call("pre_fab_signoff", {"snapshot": str(self.folder), "rules": str(PULSE.parent / "rules.yaml")})
        self.assertEqual(data, mcp)
        self.assertEqual(data["verdict"], "GO")
        self.assertEqual(data["evidence"]["pcbDrcCount"], 0)
        self.assertIn("已核验清单", data["evidence"]["snapshot"])
        legacy = json.loads(self.cli(1, "signoff", "--snapshot", CUBE, "--require-go", "--json"))
        self.assertIn("无清单", legacy["evidence"]["snapshot"])
        self.assertIsNone(legacy["evidence"]["schDrcCount"])
        self.assertEqual(legacy["verdict"], "CONDITIONAL_GO")

    def test_tampering_even_when_file_is_not_explicitly_selected(self):
        path = self.folder / "pcb_drc.json"
        path.write_bytes(path.read_bytes() + b" ")
        msg = self.cli(2, "check", "--snapshot", self.folder, "--rules", PULSE.parent / "rules.yaml")
        self.assertIn(path.name, msg)
        with self.assertRaisesRegex(ValueError, path.name):
            handle_tool_call("pre_fab_signoff", {"snapshot": str(self.folder)})
        self.cli(2, "diff", "--before", self.folder, "--after", PULSE)
        path.unlink()
        self.assertIn(path.name, self.cli(2, "verify-snapshot", self.folder))

    def test_reject_unlisted_and_linked_files(self):
        write_manifest(self.folder, ["netlist.json", "bom.csv"], self.metadata, "test", None)
        self.assertIn("清单外", self.cli(2, "verify-snapshot", self.folder))
        write_manifest(self.folder, list(FILES.values()), self.metadata, "test", None)
        link = self.work / "external.json"
        link.symlink_to(self.folder / "netlist.json")
        self.cli(2, "signoff", "--netlist", link, "--bom", PULSE / "bom.csv")
        path = self.folder / "pcb_layout.json"
        path.unlink()
        path.symlink_to(PULSE / path.name)
        self.assertIn(path.name, self.cli(2, "verify-snapshot", self.folder))

    def test_snapshot_paths_cannot_be_mixed_or_overwritten(self):
        self.cli(2, "signoff", "--snapshot", self.folder, "--project", "other.epro2")
        self.cli(2, "signoff", "--snapshot", self.folder, "--include-drc")
        self.cli(2, "signoff", "--netlist", self.folder / "netlist.json", "--bom", PULSE / "bom.csv")
        self.cli(2, "signoff", "--snapshot", self.folder, "--report", self.folder / MANIFEST)
        self.cli(2, "diff", "--before", self.folder, "--after", PULSE, "--report", self.folder / "bom.csv")
        self.cli(0, "verify-snapshot", self.folder)
        args = {key: str(self.folder / FILES[key]) for key in ("netlist", "bom", "pcb")}
        with self.assertRaisesRegex(ValueError, "pcb_drc.json"):
            handle_tool_call("pre_fab_signoff", dict(args, pcb_drc=["unrelated"]))
        with self.assertRaisesRegex(ValueError, "混用"):
            handle_tool_call("pre_fab_signoff", dict(snapshot=str(self.folder), sch_drc=[]))

    def test_one_step_drc_for_project_and_live(self):
        def export(*, out_dir, include_pcb, include_drc, **kwargs):
            self.assertTrue(include_drc and include_pcb)
            dest = Path(out_dir)
            shutil.copytree(self.folder, dest, dirs_exist_ok=True)
            return ExportArtifacts(dest / "netlist.json", dest / "bom.csv", dest / "pcb_layout.json",
                                   "Link", None, None, sch_drc_path=dest / "sch_drc.json",
                                   pcb_drc_path=dest / "pcb_drc.json")
        with patch("pineye.cli.export_project", side_effect=export):
            data = json.loads(self.cli(0, "signoff", "--project", "test.epro2", "--include-drc",
                                       "--rules", PULSE.parent / "rules.yaml", "--require-go", "--json"))
        self.assertEqual(data["verdict"], "GO")
        with patch("pineye.mcp_server.export_live_session", side_effect=export):
            result = handle_tool_call("pre_fab_signoff", dict(session_id="current", include_drc=True,
                                      rules=str(PULSE.parent / "rules.yaml")))
            self.assertEqual(result["verdict"], "GO")
            with self.assertRaises(ValueError):
                handle_tool_call("pre_fab_signoff", dict(live=True, pcb_drc=[]))

    def test_selected_draft_round_trip_and_exclusive_create(self):
        out = self.work / "new.yaml"
        self.cli(0, "draft-rules", "--snapshot", self.folder, "--part", "U2", "--net", "PULSE",
                 "--out", out, "--name", "Demo")
        draft = out.read_bytes()
        data = yaml.safe_load(draft)
        self.assertEqual([i["designators"] for i in data["bom_rules"]], [["U2"]])
        self.assertEqual([c["expected_net"] for c in data["connections"]], ["PULSE"])
        self.assertIn("**PASS**", self.cli(0, "check", "--snapshot", self.folder, "--rules", out))
        self.cli(2, "draft-rules", "--snapshot", self.folder, "--out", out)
        self.assertEqual(draft, out.read_bytes())
        self.cli(2, "draft-rules", "--snapshot", self.folder, "--part", "unknown")
        self.cli(2, "draft-rules", "--snapshot", self.folder, "--net", "unknown")

    def test_bridge_draft_reusable_without_remote_ai(self):
        body = dict(netlist=(PULSE / "netlist.json").read_text(), bomCsv=(PULSE / "bom.csv").read_text())
        draft = handle_api_request("/api/draft-rules", body)
        self.assertEqual(draft["summary"]["bom_rules"], 2)
        data = handle_api_request("/api/pre-fab-signoff", dict(
            body, rulesYaml=draft["rulesYaml"], pcbLayout=(PULSE / "pcb_layout.json").read_text(),
            schDrc=[], pcbDrc=[]))
        self.assertEqual(data["verdict"], "GO")
        self.assertEqual(data["coverage"]["bom"]["covered"], 2)
        self.assertIn("工作台", data["evidence"]["snapshot"])

    def test_coverage_deduplicates_pin_references(self):
        data = json.loads(self.cli(0, "coverage", "--snapshot", CUBE, "--rules", RULES, "--json"))
        self.assertEqual([(data[k]["covered"], data[k]["total"]) for k in ("pins", "nets", "bom")],
                         [(16, 538), (9, 137), (5, 119)])
        self.assertTrue(data["uncovered_interfaces"])
        self.assertIn("设计规则覆盖范围", self.cli(0, "check", "--snapshot", CUBE, "--rules", RULES))

    def test_diff_and_enet_exit_codes(self):
        self.cli(0, "diff", "--before", PULSE, "--after", self.folder, "--fail-on-change")
        path = self.folder / "netlist.json"
        path.write_text(path.read_text().replace('"PULSE"', '"ANOTHER"', 1))
        write_manifest(self.folder, list(FILES.values()), self.metadata, "test", None)
        result = json.loads(self.cli(1, "diff", "--before", PULSE, "--after", self.folder,
                                     "--fail-on-change", "--json"))
        self.assertTrue(result["changes"])
        original = PULSE / "netlist.json"
        self.cli(2, "check-enet", "--netlist", original, "--pcb-netlist", original)
        data = json.loads(self.cli(1, "check-enet", "--netlist", original, "--pcb-netlist", path, "--json"))
        self.assertEqual(data["summary"]["error_count"], 1)
        self.assertIsNone(data.get("verdict"))

    def test_runtime_recheck_rejects_regression_even_if_lock_is_lost(self):
        net = parse_netlist_json(CUBE / "netlist.json")
        bom = parse_bom_csv(CUBE / "bom.csv")
        layout = json.loads((CUBE / "pcb_layout.json").read_text())
        with patch("pineye.optimizer._intent_locked_pins", return_value={"U1": set()}):
            with self.assertRaisesRegex(ValueError, "ch32_to_esp_en"):
                explore_pin_optimizations(load_rules(RULES), net, layout, bom)
        self.assertEqual(net.components["U1"].pins_by_number["1"].net, "ESP_EN")
