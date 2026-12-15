"""工程级硬件评审约束的输入校验。距离单位由字段名指定。"""

from __future__ import annotations

import csv
import io
import math


def _object(value, required, optional, where):
    if not isinstance(value, dict):
        raise ValueError(f"{where} 应为对象")
    extra = value.keys() - (required | optional)
    missing = required - value.keys()
    if extra or missing:
        raise ValueError(f"{where} 字段不匹配，缺少 {sorted(missing)}，未知 {sorted(extra)}")


def _name(value, where):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{where} 应为非空且无首尾空白的字符串")
    return value


def _names(values, where):
    if not isinstance(values, list) or not values:
        raise ValueError(f"{where} 应为非空列表")
    for value in values:
        _name(value, where)
    if len(set(values)) != len(values):
        raise ValueError(f"{where} 含重复项")


def _endpoint(value, where):
    _object(value, {"designator", "pin"}, set(), where)
    for key in ("designator", "pin"):
        _name(value[key], where + "." + key)


def _number(value, where, *, positive=False):
    if (type(value) not in (float, int) or value < 0 or value > 1e12 or not math.isfinite(value)
            or (positive and value == 0)):
        raise ValueError(f"{where} 应为有效的{'正数' if positive else '非负数'}")


def validate_constraints(data: dict):
    specs = {
        "rails": ({"net"}, {"ground", "source", "loads"}),
        "decoupling": ({"designator", "pin", "max_distance_mil"}, {"capacitors", "max_return_mil"}),
        "differential_pairs": ({"id", "positive", "negative"}, {"max_skew_mm", "max_length_mm"}),
        "routes": ({"net", "length_mm"}, {"source"}),
        "high_speed": ({"net", "max_length_mm"}, set()),
    }
    _object(data, set(), set(specs) | {"required_populated"}, "hardware")
    if "required_populated" in data and data["required_populated"] != []:
        _names(data["required_populated"], "required_populated")
    used_pair_nets = set()
    for section, (required, optional) in specs.items():
        rows = data.get(section, [])
        if not isinstance(rows, list):
            raise ValueError(f"{section} 应为列表")
        seen = set()
        for i, row in enumerate(rows):
            where = f"{section}[{i}]"
            _object(row, required, optional, where)
            for key in row.keys() & {"net", "ground", "id", "designator", "pin", "positive", "negative"}:
                _name(row[key], where + "." + key)
            for key in row.keys() & {"max_skew_mm", "max_length_mm", "length_mm", "max_distance_mil", "max_return_mil"}:
                _number(row[key], where + "." + key, positive=(key != "max_skew_mm"))
            if section == "decoupling":
                identity = (row["designator"], row["pin"])
                if "capacitors" in row:
                    _names(row["capacitors"], where + ".capacitors")
            elif section == "differential_pairs":
                identity = row["id"]
                nets = {row["positive"], row["negative"]}
                if len(nets) != 2 or nets & used_pair_nets:
                    raise ValueError(f"{where} 同一网络不能重复用于一对或多对差分约束")
                used_pair_nets.update(nets)
            else:
                identity = row["net"]
            if section == "rails":
                if "source" in row:
                    _endpoint(row["source"], where + ".source")
                loads = row.get("loads", [])
                if not isinstance(loads, list):
                    raise ValueError(f"{where}.loads 应为列表")
                for load in loads:
                    _endpoint(load, where + ".loads")
            if section == "routes" and "source" in row:
                _name(row["source"], where + ".source")
            if identity in seen:
                raise ValueError(f"{where} 重复声明 {identity}")
            seen.add(identity)


def parse_route_csv(text: str) -> list[dict]:
    """读取 net,length_mm[,source]。同一网络应只有一条完整路由测量记录。"""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    fields = reader.fieldnames or []
    if len(fields) != len(set(fields)) or set(fields) not in ({"net", "length_mm"}, {"net", "length_mm", "source"}):
        raise ValueError("路由 CSV 表头须为 net,length_mm，可增加 source")
    routes = []
    for row in reader:
        if None in row or any(v is None for v in row.values()):
            raise ValueError(f"路由 CSV 第 {reader.line_num} 行缺少字段或存在额外列")
        try:
            entry = {"net": row["net"].strip(), "length_mm": float(row["length_mm"])}
        except ValueError as exc:
            raise ValueError(f"路由 CSV 第 {reader.line_num} 行长度无效") from exc
        if row.get("source", "").strip():
            entry["source"] = row["source"].strip()
        routes.append(entry)
    validate_constraints({"routes": routes})
    return routes
