"""网表与 BOM 解析器单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pineye.parsers import ParseError, parse_bom_csv, parse_netlist_json


class TestParsers(unittest.TestCase):
    def test_parse_utf16_tab_bom_expands_multi_designators(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bom_path = Path(tmp) / "bom.csv"
            content = (
                "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tManufacturer\tSupplier Part\tSupplier\n"
                "1\t2\t100nF\tC1, C2\tC0402\t100nF\tCL05B104KO5NNNC\tSAMSUNG\tC1525\tLCSC\n"
                "2\t1\tCH32V307VCT6\tU1\tLQFP-100_L14.0-W14.0-P0.50-LS16.0-BL\t\tCH32V307VCT6\tWCH\tC2943979\tLCSC\n"
            )
            bom_path.write_bytes(content.encode("utf-16"))
            entries = parse_bom_csv(bom_path)
            self.assertIn("C1", entries)
            self.assertIn("C2", entries)
            self.assertEqual(entries["C1"].supplier_part, "C1525")
            self.assertEqual(entries["U1"].manufacturer_part, "CH32V307VCT6")
            self.assertEqual(entries["U1"].footprint, "LQFP-100_L14.0-W14.0-P0.50-LS16.0-BL")

    def test_parse_netlist_json_and_merge_multi_unit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net_path = Path(tmp) / "net.json"
            payload = {
                "version": "2.0.0",
                "projectId": "p1",
                "components": {
                    "gge1": {
                        "props": {
                            "Designator": "U1",
                            "DeviceName": "CH32V307VCT6",
                            "FootprintName": "LQFP-100",
                            "Manufacturer Part": "CH32V307VCT6",
                            "Supplier Part": "C2943979",
                            "Add into BOM": "yes",
                        },
                        "pinInfoMap": {
                            "97": {"name": "PE0", "number": "97", "net": "ESP_RXD"},
                        },
                    },
                    "gge2": {
                        "props": {"Designator": "U1"},
                        "pinInfoMap": {
                            "98": {"name": "PE1", "number": "98", "net": "ESP_TXD"},
                        },
                    },
                },
            }
            net_path.write_text(json.dumps(payload), encoding="utf-8")
            net = parse_netlist_json(net_path)
            self.assertIn("U1", net.components)
            u1 = net.components["U1"]
            self.assertEqual(u1.pins_by_number["97"].net, "ESP_RXD")
            self.assertEqual(u1.pins_by_number["98"].net, "ESP_TXD")
            self.assertIn("ESP_RXD", net.nets)

    def test_missing_bom_raises_parse_error(self) -> None:
        with self.assertRaises(ParseError):
            parse_bom_csv("/nonexistent/bom.csv")


if __name__ == "__main__":
    unittest.main()
