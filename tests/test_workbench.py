"""Exercise the local workbench, frozen HTML, CLI, and comparable task evidence."""
import base64
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import yaml

from pineye import __version__
from pineye.cli import main
from pineye.snapshots import FILES, write_manifest
from pineye.web_api import handle_workbench
from pineye.workbench import audit_snapshot, workbench_html

ROOT = Path(__file__).resolve().parents[1]
PULSE = ROOT / "examples/pulse_link/baseline"
RULES = PULSE.parent / "rules.yaml"
CUBE = ROOT / "examples/cube/baseline"
CUBE_RULES = ROOT / "rules/cube.pineye.yaml"


def encoded(data):
    return base64.b64encode(data).decode("ascii")


class EmbeddedReport(HTMLParser):
    """Read the report as a browser raw-text script element."""
    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.payloads = []
        self.scripts = []
        self.current = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            attributes = dict(attrs)
            self.scripts.append(attributes)
            if attributes.get("id") == "embedded":
                self.current = []

    def handle_data(self, text):
        if self.current is not None:
            self.current.append(text)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.payloads.append(json.loads("".join(self.current)))
            self.current = None


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def cli(self, code, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = main([str(arg) for arg in args])
        self.assertEqual(rc, code, stderr.getvalue() + stdout.getvalue()[:300])
        return stdout.getvalue()

    def test_packaged_demo_actions_and_real_upload(self):
        baseline = handle_workbench("/api/workbench", {"demo": "pulse"})
        self.assertEqual(baseline["verdict"], "GO")
        fault = handle_workbench("/api/workbench", {"demo": "fault"})
        self.assertEqual(fault["verdict"], "NO_GO")
        self.assertTrue(any(c["target"] == "U2.2" for c in fault["diff"]["changes"]))
        self.assertTrue(any(f["rule_id"] == "consistency_pcb_pad_net" for f in fault["findings"]))
        cube = handle_workbench("/api/workbench", {"demo": "cube"})
        self.assertTrue(cube["hardware"]["modules"])
        self.assertTrue(cube["firmware"]["comparisons"])
        self.assertTrue(cube["layout"]["components"])
        self.assertIn("U1.1", cube["protectedPins"])

        # The transport preserves the BOM's original encoding; parsing happens
        # in the same engine used by the CLI.
        files = {name: encoded((PULSE / name).read_bytes()) for name in FILES.values()}
        files["bom.csv"] = encoded((PULSE / "bom.csv").read_text(encoding="utf-8").encode("utf-16"))
        body = {"files": files, "rulesYaml": RULES.read_text(encoding="utf-8")}
        with patch("pineye.workbench.task_advice") as advice:
            upload = handle_workbench("/api/workbench", body)
            advice.assert_not_called()
        self.assertEqual(upload["verdict"], "GO")
        self.assertEqual(upload["evidence"]["pcbDrcCount"], 0)
        self.assertEqual(upload["coverage"], baseline["coverage"])
        self.assertEqual(upload["layout"], baseline["layout"])
        view = EmbeddedReport(handle_workbench("/api/report", body))
        self.assertEqual(len(view.payloads), 1)
        self.assertEqual(view.payloads[0]["projectId"], upload["projectId"])
        self.assertEqual(view.payloads[0]["summary"], upload["summary"])

    def test_draft_and_manual_candidates_are_separate_from_approval(self):
        draft = handle_workbench("/api/draft-rules", {"demo": "pulse"})
        rules = yaml.safe_load(draft["rulesYaml"])
        self.assertTrue(rules["connections"])
        self.assertTrue(rules["bom_rules"])

        page = "Supply voltage 3.0 V to 3.6 V"
        document = handle_workbench("/api/datasheet", {"files": {"sample.txt": encoded(page.encode())}})
        match = next(c for c in document["candidates"] if c["quote"] == page)
        self.assertEqual(match["page"], 1)
        self.assertIs(match["approved"], False)
        self.assertFalse(document["aiSummary"])
        with self.assertRaises(ValueError):
            handle_workbench("/api/datasheet", {"files": {}})
        with self.assertRaises(ValueError):
            handle_workbench("/api/workbench", {"demo": "pulse", "files": {"netlist.json": encoded(b"{}")}})

    def test_owned_temporary_eda_project_is_only_used_for_complete_capture(self):
        def capture(*, project_path, out_dir, include_pcb, include_drc):
            self.assertEqual(project_path.read_bytes(), b"fixture")
            self.assertTrue(include_pcb and include_drc)
            for name in FILES.values():
                shutil.copyfile(PULSE / name, Path(out_dir) / name)
        body = {"files": {"sample.epro2": encoded(b"fixture")}, "rulesYaml": RULES.read_text()}
        with patch("pineye.web_api.export_project", side_effect=capture) as exporter:
            data = handle_workbench("/api/workbench", body)
            exporter.assert_called_once()
        self.assertEqual(data["verdict"], "GO")
        self.assertEqual(data["dimensions"]["evidence"]["present"], data["dimensions"]["evidence"]["total"])

    def test_html_round_trip_with_reserved_markup_and_unicode(self):
        source = EmbeddedReport(workbench_html())
        self.assertEqual(source.payloads, [None])
        note = '手册写作 "</ScRiPt><note>α & β</note>"\u2028下一行'
        report = {"ok": True, "projectName": note, "findings": [{"actual": note}]}
        page = workbench_html(report)
        parsed = EmbeddedReport(page)
        self.assertEqual(parsed.payloads, [report])
        self.assertEqual(parsed.scripts, source.scripts)
        self.assertNotIn("<note>", page)
        self.assertFalse(any("src" in attributes for attributes in parsed.scripts))

    def test_recheck_uses_project_variant_and_original_evidence(self):
        board = self.tmp / "board"
        shutil.copytree(PULSE, board)
        layout = board / "pcb_layout.json"
        shutil.copyfile(PULSE.parent / "faults/stale_pcb.json", layout)

        def run(previous=None):
            return audit_snapshot(board, rules_path=RULES, previous=previous)

        first = run()
        task = next(t["id"] for t in first["tasks"] if t["designator"] == "U2" and t["pin"] == "2")

        def status(report):
            return next(t["status"] for t in report["tasks"] if t["id"] == task)

        self.assertEqual(status(first), "open")
        self.assertEqual(status(run(first)), "remaining")
        good = audit_snapshot(PULSE, rules_path=RULES, previous=first)
        self.assertEqual(status(good), "resolved")
        self.assertEqual(status(run(good)), "new")

        for attr, value in (("projectId", "another-board"), ("variant", "another-assembly")):
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                run({**first, attr: value})

        layout.unlink()
        missing = run(first)
        self.assertEqual(status(missing), "unverified")
        still_missing = run(missing)
        self.assertEqual(status(still_missing), "unverified")
        restored = audit_snapshot(PULSE, rules_path=RULES, previous=still_missing)
        self.assertEqual(status(restored), "resolved")

    def test_explicit_route_limit_requires_measurements_for_green_verdict(self):
        path = self.tmp / "constraints.yaml"
        path.write_text("high_speed: [{net: PULSE, max_length_mm: 10}]")
        pending = audit_snapshot(PULSE, rules_path=RULES, constraints=path)
        self.assertEqual(pending["verdict"], "CONDITIONAL_GO")
        self.assertEqual(pending["dimensions"]["health"]["score"], 100)
        data = self.tmp / "routes.csv"
        data.write_text("net,length_mm\nPULSE,9.1\n")
        measured = audit_snapshot(PULSE, rules_path=RULES, constraints=path, routes=data)
        self.assertEqual(measured["verdict"], "GO")

    def test_copied_archive_keeps_board_history_and_drc_scope(self):
        board = self.tmp / "copy"
        shutil.copytree(PULSE, board)
        def refresh(session, pcb_id, previous=None):
            for key, field, value in (("netlist", "projectId", session), ("pcb", "pcbUuid", pcb_id)):
                path = board / FILES[key]
                item = json.loads(path.read_text())
                item[field] = value
                path.write_text(json.dumps(item))
            (board / FILES["sch_drc"]).write_text(json.dumps([
                {"rule": "ATTRMATCHCODE", "type": "warn", "primitives": [{"name": "U1", "sheet": "A"}]}]))
            write_manifest(board, list(FILES.values()), {"projectName": "Pulse", "projectUuid": session},
                           "lceda", "archive-" + session)
            return audit_snapshot(board, rules_path=RULES, previous=previous)
        first = refresh("one", "pcb-a")
        again = refresh("two", "pcb-a", first)
        self.assertEqual([t["status"] for t in again["tasks"]], ["remaining"])
        with self.assertRaises(ValueError):
            refresh("three", "pcb-b", again)

    def test_firmware_task_requires_actual_recheck_of_the_signal(self):
        mapping = self.tmp / "firmware.json"
        def run(pins, previous=None):
            mapping.write_text(json.dumps({"mcu": "U1", "pins": pins}))
            return audit_snapshot(CUBE, rules_path=CUBE_RULES, firmware=[mapping], previous=previous)

        original = run({"ESP_EN": "PE3", "ESP_RXD": "PE0"})
        f = next(f for f in original["findings"] if f["rule_id"] == "firmware_pin_ESP_EN")
        self.assertEqual((f["source"], f["designator"], f["pin"]), ("firmware", "U1", "1"))
        def state(report):
            return next(t["status"] for t in report["tasks"] if t["id"] == f["finding_key"])

        removed = run({"ESP_RXD": "PE0"}, original)
        self.assertEqual(state(removed), "unverified")
        corrected = run({"ESP_EN": "PE2", "ESP_RXD": "PE0"}, removed)
        self.assertEqual(state(corrected), "resolved")

    def test_cli_audit_exit_codes_outputs_and_doctor(self):
        html, result = self.tmp / "pulse.html", self.tmp / "pulse.json"
        self.cli(0, "audit", "--snapshot", PULSE, "--rules", RULES, "--require-go",
                 "--html", html, "--json", "--report", result)
        data = json.loads(result.read_text())
        self.assertEqual(data["verdict"], "GO")
        self.assertEqual(EmbeddedReport(html.read_text()).payloads, [data])
        fault = json.loads(self.cli(1, "audit", "--snapshot", PULSE,
                                    "--rules", PULSE.parent / "faults/five_volt_rules.yaml", "--json"))
        self.assertEqual(fault["verdict"], "NO_GO")
        yellow = json.loads(self.cli(1, "audit", "--snapshot", CUBE, "--rules", CUBE_RULES, "--require-go", "--json"))
        self.assertEqual(yellow["verdict"], "CONDITIONAL_GO")
        with patch("pineye.workbench.shutil.which", return_value=None), patch("pineye.workbench.importlib.util.find_spec", return_value=None):
            diagnostics = json.loads(self.cli(0, "doctor", "--json"))
        self.assertEqual(diagnostics["version"], __version__)
        statuses = {row["title"]: row["status"] for row in diagnostics["checks"]}
        self.assertEqual(statuses["工作台资源"], "pass")
        self.assertEqual(statuses["EDA CLI"], "warning")
        with patch("pineye.workbench.ASSETS", self.tmp):
            missing = json.loads(self.cli(2, "doctor", "--json"))
        self.assertIs(missing["ok"], False)
        self.assertTrue(any(x["status"] == "error" for x in missing["checks"]))


if __name__ == "__main__":
    unittest.main()
