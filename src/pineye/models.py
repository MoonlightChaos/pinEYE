"""PinEye 核心数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

StatusType = Literal["PASS", "FAIL"]
SeverityType = Literal["error", "warning"]


@dataclass(frozen=True)
class NetPin:
    """网表中单个引脚的连接信息。"""

    designator: str
    number: str
    name: str
    net: str
    pin_class: str = ""


@dataclass(frozen=True)
class NetComponent:
    """网表中单个元件的属性与引脚集合。"""

    designator: str
    unique_id: str
    device_name: str
    footprint_name: str
    manufacturer_part: str
    supplier_part: str
    add_into_bom: str
    convert_to_pcb: str
    description: str = ""
    jlcpcb_part_class: str = ""
    pins_by_number: dict[str, NetPin] = field(default_factory=dict)
    pins_by_name: dict[str, list[NetPin]] = field(default_factory=dict)


@dataclass(frozen=True)
class NetlistData:
    """解析后的原理图网表索引。"""

    version: str
    project_id: str
    components: dict[str, NetComponent]
    nets: dict[str, list[NetPin]]


@dataclass(frozen=True)
class BomEntry:
    """BOM 表中单个位号的物料记录。"""

    designator: str
    footprint: str
    value: str
    comment: str
    manufacturer_part: str
    manufacturer: str
    supplier_part: str
    supplier: str
    quantity: int = 1
    raw_designators: str = ""
    populate: bool | None = None


@dataclass(frozen=True)
class CheckFinding:
    """单条确定性校验结果（通过或失败）。"""

    rule_id: str
    rule_name: str
    category: Literal["connection", "isolated_net", "bom", "power", "io_level"]
    status: StatusType
    severity: SeverityType
    designator: str
    pin: str
    expected: str
    actual: str
    hint: str = ""


@dataclass(frozen=True)
class CheckReport:
    """完整校验报告。"""

    project_name: str
    rule_version: int
    total: int
    passed: int
    failed: int
    warnings: int
    findings: list[CheckFinding]

    @property
    def overall_status(self) -> StatusType:
        """只要存在 error 级别失败则整体 FAIL。"""
        return "FAIL" if self.failed > 0 else "PASS"
