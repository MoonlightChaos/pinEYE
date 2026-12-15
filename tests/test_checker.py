"""规则引擎与故障场景单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pineye.checker import run_checks
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.reporter import render_markdown_report
from pineye.rules import load_rules


def _write_fixture(tmp_dir: Path, swap_uart: bool = False, wrong_mpn: bool = False, short_uart: bool = False) -> tuple[Path, Path, Path]:
    net_esp_rx = "ESP_TXD" if swap_uart else "ESP_RXD"
    net_esp_tx = "ESP_RXD" if swap_uart else "ESP_TXD"
    if short_uart:
        net_esp_tx = net_esp_rx

    u14_mpn = "ESP-WROOM-02-FAKE" if wrong_mpn else "ESP-WROOM-02D-N4"
    u14_sp = "C999999" if wrong_mpn else "C529584"

    net_payload = {
        "version": "2.0.0",
        "projectId": "demo",
        "components": {
            "g1": {
                "props": {
                    "Designator": "U1",
                    "FootprintName": "LQFP-100",
                    "Manufacturer Part": "CH32V307VCT6",
                    "Supplier Part": "C2943979",
                    "Add into BOM": "yes",
                },
                "pinInfoMap": {
                    "97": {"name": "PE0", "number": "97", "net": "ESP_RXD"},
                    "98": {"name": "PE1", "number": "98", "net": "ESP_TXD"},
                    "68": {"name": "PA9", "number": "68", "net": "MCU_TX"},
                    "10": {"name": "VSS", "number": "10", "net": "GND"},
                },
            },
            "g2": {
                "props": {
                    "Designator": "U14",
                    "FootprintName": "WIFIM-19P",
                    "Manufacturer Part": u14_mpn,
                    "Supplier Part": u14_sp,
                    "Add into BOM": "yes",
                },
                "pinInfoMap": {
                    "11": {"name": "RXD", "number": "11", "net": net_esp_rx},
                    "12": {"name": "TXD", "number": "12", "net": net_esp_tx},
                },
            },
            "g3": {
                "props": {"Designator": "R25", "FootprintName": "R0402", "Add into BOM": "yes"},
                "pinInfoMap": {
                    "1": {"name": "1", "number": "1", "net": "UART_RX"},
                    "2": {"name": "2", "number": "2", "net": "MCU_TX"},
                },
            },
            "g4": {
                "props": {"Designator": "U12", "FootprintName": "TSSOP-20", "Add into BOM": "yes"},
                "pinInfoMap": {
                    "4": {"name": "PB11", "number": "4", "net": "UART_RX"},
                },
            },
        },
    }
    net_path = tmp_dir / "netlist.json"
    net_path.write_text(json.dumps(net_payload), encoding="utf-8")

    bom_text = (
        "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tManufacturer\tSupplier Part\tSupplier\n"
        "1\t1\tCH32V307\tU1\tLQFP-100\t\tCH32V307VCT6\tWCH\tC2943979\tLCSC\n"
        "3\t1\tSeries\tR25\tR0402\t0R\t\t\t\t\n"
        "4\t1\tMCU\tU12\tTSSOP-20\t\t\t\t\t\n"
        f"2\t1\tESP\tU14\tWIFIM-19P\t\t{u14_mpn}\tESPRESSIF\t{u14_sp}\tLCSC\n"
    )
    bom_path = tmp_dir / "bom.csv"
    bom_path.write_bytes(bom_text.encode("utf-16"))

    rules_text = """
version: 1
project: "TestFixture"
connections:
  - id: uart_tx
    name: "U1 TX -> U14 RXD"
    from: { designator: "U1", pin: "97", pin_name: "PE0" }
    to:   { designator: "U14", pin: "11", pin_name: "RXD" }
    expected_net: "ESP_RXD"
    forbid_nets: ["GND"]
  - id: uart_series
    name: "U1 PA9 -> R25 -> U12 PB11"
    from: { designator: "U1", pin: "68", pin_name: "PA9" }
    via:
      - { designator: "R25", in_pin: "2", out_pin: "1" }
    to:   { designator: "U12", pin: "4", pin_name: "PB11" }
