"""PinEye 确定性规则校验引擎。"""

from __future__ import annotations

from pineye.models import BomEntry, CheckFinding, CheckReport, NetlistData, NetPin
from pineye.parsers import inclusion_flag
from pineye.rules import (
    BomRule,
    ConnectionRule,
    IsolatedNetRule,
    PinEndpointSpec,
    PinEyeRuleSet,
)


def _format_pin_label(spec: PinEndpointSpec) -> str:
    if spec.pin and spec.pin_name:
        return f"{spec.pin} ({spec.pin_name})"
    return spec.pin or spec.pin_name


def _resolve_pin(
    netlist: NetlistData, spec: PinEndpointSpec
) -> tuple[NetPin | None, str | None]:
    """解析规则端点在网表中的实际引脚。未找到或有歧义时返回明确错误（Fail-Closed）。"""
    comp = netlist.components.get(spec.designator)
    if comp is None:
        return None, f"网表中未找到器件位号 '{spec.designator}'"

    if spec.pin:
        pin_obj = comp.pins_by_number.get(spec.pin)
        if pin_obj is None:
            return None, f"器件 '{spec.designator}' 不存在引脚编号 '{spec.pin}'"
        if spec.pin_name and pin_obj.name != spec.pin_name:
            for alias in comp.pins_by_name.get(spec.pin_name, []):
                if alias.number == spec.pin:
                    return alias, None
            return (
                None,
                f"器件 '{spec.designator}' 引脚 '{spec.pin}' 实际名称为 '{pin_obj.name}'，与预期 '{spec.pin_name}' 不符",
            )
        return pin_obj, None

    matches = comp.pins_by_name.get(spec.pin_name, [])
    if not matches:
        return None, f"器件 '{spec.designator}' 不存在引脚名称 '{spec.pin_name}'"
    if len(matches) > 1:
        nums = ", ".join(p.number for p in sorted(matches, key=lambda x: x.number))
        return (
            None,
            f"器件 '{spec.designator}' 引脚名称 '{spec.pin_name}' 存在多个匹配编号 ({nums})，请在规则中补充 pin 编号",
        )
    return matches[0], None


def _check_hop(
    rule: ConnectionRule,
    hop_label: str,
    left_spec: PinEndpointSpec,
    right_spec: PinEndpointSpec,
    netlist: NetlistData,
    expected_net: str = "",
) -> CheckFinding:
    left_pin, left_err = _resolve_pin(netlist, left_spec)
    right_pin, right_err = _resolve_pin(netlist, right_spec)

    des_pair = f"{left_spec.designator} -> {right_spec.designator}"
    pin_pair = f"{_format_pin_label(left_spec)} -> {_format_pin_label(right_spec)}"

    if left_err or right_err:
        errs = [e for e in (left_err, right_err) if e]
        return CheckFinding(
            rule_id=rule.id,
            rule_name=f"{rule.name}{hop_label}",
            category="connection",
            status="FAIL",
            severity=rule.severity,
            designator=des_pair,
            pin=pin_pair,
            expected=expected_net or "两端引脚存在且连通到同一网络",
            actual="; ".join(errs),
            hint="核对原理图位号、引脚编号及符号引脚命名是否与规则一致。",
        )

    assert left_pin is not None and right_pin is not None
    left_net = left_pin.net or "<未连接>"
    right_net = right_pin.net or "<未连接>"

    if not left_pin.net or not right_pin.net:
        return CheckFinding(
            rule_id=rule.id,
            rule_name=f"{rule.name}{hop_label}",
            category="connection",
            status="FAIL",
            severity=rule.severity,
            designator=des_pair,
            pin=pin_pair,
            expected=expected_net or "两端均接入有效网络且同网",
            actual=f"{left_spec.designator}.{left_pin.number}={left_net}, {right_spec.designator}.{right_pin.number}={right_net}",
            hint="检测到引脚悬空（未接入任何网络），请检查连线或网络标签。",
        )

    if left_pin.net != right_pin.net:
        return CheckFinding(
            rule_id=rule.id,
            rule_name=f"{rule.name}{hop_label}",
            category="connection",
            status="FAIL",
            severity=rule.severity,
            designator=des_pair,
            pin=pin_pair,
            expected=expected_net or f"同网连通 ({left_spec.designator}.{left_pin.number} == {right_spec.designator}.{right_pin.number})",
            actual=f"{left_spec.designator}.{left_pin.number}={left_net} != {right_spec.designator}.{right_pin.number}={right_net}",
            hint="两端未连接在同一网络（常见于串口 TX/RX 接反、错脚或网络标号拼写不一致）。",
        )

    if expected_net and left_pin.net != expected_net:
        return CheckFinding(
            rule_id=rule.id,
            rule_name=f"{rule.name}{hop_label}",
            category="connection",
            status="FAIL",
            severity=rule.severity,
            designator=des_pair,
            pin=pin_pair,
            expected=f"网络名={expected_net}",
            actual=f"实际网络名={left_pin.net}",
            hint="两端虽然同网，但网络名称与规则预期不一致。",
        )

    if left_pin.net in rule.forbid_nets:
        return CheckFinding(
            rule_id=rule.id,
            rule_name=f"{rule.name}{hop_label}",
            category="connection",
            status="FAIL",
            severity=rule.severity,
            designator=des_pair,
            pin=pin_pair,
            expected=f"不得接入禁止网络 {rule.forbid_nets}",
            actual=f"实际接入禁止网络={left_pin.net}",
            hint="信号误接到电源/地或禁止网络。",
        )

    return CheckFinding(
        rule_id=rule.id,
        rule_name=f"{rule.name}{hop_label}",
        category="connection",
        status="PASS",
        severity=rule.severity,
        designator=des_pair,
        pin=pin_pair,
        expected=expected_net or "同网连通",
        actual=f"net={left_pin.net}",
    )


