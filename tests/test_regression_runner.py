import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.run_regression import ROOT, main
from pineye.snapshots import write_manifest


class TestRegressionRunner(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.manifest = Path(directory.name) / "regression.json"
        self.inputs = {"rules": str(ROOT / "examples/pulse_link/rules.yaml")}
        for name in ("netlist.json", "bom.csv"):
            self.inputs[name.split(".")[0]] = str(ROOT / "examples/pulse_link/baseline" / name)

    def run_cases(self, cases):
        data = {"version": 1, "projects": [{"id": "demo", "inputs": self.inputs, "cases": cases}]}
        self.manifest.write_text(json.dumps(data))
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(["--manifest", str(self.manifest)])
        return code, output.getvalue()

    @staticmethod
    def baseline(id="correct"):
        return {"id": id, "command": "check", "expect": {"exit": 0, "rule_ids": [], "pass_count": 4}}

    def test_mismatched_rule_ids_continue_running_remaining_cases(self):
        wrong = self.baseline("wrong")
        wrong["expect"]["rule_ids"] = ["wrong_rule"]
        code, output = self.run_cases([wrong, self.baseline()])
        self.assertEqual(code, 1)
        self.assertIn("wrong_rule", output)
        self.assertIn("[PASS] demo/correct", output)
        self.assertIn("1/2", output)

    def test_invalid_fixture_guard_is_input_error(self):
        case = self.baseline("stale")
        case["set_pin_nets"] = [{"designator": "U2", "pin": "2", "from": "OLD", "to": "GND"}]
        code, output = self.run_cases([case, self.baseline()])
        self.assertEqual(code, 2)
        self.assertIn("U2.2=OLD", output)
        self.assertIn("[PASS] demo/correct", output)

    def test_verified_baseline_supports_synthetic_fault_without_changing_sources(self):
        source = self.manifest.parent / "signed"
        source.mkdir()
        for key, filename in (("netlist", "netlist.json"), ("bom", "bom.csv")):
            target = source / filename
            shutil.copyfile(self.inputs[key], target)
            self.inputs[key] = str(target)
        names = ["netlist.json", "bom.csv"]
        write_manifest(source, names, {}, "synthetic", None)
        data = (source / "netlist.json").read_bytes()
        case = self.baseline("fault")
        case["set_pin_nets"] = [{"designator": "U2", "pin": "2", "from": "PULSE", "to": ""}]
        case["expect"] = {"exit": 1, "rule_ids": ["pulse_path", "pulse_level"], "pass_count": 2}
        self.assertEqual(self.run_cases([case])[0], 0)
        self.assertEqual((source / "netlist.json").read_bytes(), data)
        (source / "bom.csv").write_text("Designator\nU9\n")
        self.assertEqual(self.run_cases([case])[0], 2)

    def test_duplicate_cases_unknown_keys_and_wrong_types_are_schema_errors(self):
        for cases in ([self.baseline(), self.baseline()],
                      [{**self.baseline(), "typo": 1}],
                      [{**self.baseline(), "expect": {"exit": False, "rule_ids": [], "pass_count": 4}}],
                      [{**self.baseline(), "command": "unknown"}]):
            with self.subTest(cases=cases):
                code, output = self.run_cases(cases)
                self.assertEqual(code, 2)
                self.assertIn("清单错误", output)

    def test_invalid_json_and_missing_input_report_exit_two(self):
        self.manifest.write_text('{"version":1,"version":1}')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--manifest", str(self.manifest)]), 2)
        self.inputs["bom"] = "missing.csv"
        code, message = self.run_cases([self.baseline()])
        self.assertEqual(code, 2)
        self.assertIn("missing.csv", message)
