"""Build the public PinEye 1.0.0 release from named files only."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import stat
import tempfile
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

if __package__:
    from .bundle_examples import FILES as EMBEDDED_EXAMPLES
else:
    from bundle_examples import FILES as EMBEDDED_EXAMPLES


ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.0"
KIT = f"PinEye-{VERSION}"
WHEEL = f"pineye-{VERSION}-py3-none-any.whl"
EEXT = f"pineye-assistant_v{VERSION}.eext"
ASSETS = (f"{KIT}.zip", WHEEL, EEXT, "demo.mp4")

PUBLIC_FILES = (
    "start.sh", "start.ps1", "README.md", "SKILL.md", "ACCEPTANCE.md",
    "docs/install.md", "docs/workbench.md", "docs/hardware.md", "docs/firmware.md", "docs/datasheet.md",
    "docs/signoff.md", "docs/release-1.0.0.md", "docs/demo.mp4", "docs/workbench.png", "docs/risk-map.png",
    "修改说明.md",
    "rules/cube.pineye.yaml", "examples/cube/pcb-swap.svg", "examples/cube/baseline_report.md",
    "examples/cube/pin_optimization_report.md", "examples/cube/acceptance_reports/baseline_pass.md",
    "examples/cube/acceptance_reports/case_a_uart_swapped_fail.md",
    "examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md",
    "examples/regression.json", "scripts/run_acceptance.py", "scripts/run_regression.py",
    "examples/cube/baseline/netlist.json", "examples/cube/baseline/bom.csv",
    "examples/cube/baseline/pcb_layout.json",
    "examples/pulse_link/README.md", "examples/pulse_link/rules.yaml",
    "examples/pulse_link/baseline/netlist.json", "examples/pulse_link/baseline/bom.csv",
    "examples/pulse_link/baseline/pcb_layout.json", "examples/pulse_link/baseline/sch_drc.json",
    "examples/pulse_link/baseline/pcb_drc.json", "examples/pulse_link/faults/stale_pcb.json",
    "examples/pulse_link/faults/five_volt_rules.yaml", "examples/variants/pulse-link.yaml",
    "examples/firmware/cube.h", "examples/firmware/cube-mismatch.json",
    "examples/hardware/cube_constraints.json", "examples/hardware/pulse_constraints.json",
    "examples/hardware/route_format.csv", "examples/datasheet/pulse-demo.pdf",
)
MODULES = (
    "__init__ __main__ ai_client checker cli consistency cost datasheet diff exporter extended_cli "
    "firmware hardware hardware_constraints hardware_topology heuristics http_bridge ignores intent "
    "mcp_server models optimizer parsers reporter rules scoring snapshots variants web_api workbench"
).split()
WHEEL_SOURCES = [f"pineye/{name}.py" for name in MODULES] + [
    "pineye/assets/examples.zip", "pineye/assets/lceda_export.js", "pineye/assets/workbench.html",
]
EXTENSION_FILES = ("extension.json", "js/index.js", "iframe/panel.html", "images/logo.png")


def public_file(root: Path, relative: str) -> Path:
    path = root / relative
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Missing public file or symbolic link: {relative}")
    return path


def check_members(archive: ZipFile, expected: set[str]) -> None:
    names = archive.namelist()
    if len(names) != len(set(names)) or set(names) != expected:
        difference = sorted(set(names) ^ expected)
        raise ValueError(f"Unexpected, missing or duplicate archive members: {difference}")
    if any(stat.S_ISLNK(item.external_attr >> 16) for item in archive.infolist()):
        raise ValueError("Archive contains a symbolic link")


def verify_wheel(root: Path, wheel: Path) -> None:
    if wheel.name != WHEEL or not wheel.is_file() or wheel.is_symlink():
        raise ValueError(f"Expected {WHEEL}")
    dist = f"pineye-{VERSION}.dist-info"
    metadata = {f"{dist}/{name}" for name in ("METADATA", "WHEEL", "RECORD", "top_level.txt", "entry_points.txt")}
    with ZipFile(wheel) as archive:
        if (root / "LICENSE").is_file() and f"{dist}/licenses/LICENSE" in archive.namelist():
            license_path = f"{dist}/licenses/LICENSE"
            metadata.add(license_path)
            if archive.read(license_path) != public_file(root, "LICENSE").read_bytes():
                raise ValueError("Wheel license differs from the source")
        check_members(archive, set(WHEEL_SOURCES) | metadata)
        meta = BytesParser().parsebytes(archive.read(f"{dist}/METADATA"))
        if meta.get("Name") != "pineye" or meta.get("Version") != VERSION:
            raise ValueError("Wheel metadata has the wrong project or version")
        for name in WHEEL_SOURCES:
            if archive.read(name) != public_file(root, f"src/{name}").read_bytes():
                raise ValueError(f"Wheel differs from release sources: {name}")
        with ZipFile(io.BytesIO(archive.read("pineye/assets/examples.zip"))) as examples:
            check_members(examples, set(EMBEDDED_EXAMPLES))
            for name, path in EMBEDDED_EXAMPLES.items():
                if examples.read(name) != public_file(root, path).read_bytes():
                    raise ValueError(f"Wheel includes a stale offline example: {name}")


def verify_extension(root: Path, eext: Path) -> None:
    with ZipFile(eext) as archive:
        check_members(archive, set(EXTENSION_FILES))
        manifest = json.loads(archive.read("extension.json"))
        if manifest.get("name") != "pineye-assistant" or manifest.get("version") != VERSION:
            raise ValueError("EDA extension has the wrong name or version")
        for name in EXTENSION_FILES:
            if archive.read(name) != public_file(root, f"extension/{name}").read_bytes():
                raise ValueError(f"EDA package differs from release sources: {name}")


def digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def package_release(root: Path, wheel: Path, output: Path) -> Path:
    root = root.resolve()
    if output.is_symlink():
        raise ValueError("Select a release output directory without symbolic links")
    output = output.resolve()
    allowed_outputs = {*ASSETS, "SHA256SUMS"}
    if output.exists() and (not output.is_dir() or any(
        p.name not in allowed_outputs or p.is_symlink() or not p.is_file() for p in output.iterdir()
    )):
        raise ValueError(f"Unexpected files in release output directory: {output}")

    files = {path: public_file(root, path) for path in PUBLIC_FILES}
    if (root / "LICENSE").exists():
        files["LICENSE"] = public_file(root, "LICENSE")
    eext_path = f"extension/dist/{EEXT}"
    eext = public_file(root, eext_path)
    verify_wheel(root, wheel)
    verify_extension(root, eext)
    files[WHEEL], files[eext_path] = wheel, eext

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "assets"
        stage.mkdir()
        with ZipFile(stage / ASSETS[0], "w") as archive:
            for name, path in sorted(files.items()):
                entry = ZipInfo(f"{KIT}/{name}")
                entry.create_system = 3
                mode = 0o755 if name == "start.sh" else 0o644
                entry.external_attr = (stat.S_IFREG | mode) << 16
                entry.compress_type = ZIP_STORED if path.suffix in {".whl", ".eext", ".mp4", ".pdf"} else ZIP_DEFLATED
                with path.open("rb") as src, archive.open(entry, "w") as dest:
                    shutil.copyfileobj(src, dest)
        for path in (wheel, eext, files["docs/demo.mp4"]):
            shutil.copyfile(path, stage / path.name)
        sums = "".join(f"{digest(stage / name)}  {name}\n" for name in sorted(ASSETS))
        (stage / "SHA256SUMS").write_bytes(sums.encode("ascii"))
        output.mkdir(exist_ok=True)
        for name in (*ASSETS, "SHA256SUMS"):
            os.replace(stage / name, output / name)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, default=ROOT / "dist/wheels" / WHEEL)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/releases")
    args = parser.parse_args()
    try:
        destination = package_release(ROOT, args.wheel, args.output)
    except (OSError, ValueError, KeyError, BadZipFile) as exc:
        parser.exit(1, f"Release packaging failed: {exc}\n")
    print(destination / ASSETS[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