def _evaluate_connection_rule(
    rule: ConnectionRule, netlist: NetlistData, bom_entries: dict[str, BomEntry]
) -> list[CheckFinding]:
    if rule.require_populated:
        absent = []
        for endpoint in (rule.source, rule.target):
            problem = _population_problem(endpoint.designator, bom_entries, netlist)
            if problem:
                absent.append(CheckFinding(
                    rule_id=rule.id, rule_name=rule.name, category="connection", status="FAIL",
                    severity=rule.severity, designator=endpoint.designator, pin=_format_pin_label(endpoint),
                    expected="功能连接的端点器件应贴装", actual=problem,
                    hint="核对所选贴装版本及功能要求。仅检查裸板焊盘时可显式关闭端点贴装要求。",
                ))
        if absent:
            return absent
    if not rule.via:
        return [_check_hop(rule, "", rule.source, rule.target, netlist, expected_net=rule.expected_net)]

    findings: list[CheckFinding] = []
    chain: list[PinEndpointSpec] = [rule.source]
    for hop in rule.via:
        chain.append(PinEndpointSpec(designator=hop.designator, pin=hop.in_pin))
        chain.append(PinEndpointSpec(designator=hop.designator, pin=hop.out_pin))
        exists, populated, *_ = _resolve_bom_fields(hop.designator, bom_entries, netlist)
        if not populated:
            start = f"{rule.source.designator}.{_format_pin_label(rule.source)}"
            end = f"{rule.target.designator}.{_format_pin_label(rule.target)}"
            findings.append(CheckFinding(
                rule_id=rule.id, rule_name=rule.name, category="connection", status="FAIL",
                severity=rule.severity, designator=hop.designator, pin=f"{hop.in_pin} -> {hop.out_pin}",
                expected=f"{start} 到 {end} 的串联路径需要贴装 {hop.designator}",
                actual=(f"串联器件 {hop.designator} 标记为 DNP，无法通过该器件连通"
                        if exists else f"BOM 缺少串联器件 {hop.designator}，无法确认该路径贴装"),
                hint="核对本版贴装清单及串联路径规则。"
            ))
    chain.append(rule.target)

    # 依次检查每个相邻节点对：(source -> via[0].in), (via[0].out -> via[1].in / target)...
    hop_count = len(chain) // 2
    for idx in range(hop_count):
        left_ep = chain[2 * idx]
        right_ep = chain[2 * idx + 1]
        findings.append(
            _check_hop(rule, f" [分段 {idx + 1}/{hop_count}]", left_ep, right_ep, netlist)
        )
    return findings


