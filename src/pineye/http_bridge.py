"""本地 HTTP Bridge 服务（供嘉立创 EDA `.eext` 四按钮扩展面板直接调用 PinEye 核心引擎）。"""

from __future__ import annotations

import json
import tempfile
import ipaddress
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from pineye import __version__
from pineye.web_api import ACTIONS, handle_workbench
from pineye.workbench import doctor, workbench_html
from pineye.ai_client import AIConfig, request_ai_advice
from pineye.cost import analyze_bom_cost
from pineye.intent import draft_rules
from pineye.ignores import add_ignore, load_ignores
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.reporter import cost_report_to_dict, stage_review_to_dict
from pineye.rules import load_rules
from pineye.scoring import pre_fab_signoff, review_placement, review_schematic


def _parse_inline_inputs(body: dict[str, Any]) -> tuple[Any, dict, dict | None, Any, dict]:
    with tempfile.TemporaryDirectory(prefix="pineye_http_") as tmp_dir:
        tmp = Path(tmp_dir)
        net_raw = body.get("netlist")
        if not net_raw:
            raise ValueError("请求体缺少 netlist 数据")
        net_path = tmp / "netlist.json"
        net_path.write_text(
            net_raw if isinstance(net_raw, str) else json.dumps(net_raw, ensure_ascii=False),
            encoding="utf-8",
        )
        netlist = parse_netlist_json(net_path)

        bom_entries = {}
        bom_raw = body.get("bomCsv") or body.get("bom")
        if bom_raw:
            bom_path = tmp / "bom.csv"
            if isinstance(bom_raw, str):
                bom_path.write_text(bom_raw, encoding="utf-8")
            bom_entries = parse_bom_csv(bom_path)

        rules = None
        rules_raw = body.get("rulesYaml") or body.get("rules")
        if rules_raw:
            rules_path = tmp / "rules.yaml"
            rules_path.write_text(
                rules_raw if isinstance(rules_raw, str) else yaml.safe_dump(rules_raw, allow_unicode=True),
                encoding="utf-8",
            )
            rules = load_rules(rules_path)

        pcb_layout = body.get("pcbLayout")
        if isinstance(pcb_layout, str) and pcb_layout.strip():
            pcb_layout = json.loads(pcb_layout)

        ignores = body.get("ignores") if isinstance(body.get("ignores"), dict) else {}
        return netlist, bom_entries, pcb_layout, rules, ignores


def handle_api_request(path: str, body: dict[str, Any], default_ignores_path: Path | None = None) -> dict[str, Any]:
    """纯函数分发 HTTP API 请求，便于单元测试与服务器复用。"""
    if path == "/api/ignore-warning":
        if "ignoresPath" in body:
            raise ValueError("请使用 serve --ignores-file 设置忽略列表路径")
        target_path = default_ignores_path or Path(".pineye-ignores.json")
        key = str(body.get("findingKey") or "").strip()
        if not key:
            raise ValueError("缺少 findingKey")
        updated = add_ignore(target_path, key, reason=str(body.get("reason") or "EDA 插件面板人工确认忽略"))
        return {"ok": True, "ignores": updated}

    if path == "/api/draft-rules":
        inputs = {key: body.get(key) for key in ("netlist", "bomCsv", "bom")}
        netlist, bom_entries, *_ = _parse_inline_inputs(inputs)
        if not bom_entries:
            raise ValueError("生成规则需要提供 BOM")
        return {"ok": True, **draft_rules(netlist, bom_entries)}

    netlist, bom_entries, pcb_layout, rules, inline_ignores = _parse_inline_inputs(body)
    if path in ("/api/optimize-cost", "/api/pre-fab-signoff", "/api/review-schematic") and not bom_entries:
        raise ValueError("缺少包含器件明细的 BOM")
    # 面板每次传递当前工程的确认列表。仅显式配置的服务端策略可叠加到该列表。
    policy = default_ignores_path
    if policy is None and "ignores" not in body:
        policy = Path(".pineye-ignores.json")
    file_ignores = load_ignores(policy)
    ignores = {**file_ignores, **inline_ignores}
    ai_cfg = AIConfig.from_env_or_dict(body.get("aiConfig"))

    if path == "/api/review-schematic":
        res = review_schematic(
            netlist,
            bom_entries,
            rules=rules,
            ignores=ignores,
            sch_drc=body.get("schDrc"),
        )
        out = stage_review_to_dict(res)
        if ai_cfg.enabled:
            prompt = (
                f"请用中文简明解读以下原理图检查结果（工程 {res.project_name}，得分 {res.summary.score}/100，状态 {res.summary.light}），"
                f"指出最优先处理项并给出改板建议：\n{out['markdown'][:4000]}"
            )
            ai_text = request_ai_advice("你是资深硬件原理图评审专家，请简洁指出实质风险，不要编造未提供的数据。", prompt, ai_cfg)
            out["aiSummary"] = ai_text
        return out

    if path == "/api/review-placement":
        if not pcb_layout:
            raise ValueError("布局确认需要提供 pcbLayout 数据")
        res = review_placement(netlist, pcb_layout, rules=rules, ignores=ignores)
        out = stage_review_to_dict(res)
        if ai_cfg.enabled:
            prompt = f"请结合以下布局评估与飞线优化数据给出简洁布局改进建议：\n{out['markdown'][:4000]}"
            out["aiSummary"] = request_ai_advice("你是资深 PCB Layout 评审专家。", prompt, ai_cfg)
        return out

    if path == "/api/pre-fab-signoff":
        res = pre_fab_signoff(
            netlist,
            bom_entries,
            pcb_layout=pcb_layout,
            rules=rules,
            ignores=ignores,
            sch_drc=body.get("schDrc"),
            pcb_drc=body.get("pcbDrc"),
        )
        res = replace(res, evidence={**res.evidence, "snapshot": "工作台请求（未附快照清单）"})
        out = stage_review_to_dict(res)
        if ai_cfg.enabled:
            prompt = f"请根据以下投板前综合评审结果给出简洁风险总结与投板建议：\n{out['markdown'][:4000]}"
            out["aiSummary"] = request_ai_advice("你是负责 PCB 打样/SMT 签核的总工。", prompt, ai_cfg)
        return out

    if path == "/api/optimize-cost":
        res = analyze_bom_cost(netlist, bom_entries)
        out = cost_report_to_dict(res)
        if ai_cfg.enabled:
            bom_preview = "\n".join(
                f"- {d}: MPN={b.manufacturer_part}, LCSC={b.supplier_part}, FP={b.footprint}, Val={b.value or b.comment}"
                for d, b in list(sorted(bom_entries.items()))[:40]
            )
            prompt = (
                f"以下是 BOM 优化统计与前 40 项物料：\n{out['markdown'][:2500]}\n\n物料样本：\n{bom_preview}\n"
                "请从封装统一、立创基础库替换、常见昂贵芯片替代方向提出工程建议（不要编造具体实时人民币单价）。"
            )
            out["aiAdvice"] = request_ai_advice("你是资深电子硬件供应链与降本工程师。", prompt, ai_cfg)
        return out

    raise ValueError(f"未知接口路径: {path}")


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _allowed_origin(origin: str) -> bool:
    if origin == "null":  # 本地 EDA iframe 的不透明来源
        return True
    url = urlsplit(origin)
    host = url.hostname or ""
    return url.scheme in ("http", "https") and (
        _loopback(host) or (url.scheme == "https" and any(
            host == domain or host.endswith("." + domain) for domain in ("lceda.cn", "easyeda.com")
        ))
    )


