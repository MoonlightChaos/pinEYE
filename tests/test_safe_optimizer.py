"""在原计量范围内验证约束锁定及真实器件的专用脚保护。"""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pineye.checker import run_checks
from pineye.models import NetPin
from pineye.optimizer import _hard_lock_reason, explore_pin_optimizations
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.rules import (
    ConnectionRule, IOLevelRule, IsolatedNetRule, PinEndpointSpec, PinEyeRuleSet, PinMuxGroup, PowerDomain, SupplyPin,
    ViaHopSpec, load_rules,
)

ROOT = Path(__file__).resolve().parents[1]
CUBE = ROOT / "examples/cube/baseline"


class TestSafeOptimizer(unittest.TestCase):
    def test_cube_reassigned_netlist_passes_all_original_checks(self):
        layout = json.loads((CUBE / "pcb_layout.json").read_text())
        rules = load_rules(ROOT / "rules/cube.pineye.yaml")
        bom = parse_bom_csv(CUBE / "bom.csv")
        netlist = parse_netlist_json(CUBE / "netlist.json")
        self.assertEqual(run_checks(rules, netlist, bom).passed, 14)
        group = explore_pin_optimizations(rules, netlist, layout).groups[0]
        self.assertEqual((group.before.crossings, group.after.crossings), (46, 43))
        new_nets = {a.suggested_pin: a.signal_net for a in group.assignments}
        self.assertEqual(len(new_nets), 5)
        self.assertEqual(new_nets["1"], "ESP_EN")

        raw = json.loads((CUBE / "netlist.json").read_text())
        for component in raw["components"].values():
            if component["props"].get("Designator") == "U1":
                for key, pin in component["pinInfoMap"].items():
                    number = str(pin.get("number") or key)
                    if number in new_nets:
                        pin["net"] = new_nets[number]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "netlist.json"
            path.write_text(json.dumps(raw))
            checked = run_checks(rules, parse_netlist_json(path), bom)
        self.assertEqual((checked.passed, checked.total), (14, 14))

    def test_real_cube_dedicated_pins_with_anonymous_nets_and_aliases(self):
        netlist = parse_netlist_json(CUBE / "netlist.json")
        layout = json.loads((CUBE / "pcb_layout.json").read_text())
        for des, pin, gpio in (
            ("U1", "22", "25"), ("U1", "12", "15"), ("U1", "8", "15"),
            ("U12", "1", "3"), ("U12", "18", "3"), ("U12", "19", "3"), ("U12", "14", "3"),
        ):
            with self.subTest(des=des, pin=pin):
                group = PinMuxGroup("bad", des, "", [pin, gpio])
                rules = PinEyeRuleSet(1, "CUBE", pinmux_constraints=[group])
                result = explore_pin_optimizations(rules, netlist, layout).groups[0]
                self.assertEqual(result.assignments, [])
                self.assertIn("硬锁定", result.skipped_reason)
                self.assertIn(f"{des}.{pin}", result.skipped_reason)
                self.assertIn(netlist.components[des].pins_by_number[pin].name, result.skipped_reason)

    def crossed_fixture(self, count, tmp):
        # 各 U1 引脚面对镜像排列的目标；第 5 脚留空，验证受约束空槽位也受到保护。
        components, layout = {}, {"components": []}
        numbers = [str(i) for i in range(1, count + 1)]
        for des in ("U1", "J1"):
            pins, pads = {}, []
            for i, num in enumerate(numbers, 1):
                net = "" if i == 5 else f"S{i}"
                pins[num] = {"name": f"IO{i}", "number": num, "net": net}
                pads.append({"padNumber": num, "net": net, "x": i if des == "U1" else count-i,
                             "y": 0 if des == "U1" else 10, "layer": 1})
            components[des] = {"props": {"Designator": des}, "pinInfoMap": pins}
            layout["components"].append({"designator": des, "pads": pads})
        path = Path(tmp) / "netlist.json"
        path.write_text(json.dumps({"components": components}))
        rules = PinEyeRuleSet(1, "crossed", pinmux_constraints=[PinMuxGroup("io", "U1", "", numbers)])
        return parse_netlist_json(path), layout, rules

    def test_qualified_supplies_regulator_and_reset_are_not_swappable(self):
        # 合成三线交叉示例，网络名不包含电源信息。
        with tempfile.TemporaryDirectory() as tmp:
            netlist, layout, rules = self.crossed_fixture(3, tmp)
            base = netlist.components["U1"]
            for name in ("VDD_USB_CAP", "VDD_SOC_IN", "NVCC_SD0", "VDDA_ADC_3P3", "VCC_ADC_DAC",
                         "VREG_1V2", "VCC-RF", "VDD12A", "REG_OUT/LDO_OUT", "DCDC_PSWITCH", "POR_B"):
                with self.subTest(name=name):
                    pin = replace(base.pins_by_number["1"], name=name)
                    netlist.components["U1"] = replace(
                        base, pins_by_number={**base.pins_by_number, "1": pin},
                        pins_by_name={**base.pins_by_name, name: [pin]},
                    )
                    group = explore_pin_optimizations(rules, netlist, layout).groups[0]
                    self.assertFalse(group.improved)
                    self.assertEqual(group.assignments, [])
                    self.assertIn(name, group.skipped_reason)

            # 多单元符号另一单元将同一物理脚标成专用脚。
            alias = replace(base.pins_by_number["1"], name="VDD_USB_CAP")
            netlist.components["U1"] = replace(base, pins_by_name={**base.pins_by_name, alias.name: [alias]})
            result = explore_pin_optimizations(rules, netlist, layout).groups[0]
            self.assertIn(alias.name, result.skipped_reason)

    def test_supply_control_nets_on_gpio_remain_swappable(self):
        for net in ("VDD_SOC_EN", "VCC_PLL_LOCK", "VDD_USB_SENSE", "DCDC_PSWITCH", "LCD_RST"):
            with self.subTest(net=net):
                self.assertEqual(_hard_lock_reason(NetPin("U1", "1", "GPIO1", net)), "")

    def test_auto_net_rename_skips_geometry_without_losing_stage_report(self):
        from pineye.scoring import review_placement

        with tempfile.TemporaryDirectory() as tmp:
            _, layout, rules = self.crossed_fixture(3, tmp)
            path = Path(tmp) / "netlist.json"
            raw = json.loads(path.read_text())
            for des in ("U1", "J1"):
                raw["components"][des]["pinInfoMap"]["1"]["net"] = "$1N7"
            path.write_text(json.dumps(raw))
            for comp in layout["components"]:
                comp["pads"][0]["net"] = "$2N8"
                comp["x"], comp["y"] = comp["pads"][0]["x"], comp["pads"][0]["y"]
            report = review_placement(parse_netlist_json(path), layout, rules)
            self.assertEqual(report.summary.error_count, 0)
            group, = report.optimization.groups
            self.assertIn("自动网名不同", group.skipped_reason)
            self.assertFalse(group.assignments)

    def test_duplicate_geometry_does_not_produce_a_swap(self):
        with tempfile.TemporaryDirectory() as tmp:
            for index in (0, 1):
                for duplicate_part in (False, True):
                    with self.subTest(component=index, duplicate_part=duplicate_part):
                        netlist, layout, rules = self.crossed_fixture(3, tmp)
                        comp = layout["components"][index]
                        if duplicate_part:
                            layout["components"].append(comp)
                        else:
                            comp["pads"].append({**comp["pads"][0], "x": 1000})
                        group = explore_pin_optimizations(rules, netlist, layout).groups[0]
                        self.assertIn("位号重复" if duplicate_part else "同号多焊盘", group.skipped_reason)
                        self.assertFalse(group.assignments)

    def test_stacked_ground_pads_outside_measured_flylines_allow_optimization(self):
        with tempfile.TemporaryDirectory() as tmp:
            netlist, layout, rules = self.crossed_fixture(3, tmp)
            ground = {"padNumber": "EP", "net": "GND", "x": 0, "y": 5, "layer": 1}
            layout["components"][0]["pads"].append(ground)
            layout["components"][1]["pads"].extend([ground, {**ground, "x": 3}])
            self.assertTrue(explore_pin_optimizations(rules, netlist, layout).groups[0].improved)

    def test_internal_net_and_unnumbered_target_never_become_free_slots(self):
        with tempfile.TemporaryDirectory() as tmp:
            for count in (5, 10):  # 穷举、贪心两条路径。
                for only_unnumbered in (False, True):
                    with self.subTest(count=count, only_unnumbered=only_unnumbered):
                        netlist, layout, rules = self.crossed_fixture(count, tmp)
                        target = layout["components"][1]["pads"][1]
                        if only_unnumbered:
                            target["padNumber"] = ""
                        else:
                            target["net"] = ""
                        result = explore_pin_optimizations(rules, netlist, layout).groups[0]
                        self.assertTrue(result.improved)
                        self.assertNotIn("2", [a.suggested_pin for a in result.assignments])
                        self.assertNotIn("2", [a.original_pin for a in result.assignments])

    def test_connection_via_isolation_named_pins_and_empty_slot_under_both_algorithms(self):
        # 6 和 9 个未锁定脚分别走全排列和贪心分支。
        with tempfile.TemporaryDirectory() as tmp:
            for count in (11, 14):
                with self.subTest(count=count):
                    netlist, layout, base = self.crossed_fixture(count, tmp)
                    rules = replace(base, connections=[
                        ConnectionRule("a", "", PinEndpointSpec("U1", pin_name="IO1"),
                                       PinEndpointSpec("J1", "1")),
                        ConnectionRule("b", "", PinEndpointSpec("J1", "2"),
                                       PinEndpointSpec("U1", "4"), [ViaHopSpec("U1", "2", "3")]),
                    ], isolated_nets=[
                        IsolatedNetRule("c", "", [PinEndpointSpec("U1", pin_name="IO5"),
                                                  PinEndpointSpec("J1", "4")]),
                    ])
                    result = explore_pin_optimizations(rules, netlist, layout).groups[0]
                    dest = {a.original_pin: a.suggested_pin for a in result.assignments}
                    self.assertEqual([dest[str(i)] for i in range(1, 5)], ["1", "2", "3", "4"])
                    self.assertNotIn("5", dest.values())
                    self.assertEqual(len(set(dest.values())), len(dest))
                    self.assertLess(result.after.crossings, result.before.crossings)

    def test_power_domain_and_io_level_endpoints_are_fixed(self):
        with tempfile.TemporaryDirectory() as tmp:
            netlist, layout, base = self.crossed_fixture(7, tmp)
            rules = replace(base, power_domains=[PowerDomain(
                "rail", "S1", 3.3, [SupplyPin(PinEndpointSpec("U1", pin_name="IO1"), 3, 3.6)])],
                io_levels=[IOLevelRule("io", PinEndpointSpec("U1", "2"), PinEndpointSpec("U1", "3"),
                                       "rail", 3.6, None, None, None, None)])
            result = explore_pin_optimizations(rules, netlist, layout).groups[0]
            dest = {a.original_pin: a.suggested_pin for a in result.assignments}
            self.assertEqual([dest[k] for k in ("1", "2", "3")], ["1", "2", "3"])
            self.assertTrue(result.improved)

    def test_uncertain_named_endpoint_refuses_to_generate_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            netlist, layout, rules = self.crossed_fixture(3, tmp)
            pin_names = netlist.components["U1"].pins_by_name
            pin_names["IO1"].extend(pin_names["IO2"])
            rules = replace(rules, connections=[ConnectionRule(
                "named", "", PinEndpointSpec("U1", pin_name="IO1"), PinEndpointSpec("J1", "1"))])
            with self.assertRaisesRegex(ValueError, "named.*多个匹配"):
                explore_pin_optimizations(rules, netlist, layout)
