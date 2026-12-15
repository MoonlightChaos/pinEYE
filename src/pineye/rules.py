"""PinEye YAML 规则加载与格式校验器。"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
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
    require_populated: bool = True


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
class SupplyPin:
    endpoint: PinEndpointSpec
    min_v: float
    max_v: float


@dataclass(frozen=True)
class PowerDomain:
    id: str
    net: str
    voltage: float
    pins: list[SupplyPin]


@dataclass(frozen=True)
class IOLevelRule:
    id: str
    source: PinEndpointSpec
    target: PinEndpointSpec
    domain: str
    max_input_v: float | None
    voh_min: float | None
    vih_min: float | None
    vol_max: float | None
    vil_max: float | None


@dataclass(frozen=True)
class PinEyeRuleSet:
    """完整的 PinEye 项目规则集。"""

    version: int
    project: str
    connections: list[ConnectionRule] = field(default_factory=list)
    isolated_nets: list[IsolatedNetRule] = field(default_factory=list)
    bom_rules: list[BomRule] = field(default_factory=list)
    pinmux_constraints: list[PinMuxGroup] = field(default_factory=list)
    power_domains: list[PowerDomain] = field(default_factory=list)
    io_levels: list[IOLevelRule] = field(default_factory=list)

    def endpoints(self):
        """所有被显式设计约束引用的引脚，供规则覆盖率及优化器使用。"""
        for rule in self.connections:
            yield rule.id, rule.source
            yield rule.id, rule.target
            for via in rule.via:
                yield rule.id, PinEndpointSpec(via.designator, via.in_pin)
                yield rule.id, PinEndpointSpec(via.designator, via.out_pin)
        for rule in self.isolated_nets:
            for endpoint in rule.endpoints:
                yield rule.id, endpoint
        for domain in self.power_domains:
            for pin in domain.pins:
                yield domain.id, pin.endpoint
        for rule in self.io_levels:
            yield rule.id, rule.source
            yield rule.id, rule.target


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
    if type(val) not in (str, int):
        raise RuleSchemaError(f"字段 '{key}' 必须为字符串或整数")
    return str(val).strip()


def _opt_str_list(obj: dict[str, Any], key: str, ctx: str) -> list[str]:
    val = obj.get(key)
    if val is None:
        return []
    if not isinstance(val, list) or not all(type(x) in (str, int) and str(x).strip() for x in val):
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


def _voltage(row: dict, key: str, ctx: str) -> float:
    value = row.get(key)
    if type(value) not in (int, float) or abs(value) > 1e6 or not math.isfinite(value):
        raise RuleSchemaError(f"{ctx}.{key} 必须为有限的伏特数值")
    return float(value)


def _electrical_rows(data: dict, section: str, fields: str):
    rows = data.get(section, [])
    if not isinstance(rows, list):
        raise RuleSchemaError(f"{section} 必须为列表")
    for index, row in enumerate(rows):
        ctx = f"{section}[{index}]"
        if not isinstance(row, dict):
            raise RuleSchemaError(f"{ctx} 必须为对象")
        _check_keys(row, fields, ctx)
        yield row, ctx


def _parse_electrical(data: dict, existing_ids: set[str]) -> tuple[list[PowerDomain], list[IOLevelRule]]:
    ids = set(existing_ids)
    domains = {}
    supply_endpoints = set()
    for row, ctx in _electrical_rows(data, "power_domains", "id net voltage pins"):
        name = _req_str(row, "id", ctx)
        net = _req_str(row, "net", ctx)
        if name in ids or any(d.net == net for d in domains.values()):
            raise RuleSchemaError(f"{ctx} 重复声明规则 ID 或供电网络 {name} / {net}")
        ids.add(name)
        pins = []
        for pin, index in _electrical_rows(row, "pins", "designator pin pin_name min_v max_v"):
            context = f"{ctx}.{index}"
            spec = _parse_endpoint({k: v for k, v in pin.items() if k not in ("min_v", "max_v")}, context)
            low = _voltage(pin, "min_v", context)
            high = _voltage(pin, "max_v", context)
            if low > high:
                raise RuleSchemaError(f"{context} 最小值不能超过最大值")
            key = (spec.designator, "number" if spec.pin else "name", spec.pin or spec.pin_name)
            if key in supply_endpoints:
                raise RuleSchemaError(f"{context} 重复声明供电引脚 {spec.designator}.{key[2]}")
            supply_endpoints.add(key)
            pins.append(SupplyPin(spec, low, high))
        if not pins:
            raise RuleSchemaError(f"{ctx} 需要至少一个供电引脚及其工作范围")
        domains[name] = PowerDomain(name, net, _voltage(row, "voltage", ctx), pins)

    levels = []
    fields = "id from to domain max_input_v voh_min vih_min vol_max vil_max"
    for row, ctx in _electrical_rows(data, "io_levels", fields):
        name = _req_str(row, "id", ctx)
        if name in ids:
            raise RuleSchemaError(f"{ctx} 重复声明规则 ID {name}")
        ids.add(name)
        domain = _req_str(row, "domain", ctx)
        if domain not in domains:
            raise RuleSchemaError(f"{ctx} 未声明驱动电源域 {domain}")
        source = _parse_endpoint(row.get("from"), f"{ctx}.from")
        target = _parse_endpoint(row.get("to"), f"{ctx}.to")
        if not any(pin.endpoint.designator == source.designator for pin in domains[domain].pins):
            raise RuleSchemaError(f"{ctx} 驱动器件未列入电源域 {domain}")
        for left, right in (("voh_min", "vih_min"), ("vol_max", "vil_max")):
            if (left in row) != (right in row):
                raise RuleSchemaError(f"{ctx} 需要同时提供 {left} 与 {right}")
        limits = {key: _voltage(row, key, ctx) if key in row else None
                  for key in ("max_input_v", "voh_min", "vih_min", "vol_max", "vil_max")}
        for high, low in (("vih_min", "vil_max"), ("voh_min", "vol_max")):
            if limits[high] is not None and limits[low] is not None and limits[high] <= limits[low]:
                raise RuleSchemaError(f"{ctx}.{high} 须高于 {low}，请核对逻辑高低阈值")
        levels.append(IOLevelRule(name, source, target, domain, **limits))
    return list(domains.values()), levels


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

    _check_keys(data, "version project connections isolated_nets bom_rules pinmux_constraints power_domains io_levels", "规则顶层")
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
        _check_keys(item, "id name from to via expected_net forbid_nets severity require_populated", ctx)
        require_populated = item.get("require_populated", True)
        if type(require_populated) is not bool:
            raise RuleSchemaError(f"{ctx}.require_populated 必须为布尔值")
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
                require_populated=require_populated,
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

    existing_ids = {rule.id for group in (connections, isolated_nets, bom_rules, pinmux_constraints) for rule in group}
    power_domains, io_levels = _parse_electrical(data, existing_ids)
    if not (connections or isolated_nets or bom_rules or pinmux_constraints or power_domains):
        raise RuleSchemaError("规则文件没有任何检查或优化约束")
    return PinEyeRuleSet(
        version=version,
        project=project,
        connections=connections,
        isolated_nets=isolated_nets,
        bom_rules=bom_rules,
        pinmux_constraints=pinmux_constraints,
        power_domains=power_domains,
        io_levels=io_levels,
    )
