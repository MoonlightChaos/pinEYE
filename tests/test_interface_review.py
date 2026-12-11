"""通过 MCP tools/call 验证一次评审只使用一个数据来源。"""
import unittest
from pathlib import Path
from unittest.mock import patch

from pineye.exporter import ExportArtifacts
from pineye.mcp_server import process_jsonrpc_message

BASE = Path(__file__).resolve().parents[1] / "examples/cube/baseline"


def call_tool(name, **arguments):
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    return process_jsonrpc_message(message)["result"]


class TestMCPInputSelection(unittest.TestCase):
    def test_conflicts_rejected_for_all_review_tools_before_export(self):
        files = {key: str(BASE / file) for key, file in (
            ("netlist", "netlist.json"), ("bom", "bom.csv"), ("pcb", "pcb_layout.json"),
        )}
        with patch("pineye.mcp_server.export_project") as project, patch("pineye.mcp_server.export_live_session") as live:
            for tool in ("review_schematic", "review_placement", "pre_fab_signoff", "optimize_bom_cost"):
                for inputs in (
                    dict(files, project="different.epro2"),
                    {"netlist": files["netlist"], "live": True},
                    {"bom": files["bom"], "session_id": "active"},
                    {"project": "archive.epro2", "session_id": "active"},
                ):
                    with self.subTest(tool=tool, inputs=inputs):
                        result = call_tool(tool, **inputs)
                        self.assertTrue(result["isError"])
                        self.assertIn("一个数据来源", result["content"][0]["text"])
            project.assert_not_called()
            live.assert_not_called()

    def test_bad_live_type_and_incomplete_snapshot(self):
        with patch("pineye.mcp_server.export_live_session") as live:
            result = call_tool("review_schematic", live="false")
            self.assertTrue(result["isError"])
            self.assertIn("布尔值", result["content"][0]["text"])
            live.assert_not_called()
        for tool, expected in (("review_schematic", "bom"), ("review_placement", "pcb")):
            result = call_tool(tool, netlist=str(BASE / "netlist.json"))
            self.assertIn(f"缺少 {expected}", result["content"][0]["text"])

    def test_each_valid_source_reads_expected_snapshot(self):
        inputs = {"netlist": str(BASE / "netlist.json"), "bom": str(BASE / "bom.csv")}
        offline = call_tool("optimize_bom_cost", live=False, **inputs)
        self.assertFalse(offline["isError"])
        artifacts = ExportArtifacts(BASE / "netlist.json", BASE / "bom.csv", None, "CUBE", None, None)
        with patch("pineye.mcp_server.export_project", return_value=artifacts) as project:
            copied = call_tool("optimize_bom_cost", project="test.epro2")
            self.assertEqual(copied, offline)
            self.assertEqual(project.call_args.kwargs["project_path"], "test.epro2")
        with patch("pineye.mcp_server.export_live_session", return_value=artifacts) as live:
            active = call_tool("optimize_bom_cost", live=True, session_id="selected")
            self.assertEqual(active, offline)
            self.assertEqual(live.call_args.kwargs["session_id"], "selected")
