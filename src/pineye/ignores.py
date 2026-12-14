"""校验黄灯确认清单，串行更新并原子替换。"""

from __future__ import annotations

import json
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def _validate_entries(items: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(items, dict):
        raise ValueError("忽略列表必须是对象")
    entries = {}
    for key, value in items.items():
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{12}", key):
            raise ValueError("请使用 PinEye 报告中的 12 位 finding_key，并检查忽略清单路径")
        if isinstance(value, str):
            value = {"reason": value}  # 兼容早期直接保存理由的清单
        if not isinstance(value, dict) or not isinstance(value.get("reason", ""), str):
            raise ValueError(f"忽略记录格式错误 {key}")
        entries[key] = value
    return entries


def load_ignores(path: str | Path | None) -> dict[str, dict[str, Any]]:
    if path is None:
        return {}
    file_path = Path(path)
    if not file_path.exists():
        return {}
    data = json.loads(file_path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "ignores" in data:
        version = data.get("version", 1)
        if type(version) is not int or version != 1 or data.keys() - {"version", "ignores"}:
            raise ValueError(f"未知的忽略清单版本或字段 {file_path}")
        data = data["ignores"]
    return _validate_entries(data)


@contextmanager
def _exclusive_update(path: Path) -> Iterator[None]:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"请指定独立的忽略清单文件 {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(f".{path.name}.lock")
    try:
        lock.touch(exist_ok=False)
    except FileExistsError as exc:
        raise ValueError(f"忽略清单正在写入，请稍后重试 {path}") from exc
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _write(path: Path, entries: dict[str, dict[str, Any]]) -> None:
    payload = {"version": 1, "ignores": dict(sorted(_validate_entries(entries).items()))}
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        pending.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def save_ignores(path: str | Path, ignores: dict[str, dict[str, Any]]) -> Path:
    target = Path(path)
    with _exclusive_update(target):
        load_ignores(target)  # 写入前确认已有文件是合法清单
        _write(target, ignores)
    return target


def add_ignore(
    path: str | Path,
    finding_key: str,
    reason: str = "人工确认无需处理",
    meta: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    target = Path(path)
    entry = {"reason": reason.strip() or "人工确认无需处理", **(meta or {})}
    with _exclusive_update(target):
        ignores = load_ignores(target)
        ignores[finding_key.strip()] = entry
        _write(target, ignores)
    return ignores