def _evaluate_isolated_net_rule(rule: IsolatedNetRule, netlist: NetlistData) -> list[CheckFinding]:
    resolved: list[tuple[PinEndpointSpec, NetPin]] = []
    missing_errors: list[str] = []

    for ep in rule.endpoints:
        pin_obj, err = _resolve_pin(netlist, ep)
        if err or pin_obj is None:
            missing_errors.append(err or f"未知错误: {ep.designator}")
        elif not pin_obj.net:
            missing_errors.append(f"{ep.designator}.{pin_obj.number} 缺少网络")
        else:
            resolved.append((ep, pin_obj))

    ep_summary_des = ", ".join(ep.designator for ep in rule.endpoints)
    ep_summary_pin = ", ".join(f"{ep.designator}.{_format_pin_label(ep)}" for ep in rule.endpoints)

    if missing_errors:
        return [
            CheckFinding(
                rule_id=rule.id,
                rule_name=rule.name,
                category="isolated_net",
                status="FAIL",
                severity=rule.severity,
                designator=ep_summary_des,
                pin=ep_summary_pin,
                expected="所有隔离端点存在且所在网络互不相同",
                actual="; ".join(missing_errors),
                hint="核对隔离端点的位号、引脚和网络字段。",
            )
        ]

    net_groups: dict[str, list[tuple[PinEndpointSpec, NetPin]]] = {}
    for ep, pin_obj in resolved:
        if pin_obj.net:
            net_groups.setdefault(pin_obj.net, []).append((ep, pin_obj))

    collisions = {net_name: items for net_name, items in sorted(net_groups.items()) if len(items) > 1}
    if collisions:
        findings: list[CheckFinding] = []
        for net_name, items in collisions.items():
            collided_des = " & ".join(ep.designator for ep, _ in items)
            collided_pins = " & ".join(f"{ep.designator}.{pin.number}({pin.name})" for ep, pin in items)
            findings.append(
                CheckFinding(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    category="isolated_net",
                    status="FAIL",
                    severity=rule.severity,
                    designator=collided_des,
                    pin=collided_pins,
                    expected="各隔离信号处于相互独立的网络",
                    actual=f"多路信号误并入同一网络 '{net_name}'",
                    hint="检查是否误使用了相同的网络标号（NetLabel）或连线短接。",
                )
            )
        return findings

    actual_nets = ", ".join(
        f"{ep.designator}.{pin.number}={pin.net or '<NC>'}" for ep, pin in resolved
    )
    return [
        CheckFinding(
            rule_id=rule.id,
            rule_name=rule.name,
            category="isolated_net",
            status="PASS",
            severity=rule.severity,
            designator=ep_summary_des,
            pin=ep_summary_pin,
            expected="所有隔离信号网络互不重叠",
            actual=actual_nets,
        )
    ]


def _resolve_bom_fields(
    designator: str,
    bom_entries: dict[str, BomEntry],
    netlist: NetlistData,
) -> tuple[bool, bool, str, str, str]:
    """汇总 BOM 与网表中的物料信息，返回 (exists_any, is_populated, mpn, supplier_part, footprint)。"""
    bom = bom_entries.get(designator)
    comp = netlist.components.get(designator)

    if bom is None and comp is None:
        return False, False, "", "", ""

    mpn = bom.manufacturer_part if bom else ""
    supplier_part = bom.supplier_part if bom else ""
    footprint = bom.footprint if bom else ""

    if bom is not None:
        if bom.populate is not None:
            is_populated = bom.populate
        elif comp is not None:
            is_populated = inclusion_flag(comp.add_into_bom) is not False
        else:
            is_populated = True
    else:
        # 仅存在于网表而不在 BOM 导出中：若 Add into BOM=no 则视作 DNP，否则视作 BOM 缺失
        if comp is not None and inclusion_flag(comp.add_into_bom) is False:
            is_populated = False
        else:
            return False, False, mpn, supplier_part, footprint

    return True, is_populated, mpn, supplier_part, footprint


def _population_problem(designator: str, bom: dict[str, BomEntry], netlist: NetlistData) -> str:
    exists, populated, *_ = _resolve_bom_fields(designator, bom, netlist)
    if not exists:
        return f"BOM 缺少功能端点 {designator}，无法确认贴装"
    return "" if populated else f"功能端点 {designator} 标记为 DNP"


