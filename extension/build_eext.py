#!/usr/bin/env python3
"""将 extension/ 打包为可直接在嘉立创 EDA 专业版导入安装的 .eext 扩展包。"""

from __future__ import annotations

import hashlib
import json
import struct
import zipfile
import zlib
from pathlib import Path

EXT_ROOT = Path(__file__).resolve().parent
DIST_DIR = EXT_ROOT / "dist"


def _ensure_logo_png(path: Path) -> None:
    """若缺少 logo.png，则用标准库生成一张 64x64 蓝色极简图标 PNG。"""
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 64, 64
    rows = []
    for y in range(h):
        row = bytearray([0])  # filter type 0
        for x in range(w):
            dx, dy = x - 31.5, y - 31.5
            r = (dx * dx + dy * dy) ** 0.5
            if r <= 28 and r >= 20:
                row.extend((37, 99, 235, 255))
            elif r < 10:
                row.extend((245, 158, 11, 255))
            elif r < 20:
                row.extend((255, 255, 255, 255))
            else:
                row.extend((0, 0, 0, 0))
        rows.append(bytes(row))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"".join(rows))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    path.write_bytes(png)


def build_eext() -> Path:
    manifest_path = EXT_ROOT / "extension.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _ensure_logo_png(EXT_ROOT / "images" / "logo.png")

    include_dirs = ("js", "iframe", "images")
    files_md5: dict[str, str] = {}
    package_files: list[Path] = []
    for sub in include_dirs:
        sub_dir = EXT_ROOT / sub
        if not sub_dir.is_dir():
            continue
        for p in sorted(sub_dir.rglob("*")):
            if p.is_file():
                rel = "/" + p.relative_to(EXT_ROOT).as_posix()
                files_md5[rel] = hashlib.md5(p.read_bytes()).hexdigest()
                package_files.append(p)

    manifest["files"] = files_md5
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    manifest_path.write_text(manifest_text, encoding="utf-8")

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DIST_DIR / f"{manifest['name']}_v{manifest['version']}.eext"
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("extension.json", manifest_text.encode("utf-8"))
        for p in package_files:
            zf.write(p, arcname=p.relative_to(EXT_ROOT).as_posix())

    return out_path


if __name__ == "__main__":
    artifact = build_eext()
    print(f"Built extension package: {artifact}")
