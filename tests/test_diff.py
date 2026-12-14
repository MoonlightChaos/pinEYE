"""离线快照语义差异及 Markdown 输出测试。"""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from pineye.diff import compare_snapshots, render_diff


CUBE = Path(__file__).resolve().parents[1] / "examples/cube/baseline"


class TestSnapshotDiff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.before = Path(self.tmp.name) / "before"
        self.after = Path(self.tmp.name) / "after"

    def write(self, directory, nets, bom=None, pcb=None, props=None):
        directory.mkdir()
        components = {}
        for designator, pins in nets.items():
            properties = {"Designator": designator}
            properties.update((props or {}).get(designator, {}))
            components[designator] = {"props": properties, "pinInfoMap": {
                str(i): {"number": str(i), "net": net} for i, net in enumerate(pins, 1)
            }}
        (directory / "netlist.json").write_text(json.dumps({"components": components}))
        with (directory / "bom.csv").open("w", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["Designator", "MPN", "LCSC Part", "Package", "DNP", "Value"])
            writer.writerows(bom or [])
        if pcb is not None:
            layout = {"components": [
                {"designator": ref, "pads": [{"padNumber": str(i), "net": net, "x": i, "y": 0, "layer": 1}
                                             for i, net in enumerate(nets, 1)]}
                for ref, nets in pcb.items()
            ]}
            (directory / "pcb_layout.json").write_text(json.dumps(layout))

    def test_only_rename_when_exact_physical_endpoints_match(self):
        old = {"U1": ["$A", "CLK"], "J2": ["$A", "CLK"]}
        new = {"J2": ["DATA", "CLK"], "U1": ["DATA", "CLK"]}
        self.write(self.before, old, pcb=old)
        self.write(self.after, new, pcb=new)
        report = compare_snapshots(self.before, self.after)
        self.assertEqual(report["changes"], [dict(kind="net_renamed", target="$A", before="$A", after="DATA")])
        self.assertTrue(report["summary"]["pcb_compared"])

    def test_same_net_swap_disconnection_and_partial_rename(self):
        self.write(self.before, {"U1": ["A", "B", "Z", "Z", "D", "D"]})
        self.write(self.after, {"U1": ["B", "A", "W", "", "D", ""]})
        changes = compare_snapshots(self.before, self.after)["changes"]
        data = {(c["kind"], c["target"]): (c["before"], c["after"]) for c in changes}
        self.assertEqual(data, {
            ("net_rewired", "A"): (["U1.1"], ["U1.2"]),
            ("net_rewired", "B"): (["U1.2"], ["U1.1"]),
            ("net_rewired", "D"): (["U1.6"], []),
            ("net_added", "W"): (None, ["U1.3"]),
            ("net_removed", "Z"): (["U1.3", "U1.4"], None),
        })
        self.assertEqual(list(data), sorted(data))

    def test_component_bom_mpn_supplier_footprint_and_dnp(self):
        self.write(self.before, {"Q1": [], "D1": []}, [
            ["Q1", "M1", "C1", "SOT", "no", ""], ["D1", "led", "", "", "", ""]],
            props={"Q1": {"Manufacturer Part": "M1", "FootprintName": "SOT"}})
        self.write(self.after, {"Q1": [], "R1": []}, [
            ["Q1", "M2", "C2", "DFN", "yes", ""], ["R1", "", "", "", "", "1k"]],
            props={"Q1": {"Manufacturer Part": "M2", "FootprintName": "DFN"}})
        report = compare_snapshots(self.before, self.after)
        data = {(c["kind"], c["target"]): (c["before"], c["after"]) for c in report["changes"]}
        for kind, target in [("component_added", "R1"), ("component_removed", "D1"), ("bom_added", "R1"),
                             ("bom_removed", "D1"), ("schematic_mpn_changed", "Q1"),
                             ("schematic_footprint_changed", "Q1")]:
            self.assertIn((kind, target), data)
        self.assertEqual(data["bom_supplier_part_changed", "Q1"], ("C1", "C2"))
        self.assertEqual(data["bom_mpn_changed", "Q1"], ("M1", "M2"))
        self.assertEqual(data["bom_footprint_changed", "Q1"], ("SOT", "DFN"))
        self.assertEqual(data["bom_populate_changed", "Q1"], (True, False))
        self.assertIn("不贴装（DNP）", render_diff(report))

    def test_pcb_only_rewire_and_partial_pcb_coverage(self):
        sch = {"U1": ["G", "A"], "J1": ["G", "A"]}
        self.write(self.before, sch, pcb=sch)
        self.write(self.after, sch, pcb={**sch, "U1": ["G", "G"]})
        report = compare_snapshots(self.before, self.after)
        self.assertEqual(report["changes"], [
            {"kind": "pcb_pad_net_changed", "target": "U1.2", "before": ["A"], "after": ["G"]}])
        (self.after / "pcb_layout.json").unlink()
        no_pcb = compare_snapshots(self.before, self.after)
        self.assertFalse(no_pcb["summary"]["pcb_compared"])
        self.assertIn("未比较", render_diff(no_pcb))
        self.assertEqual(no_pcb["changes"], [])

    def test_cube_identical_and_markdown_escaping(self):
        actual = compare_snapshots(CUBE, CUBE)
        self.assertEqual(actual["summary"], {"total": 0, "counts": {}, "pcb_compared": True})
        self.assertIn("共 0 项变化", render_diff(actual))
        self.write(self.before, {"U1": ["OLD"]})
        self.write(self.after, {"U1": ["A|<i>"]})
        rendered = render_diff(compare_snapshots(self.before, self.after))
        self.assertIn("A&#124;&lt;i&gt;", rendered)
