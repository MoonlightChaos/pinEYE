"""离线硬件分析使用物理端点、贴装状态和实际走线证据。"""

import json
import unittest
from dataclasses import replace
from pathlib import Path

from pineye.hardware import analyze_hardware
from pineye.hardware_constraints import parse_route_csv
from pineye.models import BomEntry, NetComponent, NetPin, NetlistData
from pineye.parsers import parse_bom_csv, parse_netlist_json


ROOT = Path(__file__).resolve().parents[1]


def board(components):
    net_map, parts, bom, pads = {}, {}, {}, []
    for des, value, pins in components:
        by_num, by_name, local = {}, {}, []
        for i, (name, net, x, y, layer) in enumerate(pins, 1):
            pin = NetPin(des, str(i), name, net)
            by_num[pin.number] = pin
            by_name.setdefault(name, []).append(pin)
            if net:
                net_map.setdefault(net, []).append(pin)
            local.append(dict(padNumber=pin.number, net=net, x=x, y=y, layer=layer))
        parts[des] = NetComponent(des, des, "", "DEMO", "", "", "yes", "yes",
                                  pins_by_number=by_num, pins_by_name=by_name)
        bom[des] = BomEntry(des, "DEMO", value, "", "", "", "", "", populate=True)
        pads.append(dict(designator=des, pads=local))
    return NetlistData("demo", "test", parts, net_map), bom, {"components": pads}


