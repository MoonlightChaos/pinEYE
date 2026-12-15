"""固件静态声明与公开 CUBE 物理端点的回归；所有代码片段均由测试生成。"""

import json
import tempfile
import unittest
from pathlib import Path

from pineye.firmware import compare_firmware
from pineye.parsers import parse_netlist_json


ROOT = Path(__file__).resolve().parents[1]


class TestFirmwareMapping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = parse_netlist_json(ROOT / "examples/cube/baseline/netlist.json")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def source(self, name, text):
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        return path

    def mapping(self, **kwargs):
        return self.source("board.json", json.dumps(kwargs))

    def test_exact_pin_physical_number_wrong_gpio_and_required(self):
        cfg = self.mapping(mcu="U1", pins={"ESP_EN": "PE2", "ESP_RXD": "PE9"}, required=["ESP_TXD"])
        actual = compare_firmware(self.net, [cfg])
        self.assertEqual(actual["summary"], {"passed": 1, "errors": 2, "warnings": 0})
        rows = {r["signal"]: r for r in actual["comparisons"]}
        self.assertEqual((rows["ESP_EN"]["status"], rows["ESP_EN"]["pin"]), ("pass", "1"))
        self.assertEqual((rows["ESP_RXD"]["expected"], rows["ESP_RXD"]["pin"]), ("PE0", "97"))
        self.assertEqual(rows["ESP_TXD"]["status"], "error")

    def test_mixed_supported_declarations_keep_file_and_line_evidence(self):
        header = self.source("main.h", "#ifndef DEMO_MAIN_H\n#define DEMO_MAIN_H\n"
                             "#define ENABLE_Pin GPIO_PIN_2\n#define ENABLE_GPIO_Port GPIOE\n#endif\n")
        cpp = self.source("pins.cpp", "static constexpr int LINK_RX_PIN = PE0;\n")
        ioc = self.source("board.ioc", "PE1.GPIO_Label=LINK_TX\n")
        cfg = self.mapping(mcu="U1", aliases={"ENABLE": "ESP_EN", "LINK_RX": "ESP_RXD", "LINK_TX": "ESP_TXD"})
        result = compare_firmware(self.net, [header, cpp, ioc, cfg])
        self.assertEqual(result["summary"]["passed"], 3)
        rows = {r["signal"]: r for r in result["comparisons"]}
        self.assertIn("main.h:3", rows["ESP_EN"]["source"])
        self.assertIn("pins.cpp:1", rows["ESP_RXD"]["source"])
        self.assertIn("board.ioc:1", rows["ESP_TXD"]["source"])

    def test_dead_branch_cannot_satisfy_required_signal(self):
        src = self.source("dead.h", "#if 0\n#define ESP_EN_PIN PE2\n#endif\n")
        cfg = self.mapping(required=["ESP_EN"])
        result = compare_firmware(self.net, [src, cfg])
        self.assertEqual(result["summary"], {"passed": 0, "errors": 1, "warnings": 0})

    def test_conditional_variants_and_dynamic_expression_are_not_a_verified_match(self):
        hdr = self.source("variants.h", "#if BOARD_REV\n#define ESP_EN_PIN PE2\n#else\n"
                          "#define ESP_EN_PIN PE3\n#endif\n#define ESP_RXD_PIN select_gpio()\n")
        result = compare_firmware(self.net, [hdr])
        self.assertEqual([r["status"] for r in result["comparisons"]], ["warning", "warning"])

    def test_esp_io_symbol_label_and_gpio_number_from_header(self):
        pin = self.net.components["U14"].pins_by_number["6"]
        self.assertEqual(pin.name, "IO15")
        cfg = self.mapping(mcu="U14", aliases={"BOOT_STRAP": pin.net})
        hdr = self.source("esp.h", "#define BOOT_STRAP_PIN GPIO15\n")
        row = compare_firmware(self.net, [hdr, cfg])["comparisons"][0]
        self.assertEqual((row["status"], row["designator"], row["pin"]), ("pass", "U14", "6"))

    def test_comments_are_not_declarations_and_unmapped_net_stays_unknown(self):
        hdr = self.source("notes.h", "/* note\n#define ESP_EN_PIN PE4\n*/\n// #define ESP_TXD_PIN PE3\n"
                          "#define UNRELATED_PIN PE0 // production documentation only\n")
        result = compare_firmware(self.net, [hdr, self.mapping(required=["ESP_EN"])])
        self.assertEqual(result["summary"], {"passed": 0, "errors": 1, "warnings": 1})
        self.assertEqual({r["signal"] for r in result["comparisons"]}, {"ESP_EN", "UNRELATED"})

    def test_invalid_map_or_unrecognized_inputs_raise(self):
        cfg = self.mapping(mcu="U1", pins={"ESP_EN": "1"})
        with self.assertRaises(ValueError):
            compare_firmware(self.net, [cfg])
        cfg = self.mapping(mcu="U1", pins={"ESP_EN": "PE2"})
        with self.assertRaises(ValueError):
            compare_firmware(self.net, [cfg], mcu="U14")
        for name, text in [("duplicate.json", '{"pins":{},"pins":{}}'), ("empty.h", "/* no pins */"),
                           ("binary.elf", "")]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                compare_firmware(self.net, [self.source(name, text)])
