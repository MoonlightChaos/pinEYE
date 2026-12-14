import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pineye.http_bridge import handle_api_request
from pineye.ignores import add_ignore, load_ignores, save_ignores
from pineye.mcp_server import handle_tool_call

BASE = Path(__file__).resolve().parents[1] / "examples/cube/baseline"


class ReviewStorageTests(unittest.TestCase):
    def test_ignore_never_rewrites_a_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "config.json"
            for blob in ((BASE / "netlist.json").read_bytes(), (BASE / "pcb_layout.json").read_bytes(),
                         b'{"version":1,"ignores":{},"components":{}}', b'{"state":"passed"}'):
                target.write_bytes(blob)
                with self.assertRaises(ValueError):
                    handle_tool_call("ignore_warning", {"ignores_file": str(target), "finding_key": "abcdef123456"})
                with self.assertRaises(ValueError):
                    save_ignores(target, {})
                self.assertEqual(target.read_bytes(), blob)

    def test_legacy_entries_and_atomic_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ignore.json"
            target.write_text('{"123456abcdef":"accepted"}', encoding="utf-8")
            add_ignore(target, "aaaaabbbbb00")
            self.assertEqual(load_ignores(target)["123456abcdef"]["reason"], "accepted")
            before = target.read_bytes()
            with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
                add_ignore(target, "000000000000")
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(list(target.parent.iterdir()), [target])

    def test_bad_ai_must_keep_cost_report(self):
        data = {"netlist": (BASE / "netlist.json").read_text(encoding="utf-8"),
                "bomCsv": (BASE / "bom.csv").read_text(encoding="utf-16"), "ignores": {}}
        for url, reply in (("my-model", {}), ("https://example.invalid", []),
                           ("https://example.invalid", {"choices": [{"message": []}]})):
            data["aiConfig"] = {"baseUrl": url, "apiKey": "not-a-real-key"}
            with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(reply).encode())):
                result = handle_api_request("/api/optimize-cost", data)
            self.assertEqual(result["totalBomLines"], 50)
            self.assertIn("已保留", result["aiAdvice"])
            self.assertNotIn("not-a-real-key", result["aiAdvice"])
