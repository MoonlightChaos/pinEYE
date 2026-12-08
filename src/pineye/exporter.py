"""通过嘉立创 EDA 专业版 CLI 在只读副本上安全导出网表、BOM 与（可选）PCB 布局数据。"""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class ExportError(RuntimeError):
    """EDA CLI 调用或导出失败时抛出。"""


@dataclass(frozen=True)
class ExportArtifacts:
    """导出产物路径与原工程完整性信息。"""

    netlist_path: Path
    bom_path: Path
    pcb_layout_path: Path | None
    project_name: str
    source_sha256_before: str
    source_sha256_after: str


def compute_path_fingerprint(target: Path) -> str:
    """计算单文件或目录树所有文件相对路径与内容的 SHA-256 指纹，用于验证原工程零修改。"""
    h = hashlib.sha256()
    if target.is_file():
        h.update(target.name.encode("utf-8"))
        with target.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                h.update(chunk)
        return h.hexdigest()

    if target.is_dir():
        for file_path in sorted(p for p in target.rglob("*") if p.is_file()):
            rel = file_path.relative_to(target).as_posix()
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            with file_path.open("rb") as f:
                while chunk := f.read(1024 * 1024):
                    h.update(chunk)
            h.update(b"\x00")
        return h.hexdigest()

    raise ExportError(f"工程路径不存在: {target}")


def _extract_json_envelope(stdout: str) -> dict:
    """从 lceda-pro 输出（可能夹杂 Fontconfig/Chromium 日志）中提取最终 JSON 信封。"""
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict) and "ok" in parsed:
                    return parsed
            except json.JSONDecodeError:
                continue
    raise ExportError(f"未能从 lceda-pro 输出中解析 JSON 响应:\n{stdout[-1500:]}")


