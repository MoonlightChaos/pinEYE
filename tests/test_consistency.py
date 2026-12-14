import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pineye.checker import run_checks
from pineye.consistency import compare_enets, review_consistency
from pineye.parsers import ParseError, parse_bom_csv, parse_netlist_json
from pineye.rules import load_rules


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "examples/cube/baseline"


class ConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = parse_netlist_json(BASE / "netlist.json")
        cls.bom = parse_bom_csv(BASE / "bom.csv")
        cls.pcb = json.loads((BASE / "pcb_layout.json").read_text())

    def test_cube_and_stage_without_optional_inputs(self):
        self.assertEqual(review_consistency(self.net, self.bom, self.pcb), [])
        self.assertEqual(review_consistency(self.net, None, self.pcb), [])
        self.assertEqual(review_consistency(self.net, self.bom, None), [])
        missing = review_consistency(self.net, {}, None)
        self.assertIn(("U14", "signoff_bom_missing_designator"),
                      [(f.designator, f.rule_id) for f in missing])

    def test_only_pcb_uart_swap_and_omitted_chip_block(self):
        layout = copy.deepcopy(self.pcb)
        chip = next(c for c in layout["components"] if c["designator"] == "U14")
        pads = {p["padNumber"]: p for p in chip["pads"]}
        pads["11"]["net"], pads["12"]["net"] = pads["12"]["net"], pads["11"]["net"]
        findings = review_consistency(self.net, self.bom, layout)
        self.assertEqual([(i.designator, i.pin, i.ignorable) for i in findings],
                         [("U14", "11", False), ("U14", "12", False)])
        self.assertIn("ESP_RXD", findings[0].expected)
        self.assertIn("ESP_TXD", findings[0].actual)
        layout["components"].remove(chip)
        missing, = review_consistency(self.net, None, layout)
        self.assertEqual((missing.designator, missing.rule_id, missing.severity),
                         ("U14", "consistency_pcb_missing_designator", "error"))

    def test_stacked_pads_and_repeated_board_designators(self):
        layout = copy.deepcopy(self.pcb)
        comp = layout["components"][0]
        pad = copy.copy(comp["pads"][0])
        comp["pads"].append(pad)
        self.assertEqual(review_consistency(self.net, None, layout), [])
        pad["net"] += "_DIFFERENT"
        ambiguous, = review_consistency(self.net, None, layout)
        self.assertEqual((ambiguous.rule_id, ambiguous.severity),
                         ("consistency_pcb_ambiguous_pad", "error"))
        layout["components"].append(comp)
        duplicate, = review_consistency(self.net, None, layout)
        self.assertEqual(duplicate.rule_id, "consistency_pcb_duplicate_designator")

    def test_bom_extra_and_explicit_part_differences(self):
        rows = {**self.bom, "ACC1": replace(self.bom["U14"], designator="ACC1")}
        rows["U14"] = replace(rows["U14"], manufacturer_part="ALT", supplier_part="", footprint="OTHER")
        findings = review_consistency(self.net, rows, None)
        self.assertEqual({(i.rule_id, i.severity) for i in findings}, {
            ("consistency_bom_extra_designator", "warning"), ("consistency_bom_mpn", "warning"),
            ("consistency_bom_footprint", "error"),
        })
        rows["U14"] = replace(rows["U14"], populate=False)
        self.assertEqual(len(review_consistency(self.net, rows, None)), 1)

    def test_schematic_only_part_and_board_only_fixture(self):
        layout = copy.deepcopy(self.pcb)
        chip = next(c for c in layout["components"] if c["designator"] == "U14")
        chip["designator"] = "FID1"
        comps = {**self.net.components,
                 "U14": replace(self.net.components["U14"], convert_to_pcb="no")}
        net = replace(self.net, components=comps)
        item, = review_consistency(net, None, layout)
        self.assertEqual((item.designator, item.severity), ("FID1", "warning"))
        comps["U14"] = replace(comps["U14"], convert_to_pcb="")
        self.assertEqual({(i.designator, i.severity) for i in review_consistency(net, None, layout)},
                         {("FID1", "warning"), ("U14", "warning")})

    def test_series_dnp_names_both_affected_uart_paths(self):
        bom = dict(self.bom)
        for des in ("R24", "R25"):
            bom[des] = replace(bom[des], populate=False)
        report = run_checks(load_rules(ROOT / "rules/cube.pineye.yaml"), self.net, bom)
        failures = [i for i in report.findings if i.status == "FAIL"]
        self.assertEqual({i.designator for i in failures}, {"R24", "R25"})
        self.assertTrue(all(i.severity == "error" and "DNP" in i.actual for i in failures))
        self.assertTrue(all("U1." in i.expected and "U12." in i.expected for i in failures))

    def test_missing_series_part_cannot_pass_directional_check(self):
        bom = dict(self.bom)
        del bom["R25"]
        report = run_checks(load_rules(ROOT / "rules/cube.pineye.yaml"), self.net, bom)
        failure, = [i for i in report.findings if i.status == "FAIL"]
        self.assertEqual((failure.designator, failure.category), ("R25", "connection"))
        self.assertIn("BOM 缺少串联器件", failure.actual)

    def test_bom_mounting_short_flags_and_typo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bom.csv"
            for col, value in (("DNP", "Y"), ("Populate", "N"), ("Mounted", "n")):
                path.write_text(f'Designator,{col},Quantity\n"R24,R25",{value},0\n')
                self.assertIs(parse_bom_csv(path)["R24"].populate, False)
            path.write_text("Designator,Mounted,Quantity\nR25,noo,1\n")
            with self.assertRaisesRegex(ParseError, "R25.*Mounted.*noo"):
                parse_bom_csv(path)
            path.write_text("Designator,Mounted,DNP,Quantity\nR25,Y,Y,1\n")
            with self.assertRaisesRegex(ParseError, "冲突"):
                parse_bom_csv(path)

    def test_bom_quantity_and_legacy_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bom.csv"
            for value in ("", "1", "0", "-2", "2.5", "oops"):
                path.write_text(f'Designator,Quantity\n"R1,R2",{value}\n')
                with self.subTest(value=value), self.assertRaisesRegex(ParseError, "Quantity"):
                    parse_bom_csv(path)
            path.write_text('Designator,DNP,Quantity\n"R1,R2",yes,0\n')
            row = parse_bom_csv(path)["R1"]
            self.assertEqual((row.quantity, row.populate), (0, False))
            path.write_text('Designator,MPN\n"R1,R2",legacy\n')
            self.assertEqual(parse_bom_csv(path)["R2"].quantity, 2)

    def test_enet_auto_names_compare_complete_endpoint_sets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "net.json"
            def load(nets, *, pcb=False):
                components = {
                    des: {"props": {"Designator": des, "Convert to PCB": "yes"},
                          "pinInfoMap": {"1": {"number": 1, "net": net}}}
                    for des, net in zip(("R1", "R2", "R3"), nets)
                }
                path.write_text(json.dumps({"components": components}))
                return parse_netlist_json(path, pcb=pcb)
            sch = load(("$1N1", "$1N1", "GND"))
            self.assertEqual(compare_enets(sch, load(("$5N9", "$5N9", "GND"), pcb=True)), [])
            diff = compare_enets(sch, load(("$5N9", "GND", "$5N9"), pcb=True))
            self.assertEqual({i.designator for i in diff}, {"R1", "R2", "R3"})
            named = compare_enets(sch, load(("$5N9", "$5N9", "AGND"), pcb=True))
            self.assertEqual([(i.designator, i.rule_id) for i in named],
                             [("R3", "consistency_pcb_pad_net")])

    def test_numerical_zero_and_enet_footprint_mapping_are_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "net.json"
            def load(number, net, fp):
                comp = {"props": {"Designator": "U2", "FootprintName": fp},
                        "pinInfoMap": {"pad": {"number": number, "net": net}}}
                path.write_text(json.dumps({"components": {"u": comp}}))
                return parse_netlist_json(path)
            findings = compare_enets(load(0, "GND", "QFP"), load(101, "", "LGA"))
            pad, footprint = findings
            self.assertEqual((pad.pin, pad.rule_id), ("0", "consistency_pcb_missing_pad"))
            self.assertIn("101=<未连接>", pad.actual)
            self.assertEqual(footprint.rule_id, "consistency_pcb_footprint")

    def test_enet_with_missing_pin_evidence_cannot_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pcb.enet"
            comp = {"props": {"Designator": "U1"}, "pinInfoMap": {}}
            path.write_text(json.dumps({"components": {"u": comp}}))
            pcb = parse_netlist_json(path, pcb=True)
            with self.assertRaisesRegex(ValueError, "PCB.*物理脚号"):
                compare_enets(self.net, pcb)
            comp["pinInfoMap"]["1"] = {"number": "1"}
            path.write_text(json.dumps({"components": {"u": comp}}))
            with self.assertRaisesRegex(ParseError, "U1.1.*网络字段"):
                parse_netlist_json(path, pcb=True)

    def test_multiunit_alias_and_conflicting_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "net.json"
            components = {k: {"props": {"Designator": "U1"},
                              "pinInfoMap": {"1": {"number": "1", "name": k, "net": "GND"}}}
                          for k in ("VSS", "GND")}
            path.write_text(json.dumps({"components": components}))
            net = parse_netlist_json(path)
            self.assertEqual(len(net.nets["GND"]), 1)
            self.assertEqual(set(net.components["U1"].pins_by_name), {"GND", "VSS"})
            with self.assertRaisesRegex(ParseError, "PCB.*U1.*重复"):
                parse_netlist_json(path, pcb=True)
            components["VSS"]["pinInfoMap"]["1"]["net"] = "VCC"
            path.write_text(json.dumps({"components": components}))
            with self.assertRaisesRegex(ParseError, r"U1\.1.*网络冲突"):
                parse_netlist_json(path)
