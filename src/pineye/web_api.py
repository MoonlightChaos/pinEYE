"""Loopback UI transport. Only uploaded bytes and packaged examples are readable."""
from __future__ import annotations

import base64
import json
import tempfile
from pathlib import Path
from zipfile import ZipFile

from pineye.datasheet import read_datasheet
from pineye.exporter import export_project
from pineye.firmware import SOURCE_TYPES
from pineye.intent import draft_rules
from pineye.parsers import parse_netlist_json, parse_bom_csv
from pineye.snapshots import FILES, MANIFEST, verify_snapshot
from pineye.workbench import ASSETS, audit_snapshot, workbench_html

ACTIONS = {"/api/workbench", "/api/datasheet", "/api/report", "/api/draft-rules"}
EXTRA = {"rules.yaml", "constraints.yaml", "variants.yaml", "firmware.json", "routes.csv", "previous.json"}


def _load(body: dict, dest: Path) -> None:
    dest.mkdir()
    demo = body.get("demo")
    files = body.get("files", {})
    if demo:
        if demo not in ("cube", "pulse", "fault"):
            raise ValueError("未知示例")
        labels = ("pulse", "fault") if demo == "fault" else (demo,)
        with ZipFile(ASSETS / "examples.zip") as z:
            for label in labels:
                for name in z.namelist():
                    if name.startswith(label + "/"):
                        (dest / Path(name).name).write_bytes(z.read(name))
    if not isinstance(files, dict) or len(files) > 64:
        raise ValueError("文件列表无效或超过 64 个")
    projects = []
    for name, payload in files.items():
        if not name or len(name) > 180 or any(c in name for c in ("/", "\\", ":", "\0")) or name.startswith("."):
            raise ValueError("文件名必须为普通文件名")
        path = dest / name
        ext = path.suffix.lower()
        if name not in EXTRA | set(FILES.values()) | {MANIFEST} and ext not in (*SOURCE_TYPES, ".pdf", ".txt", ".epro2"):
            raise ValueError(f"不支持的输入文件 {name}")
        if demo and (name in FILES.values() or name == MANIFEST):
            raise ValueError("不能混用示例与导入的快照")
        if not isinstance(payload, str):
            raise ValueError(f"{name} 不是有效的文件数据")
        if ext == ".epro2":
            projects.append(path)
        path.write_bytes(base64.b64decode(payload, validate=True))
    if projects:
        if demo or len(projects) != 1 or any((dest / k).exists() for k in (*FILES.values(), MANIFEST)):
            raise ValueError("单次只可导入一份工程或一组快照")
        export_project(project_path=projects[0], out_dir=dest, include_pcb=True, include_drc=True)
    if body.get("rulesYaml", "").strip():
        (dest / "rules.yaml").write_text(body["rulesYaml"], encoding="utf-8")


def handle_workbench(action: str, body: dict) -> dict | str:
    if action not in ACTIONS or not isinstance(body, dict):
        raise ValueError("不支持的工作台请求")
    with tempfile.TemporaryDirectory(prefix="pineye_ui_") as root:
        folder = Path(root) / "current"
        ai = body.get("ai") is True
        if action == "/api/datasheet":
            files = body.get("files", {})
            docs = {k: v for k, v in files.items() if k.lower().endswith((".pdf", ".txt"))}
            if len(docs) != 1:
                raise ValueError("请选择一份 PDF 或文本手册")
            _load({"files": docs}, folder)
            return {"ok": True, **read_datasheet(next(folder.iterdir()), ai=ai)}
        _load(body, folder)
        if action == "/api/draft-rules":
            verify_snapshot(folder, required=False)
            net = parse_netlist_json(folder / FILES["netlist"])
            bom = parse_bom_csv(folder / FILES["bom"])
            return {"ok": True, **draft_rules(net, bom)}
        before = None
        if body.get("before") or body.get("demo") == "fault":
            before = Path(root) / "before"
            _load(body.get("before") or {"demo": "pulse"}, before)
        def opt(name):
            path = folder / name
            return path if path.is_file() else None

        firmware = sorted(p for p in folder.iterdir() if p.suffix.lower() in SOURCE_TYPES or p.name == "firmware.json")
        prev = opt("previous.json")
        report = audit_snapshot(
            folder, rules_path=opt("rules.yaml"), constraints=opt("constraints.yaml"), firmware=firmware,
            variants=opt("variants.yaml"), variant=body.get("variant") or "", before=before,
            routes=opt("routes.csv"), previous=json.loads(prev.read_text(encoding="utf-8")) if prev else None,
            ai=ai, mcu=body.get("mcu") or None,
        )
        if action == "/api/report":
            return workbench_html(report)
        return report
