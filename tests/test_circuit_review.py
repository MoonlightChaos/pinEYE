"""硬件启发式与 BOM 物料分类的边界测试。"""
from dataclasses import replace
import unittest

from pineye.cost import analyze_bom_cost
from pineye.heuristics import run_schematic_heuristics
from pineye.models import BomEntry, NetComponent, NetlistData, NetPin


def circuit(parts):
    components = {}
    nets = {}
    for des, pins in parts.items():
        numbers = {}
        for number, (name, net) in enumerate(pins, start=1):
            pin = NetPin(des, str(number), name, net)
            numbers[pin.number] = pin
            if net:
                nets.setdefault(net, []).append(pin)
        components[des] = NetComponent(
            designator=des, unique_id=des, device_name="", footprint_name="", manufacturer_part="",
            supplier_part="", add_into_bom="yes", convert_to_pcb="yes", pins_by_number=numbers,
        )
    return NetlistData("1", "example", components, nets)


def bom_part(des):
    return BomEntry(des, "0603", "100nF", "", "M1", "", "C123", "LCSC")


class TestCircuitReview(unittest.TestCase):
    def test_uart_fanout_and_unidentified_driver(self):
        receivers = {"U2": [("RX", "BUS")], "U3": [("RXD", "BUS")]}
        for third, expected in (({}, True), ({"U1": [("TXD", "BUS")]}, False),
                                ({"J1": [("1", "BUS")]}, False)):
            with self.subTest(third=third):
                findings = run_schematic_heuristics(circuit({**receivers, **third}), {})
                self.assertEqual(any(f.rule_id == "heuristic_uart_same_direction" for f in findings), expected)

    def test_capacitor_voltage_across_both_pins(self):
        ratings = {"C1": replace(bom_part("C1"), value="100nF 6.3V")}
        for n1, n2, severity in (("+12V", "+5V", "error"), ("9V", "5V", None),
                                 ("-5V", "+5V", "error"), ("P3V3", "GND", None),
                                 ("+5V", "GND", "warning"), ("12V", "SW", None),
                                 ("12V_EN", "GND", None)):
            with self.subTest(nets=(n1, n2)):
                findings = run_schematic_heuristics(circuit({"C1": [("1", n1), ("2", n2)]}), ratings)
                self.assertEqual([item.severity for item in findings], [severity] if severity else [])

    def test_supply_aliases_and_ground_pin_on_negative_rail(self):
        for pin, net, rule in [
            ("VCC", "GND_A", "heuristic_power_gnd_short"),
            ("VDD", "USB_GND", "heuristic_power_gnd_short"),
            ("GND", "-5V", "heuristic_gnd_power_short"),
            ("VSS", "+5V_USB", "heuristic_gnd_power_short"),
            ("GND", "USB_5V_EN", None),
            ("VDD", "GND_SENSE", None),
            ("CC", "GND", None),
        ]:
            with self.subTest(pin=pin, net=net):
                findings = run_schematic_heuristics(circuit({"U1": [(pin, net)]}), {})
                self.assertEqual([item.rule_id for item in findings], [rule] if rule else [])

    def test_zero_ohm_link_is_not_an_i2c_pullup(self):
        net = circuit({"U1": [("SDA", "SDA")], "U2": [("SDA", "SDA")],
                       "R1": [("1", "SDA"), ("2", "+5V_USB")]})
        for value in ("0", "0Ω", "0R0", "0.00 ohm", "4.7kΩ"):
            with self.subTest(value=value):
                entries = {"R1": replace(bom_part("R1"), value=value)}
                findings = run_schematic_heuristics(net, entries)
                self.assertEqual(any(i.rule_id == "heuristic_i2c_missing_pullup" for i in findings), value != "4.7kΩ")

    def test_i2c_two_terminal_pullup_must_be_populated_and_connect_to_supply(self):
        bus = {"U1": [("SDA", "I2C_SDA")], "U2": [("SDA", "I2C_SDA")]}
        for other, populate, expected in (("P3V3", True, False), ("+5V", True, False),
                                          ("3V3", False, True), ("3V3", None, True), ("GND", True, True),
                                          ("I2C_SDA_MCU", True, True), ("3V3_EN", True, True)):
            with self.subTest(other=other, populate=populate):
                data = circuit({**bus, "R1": [("1", other), ("2", "I2C_SDA")]})
                entries = {"R1": replace(bom_part("R1"), populate=populate)} if populate is not None else {}
                findings = run_schematic_heuristics(data, entries)
                self.assertEqual(any(i.rule_id == "heuristic_i2c_missing_pullup" for i in findings), expected)

    def test_cost_does_not_group_milliohms_and_megohms(self):
        net = circuit({"R1": [], "R2": []})
        bom = {"R1": replace(bom_part("R1"), value="1mΩ", manufacturer_part="SHUNT"),
               "R2": replace(bom_part("R2"), value="1MΩ", manufacturer_part="HIGH-R")}
        self.assertFalse(any(item.category == "duplicate_value" for item in analyze_bom_cost(net, bom).opportunities))

    def test_cost_class_follows_actual_ordered_part(self):
        net = circuit({"C1": [], "C2": []})
        for des, comp in net.components.items():
            net.components[des] = replace(comp, jlcpcb_part_class="Basic Part", supplier_part="C123")
        bom = {des: bom_part(des) for des in net.components}
        self.assertEqual(analyze_bom_cost(net, bom).basic_part_lines, 1)
        changed = {des: replace(entry, supplier_part="C456") for des, entry in bom.items()}
        self.assertEqual(analyze_bom_cost(net, changed).unknown_class_lines, 1)
        net.components["C2"] = replace(net.components["C2"], jlcpcb_part_class="Extended Part")
        self.assertEqual(analyze_bom_cost(net, bom).unknown_class_lines, 1)

    def test_spi_panel_clock_is_not_a_shared_i2c_bus(self):
        pins = [("SDA", "SDA"), ("SCL", "SCL"), ("CS", "SELECT"), ("DC", "COMMAND")]
        net = circuit({"U1": pins, "U2": pins})
        net.components["U1"] = replace(net.components["U1"], description="SPI TFT")
        self.assertFalse(run_schematic_heuristics(net, {}))
        net.components["U1"] = replace(net.components["U1"], description="I2C TFT")
        self.assertEqual(len(run_schematic_heuristics(net, {})), 2)

    def test_programmable_logic_need_not_use_fixed_peripheral_pins(self):
        pins = [("UART_TX", "DEBUG"), ("IO_1", "CTRL_TXD")] + [("IO", "")] * 14
        net = circuit({"U1": pins})
        self.assertTrue(any(f.rule_id == "heuristic_unused_hw_peripheral" for f in run_schematic_heuristics(net, {})))
        net.components["U1"] = replace(net.components["U1"], description="FPGA")
        self.assertFalse(run_schematic_heuristics(net, {}))
