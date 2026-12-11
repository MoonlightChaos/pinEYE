"""PinEye YAML 规则加载与格式校验器。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from pineye.models import SeverityType


class RuleSchemaError(ValueError):
    """规则文件结构或字段类型不合法时抛出。"""


class _RuleLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if key.tag == "tag:yaml.org,2002:merge":
                continue
            if not isinstance(key, yaml.ScalarNode):
                raise RuleSchemaError("规则字段名必须为标量")
            if key.value in seen:
                raise RuleSchemaError(f"第 {key.start_mark.line + 1} 行字段重复: {key.value}")
            seen.add(key.value)
        return super().construct_mapping(node, deep=deep)


@dataclass(frozen=True)
class PinEndpointSpec:
    """规则中引用的单个器件引脚。"""

    designator: str
    pin: str = ""
    pin_name: str = ""
    label: str = ""


@dataclass(frozen=True)
class ViaHopSpec:
    """串联无源器件（如 0Ω/限流电阻）的中间节点。"""

    designator: str
    in_pin: str
    out_pin: str


@dataclass(frozen=True)
class ConnectionRule:
    """跨引脚/跨器件连接规则。"""

    id: str
    name: str
    source: PinEndpointSpec
    target: PinEndpointSpec
    via: list[ViaHopSpec] = field(default_factory=list)
    expected_net: str = ""
    forbid_nets: list[str] = field(default_factory=list)
    severity: SeverityType = "error"


@dataclass(frozen=True)
class IsolatedNetRule:
    """多路信号防短接/防误并网规则。"""

    id: str
    name: str
    endpoints: list[PinEndpointSpec]
    severity: SeverityType = "error"


@dataclass(frozen=True)
class AllowedPartPair:
    """成对校验原厂料号与立创编号。"""

    mpn: str = ""
    supplier_part: str = ""


@dataclass(frozen=True)
class BomRule:
    """BOM 料号与封装白名单规则。"""

    id: str
    name: str
    designators: list[str]
    allowed_mpns: list[str] = field(default_factory=list)
    allowed_supplier_parts: list[str] = field(default_factory=list)
    allowed_parts: list[AllowedPartPair] = field(default_factory=list)
    allowed_footprints: list[str] = field(default_factory=list)
    dnp: bool = False
    severity: SeverityType = "error"


@dataclass(frozen=True)
class PinMuxGroup:
    """允许探索引脚交换的复用/通用 IO 约束组（V2 优化用）。"""

    id: str
    designator: str
    description: str
    swappable_pins: list[str]
    locked_pins: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PinEyeRuleSet:
    """完整的 PinEye 项目规则集。"""

    version: int
    project: str
    connections: list[ConnectionRule] = field(default_factory=list)
    isolated_nets: list[IsolatedNetRule] = field(default_factory=list)
    bom_rules: list[BomRule] = field(default_factory=list)
    pinmux_constraints: list[PinMuxGroup] = field(default_factory=list)


def _check_keys(obj: dict, allowed: str, ctx: str) -> None:
    unknown = obj.keys() - set(allowed.split())
    if unknown:
        raise RuleSchemaError(f"{ctx} 有未知字段: {', '.join(sorted(map(str, unknown)))}")


def _req_str(obj: dict[str, Any], key: str, ctx: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise RuleSchemaError(f"{ctx} 缺少非空字符串字段 '{key}'")
    return val.strip()


def _opt_str(obj: dict[str, Any], key: str) -> str:
    val = obj.get(key)
    if val is None:
        return ""
    if not isinstance(val, (str, int)):
        raise RuleSchemaError(f"字段 '{key}' 必须为字符串或整数")
    return str(val).strip()


def _opt_str_list(obj: dict[str, Any], key: str, ctx: str) -> list[str]:
    val = obj.get(key)
    if val is None:
        return []
    if not isinstance(val, list) or not all(isinstance(x, (str, int)) and str(x).strip() for x in val):
        raise RuleSchemaError(f"{ctx} 中的 '{key}' 必须是非空字符串列表")
    return [str(x).strip() for x in val]


def _parse_severity(obj: dict[str, Any], ctx: str) -> SeverityType:
    sev = obj.get("severity", "error")
    if sev not in ("error", "warning"):
        raise RuleSchemaError(f"{ctx} 的 severity 必须为 'error' 或 'warning'")
    return sev


def _parse_endpoint(raw: Any, ctx: str) -> PinEndpointSpec:
    if not isinstance(raw, dict):
        raise RuleSchemaError(f"{ctx} 必须为映射对象")
    _check_keys(raw, "designator pin pin_name label", ctx)
    designator = _req_str(raw, "designator", ctx)
    pin = _opt_str(raw, "pin")
    pin_name = _opt_str(raw, "pin_name")
    label = _opt_str(raw, "label")
    if not pin and not pin_name:
        raise RuleSchemaError(f"{ctx} 必须至少指定 'pin' 或 'pin_name'")
    return PinEndpointSpec(designator=designator, pin=pin, pin_name=pin_name, label=label)


def _parse_via(raw_list: Any, ctx: str) -> list[ViaHopSpec]:
    if raw_list is None:
        return []
    if not isinstance(raw_list, list):
        raise RuleSchemaError(f"{ctx}.via 必须为列表")
    hops: list[ViaHopSpec] = []
    for idx, item in enumerate(raw_list):
        item_ctx = f"{ctx}.via[{idx}]"
        if not isinstance(item, dict):
            raise RuleSchemaError(f"{item_ctx} 必须为映射对象")
        _check_keys(item, "designator pins in_pin out_pin", item_ctx)
        designator = _req_str(item, "designator", item_ctx)
        if "pins" in item:
            if "in_pin" in item or "out_pin" in item:
                raise RuleSchemaError(f"{item_ctx} 的 pins 与 in_pin/out_pin 只能选用一种写法")
            pins = _opt_str_list(item, "pins", item_ctx)
            if len(pins) != 2:
                raise RuleSchemaError(f"{item_ctx}.pins 必须为长度为 2 的引脚列表 [in_pin, out_pin]")
            in_pin, out_pin = pins
        else:
            in_pin = _opt_str(item, "in_pin")
            out_pin = _opt_str(item, "out_pin")
        if not in_pin or not out_pin:
            raise RuleSchemaError(f"{item_ctx} 必须指定有效的 in_pin 与 out_pin（或 pins: [in, out]）")
        if in_pin == out_pin:
            raise RuleSchemaError(f"{item_ctx} 串联器件的输入和输出须使用不同引脚")
        hops.append(ViaHopSpec(designator=designator, in_pin=in_pin, out_pin=out_pin))
    return hops


def load_rules(path: str | Path) -> PinEyeRuleSet:
    """读取并校验 PinEye YAML 规则文件。"""
    rule_path = Path(path)
    if not rule_path.is_file():
        raise RuleSchemaError(f"规则文件不存在: {rule_path}")

    try:
        data = yaml.load(rule_path.read_text(encoding="utf-8"), Loader=_RuleLoader)
    except (OSError, yaml.YAMLError) as exc:
        raise RuleSchemaError(f"规则 YAML 解析失败 ({rule_path}): {exc}") from exc

    if not isinstance(data, dict):
        raise RuleSchemaError("规则文件顶层必须为 YAML 对象")

    _check_keys(data, "version project connections isolated_nets bom_rules pinmux_constraints", "规则顶层")
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise RuleSchemaError(f"不支持的规则版本 version={version!r}，当前仅支持 version: 1")

    project = _opt_str(data, "project") or rule_path.stem

    connections: list[ConnectionRule] = []
    raw_conns = data.get("connections", [])
    if not isinstance(raw_conns, list):
        raise RuleSchemaError("'connections' 必须为列表")
    for idx, item in enumerate(raw_conns):
        ctx = f"connections[{idx}]"
        if not isinstance(item, dict):
            raise RuleSchemaError(f"{ctx} 必须为对象")
        rid = _req_str(item, "id", ctx)
        name = _opt_str(item, "name") or rid
        _check_keys(item, "id name from to via expected_net forbid_nets severity", ctx)
        source = _parse_endpoint(item.get("from"), f"{ctx}.from")
        target = _parse_endpoint(item.get("to"), f"{ctx}.to")
        via = _parse_via(item.get("via"), ctx)
        expected_net = _opt_str(item, "expected_net")
        if expected_net and via:
            raise RuleSchemaError(f"{ctx}: 使用 via 串联分段时请勿指定单一 expected_net")
        forbid_nets = _opt_str_list(item, "forbid_nets", ctx)
        connections.append(
            ConnectionRule(
                id=rid,
                name=name,
                source=source,
                target=target,
                via=via,
                expected_net=expected_net,
                forbid_nets=forbid_nets,
                severity=_parse_severity(item, ctx),
            )
        )

    isolated_nets: list[IsolatedNetRule] = []
    raw_iso = data.get("isolated_nets", [])
    if not isinstance(raw_iso, list):
        raise RuleSchemaError("'isolated_nets' 必须为列表")
    for idx, item in enumerate(raw_iso):
        ctx = f"isolated_nets[{idx}]"
        if not isinstance(item, dict):
            raise RuleSchemaError(f"{ctx} 必须为对象")
        rid = _req_str(item, "id", ctx)
        name = _opt_str(item, "name") or rid
        _check_keys(item, "id name endpoints severity", ctx)
        eps_raw = item.get("endpoints")
        if not isinstance(eps_raw, list) or len(eps_raw) < 2:
            raise RuleSchemaError(f"{ctx}.endpoints 至少需要 2 个引脚端点")
        endpoints = [_parse_endpoint(ep, f"{ctx}.endpoints[{i}]") for i, ep in enumerate(eps_raw)]
        isolated_nets.append(
            IsolatedNetRule(
                id=rid,
                name=name,
                endpoints=endpoints,
                severity=_parse_severity(item, ctx),
            )
        )

    bom_rules: list[BomRule] = []
    raw_bom = data.get("bom_rules", [])
    if not isinstance(raw_bom, list):
        raise RuleSchemaError("'bom_rules' 必须为列表")
    for idx, item in enumerate(raw_bom):
        ctx = f"bom_rules[{idx}]"
        if not isinstance(item, dict):
            raise RuleSchemaError(f"{ctx} 必须为对象")
        rid = _req_str(item, "id", ctx)
        name = _opt_str(item, "name") or rid
        _check_keys(item, "id name designators allowed_mpns allowed_supplier_parts allowed_footprints allowed_parts dnp severity", ctx)
        designators = _opt_str_list(item, "designators", ctx)
        if not designators:
            raise RuleSchemaError(f"{ctx}.designators 不能为空")
        allowed_mpns = _opt_str_list(item, "allowed_mpns", ctx)
        allowed_supplier_parts = _opt_str_list(item, "allowed_supplier_parts", ctx)
        allowed_footprints = _opt_str_list(item, "allowed_footprints", ctx)

        allowed_parts: list[AllowedPartPair] = []
        raw_pairs = item.get("allowed_parts", [])
        if not isinstance(raw_pairs, list):
            raise RuleSchemaError(f"{ctx}.allowed_parts 必须为列表")
        for p_idx, pair in enumerate(raw_pairs):
            if not isinstance(pair, dict):
                raise RuleSchemaError(f"{ctx}.allowed_parts[{p_idx}] 必须为对象")
            _check_keys(pair, "mpn supplier_part", f"{ctx}.allowed_parts[{p_idx}]")
            mpn = _opt_str(pair, "mpn")
            sp = _opt_str(pair, "supplier_part")
            if not mpn and not sp:
                raise RuleSchemaError(f"{ctx}.allowed_parts[{p_idx}] 需至少包含 mpn 或 supplier_part")
            allowed_parts.append(AllowedPartPair(mpn=mpn, supplier_part=sp))

        dnp = item.get("dnp", False)
        if not isinstance(dnp, bool):
            raise RuleSchemaError(f"{ctx}.dnp 必须为布尔值")
        if not dnp and not (allowed_mpns or allowed_supplier_parts or allowed_parts or allowed_footprints):
            raise RuleSchemaError(f"{ctx} 未配置任何允许的料号或封装约束")

        bom_rules.append(
            BomRule(
                id=rid,
                name=name,
                designators=designators,
                allowed_mpns=allowed_mpns,
                allowed_supplier_parts=allowed_supplier_parts,
                allowed_parts=allowed_parts,
                allowed_footprints=allowed_footprints,
                dnp=dnp,
                severity=_parse_severity(item, ctx),
            )
        )

    pinmux_constraints: list[PinMuxGroup] = []
    raw_mux = data.get("pinmux_constraints", [])
    if not isinstance(raw_mux, list):
        raise RuleSchemaError("'pinmux_constraints' 必须为列表")
    for idx, item in enumerate(raw_mux):
        ctx = f"pinmux_constraints[{idx}]"
        if not isinstance(item, dict):
            raise RuleSchemaError(f"{ctx} 必须为对象")
        _check_keys(item, "id designator description swappable_pins locked_pins", ctx)
        gid = _req_str(item, "id", ctx)
        des = _req_str(item, "designator", ctx)
        desc = _opt_str(item, "description") or gid
        swappable = _opt_str_list(item, "swappable_pins", ctx)
        if len(swappable) < 2:
            raise RuleSchemaError(f"{ctx}.swappable_pins 至少需要 2 个可交换引脚")
        locked = _opt_str_list(item, "locked_pins", ctx)
        if len(set(swappable)) != len(swappable):
            raise RuleSchemaError(f"{ctx}.swappable_pins 含重复引脚")
        for other in pinmux_constraints:
            if other.designator == des and (set(other.swappable_pins) & set(swappable)
                    or set(other.locked_pins) & set(swappable) or set(other.swappable_pins) & set(locked)):
                raise RuleSchemaError(f"{ctx} 与 {other.id} 的引脚约束冲突")
        pinmux_constraints.append(
            PinMuxGroup(
                id=gid,
                designator=des,
                description=desc,
                swappable_pins=swappable,
                locked_pins=locked,
            )
        )

    if not (connections or isolated_nets or bom_rules or pinmux_constraints):
        raise RuleSchemaError("规则文件没有任何检查或优化约束")
    return PinEyeRuleSet(
        version=version,
        project=project,
        connections=connections,
        isolated_nets=isolated_nets,
        bom_rules=bom_rules,
        pinmux_constraints=pinmux_constraints,
    )
