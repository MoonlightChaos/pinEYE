"""Package only the named, public regression fixtures for installed offline use."""
import io
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "cube/rules.yaml": "rules/cube.pineye.yaml",
    "cube/constraints.yaml": "examples/hardware/cube_constraints.json",
    "cube/cube.h": "examples/firmware/cube.h",
    "pulse/rules.yaml": "examples/pulse_link/rules.yaml",
    "pulse/variants.yaml": "examples/variants/pulse-link.yaml",
    "fault/pcb_layout.json": "examples/pulse_link/faults/stale_pcb.json",
}
for label, folder in (("cube", "cube"), ("pulse", "pulse_link")):
    for name in ("netlist.json", "bom.csv", "pcb_layout.json", "sch_drc.json", "pcb_drc.json"):
        if label == "cube" and "drc" in name:
            continue
        FILES[f"{label}/{name}"] = f"examples/{folder}/baseline/{name}"

if __name__ == "__main__":
    dest = ROOT / "src/pineye/assets/examples.zip"
    if "--check" in sys.argv:
        with ZipFile(dest) as z:
            if (sorted(z.namelist()) != sorted(FILES)
                    or any(z.read(key) != (ROOT / value).read_bytes() for key, value in FILES.items())):
                raise SystemExit("公开样例已发生变化，请运行 python scripts/bundle_examples.py")
    else:
        buf = io.BytesIO()
        with ZipFile(buf, "w") as z:
            for key, value in sorted(FILES.items()):
                z.writestr(ZipInfo(key), (ROOT / value).read_bytes(), compress_type=ZIP_DEFLATED)
        dest.write_bytes(buf.getvalue())