def _evaluate_bom_rule(
    rule: BomRule,
    bom_entries: dict[str, BomEntry],
    netlist: NetlistData,
) -> list[CheckFinding]:
    findings: list[CheckFinding] = []
    for designator in sorted(rule.designators):
        exists_any, is_populated, mpn, supplier_part, footprint = _resolve_bom_fields(
            designator, bom_entries, netlist
        )

        if not exists_any:
            findings.append(
                CheckFinding(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    category="bom",
                    status="FAIL",
                    severity=rule.severity,
                    designator=designator,
                    pin="-",
                    expected="BOM 中存在该位号且符合用料规则",
                    actual="下单 BOM 中未找到该位号，亦无明确的不贴片标记",
                    hint="确认原理图位号是否被重命名或遗漏加入 BOM。",
                )
            )
            continue

        if rule.dnp:
            if is_populated:
                findings.append(
                    CheckFinding(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        category="bom",
                        status="FAIL",
                        severity=rule.severity,
                        designator=designator,
                        pin="-",
                        expected="DNP（不贴片 / Add into BOM=no）",
                        actual=f"当前标记为贴片 (MPN={mpn or '<空>'}, Footprint={footprint or '<空>'})",
                        hint="如该器件本版不贴片，请在原理图属性中将 Add into BOM 设为 no。",
                    )
                )
            else:
                findings.append(
                    CheckFinding(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        category="bom",
                        status="PASS",
                        severity=rule.severity,
                        designator=designator,
                        pin="-",
                        expected="DNP（不贴片）",
                        actual="已标记为不贴片 (DNP)",
                    )
                )
            continue

        if not is_populated:
            findings.append(
                CheckFinding(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    category="bom",
                    status="FAIL",
                    severity=rule.severity,
                    designator=designator,
                    pin="-",
                    expected="贴片器件（Populate）",
                    actual="当前标记为 DNP / 未加入 BOM",
                    hint="请检查原理图该元件的 Add into BOM 属性。",
                )
            )
            continue

        reasons: list[str] = []
        expected_parts_desc: list[str] = []

        if rule.allowed_footprints:
            expected_parts_desc.append(f"封装∈{rule.allowed_footprints}")
            if footprint not in rule.allowed_footprints:
                reasons.append(f"封装不匹配: 实际 '{footprint or '<空>'}'")

        if rule.allowed_mpns:
            expected_parts_desc.append(f"MPN∈{rule.allowed_mpns}")
            if mpn not in rule.allowed_mpns:
                reasons.append(f"原厂型号(MPN)不匹配: 实际 '{mpn or '<空>'}'")

        if rule.allowed_supplier_parts:
            expected_parts_desc.append(f"立创编号∈{rule.allowed_supplier_parts}")
            if supplier_part not in rule.allowed_supplier_parts:
                reasons.append(f"立创编号不匹配: 实际 '{supplier_part or '<空>'}'")

        if rule.allowed_parts:
            pair_strs = [
                f"({p.mpn or '*'}, {p.supplier_part or '*'})" for p in rule.allowed_parts
            ]
            expected_parts_desc.append(f"物料组合∈[{', '.join(pair_strs)}]")
            matched_pair = any(
                (not p.mpn or p.mpn == mpn)
                and (not p.supplier_part or p.supplier_part == supplier_part)
                for p in rule.allowed_parts
            )
            if not matched_pair:
                reasons.append(
                    f"物料组合不在白名单内: 实际 MPN='{mpn or '<空>'}', 立创编号='{supplier_part or '<空>'}'"
                )

        actual_desc = f"MPN={mpn or '<空>'}, 立创编号={supplier_part or '<空>'}, 封装={footprint or '<空>'}"
        expected_desc = "; ".join(expected_parts_desc)

        if reasons:
            findings.append(
                CheckFinding(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    category="bom",
                    status="FAIL",
                    severity=rule.severity,
                    designator=designator,
                    pin="-",
                    expected=expected_desc,
                    actual=f"{actual_desc}（{'; '.join(reasons)}）",
                    hint="疑似同封装错料或未在白名单内的替代料，请在发板/SMT 下单前确认。",
                )
            )
        else:
            findings.append(
                CheckFinding(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    category="bom",
                    status="PASS",
                    severity=rule.severity,
                    designator=designator,
                    pin="-",
                    expected=expected_desc,
                    actual=actual_desc,
                )
            )

    return findings