def _run_lceda(lceda_bin: str, args: list[str], timeout: int = 120) -> dict:
    cmd = [lceda_bin, *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    envelope = _extract_json_envelope(proc.stdout + "\n" + proc.stderr)
    if not envelope.get("ok"):
        err = envelope.get("error") or {}
        raise ExportError(
            f"lceda-pro 命令失败 ({' '.join(args[:2])}): [{err.get('code', 'UNKNOWN')}] {err.get('message', envelope)}"
        )
    return envelope


def _resolve_lceda_bin(cli_bin: str) -> str:
    resolved = shutil.which(cli_bin)
    if resolved:
        return resolved
    candidate = Path(cli_bin)
    if candidate.is_file():
        return str(candidate)
    raise ExportError(
        f"未找到嘉立创 EDA 专业版 CLI '{cli_bin}'，请先安装 V4.1.70+ 桌面客户端并确认其位于 PATH 中。"
    )


def _get_export_script_path(scratch_dir: Path) -> Path:
    script_text = importlib.resources.files("pineye.assets").joinpath("lceda_export.js").read_text(
        encoding="utf-8"
    )
    script_path = scratch_dir / "lceda_export.js"
    script_path.write_text(script_text, encoding="utf-8")
    return script_path


def _find_eprj3_root(project_path: Path) -> Path:
    """确认 .eprj3 工程根目录（可能传入目录本身，或目录内唯一的 .eprj3 子目录）。"""
    if project_path.is_dir():
        if (project_path / "project.json").is_file() or any(project_path.glob("*.eprj3")):
            return project_path
        eprj_dirs = [p for p in project_path.iterdir() if p.is_dir() and (p / "project.json").is_file()]
        if len(eprj_dirs) == 1:
            return eprj_dirs[0]
        return project_path
    raise ExportError(f"无效的工程路径: {project_path}")


def export_project(
    project_path: str | Path,
    out_dir: str | Path,
    lceda_bin: str = "lceda-pro",
    include_pcb: bool = False,
) -> ExportArtifacts:
    """在临时隔离副本上通过 lceda-pro 导出网表和 BOM，并校验原工程零改动。"""
    src_path = Path(project_path).resolve()
    if not src_path.exists():
        raise ExportError(f"工程路径不存在: {src_path}")

    resolved_bin = _resolve_lceda_bin(lceda_bin)
    target_out = Path(out_dir).resolve()
    target_out.mkdir(parents=True, exist_ok=True)

    fingerprint_before = compute_path_fingerprint(src_path)

    pre_sessions: set[str] = set()
    try:
        sess_res = _run_lceda(resolved_bin, ["session", "list"], timeout=30)
        for item in sess_res.get("value") or []:
            if isinstance(item, dict) and item.get("sessionId"):
                pre_sessions.add(str(item["sessionId"]))
    except ExportError:
        pre_sessions = set()

    session_id: str | None = None
    with tempfile.TemporaryDirectory(prefix="pineye_copy_") as tmp_root:
        tmp_dir = Path(tmp_root)
        script_path = _get_export_script_path(tmp_dir)
        invoke_args: dict[str, object] = {
            "outDir": target_out.as_posix(),
            "includePcb": include_pcb,
        }

        if src_path.is_file() and src_path.suffix.lower() == ".epro2":
            copy_epro2 = tmp_dir / "copy_project.epro2"
            shutil.copy2(src_path, copy_epro2)
            proj_dir = tmp_dir / "imported_eprj3"
            proj_dir.mkdir(parents=True, exist_ok=True)
            invoke_args["epro2Path"] = copy_epro2.as_posix()
            invoke_args["projDir"] = proj_dir.as_posix()
            open_cmd = ["open", "--headless", "true"]
        elif src_path.is_dir():
            copy_proj = tmp_dir / src_path.name
            shutil.copytree(src_path, copy_proj)
            eprj3_root = _find_eprj3_root(copy_proj)
            open_cmd = ["open", "--path", eprj3_root.as_posix(), "--headless", "true"]
        else:
            raise ExportError(f"仅支持 .epro2 文件或包含 .eprj3 工程的目录，当前输入: {src_path}")

        try:
            open_res = _run_lceda(resolved_bin, open_cmd, timeout=90)
            session_id = str((open_res.get("value") or {}).get("sessionId") or "")
            if not session_id:
                raise ExportError(f"打开无头会话未返回 sessionId: {open_res}")

            invoke_res = _run_lceda(
                resolved_bin,
                [
                    "invoke",
                    "--session",
                    session_id,
                    "--ext-uuid",
                    "eda",
                    "--code-file",
                    script_path.as_posix(),
                    "--args",
                    json.dumps(invoke_args, ensure_ascii=False),
                    "--timeout",
                    "90000",
                ],
                timeout=120,
            )
            val = invoke_res.get("value") or {}
        finally:
            if session_id:
                try:
                    _run_lceda(
                        resolved_bin,
                        ["session", "close", "--session", session_id, "--destroy"],
                        timeout=30,
                    )
                except ExportError:
                    pass
            if not pre_sessions:
                try:
                    _run_lceda(resolved_bin, ["stop"], timeout=30)
                except ExportError:
                    pass

    fingerprint_after = compute_path_fingerprint(src_path)
    if fingerprint_before != fingerprint_after:
        raise ExportError("检测到原工程文件指纹发生变化（只读保护告警）")

    netlist_path = target_out / "netlist.json"
    bom_path = target_out / "bom.csv"
    pcb_path = target_out / "pcb_layout.json"

    if not netlist_path.is_file() or not bom_path.is_file():
        raise ExportError(f"导出产物不完整，请检查目录: {target_out}")

    return ExportArtifacts(
        netlist_path=netlist_path,
        bom_path=bom_path,
        pcb_layout_path=pcb_path if pcb_path.is_file() else None,
        project_name=str(val.get("projectName") or src_path.stem),
        source_sha256_before=fingerprint_before,
        source_sha256_after=fingerprint_after,
    )
