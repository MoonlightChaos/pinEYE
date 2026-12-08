"""CLI 退出码与报告输出单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pineye.cli import EXIT_CHECK_FAILED, EXIT_PASS, EXIT_RUNTIME_ERROR, main
from tests.test_checker import _write_fixture


class TestCli(unittest.TestCase):
    def test_cli_exit_codes_and_report_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_p, bom_p, rules_p = _write_fixture(tmp_dir)
            report_p = tmp_dir / "report.md"

            rc = main(["check", "--netlist", str(net_p), "--bom", str(bom_p), "--rules", str(rules_p), "--report", str(report_p)])
            self.assertEqual(rc, EXIT_PASS)
            self.assertTrue(report_p.is_file())
            self.assertIn("**PASS**", report_p.read_text(encoding="utf-8"))

            net_bad, bom_bad, rules_bad = _write_fixture(tmp_dir, swap_uart=True)
            rc_fail = main(["check", "--netlist", str(net_bad), "--bom", str(bom_bad), "--rules", str(rules_bad)])
            self.assertEqual(rc_fail, EXIT_CHECK_FAILED)

            rc_err = main(["check", "--netlist", "/missing/net.json", "--bom", str(bom_p), "--rules", str(rules_p)])
            self.assertEqual(rc_err, EXIT_RUNTIME_ERROR)

    def test_validate_rules_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, _, rules_p = _write_fixture(Path(tmp))
            self.assertEqual(main(["validate-rules", "--rules", str(rules_p)]), EXIT_PASS)


if __name__ == "__main__":
    unittest.main()
