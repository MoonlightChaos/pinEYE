"""四按钮评审引擎、评分忽略、成本优化、MCP Server、HTTP Bridge 与 .eext 插件回归测试。"""

from __future__ import annotations

import hashlib
import http.client
import json
import tempfile
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

from pineye.cli import main
from pineye.cost import analyze_bom_cost
from pineye.http_bridge import handle_api_request
from pineye.ignores import add_ignore, load_ignores
from pineye.mcp_server import process_jsonrpc_message
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.rules import load_rules
from pineye.scoring import pre_fab_signoff, review_placement, review_schematic

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "examples/cube/baseline"
RULES = ROOT / "rules/cube.pineye.yaml"


class TestV3Features(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_heuristics_red_and_yellow_and_ignore_rules(self) -> None:
        net_path = self.tmp / "net.json"
        net_path.write_text(
            json.dumps(
                {
                    "version": "2.0.0",
                    "projectId": "heur_demo",
                    "components": {
                        "g1": {
                            "props": {"Designator": "U1", "DeviceName": "MCU", "Add into BOM": "yes"},
                            "pinInfoMap": {
                                "1": {"name": "PA9/USART1_TX", "number": "1", "net": "UART_A"},
                                "2": {"name": "PB10/I2C2_SCL", "number": "2", "net": ""},
                                "3": {"name": "PA0", "number": "3", "net": "I2C_SDA"},
                                "4": {"name": "EN", "number": "4", "net": ""},
                                **{str(i): {"name": f"PA{i}", "number": str(i), "net": ""} for i in range(5, 21)},
                            },
                        },
                        "g2": {
                            "props": {"Designator": "U2", "DeviceName": "MOD", "Add into BOM": "yes"},
                            "pinInfoMap": {
                                "1": {"name": "TXD", "number": "1", "net": "UART_A"},
                                "2": {"name": "SDA", "number": "2", "net": "I2C_SDA"},
                            },
                        },
                        "g3": {
                            "props": {"Designator": "C1", "DeviceName": "10uF 6.3V", "Description": "10uF 6.3V X5R", "Add into BOM": "yes"},
                            "pinInfoMap": {
                                "1": {"name": "1", "number": "1", "net": "12V"},
                                "2": {"name": "2", "number": "2", "net": "GND"},
                            },
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        bom_path = self.tmp / "bom.csv"
        bom_path.write_text(
            "No.\tDesignator\tFootprint\tValue\tManufacturer Part\tSupplier Part\n"
            "1\tU1\tLQFP-48\t\tMCU\tC100\n"
            "2\tU2\tSOP-8\t\tMOD\tC200\n"
            "3\tC1\tC0603\t10uF 6.3V\tCAP10U6V3\tC300\n",
            encoding="utf-8",
        )
        net = parse_netlist_json(net_path)
        bom = parse_bom_csv(bom_path)

        res = review_schematic(net, bom)
        self.assertEqual(res.summary.light, "RED")
        rule_ids = {f.rule_id for f in res.findings}
        self.assertIn("heuristic_uart_same_direction", rule_ids)
        self.assertIn("heuristic_voltage_overstress", rule_ids)
        self.assertIn("heuristic_i2c_missing_pullup", rule_ids)
        self.assertIn("heuristic_floating_control_pin", rule_ids)
        self.assertIn("heuristic_unused_hw_peripheral", rule_ids)

        # 红灯不可忽略，黄灯可忽略
        ignores_file = self.tmp / "ignores.json"
        err_item = next(f for f in res.findings if f.severity == "error")
        warn_item = next(f for f in res.findings if f.severity == "warning")
        add_ignore(ignores_file, err_item.finding_key, "尝试忽略红灯")
        add_ignore(ignores_file, warn_item.finding_key, "人工确认")
        res2 = review_schematic(net, bom, ignores=load_ignores(ignores_file))
        self.assertEqual(res2.summary.error_count, res.summary.error_count)
        self.assertEqual(res2.summary.ignored_count, 1)
        self.assertEqual(res2.summary.warning_count, res.summary.warning_count - 1)

    def test_cube_signoff_ignore_turns_green_go(self) -> None:
        net = parse_netlist_json(BASE / "netlist.json")
        bom = parse_bom_csv(BASE / "bom.csv")
        pcb = json.loads((BASE / "pcb_layout.json").read_text(encoding="utf-8"))
        rules = load_rules(RULES)

        res1 = pre_fab_signoff(net, bom, pcb_layout=pcb, rules=rules)
        self.assertEqual(res1.verdict, "CONDITIONAL_GO")
        self.assertEqual(res1.summary.light, "YELLOW")
        self.assertGreater(res1.summary.warning_count, 0)

        ignores_file = self.tmp / "cube_ignores.json"
        for f in res1.findings:
            if f.severity == "warning":
                add_ignore(ignores_file, f.finding_key, "确认")

        without_drc = pre_fab_signoff(net, bom, pcb_layout=pcb, rules=rules, ignores=load_ignores(ignores_file))
        self.assertEqual(without_drc.verdict, "CONDITIONAL_GO")
        res2 = pre_fab_signoff(net, bom, pcb_layout=pcb, rules=rules, ignores=load_ignores(ignores_file),
                               sch_drc=[], pcb_drc={"violations": []})
        self.assertEqual(res2.verdict, "GO")
        self.assertEqual(res2.summary.light, "GREEN")
        self.assertEqual(res2.summary.score, 100)

    def test_cost_optimization_detects_cube_duplicate_100nf_and_extended(self) -> None:
        net = parse_netlist_json(BASE / "netlist.json")
        bom = parse_bom_csv(BASE / "bom.csv")
        report = analyze_bom_cost(net, bom, project_name="CUBE")
        self.assertEqual(report.total_bom_lines, 50)
        self.assertEqual(report.basic_part_lines, 3)
        self.assertEqual(report.extended_part_lines, 44)
        dup_100n = [o for o in report.opportunities if o.category == "duplicate_value" and "100NF" in o.detail]
        self.assertEqual(len(dup_100n), 1)
        ext_opps = [o for o in report.opportunities if o.category == "extended_part"]
        self.assertGreater(len(ext_opps), 10)

    def test_mcp_server_protocol_and_tools(self) -> None:
        init_res = process_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init_res is not None
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "pineye-mcp")

        list_res = process_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert list_res is not None
        names = [t["name"] for t in list_res["result"]["tools"]]
        self.assertEqual(
            names,
            ["review_schematic", "review_placement", "pre_fab_signoff", "optimize_bom_cost", "ignore_warning"],
        )

        call_res = process_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "review_schematic",
                    "arguments": {
                        "netlist": str(BASE / "netlist.json"),
                        "bom": str(BASE / "bom.csv"),
                        "rules": str(RULES),
                    },
                },
            }
        )
        assert call_res is not None
        self.assertFalse(call_res["result"]["isError"])
        self.assertEqual(call_res["result"]["structuredContent"]["summary"]["score"], 95)

    def test_http_bridge_and_eext_package_integrity(self) -> None:
        net_text = (BASE / "netlist.json").read_text(encoding="utf-8")
        bom_text = (BASE / "bom.csv").read_bytes().decode("utf-16")
        pcb_json = json.loads((BASE / "pcb_layout.json").read_text(encoding="utf-8"))

        sch_out = handle_api_request(
            "/api/review-schematic",
            {"netlist": net_text, "bomCsv": bom_text, "rulesYaml": RULES.read_text(encoding="utf-8")},
        )
        self.assertEqual(sch_out["summary"]["score"], 95)

        plc_out = handle_api_request(
            "/api/review-placement",
            {"netlist": net_text, "pcbLayout": pcb_json, "rulesYaml": RULES.read_text(encoding="utf-8")},
        )
        self.assertEqual(plc_out["optimization"]["groups"][0]["after"]["crossings"], 40)

        cost_out = handle_api_request("/api/optimize-cost", {"netlist": net_text, "bomCsv": bom_text})
        self.assertEqual(cost_out["basicPartLines"], 3)

        # 验证 .eext 压缩包完整与 MD5 匹配
        eext_list = list((ROOT / "extension/dist").glob("pineye-assistant_v*.eext"))
        self.assertEqual(len(eext_list), 1)
        eext = eext_list[0]
        with zipfile.ZipFile(eext) as zf:
            manifest = json.loads(zf.read("extension.json").decode("utf-8"))
            self.assertEqual(manifest["entry"], "js/index.js")
            for rel, md5_hex in manifest["files"].items():
                arc = rel.lstrip("/")
                self.assertEqual(hashlib.md5(zf.read(arc)).hexdigest(), md5_hex)

    def test_cli_new_subcommands(self) -> None:
        rep = self.tmp / "signoff.md"
        rc = main(
            [
                "signoff",
                "--netlist",
                str(BASE / "netlist.json"),
                "--bom",
                str(BASE / "bom.csv"),
                "--pcb",
                str(BASE / "pcb_layout.json"),
                "--rules",
                str(RULES),
                "--report",
                str(rep),
            ]
        )
        self.assertEqual(rc, 0)
        self.assertIn("CONDITIONAL_GO", rep.read_text(encoding="utf-8"))

        rc_cost = main(["optimize-cost", "--netlist", str(BASE / "netlist.json"), "--bom", str(BASE / "bom.csv"), "--json"])
        self.assertEqual(rc_cost, 0)


if __name__ == "__main__":
    unittest.main()
