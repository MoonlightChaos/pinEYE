"""将独立 YAML 贴装方案应用到单板主 BOM，保留原始快照。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import yaml

from pineye.models import BomEntry, NetlistData
from pineye.parsers import inclusion_flag
from pineye.rules import _RuleLoader


@dataclass(frozen=True)
class Variant:
    populate: frozenset[str]
    dnp: frozenset[str]


@dataclass(frozen=True)
class VariantCatalog:
    required: frozenset[str]
    optional: frozenset[str]
    variants: dict[str, Variant]

    @property
    def names(self) -> list[str]:
        return sorted(self.variants)


def _refs(value: object, label: str) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{label} 应为非空位号字符串组成的列表")
    refs = frozenset(v.strip() for v in value)
    if len(refs) != len(value):
        raise ValueError(f"{label} 有重复位号")
    return refs


def _reject_refs(refs: set | frozenset, message: str) -> None:
    if refs:
        raise ValueError(f"{message}：{', '.join(sorted(refs))}")


def parse_variants(text: str) -> VariantCatalog:
    try:
        doc = yaml.load(text, Loader=_RuleLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"变体 YAML 解析失败：{exc}") from exc
    if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1:
        raise ValueError("变体文件需要 version: 1")
    if doc.keys() - {"version", "required", "optional", "variants"}:
        raise ValueError("变体文件有未知字段")
    entries = doc.get("variants")
    if not isinstance(entries, dict) or not entries:
        raise ValueError("variants 需要至少一个命名方案")
    required = _refs(doc.get("required", []), "required")
    optional = _refs(doc.get("optional", []), "optional")
    _reject_refs(required & optional, "以下位号同时声明为可选和必装")
    variants = {}
    for name, settings in entries.items():
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ValueError("变体名称应为不含首尾空格的非空字符串")
        if not isinstance(settings, dict) or settings.keys() - {"populate", "dnp"}:
            raise ValueError(f"变体 {name} 只接受 populate、dnp 列表")
        fitted = _refs(settings.get("populate", []), name + ".populate")
        omitted = _refs(settings.get("dnp", []), name + ".dnp")
        _reject_refs(fitted & omitted, f"{name} 同时要求贴装和 DNP")
        _reject_refs(required & omitted, f"{name} 将必装位号设为 DNP")
        if "optional" in doc:
            _reject_refs((fitted | omitted) - (optional | required), f"{name} 包含未声明的可选位号")
        variants[name] = Variant(fitted, omitted)
    if "optional" not in doc:
        optional = frozenset(ref for item in variants.values() for ref in item.populate | item.dnp) - required
    return VariantCatalog(required, optional, variants)


def load_variants(path: str | Path) -> VariantCatalog:
    return parse_variants(Path(path).read_text(encoding="utf-8-sig"))


def apply_variant(
    catalog: VariantCatalog, name: str, bom_entries: dict[str, BomEntry], netlist: NetlistData,
) -> dict[str, BomEntry]:
    if name not in catalog.variants:
        raise ValueError(f"未知贴装变体 {name}，可选 {', '.join(catalog.names)}")
    declared = catalog.required | catalog.optional
    _reject_refs(declared - netlist.components.keys(), "原理图缺少变体位号")
    _reject_refs(declared - bom_entries.keys(), "主 BOM 缺少变体位号")
    spec = catalog.variants[name]
    effective = {}
    for ref, row in bom_entries.items():
        comp = netlist.components.get(ref)
        mounted = row.populate
        if mounted is None:
            mounted = not comp or inclusion_flag(comp.add_into_bom) is not False
        if ref in spec.populate:
            mounted = True
        if ref in spec.dnp:
            mounted = False
        if ref in catalog.required and not mounted:
            raise ValueError(f"{name} 的必装位号 {ref} 在主 BOM 标记为 DNP，请明确贴装")
        effective[ref] = replace(row, populate=mounted, quantity=int(mounted), raw_designators=ref)
    return effective


def compare_variants(
    catalog: VariantCatalog, before: str, after: str, bom_entries: dict[str, BomEntry], netlist: NetlistData,
) -> dict:
    old = apply_variant(catalog, before, bom_entries, netlist)
    new = apply_variant(catalog, after, bom_entries, netlist)
    changes = [
        {"designator": ref, "before": old[ref].populate, "after": new[ref].populate}
        for ref in sorted(old) if old[ref].populate != new[ref].populate
    ]
    return {
        "before": before, "after": after, "changes": changes,
        "summary": {"total": len(changes), "beforeFitted": sum(row.quantity for row in old.values()),
                    "afterFitted": sum(row.quantity for row in new.values())},
    }
