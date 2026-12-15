"""手册摘录、人工确认导出与可选模型回包验证，全部使用本地合成数据。"""

import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from pineye.ai_client import AIConfig
from pineye.cli import main
from pineye.datasheet import confirmed_supply, pages_from_file, read_datasheet
from pineye.rules import load_rules


ROOT = Path(__file__).resolve().parents[1]
DEMO_PDF = ROOT / "examples/datasheet/pulse-demo.pdf"
WORK = "VDD supply voltage: 3.0 V to 3.6 V"
THRESHOLD = "VIH logic high: 2.0 V min"


class TestDatasheet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source = self.folder / "demo.txt"
        self.source.write_text(WORK + "\n" + THRESHOLD + "\f\fVDD decoupling: 100 nF\n", encoding="utf-8-sig")
        # 每个用例都替换模型传输函数，即使运行环境已有凭据也不连接外部服务。
        mock = patch("pineye.datasheet.request_ai_advice", side_effect=AssertionError("unexpected AI request"))
        self.ask = mock.start()
        self.addCleanup(mock.stop)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main(["datasheet", str(self.source), *map(str, args)])
        return status, out.getvalue(), err.getvalue()

    def test_text_pages_evidence_and_default_no_ai(self):
        data = read_datasheet(self.source)
        self.assertEqual((data["pages"], data["blankPages"]), (3, [2]))
        self.assertEqual(data["sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual([(r["page"], r["quote"], r["approved"]) for r in data["candidates"]],
                         [(1, WORK, False), (1, THRESHOLD, False), (3, "VDD decoupling: 100 nF", False)])
        self.assertEqual(data["aiVerified"], [])
        self.ask.assert_not_called()

    def test_json_cli_and_confirmed_export_do_not_overwrite_evidence(self):
        original = self.source.read_bytes()
        status, text, _ = self.cli("--json")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(text)["candidates"][0]["page"], 1)
        self.assertEqual(list(self.folder.iterdir()), [self.source])
        dst = self.folder / "rules" / "generated.yaml"
        args = ["--confirm-supply", "1", "U1.1", "VLOGIC", "3.3", "--rule-out", dst]
        self.assertEqual(self.cli(*args)[0], 0)
        domain = load_rules(dst).power_domains[0]
        self.assertEqual((domain.net, domain.voltage), ("VLOGIC", 3.3))
        pin = domain.pins[0]
        self.assertEqual((pin.endpoint.designator, pin.endpoint.pin, pin.min_v, pin.max_v), ("U1", "1", 3.0, 3.6))
        saved = dst.read_bytes()
        self.assertIn(hashlib.sha256(original).hexdigest(), saved.decode())
        self.assertIn(WORK, saved.decode())
        self.assertEqual(self.cli(*args)[0], 2)
        self.assertEqual(dst.read_bytes(), saved)
        self.assertEqual(self.source.read_bytes(), original)

    def test_requires_matching_export_flags_and_valid_physical_endpoint(self):
        for args in (["--rule-out", self.folder / "x.yaml"], ["--confirm-supply", "1", "U2.1", "VDD", "3.3"],
                     ["--confirm-supply", "1", "U2", "VDD", "3.3", "--rule-out", self.folder / "x.yaml"]):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args)[0], 2)
                self.assertFalse((self.folder / "x.yaml").exists())

    def test_voltage_guard_index_kind_singletons_bounds_and_units(self):
        self.source.write_text("\n".join((WORK, THRESHOLD, "Absolute maximum VDD: 2 to 4 V",
                                         "VDD voltage: 3.3 V", "VDD supply voltage: 3000 to 3600 mV")))
        data = read_datasheet(self.source)
        for index, value in (("0", "3.3"), ("6", "3.3"), ("1", "2.99"), ("1", "3.61"), ("1", "NaN"),
                             ("1", "inf"), ("2", "2.0"), ("3", "3.3"), ("4", "3.3"), ("5", "3.3")):
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                confirmed_supply(data, [index, "U1.1", "VDD", value])
        for boundary in ("3.0", "3.6"):
            self.assertIn("power_domains", confirmed_supply(data, ["1", "U1.1", "VDD", boundary]))

    def test_absolute_maximum_table_context_cannot_be_exported_as_operating_voltage(self):
        self.source.write_text("Absolute maximum ratings\nVDD supply voltage 0.2 to 6.0 V\n"
                               "Recommended operating conditions\n" + WORK)
        data = read_datasheet(self.source)
        bad, good = (next(c["index"] for c in data["candidates"] if c["quote"] == quote)
                     for quote in ("VDD supply voltage 0.2 to 6.0 V", WORK))
        dst = self.folder / "supply.yaml"
        self.assertEqual(self.cli("--confirm-supply", str(bad), "U1.1", "VDD", "3.3", "--rule-out", dst)[0], 2)
        self.assertFalse(dst.exists())
        self.assertEqual(self.cli("--confirm-supply", str(good), "U1.1", "VDD", "3.3", "--rule-out", dst)[0], 0)

    def test_rejects_two_distinct_voltage_ranges_in_one_row(self):
        self.source.write_text("Operating supply: VDD1 1.0 to 1.2 V; VDD2 3.0 to 3.6 V")
        with self.assertRaises(ValueError):
            confirmed_supply(read_datasheet(self.source), ["1", "U1.1", "VDD", "1.1"])

    @unittest.skipUnless(shutil.which("pdftotext") or importlib.util.find_spec("pypdf"), "optional PDF extractor")
    def test_public_demo_pdf_with_installed_extractor(self):
        data = read_datasheet(DEMO_PDF)
        self.assertEqual(data["pages"], 2)
        self.assertTrue(any("3.6 V" in r["quote"] and r["page"] == 1 for r in data["candidates"]))
        self.assertTrue(any(r["kind"] == "去耦" and r["page"] == 2 for r in data["candidates"]))

    def test_pdf_fallback_missing_dependency_and_scanned_pages(self):
        pdf = self.folder / "text.pdf"
        pdf.write_bytes(b"%PDF-test")
        fake_reader = types.SimpleNamespace(PdfReader=lambda _: types.SimpleNamespace(pages=[
            types.SimpleNamespace(extract_text=lambda: WORK), types.SimpleNamespace(extract_text=lambda: THRESHOLD)]))
        with patch("pineye.datasheet.shutil.which", return_value=None):
            with patch.dict(sys.modules, {"pypdf": fake_reader}):
                self.assertEqual(pages_from_file(pdf), [WORK, THRESHOLD])
            with patch.dict(sys.modules, {"pypdf": None}), self.assertRaisesRegex(ValueError, "pdftotext|pypdf"):
                pages_from_file(pdf)
        self.source.write_text("\f\n")
        with self.assertRaisesRegex(ValueError, "OCR|文本"):
            pages_from_file(self.source)

    def test_ai_requires_opt_in_credentials_and_one_or_more_excerpts(self):
        with patch.object(AIConfig, "from_env_or_dict", return_value=AIConfig(api_key="fixture")):
            read_datasheet(self.source)
            other = self.folder / "other.txt"
            other.write_text("Overview and legal notices.")
            self.assertFalse(read_datasheet(other, ai=True)["aiVerified"])
        with patch.object(AIConfig, "from_env_or_dict", return_value=AIConfig()):
            self.assertFalse(read_datasheet(self.source, ai=True)["aiVerified"])
        self.ask.assert_not_called()

    def test_cli_ai_sends_only_first_fifty_candidate_excerpts(self):
        body = "Private placeholder outside selected topics.\n" + "\n".join(
            f"VDD supply voltage 3.3 V, fixture {i}" for i in range(55))
        self.source.write_text(body)
        self.ask.side_effect = None
        self.ask.return_value = "[]"
        with patch.object(AIConfig, "from_env_or_dict", return_value=AIConfig(api_key="fixture")):
            status, stdout, _ = self.cli("--ai", "--json")
        self.assertEqual(status, 0)
        self.assertEqual(len(json.loads(stdout)["candidates"]), 55)
        self.ask.assert_called_once()
        excerpt_text = self.ask.call_args.args[1]
        self.assertEqual(len(json.loads(excerpt_text)), 50)
        self.assertNotIn("fixture 54", excerpt_text)
        self.assertNotIn("Private placeholder", excerpt_text)

    def test_truncated_candidate_cannot_be_promoted_to_rule(self):
        self.source.write_text(WORK + " " + ("condition " * 64) + "absolute maximum ratings")
        data = read_datasheet(self.source)
        self.assertTrue(data["candidates"][0]["truncated"])
        with self.assertRaises(ValueError):
            confirmed_supply(data, ["1", "U1.1", "VDD", "3.3"])

    def test_ai_rejects_invented_page_quote_value_and_undeclared_numeric_spec(self):
        ok = {"page": 1, "quote": THRESHOLD, "value": "2.0 V", "review": "请复核这一行的测量条件。"}
        rows = [dict(ok, page=2), dict(ok, page=True), dict(ok, quote=THRESHOLD + " altered"),
                dict(ok, value="0 V"), dict(ok, review="输入允许达到 24 V。"), dict(ok, review="该输入允许24 V。"),
                dict(ok, review="该输入允许24伏。"), dict(ok, review="Input allows 24 volts."), ok]
        self.ask.side_effect = None
        self.ask.return_value = json.dumps(rows, ensure_ascii=False)
        with patch.object(AIConfig, "from_env_or_dict", return_value=AIConfig(api_key="fixture")):
            data = read_datasheet(self.source, ai=True)
        self.ask.assert_called_once()
        excerpts = json.loads(self.ask.call_args.args[1])
        self.assertIn({"page": 1, "quote": THRESHOLD}, excerpts)
        self.assertNotIn("24", data["aiSummary"])
        self.assertTrue(any(item["value"] == "2.0 V" and item["page"] == 1 for item in data["aiVerified"]))
        self.assertTrue(all(item["page"] == 1 and item["quote"] == THRESHOLD and item["value"] == "2.0 V"
                            for item in data["aiVerified"]))
        self.assertTrue(all(not row["approved"] for row in data["candidates"]))

    def test_ai_malformed_or_failed_response_preserves_local_candidates(self):
        base = read_datasheet(self.source)["candidates"]
        self.ask.side_effect = None
        with patch.object(AIConfig, "from_env_or_dict", return_value=AIConfig(api_key="fixture")):
            for reply in ("unstructured", '{"bad":true}', "[AI 增强调用失败，已保留确定性检查结果]"):
                with self.subTest(reply=reply):
                    self.ask.return_value = reply
                    data = read_datasheet(self.source, ai=True)
                    self.assertEqual(data["candidates"], base)
                    self.assertFalse(data["aiVerified"])
                    self.assertTrue(data["aiSummary"])