isolated_nets:
  - id: no_short
    name: "RXD 与 TXD 与 GND 隔离"
    endpoints:
      - { designator: "U14", pin: "11" }
      - { designator: "U14", pin: "12" }
      - { designator: "U1", pin: "10" }
bom_rules:
  - id: bom_u14
    name: "ESP 模组白名单"
    designators: ["U14"]
    allowed_mpns: ["ESP-WROOM-02D-N4"]
    allowed_supplier_parts: ["C529584"]
    allowed_footprints: ["WIFIM-19P"]
"""
    rules_path = tmp_dir / "rules.yaml"
    rules_path.write_text(rules_text, encoding="utf-8")
    return net_path, bom_path, rules_path


class TestChecker(unittest.TestCase):
    def test_baseline_passes_and_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net_p, bom_p, rules_p = _write_fixture(Path(tmp))
            r1 = render_markdown_report(run_checks(load_rules(rules_p), parse_netlist_json(net_p), parse_bom_csv(bom_p)))
            r2 = render_markdown_report(run_checks(load_rules(rules_p), parse_netlist_json(net_p), parse_bom_csv(bom_p)))
            self.assertEqual(r1, r2)
            self.assertIn("**PASS**", r1)

    def test_swapped_uart_fails_with_pin_and_designator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net_p, bom_p, rules_p = _write_fixture(Path(tmp), swap_uart=True)
            report = run_checks(load_rules(rules_p), parse_netlist_json(net_p), parse_bom_csv(bom_p))
            self.assertEqual(report.overall_status, "FAIL")
            self.assertEqual(report.failed, 1)
            failed_item = next(f for f in report.findings if f.status == "FAIL")
            self.assertIn("U1", failed_item.designator)
            self.assertIn("U14", failed_item.designator)
            self.assertIn("97", failed_item.pin)

    def test_shorted_signals_caught_by_isolated_nets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net_p, bom_p, rules_p = _write_fixture(Path(tmp), short_uart=True)
            report = run_checks(load_rules(rules_p), parse_netlist_json(net_p), parse_bom_csv(bom_p))
            self.assertEqual(report.overall_status, "FAIL")
            iso_fail = [f for f in report.findings if f.category == "isolated_net" and f.status == "FAIL"]
            self.assertEqual(len(iso_fail), 1)
            self.assertIn("ESP_RXD", iso_fail[0].actual)

    def test_wrong_mpn_same_footprint_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net_p, bom_p, rules_p = _write_fixture(Path(tmp), wrong_mpn=True)
            report = run_checks(load_rules(rules_p), parse_netlist_json(net_p), parse_bom_csv(bom_p))
            self.assertEqual(report.overall_status, "FAIL")
            bom_fail = [f for f in report.findings if f.category == "bom" and f.status == "FAIL"]
            self.assertEqual(len(bom_fail), 1)
            self.assertEqual(bom_fail[0].designator, "U14")
            self.assertIn("ESP-WROOM-02-FAKE", bom_fail[0].actual)

    def test_fail_closed_when_designator_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net_p, bom_p, rules_p = _write_fixture(Path(tmp))
            rules_p.write_text(
                rules_p.read_text(encoding="utf-8") + '\n  - id: missing_ic\n    name: "缺失器件"\n    designators: ["U999"]\n    allowed_mpns: ["FOO"]\n',
                encoding="utf-8",
            )
            report = run_checks(load_rules(rules_p), parse_netlist_json(net_p), parse_bom_csv(bom_p))
            self.assertEqual(report.overall_status, "FAIL")
            missing_fail = [f for f in report.findings if f.designator == "U999"]
            self.assertEqual(missing_fail[0].status, "FAIL")


if __name__ == "__main__":
    unittest.main()
