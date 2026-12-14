"""PinEye 本地 STDIO MCP Server（暴露 4 大评审能力与人工忽略工具给任意 MCP 客户端）。"""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from pineye import __version__
from pineye.cost import analyze_bom_cost
from pineye.exporter import export_live_session, export_project
from pineye.ignores import add_ignore, load_ignores
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.reporter import (
    cost_report_to_dict,
    render_cost_markdown,
    render_stage_review_markdown,
    stage_review_to_dict,
)
from pineye.rules import load_rules
from pineye.snapshots import FILES, evidence_source, verify_inputs
from pineye.scoring import pre_fab_signoff, review_placement, review_schematic

TOOLS_SCHEMA = [
    {
        "name": "review_schematic",
        "description": "按钮 1【原理图确认】：对原理图执行规则与通用硬件启发式检查（串口冲突、耐压核对、I2C上拉、MCU硬件外设提示），返回红黄绿灯、0~100 评分及可忽略项 Key。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "可选：.epro2 工程路径（与 live/netlist+bom 三选一）"},
                "live": {"type": "boolean", "description": "是否直连当前已打开的嘉立创 EDA 窗口"},
                "session_id": {"type": "string", "description": "可选：指定 EDA 会话 ID"},
                "netlist": {"type": "string", "description": "离线网表 JSON 路径"},
                "bom": {"type": "string", "description": "离线 BOM CSV 路径"},
                "rules": {"type": "string", "description": "可选：PinEye YAML 规则路径"},
                "ignores_file": {"type": "string", "description": "可选：人工忽略列表 JSON 路径"},
            },
        },
    },
    {
        "name": "review_placement",
        "description": "按钮 2【布局后中期确认】：检查去耦电容/晶振布局距离，并在 PinMux 约束范围内计算减少飞线交叉（打结）与换层的引脚优化建议与评分。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "live": {"type": "boolean"},
                "session_id": {"type": "string"},
                "netlist": {"type": "string"},
                "pcb": {"type": "string"},
                "rules": {"type": "string"},
                "ignores_file": {"type": "string"},
            },
        },
    },
    {
        "name": "pre_fab_signoff",
        "description": "按钮 3【投板前确认】：综合原理图、BOM 完整性、布局合理性与 DRC，输出综合评分、红黄绿灯及 GO / CONDITIONAL_GO / NO_GO 投板建议。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "live": {"type": "boolean"},
                "session_id": {"type": "string"},
                "netlist": {"type": "string"},
                "bom": {"type": "string"},
                "snapshot": {"type": "string", "description": "同批离线快照目录，自动读取已有的两端 DRC"},
                "include_drc": {"type": "boolean", "description": "随 project 或 live 采集两端详细 DRC"},
                "sch_drc": {"type": "array", "description": "原理图 DRC 明细"},
                "pcb_drc": {"description": "PCB DRC 明细数组或包含 violations 的结果对象"},
                "pcb": {"type": "string"},
                "rules": {"type": "string"},
                "ignores_file": {"type": "string"},
            },
        },
    },
    {
        "name": "optimize_bom_cost",
        "description": "按钮 4【成本优化】：分析 BOM 基础库 (Basic) 覆盖率、产生 SMT 换料费的扩展库无源器件，以及同参数多料号分散归一机会。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "live": {"type": "boolean"},
                "session_id": {"type": "string"},
                "netlist": {"type": "string"},
                "bom": {"type": "string"},
            },
        },
    },
    {
        "name": "ignore_warning",
        "description": "人工确认忽略指定的黄灯警告 Key（红灯错误不可忽略），持久化保存到 ignores_file。",
        "inputSchema": {
            "type": "object",
            "required": ["ignores_file", "finding_key"],
            "properties": {
                "ignores_file": {"type": "string", "description": "保存忽略记录的 JSON 文件路径"},
                "finding_key": {"type": "string", "description": "要忽略的黄灯条目 finding_key"},
                "reason": {"type": "string", "description": "人工确认理由"},
            },
        },
    },
]


