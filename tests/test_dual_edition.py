"""EasyEDA Pro (easyeda-pro) 与嘉立创 EDA 专业版 (lceda-pro) 双端适配测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pineye.exporter import ExportError, _detect_edition, _resolve_lceda_bin
from pineye.parsers import parse_bom_csv


class TestDualEdition(unittest.TestCase):
    def test_auto_resolve_lceda_or_easyeda_cli(self) -> None:
        def only_easyeda(name: str) -> str | None:
            return "/usr/bin/easyeda-pro" if name == "easyeda-pro" else None

        with patch("pineye.exporter.shutil.which", side_effect=only_easyeda):
            resolved = _resolve_lceda_bin("auto")
            self.assertEqual(resolved, "/usr/bin/easyeda-pro")
            self.assertEqual(_detect_edition(resolved), "easyeda")

        def both_present(name: str) -> str | None:
            return f"/usr/local/bin/{name}"

        with patch("pineye.exporter.shutil.which", side_effect=both_present):
            resolved = _resolve_lceda_bin("auto")
            self.assertEqual(resolved, "/usr/local/bin/lceda-pro")
            self.assertEqual(_detect_edition(resolved), "lceda")

        with patch("pineye.exporter.shutil.which", return_value=None):
            with self.assertRaises(ExportError):
                _resolve_lceda_bin("auto")

    def test_parse_international_bom_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bom_path = Path(tmp) / "easyeda_bom.csv"
            bom_path.write_text(
                "No.\tDesignator\tPackage\tValue\tMPN\tLCSC Part\n"
                "1\tU14\tWIFIM-19P\t2.4GHz\tESP-WROOM-02D-N4\tC529584\n",
                encoding="utf-8",
            )
            entries = parse_bom_csv(bom_path)
            self.assertEqual(entries["U14"].footprint, "WIFIM-19P")
            self.assertEqual(entries["U14"].manufacturer_part, "ESP-WROOM-02D-N4")
            self.assertEqual(entries["U14"].supplier_part, "C529584")


if __name__ == "__main__":
    unittest.main()
