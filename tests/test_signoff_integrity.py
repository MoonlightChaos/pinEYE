"""签核输入完整性与官方 IPCB_DrcResult 状态的回归用例。"""

import json
import tempfile
import unittest
from pathlib import Path

from pineye.parsers import ParseError, parse_bom_csv, parse_netlist_json
from pineye.rules import RuleSchemaError, load_rules
from pineye.scoring import pre_fab_signoff, validate_drc_results


BASE = Path(__file__).resolve().parents[1] / "examples" / "cube" / "baseline"


class SignoffIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = parse_netlist_json(BASE / "netlist.json")
        cls.bom = parse_bom_csv(BASE / "bom.csv")
        cls.pcb = json.loads((BASE / "pcb_layout.json").read_text(encoding="utf-8"))

    def test_incomplete_drc_is_not_clean_evidence(self):
        valid = {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": []}
        validate_drc_results([], valid)
        for override in ({"state": "notChecked"}, {"state": "checking"}, {"state": "incomplete"},
                         {"failedItems": 1}, {"totalCount": 1}, {"totalCount": "0"},
                         {"failedItems": False}, {"passed": "false"}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                validate_drc_results([], {**valid, **override})
        for sch, pcb in ((None, []), ([], None)):
            with self.assertRaises(ValueError):
                validate_drc_results(sch, pcb)

    def test_official_failed_pcb_drc_blocks_with_or_without_details(self):
        for violations in ([], [{"explanation": "焊盘间距不足", "globalIndex": "1"}]):
            evidence = {"state": "failed", "failedItems": 0, "violations": violations,
                        "totalCount": len(violations)}
            validate_drc_results([], evidence)
            result = pre_fab_signoff(self.net, self.bom, self.pcb, sch_drc=[], pcb_drc=evidence)
            self.assertEqual("NO_GO", result.verdict)
            if violations:
                self.assertIn("焊盘间距不足", [f.actual for f in result.findings])

    def test_missing_non_whitelisted_bom_reference_blocks(self):
        self.assertIn("R1", self.bom)
        incomplete = {des: row for des, row in self.bom.items() if des != "R1"}
        result = pre_fab_signoff(self.net, incomplete, self.pcb, sch_drc=[], pcb_drc=[])
        self.assertEqual("NO_GO", result.verdict)
        self.assertIn(("R1", "signoff_bom_missing_designator"),
                      [(f.designator, f.rule_id) for f in result.findings])

    def test_duplicate_designator_and_population_conflict_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bom.csv"
            path.write_text("Designator,MPN\nR1,wrong\nR1,allowed\n")
            with self.assertRaisesRegex(ParseError, "R1.*重复"):
                parse_bom_csv(path)
            path.write_text("Designator,Populate,DNP\nU1,yes,yes\n")
            with self.assertRaisesRegex(ParseError, "U1.*冲突"):
                parse_bom_csv(path)
            path.write_text("Designator,Add into BOM,DNP\nU1,yes,yes\n")
            self.assertIs(parse_bom_csv(path)["U1"].populate, False)

    def test_invalid_netlist_cannot_silently_yield_empty_scans(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "netlist.json"
            for components in ({}, {"x": 0}, {"x": {"props": []}},
                               {"x": {"props": {"Designator": "U1"}, "pinInfoMap": ["bad"]}}):
                path.write_text(json.dumps({"components": components}))
                with self.subTest(components=components), self.assertRaises(ParseError):
                    parse_netlist_json(path)

    def test_series_hop_requires_unambiguous_distinct_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            connection = {"id": "series", "from": {"designator": "U1", "pin": "1"},
                          "to": {"designator": "U2", "pin": "1"}}
            for spec in ({"in_pin": 1, "out_pin": 1}, {"pins": [1, 2], "out_pin": 3},
                         {"pins": [1, None]}):
                connection["via"] = [{"designator": "R1", **spec}]
                path.write_text(json.dumps({"version": 1, "connections": [connection]}))
                with self.subTest(spec=spec), self.assertRaises(RuleSchemaError):
                    load_rules(path)