def _load_inputs_from_args(args: dict[str, Any], need_bom: bool, need_pcb: bool, *,
                           signoff: bool = False) -> tuple[Any, dict, dict | None, dict]:
    live = args.get("live", False)
    if not isinstance(live, bool):
        raise ValueError("live 必须是布尔值")
    for key in ("netlist", "bom", "pcb", "project", "session_id"):
        value = args.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{key} 必须是非空字符串")

    use_live = live or bool(args.get("session_id"))
    use_project = bool(args.get("project"))
    use_files = any(args.get(key) for key in ("netlist", "bom", "pcb"))
    if sum((use_live, use_project, use_files)) != 1:
        raise ValueError("请选择一个数据来源：离线快照、project 工程或 live/session_id 活动会话")

    drc = {key: args.get(key) for key in ("sch_drc", "pcb_drc")}
    include_drc = args.get("include_drc", False)
    if not isinstance(include_drc, bool):
        raise ValueError("include_drc 必须是布尔值")
    if include_drc and (use_files or not signoff):
        raise ValueError("include_drc 仅适用于工程或活动会话签核")
    if not use_files and any(value is not None for value in drc.values()):
        raise ValueError("工程签核请用 include_drc 采集同批 DRC")
    if use_files:
        if not args.get("netlist"):
            raise ValueError("离线模式缺少 netlist")
        if need_bom and not args.get("bom"):
            raise ValueError("离线模式缺少 bom")
        if need_pcb and not args.get("pcb"):
            raise ValueError("离线模式缺少 pcb")
        manifest = verify_inputs({key: args.get(key) for key in ("netlist", "bom", "pcb")})
        if signoff and (manifest or args.get('snapshot')):
            folder = Path(args["netlist"]).parent
            for key, supplied in drc.items():
                path = folder / FILES[key]
                expected = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
                if supplied is not None and supplied != expected:
                    raise ValueError(f"{path.name} 与快照清单批次不符")
                drc[key] = expected
        netlist = parse_netlist_json(args["netlist"])
        bom = parse_bom_csv(args["bom"]) if args.get("bom") else {}
        pcb = json.loads(Path(args["pcb"]).read_text(encoding="utf-8")) if args.get("pcb") else None
        return netlist, bom, pcb, dict(drc, snapshot=evidence_source(manifest))

    with tempfile.TemporaryDirectory(prefix="pineye_mcp_") as tmp_dir:
        if use_live:
            artifacts = export_live_session(
                out_dir=tmp_dir,
                session_id=args.get("session_id"),
                include_pcb=need_pcb, include_drc=include_drc,
            )
        else:
            artifacts = export_project(
                project_path=args["project"],
                out_dir=tmp_dir,
                include_pcb=need_pcb, include_drc=include_drc,
            )

        netlist = parse_netlist_json(artifacts.netlist_path)
        bom = parse_bom_csv(artifacts.bom_path)
        pcb = (
            json.loads(artifacts.pcb_layout_path.read_text(encoding="utf-8"))
            if artifacts.pcb_layout_path
            else None
        )
        if include_drc:
            for key in drc:
                path = getattr(artifacts, key + "_path")
                if path is None:
                    raise ValueError(f"缺少 {FILES[key]}，请重新采集")
                drc[key] = json.loads(path.read_text(encoding="utf-8"))
        return netlist, bom, pcb, dict(drc, snapshot=evidence_source(None, session=True))


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """执行 MCP 工具并返回结构化内容。"""
    if name == "ignore_warning":
        updated = add_ignore(
            args["ignores_file"],
            args["finding_key"],
            reason=str(args.get("reason") or "人工确认忽略"),
        )
        return {"ok": True, "ignoresCount": len(updated), "markdown": f"已记录忽略 `{args['finding_key']}`。"}

    rules = load_rules(args["rules"]) if args.get("rules") else None
    ignores = load_ignores(args.get("ignores_file"))

    if name == "review_schematic":
        netlist, bom, _, _ = _load_inputs_from_args(args, need_bom=True, need_pcb=False)
        res = review_schematic(netlist, bom, rules=rules, ignores=ignores)
        return stage_review_to_dict(res)

    if name == "review_placement":
        netlist, _, pcb, _ = _load_inputs_from_args(args, need_bom=False, need_pcb=True)
        assert pcb is not None
        res = review_placement(netlist, pcb, rules=rules, ignores=ignores)
        return stage_review_to_dict(res)

    if name == "pre_fab_signoff":
        if "snapshot" in args:
            if not isinstance(args["snapshot"], str) or not args["snapshot"].strip():
                raise ValueError("snapshot 必须是非空路径")
            if any(args.get(k) is not None for k in FILES) or any(args.get(k) for k in ("project", "live", "session_id")):
                raise ValueError("请选择一个数据来源，snapshot 不能与其他输入混用")
            folder = Path(args["snapshot"])
            args = dict(args, netlist=str(folder / FILES["netlist"]), bom=str(folder / FILES["bom"]))
            if (folder / FILES["pcb"]).is_file():
                args["pcb"] = str(folder / FILES["pcb"])
        need_pcb = bool(args.get("pcb") or args.get("project") or args.get("live") or args.get("session_id"))
        netlist, bom, pcb, evidence = _load_inputs_from_args(args, need_bom=True, need_pcb=need_pcb, signoff=True)
        res = pre_fab_signoff(netlist, bom, pcb_layout=pcb, rules=rules, ignores=ignores,
                              sch_drc=evidence["sch_drc"], pcb_drc=evidence["pcb_drc"])
        res = replace(res, evidence={**res.evidence, "snapshot": evidence["snapshot"]})
        return stage_review_to_dict(res)

    if name == "optimize_bom_cost":
        netlist, bom, _, _ = _load_inputs_from_args(args, need_bom=True, need_pcb=False)
        res = analyze_bom_cost(netlist, bom)
        return cost_report_to_dict(res)

    raise ValueError(f"未知 MCP 工具: {name}")


def process_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """处理单条 MCP JSON-RPC 2.0 请求。"""
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "pineye-mcp", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}}

    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            payload = handle_tool_call(tool_name, tool_args)
            md = payload.get("markdown") or json.dumps(payload, ensure_ascii=False, indent=2)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": md}],
                    "structuredContent": payload,
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"[PinEye MCP ERROR] {exc}"}],
                    "isError": True,
                },
            }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio_mcp() -> int:
    """运行 STDIO MCP Server 循环（支持按行 JSON-RPC）。"""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        reply = process_jsonrpc_message(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