def _electrical_checks(rules: PinEyeRuleSet, netlist: NetlistData, bom: dict[str, BomEntry]) -> list[CheckFinding]:
    """按用户声明的供电、容限及逻辑阈值检查，电平转换器两侧分别声明。"""
    findings = []
    voltages = {domain.id: domain.voltage for domain in rules.power_domains}
    supply_nets = {domain.net for domain in rules.power_domains}
    unverified_supplies = set()
    for domain in rules.power_domains:
        for supply in domain.pins:
            spec = supply.endpoint
            pin, error = _resolve_pin(netlist, spec)
            error = error or _population_problem(spec.designator, bom, netlist)
            valid = not error and pin is not None and pin.net == domain.net and supply.min_v <= domain.voltage <= supply.max_v
            if not valid:
                unverified_supplies.add((domain.id, spec.designator))
            findings.append(CheckFinding(
                rule_id=domain.id, rule_name=f"电源域 {domain.id}", category="power",
                status="PASS" if valid else "FAIL", severity="error", designator=spec.designator,
                pin=_format_pin_label(spec), expected=f"{domain.net}，{supply.min_v:g} 至 {supply.max_v:g} V",
                actual=error or f"{pin.net or '悬空'}，声明供电 {domain.voltage:g} V",
                hint="按器件工作范围核对电源网络及规则中的标称供电。",
            ))
    for rule in rules.io_levels:
        driver, left_error = _resolve_pin(netlist, rule.source)
        receiver, right_error = _resolve_pin(netlist, rule.target)
        left_error = left_error or _population_problem(rule.source.designator, bom, netlist)
        right_error = right_error or _population_problem(rule.target.designator, bom, netlist)
        errors = [message for message in (left_error, right_error) if message]
        level = voltages[rule.domain]
        limits = []
        if (rule.domain, rule.source.designator) in unverified_supplies:
            errors.append(f"驱动器件 {rule.source.designator} 的 {rule.domain} 供电引脚检查失败")
        if driver and receiver:
            if not driver.net or driver.net != receiver.net or driver == receiver:
                errors.append(f"需两个直接同网的不同端点，实际为 {driver.net or '悬空'} / {receiver.net or '悬空'}")
            elif driver.net in supply_nets or driver.net.upper() in {"GND", "AGND", "DGND", "VSS"}:
                errors.append(f"IO 信号两端均连接到供电或地网络 {driver.net}")
        if rule.max_input_v is not None:
            limits.append(f"输入上限 {rule.max_input_v:g} V")
            if level > rule.max_input_v:
                errors.append(f"驱动域 {level:g} V 超过输入上限 {rule.max_input_v:g} V")
        if rule.voh_min is not None:
            limits.append(f"VOH≥VIH ({rule.voh_min:g} / {rule.vih_min:g} V)")
            if rule.voh_min < rule.vih_min:
                errors.append("输出高电平下限不足")
        else:
            limits.append("VOH/VIH 未声明")
        if rule.vol_max is not None:
            limits.append(f"VOL≤VIL ({rule.vol_max:g} / {rule.vil_max:g} V)")
            if rule.vol_max > rule.vil_max:
                errors.append("输出低电平上限过高")
        else:
            limits.append("VOL/VIL 未声明")
        missing_limit = rule.max_input_v is None
        if missing_limit:
            limits.append("需声明输入耐压")
        actual = "；".join(errors) or f"{rule.domain} 标称 {level:g} V 同网直连"
        if missing_limit:
            actual += "，缺少 max_input_v"
        findings.append(CheckFinding(
            rule_id=rule.id, rule_name=f"IO 电平 {rule.id}", category="io_level",
            status="FAIL" if errors or missing_limit else "PASS",
            severity="warning" if missing_limit and not errors else "error",
            designator=f"{rule.source.designator} -> {rule.target.designator}",
            pin=f"{_format_pin_label(rule.source)} -> {_format_pin_label(rule.target)}",
            expected="，".join(limits), actual=actual,
            hint="核对数据手册中该工作模式的容限和逻辑阈值。电平转换器两侧请分别声明。",
        ))
    return findings


def run_checks(
    rules: PinEyeRuleSet,
    netlist: NetlistData,
    bom_entries: dict[str, BomEntry],
) -> CheckReport:
    """按固定确定性顺序执行所有规则校验。"""
    findings: list[CheckFinding] = []

    for conn_rule in rules.connections:
        findings.extend(_evaluate_connection_rule(conn_rule, netlist, bom_entries))

    for iso_rule in rules.isolated_nets:
        findings.extend(_evaluate_isolated_net_rule(iso_rule, netlist))

    for bom_rule in rules.bom_rules:
        findings.extend(_evaluate_bom_rule(bom_rule, bom_entries, netlist))

    findings.extend(_electrical_checks(rules, netlist, bom_entries))
    total = len(findings)
    failed_errors = sum(1 for f in findings if f.status == "FAIL" and f.severity == "error")
    warnings = sum(1 for f in findings if f.status == "FAIL" and f.severity == "warning")
    passed = sum(1 for f in findings if f.status == "PASS")

    return CheckReport(
        project_name=rules.project,
        rule_version=rules.version,
        total=total,
        passed=passed,
        failed=failed_errors,
        warnings=warnings,
        findings=findings,
    )
