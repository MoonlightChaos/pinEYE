"""人工确认忽略（Warning Acknowledge）持久化管理。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_ignores(path: str | Path | None) -> dict[str, dict[str, Any]]:
    """读取已人工确认忽略的黄灯记录映射 {finding_key: {reason, title, ...}}。"""
    if path is None:
        return {}
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"忽略列表文件解析失败 ({file_path}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"忽略列表格式不正确: {file_path}")
    items = data.get("ignores") if "ignores" in data else data
    if not isinstance(items, dict):
        raise ValueError(f"忽略列表 ignores 字段必须为对象: {file_path}")
    return {str(k): v if isinstance(v, dict) else {"reason": str(v)} for k, v in items.items()}


def save_ignores(path: str | Path, ignores: dict[str, dict[str, Any]]) -> Path:
    """保存人工确认忽略列表。"""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "ignores": dict(sorted(ignores.items()))}
    file_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return file_path


def add_ignore(
    path: str | Path,
    finding_key: str,
    reason: str = "人工确认无需处理",
    meta: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """向忽略列表中添加一条黄灯确认记录。"""
    ignores = load_ignores(path)
    entry: dict[str, Any] = {"reason": reason.strip() or "人工确认无需处理"}
    if meta:
        entry.update(meta)
    ignores[finding_key.strip()] = entry
    save_ignores(path, ignores)
    return ignores
