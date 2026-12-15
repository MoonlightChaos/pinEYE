"""同批导出文件的清单、校验及离线输入选择。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pineye import __version__

MANIFEST = "pineye.snapshot.json"
FILES = {
    "netlist": "netlist.json",
    "bom": "bom.csv",
    "pcb": "pcb_layout.json",
    "sch_drc": "sch_drc.json",
    "pcb_drc": "pcb_drc.json",
}


def _digest(file: Path) -> str:
    digest = hashlib.sha256()
    with file.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_manifest(stage: Path, names: list[str], metadata: dict, edition: str, source_hash: str | None) -> None:
    layout = {}
    if FILES["pcb"] in names:
        layout = json.loads((stage / FILES["pcb"]).read_text(encoding="utf-8"))
    data = {
        "schema": 1,
        "pineyeVersion": __version__,
        "eda": edition,
        "edaVersion": metadata.get("edaVersion"),
        "project": metadata.get("projectName", ""),
        "projectId": metadata.get("projectUuid", ""),
        "board": layout.get("pcbName", ""),
        "boardId": layout.get("pcbUuid", ""),
        "sourceFingerprint": source_hash,
        "files": {name: _digest(stage / name) for name in names},
    }
    (stage / MANIFEST).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def verify_snapshot(folder: Path, *, required: bool = True) -> dict | None:
    manifest = folder / MANIFEST
    if not manifest.exists() and not manifest.is_symlink() and not required:
        return None
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError(f"缺少有效快照清单 {manifest}")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
        raise ValueError(f"不支持的快照清单格式 {manifest}")
    hashes = data.get("files")
    if not isinstance(hashes, dict) or not {"netlist.json", "bom.csv"} <= hashes.keys():
        raise ValueError("清单缺少网表或 BOM")
    if hashes.keys() - set(FILES.values()):
        raise ValueError("快照清单包含未知文件")
    if {"sch_drc.json", "pcb_drc.json"} & hashes.keys() and set(hashes) != set(FILES.values()):
        raise ValueError("DRC 快照清单必须包含布局和两端检查结果")
    for name in FILES.values():
        path = folder / name
        if name not in hashes:
            if path.exists() or path.is_symlink():
                raise ValueError(f"发现清单外的快照文件 {name}，请检查是否混版")
        elif path.is_symlink() or not path.is_file() or _digest(path) != hashes[name]:
            raise ValueError(f"快照文件缺失或内容不匹配 {name}，请重新导出同一版本")
    return data


def verify_inputs(paths: dict[str, str | Path | None]) -> dict | None:
    """检测显式选择文件时的混版。旧快照保留分散文件的兼容入口。"""
    selected = {key: Path(value).absolute() for key, value in paths.items() if value}
    folders = {path.parent.resolve() for path in selected.values()}
    # 即使通过外部目录的符号链接选择已登记文件，也不能绕开清单核验。
    folders.update(path.resolve().parent for path in selected.values() if path.is_symlink())
    manifests = [folder for folder in folders if (folder / MANIFEST).exists() or (folder / MANIFEST).is_symlink()]
    if not manifests:
        return None
    folder = manifests[0]
    if len(folders) != 1:
        raise ValueError("清单快照不能混用其他目录的输入 " + ", ".join(str(v) for v in selected.values()))
    data = verify_snapshot(folder)
    for key, path in selected.items():
        if path.name != FILES[key] or path.name not in data["files"]:
            raise ValueError(f"输入不属于本批快照 {path.name}")
    return data


def review_identity(manifest: dict | None, layout: dict | None, project_id: str) -> str:
    """临时打开 .epro2 时会产生新的工程 UUID，使用同名工程中可交叉核验的板卡 ID。"""
    if manifest and manifest.get("sourceFingerprint") and manifest.get("project"):
        board = (layout or {}).get("pcbUuid")
        if board and board == manifest.get("boardId"):
            key = [manifest.get("eda"), manifest["project"], board]
            return "board-" + hashlib.sha256(json.dumps(key).encode()).hexdigest()
    return project_id or (manifest or {}).get("projectId") or ""


def evidence_source(manifest: dict | None, *, session: bool = False) -> str:
    if manifest:
        return f"已核验清单 · {manifest.get('project', '')} / {manifest.get('board', '')}"
    return "本次 EDA 会话" if session else "独立文件（无清单，来源待确认）"
