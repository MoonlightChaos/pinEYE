"""原理图网表（JLCEDA JSON）与 BOM（CSV/TSV）解析器。"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from pineye.models import BomEntry, NetComponent, NetlistData, NetPin


class ParseError(ValueError):
    """输入网表或 BOM 格式非法时抛出。"""


def _decode_text_bytes(raw: bytes) -> str:
    """按常见 BOM 编码（UTF-16LE/BE、UTF-8-SIG、UTF-8、GBK）解码文本。"""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    for encoding in ("utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ParseError("无法识别 BOM 文件字符编码")


def _clean(value: object) -> str:
    return str(value).strip() if value is not None else ""


def parse_netlist_json(path: str | Path) -> NetlistData:
    """解析嘉立创 EDA 专业版导出的 JLCEDA 格式 JSON 网表。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise ParseError(f"网表文件不存在: {file_path}")

    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ParseError(f"网表 JSON 解析失败 ({file_path}): {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("components"), dict):
        raise ParseError(f"网表格式不正确，缺少顶层 components 对象: {file_path}")

    components: dict[str, NetComponent] = {}
    nets: dict[str, list[NetPin]] = {}

    for comp_id, raw_comp in sorted(payload["components"].items()):
        if not isinstance(raw_comp, dict):
            raise ParseError(f"网表器件 {comp_id} 的记录必须为对象")
        props = raw_comp.get("props", {})
        if not isinstance(props, dict):
            raise ParseError(f"网表器件 {comp_id} 的 props 必须为对象")
        designator = _clean(props.get("Designator"))
        if not designator:
            continue

        existing = components.get(designator)
        pins_by_number = dict(existing.pins_by_number) if existing else {}
        pins_by_name: dict[str, list[NetPin]] = (
            {k: list(v) for k, v in existing.pins_by_name.items()} if existing else {}
        )

        pin_map = raw_comp.get("pinInfoMap", {})
        if not isinstance(pin_map, dict):
            raise ParseError(f"器件 {designator} 的 pinInfoMap 必须为对象")
        for pin_key, raw_pin in sorted(pin_map.items()):
            if not isinstance(raw_pin, dict):
                raise ParseError(f"器件 {designator} 的引脚 {pin_key} 记录必须为对象")
            number = _clean(raw_pin.get("number") or pin_key)
            name = _clean(raw_pin.get("name"))
            net = _clean(raw_pin.get("net"))
            pin_obj = NetPin(
                designator=designator,
                number=number,
                name=name,
                net=net,
                pin_class=_clean(raw_pin.get("pinClass")),
            )
            if number:
                pins_by_number[number] = pin_obj
            if name:
                pins_by_name.setdefault(name, []).append(pin_obj)
            if net:
                nets.setdefault(net, []).append(pin_obj)

        components[designator] = NetComponent(
            designator=designator,
            unique_id=existing.unique_id if existing else _clean(props.get("Unique ID") or comp_id),
            device_name=existing.device_name if existing and existing.device_name else _clean(props.get("DeviceName")),
            footprint_name=(
                existing.footprint_name
                if existing and existing.footprint_name
                else _clean(props.get("FootprintName"))
            ),
            manufacturer_part=(
                existing.manufacturer_part
                if existing and existing.manufacturer_part
                else _clean(props.get("Manufacturer Part"))
            ),
            supplier_part=(
                existing.supplier_part
                if existing and existing.supplier_part
                else _clean(props.get("Supplier Part"))
            ),
            add_into_bom=(
                existing.add_into_bom
                if existing and existing.add_into_bom
                else _clean(props.get("Add into BOM"))
            ),
            convert_to_pcb=(
                existing.convert_to_pcb
                if existing and existing.convert_to_pcb
                else _clean(props.get("Convert to PCB"))
            ),
            description=(
                existing.description
                if existing and existing.description
                else _clean(props.get("Description"))
            ),
            jlcpcb_part_class=(
                existing.jlcpcb_part_class
                if existing and existing.jlcpcb_part_class
                else _clean(props.get("JLCPCB Part Class"))
            ),
            pins_by_number=pins_by_number,
            pins_by_name=pins_by_name,
        )

    if not components:
        raise ParseError("网表没有可识别位号的器件")
    for net_name in nets:
        nets[net_name].sort(key=lambda p: (p.designator, p.number))

    return NetlistData(
        version=_clean(payload.get("version")),
        project_id=_clean(payload.get("projectId")),
        components=components,
        nets=nets,
    )


def _detect_delimiter(header_line: str) -> str:
    if "\t" in header_line:
        return "\t"
    if ";" in header_line and "," not in header_line:
        return ";"
    return ","


def _parse_populate_flag(row: dict[str, str]) -> bool | None:
    flags = set()
    for col in ("Populate", "DNP", "Mounted"):
        val = _clean(row.get(col)).lower()
        if val in ("yes", "true", "1", "是"):
            flags.add(col != "DNP")
        elif val in ("no", "false", "0", "否"):
            flags.add(col == "DNP")
        elif val == "dnp":
            flags.add(False)
    if len(flags) > 1:
        raise ParseError(f"BOM 位号 {row.get('Designator', '')} 的贴片标记冲突")
    if flags:
        return flags.pop()
    # 旧版本导出仅含 Add into BOM，有明确贴片标记时以贴片标记为准。
    included = _clean(row.get("Add into BOM")).lower()
    if included in ("yes", "true", "1", "是"):
        return True
    if included in ("no", "false", "0", "否", "dnp"):
        return False
    return None


def parse_bom_csv(path: str | Path) -> dict[str, BomEntry]:
    """解析嘉立创 EDA 导出的 BOM CSV/TSV，并按单个位号展开索引。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise ParseError(f"BOM 文件不存在: {file_path}")

    raw = file_path.read_bytes()
    if not raw.strip():
        raise ParseError(f"BOM 文件为空: {file_path}")

    text = _decode_text_bytes(raw)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ParseError(f"BOM 文件无有效表头: {file_path}")

    delimiter = _detect_delimiter(lines[0])
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    if not reader.fieldnames:
        raise ParseError(f"无法解析 BOM 表头: {file_path}")

    normalized_fields = [_clean(name) for name in reader.fieldnames]
    if len(set(normalized_fields)) != len(normalized_fields):
        raise ParseError("BOM 中有重复列名")
    if "Designator" not in normalized_fields:
        raise ParseError(f"BOM 缺少必须列 'Designator': {file_path}")

    entries: dict[str, BomEntry] = {}
    for raw_row in reader:
        row = {_clean(k): _clean(v) for k, v in raw_row.items() if k is not None}
        raw_des = row.get("Designator", "")
        if not raw_des:
            continue

        qty_raw = row.get("Quantity", "1")
        try:
            qty = int(qty_raw) if qty_raw else 1
        except ValueError:
            qty = 1

        populate_flag = _parse_populate_flag(row)
        designators = [item.strip() for item in raw_des.split(",") if item.strip()]
        for des in designators:
            if des in entries:
                raise ParseError(f"BOM 位号 {des} 重复（第 {reader.line_num} 行），请检查合并行和重复物料")
            entries[des] = BomEntry(
                designator=des,
                footprint=row.get("Footprint") or row.get("Package") or "",
                value=row.get("Value", ""),
                comment=row.get("Comment", ""),
                manufacturer_part=row.get("Manufacturer Part") or row.get("MPN") or "",
                manufacturer=row.get("Manufacturer", ""),
                supplier_part=row.get("Supplier Part") or row.get("LCSC Part") or "",
                supplier=row.get("Supplier", ""),
                quantity=qty,
                raw_designators=raw_des,
                populate=populate_flag,
            )

    return entries
