"""显式供电和数字直连电平规则的解析、判定、资料缺失及覆盖率。"""

import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import yaml

from pineye.checker import run_checks
from pineye.intent import rule_coverage
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.rules import RuleSchemaError, load_rules
from pineye.scoring import pre_fab_signoff


DEMO = Path(__file__).resolve().parents[1] / "examples/pulse_link"


class TestElectricalRules(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.doc = yaml.safe_load((DEMO / "rules.yaml").read_text())
        self.domain = self.doc["power_domains"][0]
        self.io = self.doc["io_levels"][0]
        self.data = json.loads((DEMO / "baseline/netlist.json").read_text())
        self.bom = parse_bom_csv(DEMO / "baseline/bom.csv")

    def parse_rules(self, doc=None):
        path = self.tmp / "rules.yaml"
        path.write_text(yaml.safe_dump(self.doc if doc is None else doc))
        return load_rules(path)

    def parse_netlist(self):
        path = self.tmp / "netlist.json"
        path.write_text(json.dumps(self.data))
        return parse_netlist_json(path)

    def checked(self):
        return run_checks(self.parse_rules(), self.parse_netlist(), self.bom)

    def io_result(self):
        return next(f for f in self.checked().findings if f.category == "io_level")

    def test_inclusive_voltage_limits_and_electrical_only_coverage(self):
        self.doc.pop("connections")
        self.domain["pins"][0].update(min_v=3.3)
        self.domain["pins"][1].update(max_v=3.3)
        self.io.update(max_input_v=3.3, voh_min=2.0, vih_min=2.0, vol_max=0.3, vil_max=0.3)
        rules, net = self.parse_rules(), self.parse_netlist()
        report = run_checks(rules, net, self.bom)
        self.assertEqual((report.total, report.passed, report.warnings, report.failed), (3, 3, 0, 0))
        coverage = rule_coverage(net, self.bom, rules)
        self.assertEqual(coverage["pins"], {"covered": 4, "total": 6, "percent": 66.7})
        self.assertEqual(coverage["nets"]["covered"], 2)
        self.assertEqual(coverage["bom"]["covered"], 0)

    def test_undervoltage_and_overvoltage_are_specific_blocking_findings(self):
        for voltage in (2.99, 3.61):
            with self.subTest(voltage=voltage):
                self.domain["voltage"] = voltage
                failed = [f for f in self.checked().findings if f.status == "FAIL"]
                self.assertEqual({f.rule_id for f in failed}, {"logic_supply", "pulse_level"})
                self.assertEqual({f.designator for f in failed if f.rule_id == "logic_supply"}, {"U1", "U2"})
                for f in failed:
                    self.assertEqual(f.severity, "error")

    def test_weak_high_and_weak_low_outputs_report_independent_mismatches(self):
        self.io.update(voh_min=1.9, vih_min=2.0, vol_max=0.9, vil_max=0.8)
        item = self.io_result()
        self.assertEqual((item.status, item.severity), ("FAIL", "error"))
        self.assertIn("输出高电平下限不足", item.actual)
        self.assertIn("输出低电平上限过高", item.actual)

    def test_open_wrong_or_same_physical_endpoints_fail(self):
        pin = self.data["components"]["receiver"]["pinInfoMap"]["2"]
        for net in ("", "ANOTHER_NET"):
            with self.subTest(net=net):
                pin["net"] = net
                item = self.io_result()
                self.assertEqual((item.status, item.severity), ("FAIL", "error"))
                self.assertIn("需两个直接同网的不同端点", item.actual)
        pin["net"] = "PULSE"
        self.io["to"] = {"designator": "U1", "pin_name": "OUT"}
        self.assertEqual(self.io_result().status, "FAIL")
        self.io["to"] = {"designator": "U2", "pin": "9"}
        self.assertIn("不存在引脚编号", self.io_result().actual)

    def test_connected_io_pins_on_supply_or_ground_do_not_pass(self):
        for net in ("VLOGIC", "GND"):
            with self.subTest(net=net):
                for comp in self.data["components"].values():
                    comp["pinInfoMap"]["2"]["net"] = net
                finding = self.io_result()
                self.assertEqual((finding.status, finding.severity), ("FAIL", "error"))
                self.assertIn(net, finding.actual)

    def test_disconnected_or_missing_driver_supply_invalidates_io_claim(self):
        pins = self.data["components"]["sender"]["pinInfoMap"]
        pins["1"]["net"] = "OTHER_RAIL"
        result = self.io_result()
        self.assertEqual(result.status, "FAIL")
        self.assertIn("logic_supply 供电引脚检查失败", result.actual)
        del pins["1"]
        error = next(f for f in self.checked().findings if f.rule_id == "logic_supply" and f.designator == "U1")
        self.assertIn("不存在引脚编号", error.actual)

    def test_missing_tolerance_conditional_known_unsafe_connection_blocks(self):
        self.io.pop("max_input_v")
        result = self.io_result()
        self.assertEqual((result.status, result.severity), ("FAIL", "warning"))
        self.assertIn("缺少 max_input_v", result.actual)
        pcb = json.loads((DEMO / "baseline/pcb_layout.json").read_text())
        review = pre_fab_signoff(self.parse_netlist(), self.bom, pcb_layout=pcb,
                                 rules=self.parse_rules(), sch_drc=[], pcb_drc=[])
        self.assertEqual(review.verdict, "CONDITIONAL_GO")
        self.data["components"]["receiver"]["pinInfoMap"]["2"]["net"] = ""
        result = self.io_result()
        self.assertEqual((result.status, result.severity), ("FAIL", "error"))

    def test_tolerant_input_and_optional_threshold_reporting(self):
        self.domain["voltage"] = 5
        for pin in self.domain["pins"]:
            pin["max_v"] = 5
        for key in ("voh_min", "vih_min", "vol_max", "vil_max"):
            self.io.pop(key)
        self.assertEqual(self.io_result().status, "FAIL")
        self.io["max_input_v"] = 5
        result = self.io_result()
        self.assertEqual(result.status, "PASS")
        self.assertIn("VOH/VIH 未声明", result.expected)
        self.assertIn("VOL/VIL 未声明", result.expected)

    def test_level_shifter_two_direct_segments_with_independent_domains(self):
        # 所有器件和阈值均为测试数据。转换器高、低两侧有独立供电脚与信号脚。
        del self.doc["connections"]
        comp = self.data["components"]
        comp["sender"]["pinInfoMap"]["1"]["net"] = "VH"
        comp["sender"]["pinInfoMap"]["2"]["net"] = "PULSE_H"
        comp["receiver"]["pinInfoMap"]["2"]["net"] = "PULSE_L"
        comp["translator"] = {"props": {"Designator": "U3"}, "pinInfoMap": {
            "1": {"name": "VCCA", "net": "VH"}, "2": {"name": "A", "net": "PULSE_H"},
            "3": {"name": "VCCB", "net": "VLOGIC"}, "4": {"name": "B", "net": "PULSE_L"}}}
        self.bom["U3"] = replace(self.bom["U1"], designator="U3", manufacturer_part="DEMO-SHIFTER")
        self.domain["pins"] = [self.domain["pins"][1], {"designator": "U3", "pin": "3", "min_v": 3, "max_v": 3.6}]
        self.doc["power_domains"].append({"id": "high", "net": "VH", "voltage": 5, "pins": [
            {"designator": des, "pin": "1", "min_v": 4.5, "max_v": 5.5} for des in ("U1", "U3")]})
        self.io["from"] = {"designator": "U3", "pin": "4"}
        self.doc["io_levels"].append({**self.io, "id": "sensor_to_shifter", "domain": "high",
                                      "from": {"designator": "U1", "pin": "2"},
                                      "to": {"designator": "U3", "pin": "2"}, "max_input_v": 5.5})
        report = self.checked()
        self.assertEqual((report.passed, report.total), (6, 6))

    def test_rule_schema_rejects_invalid_values_references_and_thresholds(self):
        for key, val in (("max_input_v", True), ("max_input_v", "3.6"), ("max_input_v", float("inf")),
                         ("max_input_v", float("nan")), ("domain", "missing"), ("voh_min", 0.1),
                         ("vih_min", 0.7), ("invented", 1), ("from", {"designator": "U9", "pin": "2"}),
                         ("to", {"designator": "U2", "pin": True})):
            with self.subTest(key=key, val=val):
                doc = copy.deepcopy(self.doc)
                doc["io_levels"][0][key] = val
                with self.assertRaises(RuleSchemaError):
                    self.parse_rules(doc)
        del self.io["vol_max"]
        with self.assertRaisesRegex(RuleSchemaError, "同时提供"):
            self.parse_rules()

    def test_ambiguous_domain_ranges_pin_declarations_and_rule_ids(self):
        cases = []
        for fields in ({"min_v": 4}, {"max_v": None}):
            doc = copy.deepcopy(self.doc)
            doc["power_domains"][0]["pins"][0].update(fields)
            cases.append(doc)
        for section in ("power_domains", "io_levels"):
            doc = copy.deepcopy(self.doc)
            doc[section].append(copy.deepcopy(doc[section][0]))
            cases.append(doc)
        doc = copy.deepcopy(self.doc)
        doc["power_domains"][0]["pins"].append(copy.deepcopy(self.domain["pins"][0]))
        cases.append(doc)
        doc = copy.deepcopy(self.doc)
        doc["io_levels"][0]["id"] = doc["connections"][0]["id"]
        cases.append(doc)
        for index, doc in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(RuleSchemaError):
                self.parse_rules(doc)
