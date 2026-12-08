#!/usr/bin/env python3
"""PinEye 一键验收脚本：基线通过 + 「串口接反」失败 + 「同封装错料」失败 + 确定性 + 原工程零改动校验。"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

from pineye.exporter import compute_path_fingerprint  # noqa: E402


def _run_pineye(args: list[str]) -> subprocess.CompletedProcess[str]:
    env_cmd = [sys.executable, "-m", "pineye", *args]
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR)
    return subprocess.run(
        env_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=180,
    )


def _create_uart_swapped_copy(src_netlist: Path, dst_netlist: Path) -> None:
    """在测试副本中将 U14 (ESP8266) 的 RXD(11) 与 TXD(12) 网络对调，构造串口接反案例。"""
    data = copy.deepcopy(json.loads(src_netlist.read_text(encoding="utf-8")))
    swapped = False
    for comp in data.get("components", {}).values():
        props = comp.get("props") or {}
        if props.get("Designator") == "U14":
            pins = comp.get("pinInfoMap") or {}
            p11 = pins.get("11")
            p12 = pins.get("12")
            if not p11 or not p12:
                raise RuntimeError("测试网表中未找到 U14 的 11/12 引脚")
            p11["net"], p12["net"] = p12["net"], p11["net"]
            swapped = True
            break
    if not swapped:
        raise RuntimeError("测试网表中未找到 U14")
    dst_netlist.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _create_wrong_mpn_same_footprint_copy(
    src_netlist: Path,
    src_bom: Path,
    dst_netlist: Path,
    dst_bom: Path,
) -> None:
    """在测试副本中保持封装不变，将 U14 替换为未在白名单内的同封装料号，构造同封装错料案例。"""
    data = copy.deepcopy(json.loads(src_netlist.read_text(encoding="utf-8")))
    for comp in data.get("components", {}).values():
        props = comp.get("props") or {}
        if props.get("Designator") == "U14":
            props["Manufacturer Part"] = "ESP-WROOM-02U-N4"
            props["Supplier Part"] = "C700000"
            break
    dst_netlist.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    raw = src_bom.read_bytes()
    text = raw.decode("utf-16")
    lines = text.splitlines()
    new_lines: list[str] = []
    replaced = False
    for line in lines:
        cols = line.split("\t")
        if len(cols) >= 9 and cols[3].strip() == "U14":
            # 保持第 5 列 Footprint 完全不变，仅替换 Manufacturer Part 与 Supplier Part
            cols[6] = "ESP-WROOM-02U-N4"
            cols[8] = "C700000"
            replaced = True
            new_lines.append("\t".join(cols))
        else:
            new_lines.append(line)
    if not replaced:
        raise RuntimeError("测试 BOM 中未找到 U14 行")
    dst_bom.write_bytes("\n".join(new_lines).encode("utf-16"))


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 PinEye CUBE 项目自动验收")
    parser.add_argument(
        "--live-eda",
        help="可选：传入原始 .epro2/.eprj3 工程路径，先用 lceda-pro 跑实机导出基线并校验原工程 SHA-256 零变化",
    )
    parser.add_argument(
        "--report-dir",
        help="可选：将本次验收生成的三份报告保存到指定目录",
    )
    args = parser.parse_args()

    rules_path = ROOT / "rules" / "cube.pineye.yaml"
    baseline_net = ROOT / "examples" / "cube" / "baseline" / "netlist.json"
    baseline_bom = ROOT / "examples" / "cube" / "baseline" / "bom.csv"

    orig_path = Path(args.live_eda).resolve() if args.live_eda else None
    orig_fp_before = compute_path_fingerprint(orig_path) if orig_path else None

    with tempfile.TemporaryDirectory(prefix="pineye_accept_") as tmp_root:
        tmp_dir = Path(tmp_root)

        if orig_path is not None:
            print(f"[0/4] 实机 EDA 导出基线: {orig_path}")
            live_export_dir = tmp_dir / "live_export"
            live_report = tmp_dir / "live_report.md"
            res_live = _run_pineye(
                [
                    "run",
                    "--project",
                    str(orig_path),
                    "--rules",
                    str(rules_path),
                    "--export-dir",
                    str(live_export_dir),
                    "--report",
                    str(live_report),
                ]
            )
            if res_live.returncode != 0:
                print(res_live.stderr, file=sys.stderr)
                raise AssertionError(f"实机 EDA 基线校验失败，退出码={res_live.returncode}")
            baseline_net = live_export_dir / "netlist.json"
            baseline_bom = live_export_dir / "bom.csv"
            print("  -> 实机 EDA 导出与基线校验通过 (exit=0)")

        # 1. 基线两次运行（验证 PASS 与确定性）
        print("[1/4] 校验正确基线（含两次重复运行一致性）...")
        rep_base_1 = tmp_dir / "report_baseline_1.md"
        rep_base_2 = tmp_dir / "report_baseline_2.md"
        r1 = _run_pineye(
            ["check", "--netlist", str(baseline_net), "--bom", str(baseline_bom), "--rules", str(rules_path), "--report", str(rep_base_1)]
        )
        r2 = _run_pineye(
            ["check", "--netlist", str(baseline_net), "--bom", str(baseline_bom), "--rules", str(rules_path), "--report", str(rep_base_2)]
        )
        assert r1.returncode == 0, f"基线应返回 0，实际={r1.returncode}\n{r1.stderr}"
        assert r2.returncode == 0, f"基线第二次运行应返回 0，实际={r2.returncode}"
        t1 = rep_base_1.read_text(encoding="utf-8")
        t2 = rep_base_2.read_text(encoding="utf-8")
        assert t1 == t2, "同一工程与规则重复运行结果不一致！"
        assert "**PASS**" in t1
        print("  -> 基线 PASS 且两次报告字节级完全一致 (exit=0)")

        # 2. 案例 A：串口接反
        print("[2/4] 构造并验证案例 A「串口接反」...")
        case_a_dir = tmp_dir / "case_uart_swapped"
        case_a_dir.mkdir()
        net_a = case_a_dir / "netlist.json"
        bom_a = case_a_dir / "bom.csv"
        shutil.copy2(baseline_bom, bom_a)
        _create_uart_swapped_copy(baseline_net, net_a)
        rep_a = tmp_dir / "report_case_a_uart_swapped.md"
        ra = _run_pineye(
            ["check", "--netlist", str(net_a), "--bom", str(bom_a), "--rules", str(rules_path), "--report", str(rep_a)]
        )
        assert ra.returncode == 1, f"串口接反案例应返回 1，实际={ra.returncode}"
        ta = rep_a.read_text(encoding="utf-8")
        assert "**FAIL**" in ta
        assert "U1 -> U14" in ta and "97 (PE0) -> 11 (RXD)" in ta and "98 (PE1) -> 12 (TXD)" in ta
        print("  -> 案例 A 准确检出串口接反并定位 U1/U14 及引脚 97/11、98/12 (exit=1)")

        # 3. 案例 B：同封装错料
        print("[3/4] 构造并验证案例 B「同封装错料」...")
        case_b_dir = tmp_dir / "case_wrong_mpn"
        case_b_dir.mkdir()
        net_b = case_b_dir / "netlist.json"
        bom_b = case_b_dir / "bom.csv"
        _create_wrong_mpn_same_footprint_copy(baseline_net, baseline_bom, net_b, bom_b)
        rep_b = tmp_dir / "report_case_b_wrong_mpn.md"
        rb = _run_pineye(
            ["check", "--netlist", str(net_b), "--bom", str(bom_b), "--rules", str(rules_path), "--report", str(rep_b)]
        )
        assert rb.returncode == 1, f"同封装错料案例应返回 1，实际={rb.returncode}"
        tb = rep_b.read_text(encoding="utf-8")
        assert "**FAIL**" in tb
        assert "`U14`" in tb and "ESP-WROOM-02U-N4" in tb and "C700000" in tb
        print("  -> 案例 B 准确检出同封装错料并定位 U14 与错误料号 ESP-WROOM-02U-N4 (exit=1)")

        if args.report_dir:
            out_rep = Path(args.report_dir)
            out_rep.mkdir(parents=True, exist_ok=True)
            shutil.copy2(rep_base_1, out_rep / "baseline_pass.md")
            shutil.copy2(rep_a, out_rep / "case_a_uart_swapped_fail.md")
            shutil.copy2(rep_b, out_rep / "case_b_wrong_mpn_fail.md")

    if orig_path is not None:
        print("[4/4] 校验原工程 SHA-256 指纹未发生任何改动...")
        orig_fp_after = compute_path_fingerprint(orig_path)
        assert orig_fp_before == orig_fp_after, "原工程指纹发生变化！"
        print(f"  -> 原工程零改动验证通过 (sha256={orig_fp_after})")
    else:
        print("[4/4] 离线快照模式完成（如需连带实机 EDA 导出验收，请附加 --live-eda <工程路径>）")

    print("\nALL ACCEPTANCE CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