def serve_http_bridge(host: str = "127.0.0.1", port: int = 18421, ignores_path: Path | None = None,
                      allowed_origins: tuple[str, ...] = (), open_browser: bool = False) -> None:
    """启动本地 HTTP Bridge 服务（仅绑定本机回环地址）。"""

    if not _loopback(host):
        raise ValueError("HTTP Bridge 仅支持绑定本机回环地址")

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            origin = self.headers.get("Origin")
            if origin and (origin in allowed_origins or _allowed_origin(origin)):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            origin = self.headers.get("Origin")
            if origin and (origin in allowed_origins or _allowed_origin(origin)):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def _html(self, text: str, *, download: bool = False) -> None:
            data = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "connect-src 'self'; img-src data: blob:; base-uri 'none'; frame-ancestors 'none'")
            if download:
                self.send_header("Content-Disposition", 'attachment; filename="pineye-report.html"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if not _loopback(urlsplit("//" + self.headers.get("Host", "")).hostname or ""):
                self._send_json(403, {"ok": False, "error": "需要本机主机名"})
                return
            if self.path in ("/", "/index.html"):
                self._html(workbench_html())
                return
            if self.path == "/api/doctor":
                self._send_json(200, doctor())
                return
            if self.path == "/health":
                self._send_json(200, {"ok": True, "service": "pineye", "version": __version__})
                return
            self._send_json(404, {"ok": False, "error": f"Not found: {self.path}"})

        def do_POST(self) -> None:  # noqa: N802
            try:
                request_host = urlsplit("//" + self.headers.get("Host", "")).hostname or ""
                if not _loopback(request_host):
                    self._send_json(403, {"ok": False, "error": "需要本机主机名"})
                    return
                origin = self.headers.get("Origin")
                if origin and origin not in allowed_origins and not _allowed_origin(origin):
                    self._send_json(403, {"ok": False, "error": "来源未授权"})
                    return
                if self.headers.get_content_type() != "application/json":
                    self._send_json(415, {"ok": False, "error": "需要 application/json"})
                    return
                length = int(self.headers.get("Content-Length") or "0")
                if length < 0 or length > 64 * 1024 * 1024:
                    self._send_json(413, {"ok": False, "error": "请求体超过 64 MiB"})
                    return
                workbench = self.path in ACTIONS and (
                    self.path != "/api/draft-rules" or self.headers.get("X-PinEye") == "1")
                if workbench and (self.headers.get("X-PinEye") != "1" or
                                   (origin and origin != "http://" + self.headers.get("Host", ""))):
                    self._send_json(403, {"ok": False, "error": "请通过本机工作台导入文件"})
                    return
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("请求体需要 JSON 对象")
                if workbench:
                    result = handle_workbench(self.path, body)
                    if isinstance(result, str):
                        self._html(result, download=True)
                        return
                else:
                    result = handle_api_request(self.path, body, default_ignores_path=ignores_path)
                self._send_json(200, {"ok": True, **result})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{server.server_port}"
    print(f"PinEye HTTP Bridge listening on {url}", flush=True)
    if open_browser:
        import webbrowser
        import threading
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
