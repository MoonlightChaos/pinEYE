"""布局后引脚优化探索模块单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pineye.optimizer import explore_pin_optimizations
from pineye.parsers import parse_netlist_json
from pineye.rules import load_rules


class TestOptimizer(unittest.TestCase):
    def test_untangles_crossed_gpio_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = tmp_dir / "net.json"
            net_path.write_text(
                json.dumps(
                    {
                        "version": "2.0.0",
                        "projectId": "p1",
                        "components": {
                            "g1": {
                                "props": {"Designator": "U1"},
                                "pinInfoMap": {
                                    "1": {"name": "PA0", "number": "1", "net": "SIG_A"},
                                    "2": {"name": "PA1", "number": "2", "net": "SIG_B"},
                                },
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            rules_path = tmp_dir / "rules.yaml"
            rules_path.write_text(
                """
version: 1
project: "OptTest"
pinmux_constraints:
  - id: gpio_swap
    designator: "U1"
    description: "Swappable GPIOs"
    swappable_pins: ["1", "2"]
""",
                encoding="utf-8",
            )
            # U1.1 在左(0,0)却连到右边(100,100), U1.2 在右(100,0)却连到左边(0,100) -> 交叉 1 次
            pcb_data = {
                "pcbName": "PCB1",
                "components": [
                    {
                        "designator": "U1",
                        "pads": [
                            {"padNumber": "1", "net": "SIG_A", "x": 0.0, "y": 0.0, "layer": 1},
                            {"padNumber": "2", "net": "SIG_B", "x": 100.0, "y": 0.0, "layer": 1},
                        ],
                    },
                    {
                        "designator": "J1",
                        "pads": [
                            {"padNumber": "1", "net": "SIG_A", "x": 100.0, "y": 100.0, "layer": 1},
                            {"padNumber": "2", "net": "SIG_B", "x": 0.0, "y": 100.0, "layer": 1},
                        ],
                    },
                ],
            }
            report = explore_pin_optimizations(load_rules(rules_path), parse_netlist_json(net_path), pcb_data)
            self.assertEqual(len(report.groups), 1)
            grp = report.groups[0]
            self.assertTrue(grp.improved)
            self.assertEqual(grp.before.crossings, 1)
            self.assertEqual(grp.after.crossings, 0)
            self.assertLess(grp.after.total_euclidean_mil, grp.before.total_euclidean_mil)

    def test_refuses_swapping_power_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = tmp_dir / "net.json"
            net_path.write_text(
                json.dumps(
                    {
                        "version": "2.0.0",
                        "projectId": "p1",
                        "components": {
                            "g1": {
                                "props": {"Designator": "U1"},
                                "pinInfoMap": {
                                    "1": {"name": "GND", "number": "1", "net": "GND"},
                                    "2": {"name": "PA1", "number": "2", "net": "SIG_B"},
                                },
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            rules_path = tmp_dir / "rules.yaml"
            rules_path.write_text(
                """
version: 1
project: "PowerLockTest"
pinmux_constraints:
  - id: bad_group
    designator: "U1"
    swappable_pins: ["1", "2"]
""",
                encoding="utf-8",
            )
            pcb_data = {
                "pcbName": "PCB1",
                "components": [
                    {
                        "designator": "U1",
                        "pads": [
                            {"padNumber": "1", "net": "GND", "x": 0.0, "y": 0.0, "layer": 1},
                            {"padNumber": "2", "net": "SIG_B", "x": 100.0, "y": 0.0, "layer": 1},
                        ],
                    }
                ],
            }
            report = explore_pin_optimizations(load_rules(rules_path), parse_netlist_json(net_path), pcb_data)
            self.assertFalse(report.groups[0].improved)
            self.assertIn("硬锁定", report.groups[0].skipped_reason)


if __name__ == "__main__":
    unittest.main()
