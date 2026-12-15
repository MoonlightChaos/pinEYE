import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pineye.checker import run_checks
from pineye.diff import compare_snapshots, render_diff
from pineye.heuristics import ReviewFinding
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.reporter import stage_review_to_dict
from pineye.rules import load_rules
from pineye.scoring import pre_fab_signoff
from pineye.variants import apply_variant, compare_variants, load_variants, parse_variants

ROOT = Path(__file__).resolve().parents[1]
PULSE = ROOT / "examples/pulse_link/baseline"
CUBE = ROOT / "examples/cube/baseline"


class VariantSignoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = parse_netlist_json(PULSE / "netlist.json")
        cls.bom = parse_bom_csv(PULSE / "bom.csv")
        cls.pcb = json.loads((PULSE / "pcb_layout.json").read_text())
        cls.rules = load_rules(PULSE.parent / "rules.yaml")
        cls.catalog = load_variants(ROOT / "examples/variants/pulse-link.yaml")

    def review(self, **kw):
        options = dict(pcb_layout=self.pcb, rules=self.rules, sch_drc=[], pcb_drc=[])
        options.update(kw)
        return pre_fab_signoff(self.net, options.pop("bom", self.bom), **options)

    def test_variants_check_each_functional_endpoint_and_preserve_master(self):
        full = apply_variant(self.catalog, "full", self.bom, self.net)
        tx = apply_variant(self.catalog, "tx-only", self.bom, self.net)
        self.assertEqual(self.catalog.names, ["full", "tx-only"])
        self.assertEqual(self.review(bom=full).verdict, "GO")
        self.assertEqual(self.review(bom=tx).verdict, "NO_GO")
        self.assertEqual((tx["U2"].quantity, self.bom["U2"].quantity), (0, 1))
        check = run_checks(self.rules, self.net, tx)
        failures = {f.rule_id: f for f in check.findings if f.status == "FAIL"}
        self.assertEqual(set(failures), {"pulse_path", "pulse_level", "logic_supply"})
        self.assertTrue(all("U2" in f.actual and "DNP" in f.actual for f in failures.values()))
        diff = compare_variants(self.catalog, "full", "tx-only", self.bom, self.net)
        self.assertEqual(diff["changes"], [{"designator": "U2", "before": True, "after": False}])
        self.assertEqual(diff["summary"], {"total": 1, "beforeFitted": 2, "afterFitted": 1})
        copper = replace(self.rules, power_domains=[], io_levels=[],
                         connections=[replace(self.rules.connections[0], require_populated=False)])
        self.assertEqual(run_checks(copper, self.net, tx).overall_status, "PASS")
        self.assertEqual(run_checks(self.rules, self.net, {"U1": self.bom["U1"]}).overall_status, "FAIL")

    def test_grouped_bom_can_split_and_restore_individual_population(self):
        n = parse_netlist_json(CUBE / "netlist.json")
        b = parse_bom_csv(CUBE / "bom.csv")
        cfg = parse_variants("version: 1\nvariants: {proto: {dnp: [R25]}, production: {populate: [R25]}}")
        old = b["R25"]
        self.assertGreater(old.quantity, 1)
        tx = apply_variant(cfg, "proto", b, n)
        self.assertEqual((tx["R25"].quantity, tx["R24"].quantity, tx["R24"].raw_designators), (0, 1, "R24"))
        self.assertEqual(b["R25"], old)
        self.assertEqual(apply_variant(cfg, "production", {**b, "R25": tx["R25"]}, n)["R25"].quantity, 1)

    def test_variant_validation_and_required_vs_optional(self):
        for text in ("required: [U1]\noptional: [U1]\nvariants: {a: {}}",
                     "required: [U1]\nvariants: {a: {dnp: [U1]}}",
                     "variants: {a: {dnp: [U1], populate: [U1]}}",
                     "variants: {a: {dnp: [U1, U1]}}",
                     "variants: {a: {}, a: {}}", "optional: [U2]\nvariants: {a: {dnp: [U1]}}"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_variants("version: 1\n" + text)
        for name, bom in (("unknown", self.bom), ("full", {"U1": self.bom["U1"]}),
                          ("full", {**self.bom, "U1": replace(self.bom["U1"], populate=False)})):
            with self.assertRaises(ValueError):
                apply_variant(self.catalog, name, bom, self.net)
        unknown = parse_variants("version: 1\nvariants: {a: {dnp: [R123]}}")
        with self.assertRaisesRegex(ValueError, "R123"):
            apply_variant(unknown, "a", self.bom, self.net)

    def test_drc_approval_follows_primitive_project_and_sheet(self):
        a = {"name": "U1", "sheet": "page1", "primitiveId": "first"}
        b = {"name": "U2", "sheet": "page1", "primitiveId": "second"}
        rule = {"type": "warning", "rule": "ERC", "message": "same"}
        old = self.review(sch_drc=[{**rule, "primitives": [a, b]}])
        ack = {old.findings[0].finding_key: {"reason": "checked U1 and U2 on page1"}}
        self.assertEqual(self.review(sch_drc=[{**rule, "primitives": [b, a]}], ignores=ack).verdict, "GO")
        for changed in ({**b, "name": "U3"}, {**b, "sheet": "page2"}, {**b, "primitiveId": "other"}):
            report = self.review(sch_drc=[{**rule, "primitives": [a, changed]}], ignores=ack)
            self.assertEqual((report.verdict, report.summary.ignored_count), ("CONDITIONAL_GO", 0))
        other = pre_fab_signoff(replace(self.net, project_id="other"), self.bom, self.pcb, self.rules, ack,
                                [{**rule, "primitives": [a, b]}], [])
        self.assertEqual(other.verdict, "CONDITIONAL_GO")
        self.assertFalse(self.review(sch_drc=[rule]).findings[0].ignorable)

    def test_three_dimensions_and_additional_failures(self):
        all_good = self.review()
        self.assertEqual(all_good.dimensions["coverage"]["ruleCount"], 3)
        self.assertEqual(all_good.dimensions["evidence"]["percent"], 100)
        unchecked = self.review(rules=None)
        key = unchecked.findings[0].finding_key
        self.assertEqual(self.review(rules=None, ignores={key: {"reason": "test"}}).verdict, "CONDITIONAL_GO")
        self.assertEqual(unchecked.dimensions["health"]["score"], 100)
        self.assertEqual(unchecked.summary.light, "YELLOW")
        missing = self.review(pcb_drc=None)
        self.assertEqual((missing.dimensions["health"]["score"], missing.dimensions["evidence"]["present"]),
                         (100, 4))
        finding = ReviewFinding("ab" * 6, "external", "test", "signoff", "firmware", "error",
                                "U1", "2", "PA0", "PA2")
        broken = self.review(extra_findings=[finding])
        self.assertEqual((broken.verdict, broken.dimensions["health"]["score"]), ("NO_GO", 80))
        data = stage_review_to_dict(broken)
        self.assertIn("健康度", data["markdown"])
        self.assertEqual(data["dimensions"], broken.dimensions)

    def test_rename_progress_identifies_partial_absent_and_complete_board_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "next"
            shutil.copytree(CUBE, dest)
            p = dest / "netlist.json"
            data = json.loads(p.read_text())
            for comp in data["components"].values():
                for pin in comp["pinInfoMap"].values():
                    if pin["net"] == "ESP_RXD":
                        pin["net"] = "ESP_RX_V2"
            p.write_text(json.dumps(data))
            path = dest / "pcb_layout.json"
            layout = json.loads(path.read_text())
            for count in (0, 1, 2):
                items = [pad for comp in layout["components"] for pad in comp["pads"] if pad["net"] == "ESP_RXD"]
                if count:
                    items[0]["net"] = "ESP_RX_V2"
                path.write_text(json.dumps(layout))
                report = compare_snapshots(CUBE, dest)
                row, = report["renameSync"]
                self.assertEqual((row["matched"], row["total"], len(row["unsynced"])), (count, 2, 2-count))
                if not count:
                    self.assertEqual({p["target"] for p in row["unsynced"]}, {"U1.97", "U14.11"})
                self.assertIn(f"{count}/2", render_diff(report))
            path.unlink()
            self.assertIsNone(compare_snapshots(CUBE, dest)["renameSync"][0]["matched"])
