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

from pineye.optimizer import validate_pcb_layout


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


def protect_output(output: Path, inputs: list[Path]) -> None:
    dest = output.resolve()
    for source in inputs:
        src = source.resolve()
        if dest == src or src.is_dir() and src in dest.parents or (
            src.exists() and dest.exists() and dest.samefile(src)
        ):
            raise ExportError(f"输出路径与输入冲突: {output} / {source}")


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
    if proc.returncode or not envelope.get("ok"):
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


def project_source(path: Path) -> Path:
    path = path.resolve()
    if path.is_file() and path.suffix.lower() == ".eprj3":
        return path.parent
    return path


def _find_manifest(directory: Path) -> Path:
    matches = [path for path in directory.glob("*.eprj3") if path.is_file()]
    if not matches:
        matches = [path for path in directory.glob("*/*.eprj3") if path.is_file()]
    if len(matches) != 1:
        raise ExportError(f"需要唯一的 .eprj3 工程入口，找到 {len(matches)} 个")
    return matches[0]


def export_project(
    project_path: str | Path,
    out_dir: str | Path,
    lceda_bin: str = "lceda-pro",
    include_pcb: bool = False,
) -> ExportArtifacts:
    """在临时隔离副本上通过 lceda-pro 导出网表和 BOM，并校验原工程零改动。"""
    entry = Path(project_path).resolve()
    src_path = project_source(entry)
    if not src_path.exists():
        raise ExportError(f"工程路径不存在: {src_path}")

    target_out = Path(out_dir).resolve()
    protect_output(target_out, [src_path])
    names = ["netlist.json", "bom.csv"]
    if include_pcb:
        names.append("pcb_layout.json")
    for name in ("netlist.json", "bom.csv", "pcb_layout.json"):
        path = target_out / name
        if path.exists() or path.is_symlink():
            raise ExportError(f"输出目录已有快照文件，请使用新目录: {path}")
    manifest = None
    if src_path.is_dir():
        manifest = entry if entry.is_file() else _find_manifest(src_path)
    elif src_path.suffix.lower() != ".epro2":
        raise ExportError(f"不支持的工程类型: {entry}")
    resolved_bin = _resolve_lceda_bin(lceda_bin)
    target_out.mkdir(parents=True, exist_ok=True)

    fingerprint_before = compute_path_fingerprint(src_path)

    session_id: str | None = None
    with tempfile.TemporaryDirectory(prefix="pineye_copy_") as tmp_root, tempfile.TemporaryDirectory(
        prefix=".pineye-", dir=target_out
    ) as staging:
        stage = Path(staging)
        tmp_dir = Path(tmp_root)
        script_path = _get_export_script_path(tmp_dir)
        invoke_args: dict[str, object] = {
            "outDir": stage.as_posix(),
            "includePcb": include_pcb,
        }

        if manifest is None:
            copy_epro2 = tmp_dir / "copy_project.epro2"
            shutil.copy2(src_path, copy_epro2)
            proj_dir = tmp_dir / "imported_eprj3"
            proj_dir.mkdir(parents=True, exist_ok=True)
            invoke_args["epro2Path"] = copy_epro2.as_posix()
            invoke_args["projDir"] = proj_dir.as_posix()
            open_cmd = ["open", "--headless", "true"]
        else:
            copy_proj = tmp_dir / src_path.name
            shutil.copytree(src_path, copy_proj)
            copy_entry = copy_proj / manifest.relative_to(src_path)
            open_cmd = ["open", "--path", copy_entry.as_posix(), "--headless", "true"]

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
        fingerprint_after = compute_path_fingerprint(src_path)
        if fingerprint_before != fingerprint_after:
            raise ExportError("检测到原工程文件指纹发生变化")
        for name in names:
            path = stage / name
            if not path.is_file() or not path.stat().st_size:
                raise ExportError(f"本次导出缺少有效产物: {name}")
        if include_pcb:
            if val.get("pcbExported") is not True:
                raise ExportError("EDA 未确认 PCB 布局导出成功")
            validate_pcb_layout(json.loads((stage / "pcb_layout.json").read_text(encoding="utf-8")))

        # 用独占创建避免同时导出时互相覆盖，仅回滚本次发布的文件。
        published = []
        try:
            for name in names:
                dest = target_out / name
                with dest.open("xb") as out:
                    published.append(dest)
                    with (stage / name).open("rb") as source:
                        shutil.copyfileobj(source, out)
        except BaseException:
            for dest in published:
                dest.unlink()
            raise

    return ExportArtifacts(
        netlist_path=target_out / "netlist.json",
        bom_path=target_out / "bom.csv",
        pcb_layout_path=target_out / "pcb_layout.json" if include_pcb else None,
        project_name=str(val.get("projectName") or src_path.stem),
        source_sha256_before=fingerprint_before,
        source_sha256_after=fingerprint_after,
    )