class TestHardwareReview(unittest.TestCase):
    def setUp(self):
        self.net, self.bom, self.pcb = board([
            ("U1", "", [("VDD", "VLOGIC", 0, 0, 1), ("GND", "GND", 5, 0, 1),
                        ("DP", "USB_DP", 0, 10, 1), ("DM", "USB_DM", 0, 20, 1),
                        ("SCL", "I2C1_SCL", 0, 30, 1), ("SDA", "I2C1_SDA", 0, 40, 1)]),
            ("J1", "", [("DP", "USB_DP", 2000, 10, 1), ("DM", "USB_DM", 75, 20, 1),
                        ("SCL", "I2C1_SCL", 100, 30, 1), ("SDA", "I2C1_SDA", 100, 40, 1)]),
            ("C1", "100nF", [("1", "VLOGIC", 10, 0, 1), ("2", "GND", 15, 0, 1)]),
            ("C2", "1 μF", [("1", "VLOGIC", 80, 0, 2), ("2", "GND", 90, 0, 2)]),
            ("C3", "10 nF", [("1", "VLOGIC", 1, 0, 1), ("2", "REF", 1, 1, 1)]),
            ("R1", "0Ω", [("1", "VLOGIC", 5, 0, 1), ("2", "GND", 6, 0, 1)]),
        ])
        self.bom["R1"] = replace(self.bom["R1"], populate=False)
        self.config = {"rails": [{"net": "VLOGIC", "ground": "GND"}], "decoupling": [
            {"designator": "U1", "pin": "1", "max_distance_mil": 10}],
            "differential_pairs": [{"id": "usb", "positive": "USB_DP", "negative": "USB_DM",
                                    "max_skew_mm": 0.2, "max_length_mm": 20}]}

    def review(self):
        return analyze_hardware(self.net, self.bom, self.pcb, self.config)

    def test_modules_require_joint_reference_evidence(self):
        modules = self.review()["modules"]
        i2c = next(m for m in modules if m["kind"] == "i2c")
        self.assertEqual((i2c["designators"], i2c["nets"], i2c["confidence"]),
                         (["J1", "U1"], ["I2C1_SCL", "I2C1_SDA"], "high"))
        self.assertTrue(i2c["evidence"])
        other, bom, _ = board([
            ("U1", "", [("CLK", "I2C1_SCL", 0, 0, 1), ("DATA", "I2C1_SDA", 0, 1, 1)]),
            ("J1", "", [("1", "I2C1_SCL", 0, 0, 1)]), ("J2", "", [("1", "I2C1_SDA", 0, 1, 1)])])
        self.assertNotIn("i2c", {m["kind"] for m in analyze_hardware(other, bom)["modules"]})

    def test_declared_rail_checks_assembly_and_zero_ohm_with_coordinates(self):
        self.config["required_populated"] = ["C2"]
        self.config["rails"][0]["source"] = {"designator": "J1", "pin": "2"}
        self.bom["C2"] = replace(self.bom["C2"], populate=False)
        self.bom["R1"] = replace(self.bom["R1"], populate=True)
        errors = {f["rule_id"]: f for f in self.review()["findings"] if f["severity"] == "error"}
        self.assertEqual(set(errors), {"power_required_dnp", "power_endpoint_net", "power_zero_ohm_to_ground"})
        self.assertEqual((errors["power_endpoint_net"]["x"], errors["power_endpoint_net"]["y"]), (75, 20))
        self.assertEqual((errors["power_zero_ohm_to_ground"]["designator"], errors["power_zero_ohm_to_ground"]["pin"]),
                         ("R1", "1"))

    def test_decoupling_uses_power_pads_return_nets_and_population(self):
        target = self.review()["decoupling"][0]
        self.assertEqual((target["capacitor"], target["status"], target["distance_mil"], target["return_distance_mil"]),
                         ("C1", "measured", 10, 10))
        self.bom["C1"] = replace(self.bom["C1"], populate=False)
        report = self.review()
        target = report["decoupling"][0]
        self.assertEqual((target["capacitor"], target["status"], target["same_layer"]), ("C2", "over_limit", False))
        self.assertIn("decoupling_return_review", {f["rule_id"] for f in report["findings"]})
        self.config["decoupling"][0]["capacitors"] = ["C3"]
        self.assertEqual(self.review()["decoupling"][0]["status"], "no_candidate")

    def test_ground_leg_can_change_capacitor_selection(self):
        self.pcb["components"][2]["pads"][1]["x"] = 1000
        limit = self.config["decoupling"][0]
        limit.update(max_distance_mil=90, max_return_mil=90)
        self.assertEqual(self.review()["decoupling"][0]["capacitor"], "C2")
        limit["capacitors"] = ["C1"]
        report = self.review()
        self.assertEqual(report["decoupling"][0]["status"], "over_limit")
        self.assertIn("decoupling_return_distance", {f["rule_id"] for f in report["findings"]})

    def test_spi_display_and_audio_regulator_topologies(self):
        display_pins = [("SCL", "SCL", 0, 1, 1), ("SDA", "SDA", 0, 2, 1),
                        ("CS", "CS1", 0, 3, 1), ("DC", "CMD", 0, 4, 1)]
        net, bom, _ = board([
            ("LCD1", "", display_pins), ("J1", "", display_pins),
            ("U1", "", [("VIN", "VRAW", 0, 0, 1), ("SW", "SW_A", 0, 1, 1), ("GND", "GND", 0, 2, 1)]),
            ("L1", "", [("1", "SW_A", 0, 0, 1), ("2", "VOUT", 0, 1, 1)]),
            ("U2", "", [("IN", "VRAW", 0, 0, 1), ("OUT", "VA", 0, 1, 1), ("GND", "GND", 0, 2, 1)]),
            ("U3", "", [("BCLK", "AUD_CLK", 0, 0, 1), ("LRCK", "AUD_LR", 0, 1, 1), ("SDOUT", "AUD_D", 0, 2, 1)])])
        net.components["LCD1"] = replace(net.components["LCD1"], description="SPI TFT display")
        net.components["U2"] = replace(net.components["U2"], description="low-dropout linear regulator")
        kinds = {row["kind"] for row in analyze_hardware(net, bom)["modules"]}
        self.assertTrue({"spi_display", "digital_audio", "ldo", "dc_dc"} <= kinds)
        self.assertNotIn("i2c", kinds)

    def test_mismatched_pcb_net_not_used_for_distance_and_no_layout(self):
        self.config["decoupling"][0]["capacitors"] = ["C1"]
        self.pcb["components"][2]["pads"][0]["net"] = "OTHER"
        target = self.review()["decoupling"][0]
        self.assertEqual((target["status"], target["distance_mil"]), ("geometry_unavailable", None))
        report = analyze_hardware(self.net, self.bom, None, self.config)
        self.assertFalse(report["evidence"]["layout"])
        self.assertTrue(all(f["x"] is None for f in report["findings"]))

    def test_pad_separation_never_substitutes_for_routed_lengths(self):
        report = self.review()
        pair = report["differential_pairs"][0]
        self.assertEqual((pair["positive_mm"], pair["skew_mm"], pair["status"]), (None, None, "unverified"))
        self.assertIn("pair_route_evidence", {f["rule_id"] for f in report["findings"]})
        self.config["routes"] = [{"net": "USB_DP", "length_mm": 22}]
        partial = self.review()
        self.assertIsNone(partial["differential_pairs"][0]["skew_mm"])
        self.assertEqual({f["rule_id"] for f in partial["findings"]}, {"route_length", "pair_route_evidence"})

    def test_routed_limits_single_ended_and_diff(self):
        self.config["high_speed"] = [{"net": "I2C1_SCL", "max_length_mm": 3}]
        self.config["routes"] = [{"net": "USB_DP", "length_mm": 10.2}, {"net": "USB_DM", "length_mm": 10.0},
                                 {"net": "I2C1_SCL", "length_mm": 3.1}]
        report = self.review()
        self.assertEqual(report["differential_pairs"][0]["status"], "measured")
        self.assertEqual(report["high_speed"][0]["status"], "over_limit")
        self.config["routes"][0]["length_mm"] = 10.21
        report = self.review()
        self.assertEqual(report["differential_pairs"][0]["skew_mm"], 0.21)
        self.assertIn("pair_skew", {f["rule_id"] for f in report["findings"]})

    def test_auto_pair_and_missing_explicit_member(self):
        report = analyze_hardware(self.net, self.bom)
        self.assertEqual(len(report["differential_pairs"]), 1)
        self.assertFalse(report["differential_pairs"][0]["declared"])
        self.config["differential_pairs"][0]["negative"] = "REMOVED"
        self.assertIn("pair_missing_net", {f["rule_id"] for f in self.review()["findings"]})

    def test_battery_polarity_alone_does_not_define_a_high_speed_pair(self):
        n, bom, _ = board([("J1", "", [("+", "BAT+", 0, 0, 1), ("-", "BAT-", 0, 2, 1)])])
        self.assertEqual(analyze_hardware(n, bom)["differential_pairs"], [])

    def test_csv_units_validation_and_duplicates(self):
        self.assertEqual(parse_route_csv("net,length_mm,source\nUSB_DM,10,PCB1\n"),
                         [{"net": "USB_DM", "length_mm": 10.0, "source": "PCB1"}])
        for invalid in ("net,length_mil\nA,1", "net,length_mm\nA,nan", "net,length_mm\nA,2\nA,3",
                        "net,length_mm\nA,"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_route_csv(invalid)
        for config in ({"route": []}, {"routes": [{"net": "A", "length_mm": True}]},
                       {"decoupling": [{"designator": "U1", "pin": "1", "max_distance_mil": 0}]},
                       {"differential_pairs": [{"id": "bad", "positive": "A", "negative": "A"}]}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                analyze_hardware(self.net, self.bom, constraints=config)

    def test_public_cube_and_pulse_example_configs(self):
        for board_name in ("cube", "pulse_link"):
            folder = ROOT / "examples" / board_name / "baseline"
            name = "pulse" if board_name == "pulse_link" else board_name
            cfg = json.loads((ROOT / f"examples/hardware/{name}_constraints.json").read_text())
            report = analyze_hardware(parse_netlist_json(folder / "netlist.json"), parse_bom_csv(folder / "bom.csv"),
                                      json.loads((folder / "pcb_layout.json").read_text()), cfg)
            self.assertGreater(len(report["modules"]), 0)
            self.assertTrue(report["evidence"]["layout"])
            if name == "cube":
                self.assertIn("crystal", {m["kind"] for m in report["modules"]})
                self.assertTrue(all(row["skew_mm"] is None for row in report["differential_pairs"]))
