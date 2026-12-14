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


def inclusion_flag(value: str) -> bool | None:
    """识别导出的布尔属性。缺少或未识别的标记保留为未知。"""
    flag = value.strip().lower()
    if flag in ("yes", "y", "true", "1", "是"):
        return True
    if flag in ("no", "n", "false", "0", "否"):
        return False
    return None


def parse_netlist_json(path: str | Path, *, pcb: bool = False) -> NetlistData:
    """解析 JLCEDA JSON 网表。原理图可合并多单元，PCB 位号必须唯一。"""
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
        if existing:
            if pcb:
                raise ParseError(f"PCB 网表位号 {designator} 重复，请核对板卡范围和同位号器件")
            for field, previous in (("FootprintName", existing.footprint_name),
                                    ("Manufacturer Part", existing.manufacturer_part),
                                    ("Supplier Part", existing.supplier_part)):
                current = _clean(props.get(field))
                if previous and current and previous != current:
                    raise ParseError(f"网表重复位号 {designator} 的 {field} 冲突: {previous} / {current}")
            for field, previous in (("Add into BOM", existing.add_into_bom),
                                    ("Convert to PCB", existing.convert_to_pcb)):
                old_flag = inclusion_flag(previous)
                new_flag = inclusion_flag(_clean(props.get(field)))
                if old_flag is not None and new_flag is not None and old_flag != new_flag:
                    raise ParseError(f"网表重复位号 {designator} 的 {field} 冲突")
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
            number = _clean(raw_pin.get("number")) or _clean(pin_key)
            if pcb and not isinstance(raw_pin.get("net"), str):
                raise ParseError(f"PCB 网表物理脚 {designator}.{number} 缺少有效的网络字段")
            name = _clean(raw_pin.get("name"))
            net = _clean(raw_pin.get("net"))
            pin_obj = NetPin(
                designator=designator,
                number=number,
                name=name,
                net=net,
                pin_class=_clean(raw_pin.get("pinClass")),
            )
            previous_pin = pins_by_number.get(number)
            if previous_pin and previous_pin.net != net:
                raise ParseError(
                    f"网表物理脚 {designator}.{number} 重复且网络冲突: "
                    f"{previous_pin.net or '<未连接>'} / {net or '<未连接>'}"
                )
            if number and (previous_pin is None or not previous_pin.name):
                pins_by_number[number] = pin_obj
            if name and not any(pin.number == number for pin in pins_by_name.get(name, [])):
                pins_by_name.setdefault(name, []).append(pin_obj)
            if net and previous_pin is None:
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
        flag = inclusion_flag(val)
        if flag is not None:
            flags.add(not flag if col == "DNP" else flag)
        elif val == "dnp":
            flags.add(False)
        elif val:
            raise ParseError(f"BOM 位号 {row.get('Designator', '')} 的 {col} 贴装标记无法识别 '{val}'")
    if len(flags) > 1:
        raise ParseError(f"BOM 位号 {row.get('Designator', '')} 的贴片标记冲突")
    if flags:
        return flags.pop()
    # 旧版本导出仅含 Add into BOM，有明确贴片标记时以贴片标记为准。
    included = _clean(row.get("Add into BOM")).lower()
    return False if included == "dnp" else inclusion_flag(included)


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
        if None in raw_row:
            raise ParseError(f"BOM 第 {reader.line_num} 行字段多于表头，请检查含逗号的位号是否已加引号")
        row = {_clean(k): _clean(v) for k, v in raw_row.items() if k is not None}
        raw_des = row.get("Designator", "")
        if not raw_des:
            continue

        populate_flag = _parse_populate_flag(row)
        designators = [item.strip() for item in raw_des.split(",") if item.strip()]
        if not designators:
            raise ParseError(f"BOM 第 {reader.line_num} 行没有可识别的位号")
        qty = len(designators)
        if "Quantity" in row:
            qty_raw = row["Quantity"]
            if not qty_raw.isascii() or not qty_raw.isdecimal():
                raise ParseError(f"BOM 第 {reader.line_num} 行 {raw_des} 的 Quantity 应为单板整数，实际为 '{qty_raw}'")
            qty = int(qty_raw)
            if qty != len(designators) and not (qty == 0 and populate_flag is False):
                raise ParseError(
                    f"BOM 第 {reader.line_num} 行 {raw_des} 的 Quantity={qty} 与单板位号数 "
                    f"{len(designators)} 不一致，只有明确标为 DNP 的行可填 0"
                )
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
