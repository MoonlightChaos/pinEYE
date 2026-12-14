#!/usr/bin/env python3
"""用声明式清单对多个离线工程运行 PinEye check / signoff。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pineye.snapshots import FILES, verify_inputs

CHECK_INPUTS = {"netlist", "bom", "rules"}
ALL_INPUTS = CHECK_INPUTS | {"pcb", "sch_drc", "pcb_drc"}


def _object(value, allowed, required, where):
    if not isinstance(value, dict):
        raise ValueError(f"{where} 必须为对象")
    extra, missing = value.keys() - allowed, required - value.keys()
    if extra or missing:
        raise ValueError(f"{where} 字段不匹配，未知 {sorted(extra)}，缺少 {sorted(missing)}")
    return value


def _named_items(items, where):
    if not isinstance(items, list) or not items:
        raise ValueError(f"{where} 必须为非空列表")
    seen = set()
    for item in items:
        name = item.get("id") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip() or name in seen:
            raise ValueError(f"{where} 含空、非字符串或重复的 id {name!r}")
        seen.add(name)
        yield item


def _unique_keys(pairs):
    data = {}
    for k, v in pairs:
        if k in data:
            raise ValueError(f"重复的 JSON 字段 {k}")
        data[k] = v
    return data


def load_cases(path: Path) -> list[dict]:
    manifest = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    _object(manifest, {"version", "projects"}, {"version", "projects"}, "清单")
    if type(manifest["version"]) is not int or manifest["version"] != 1:
        raise ValueError("仅支持 version=1 的回归清单")
    cases = []
    for project in _named_items(manifest["projects"], "projects"):
        _object(project, {"id", "inputs", "cases"}, {"inputs", "cases"}, project["id"])
        common = _object(project["inputs"], ALL_INPUTS, CHECK_INPUTS, project["id"])
        for case in _named_items(project["cases"], project["id"] + ".cases"):
            name = f"{project['id']}/{case['id']}"
            _object(case, {"id", "command", "expect", "inputs", "set_pin_nets"}, {"command", "expect"}, name)
            cmd = case["command"]
            if cmd not in ("check", "signoff"):
                raise ValueError(f"{name} 仅支持 check 和 signoff")
            overrides = _object(case.get("inputs", {}), ALL_INPUTS, set(), name)
            inputs = {}
            for key, value in (common | overrides).items():
                if value is None and key not in CHECK_INPUTS:
                    continue
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{name} 缺少有效的 {key} 路径")
                local = (path.parent / value).resolve()
                if not local.is_file():
                    raise ValueError(f"{name} 缺少文件 {local}")
                if cmd == "signoff" or key in CHECK_INPUTS:
                    inputs[key] = local
            keys = {"exit", "rule_ids", "pass_count" if cmd == "check" else "verdict"}
            expected = _object(case["expect"], keys, keys, name + ".expect")
            ids = expected["rule_ids"]
            if (not isinstance(ids, list) or not all(isinstance(v, str) and v for v in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError(f"{name} rule_ids 应为无重复项的字符串列表")
            if type(expected["exit"]) is not int or expected["exit"] not in (0, 1):
                raise ValueError(f"{name} exit 应为 0 或 1")
            if cmd == "check" and (type(expected["pass_count"]) is not int or expected["pass_count"] < 0):
                raise ValueError(f"{name} pass_count 应为非负整数")
            if cmd == "signoff" and expected["verdict"] not in ("GO", "CONDITIONAL_GO", "NO_GO"):
                raise ValueError(f"{name} verdict 无效")
            mutations = case.get("set_pin_nets", [])
            if not isinstance(mutations, list):
                raise ValueError(f"{name} set_pin_nets 应为列表")
            seen = set()
            for edit in mutations:
                fields = {"designator", "pin", "from", "to"}
                _object(edit, fields, fields, name + ".set_pin_nets")
                if not all(isinstance(s, str) for s in edit.values()) or not edit["designator"] or not edit["pin"]:
                    raise ValueError(f"{name} 变更需要位号、物理脚号及字符串网络名")
                pin = (edit["designator"], edit["pin"])
                if pin in seen or edit["from"] == edit["to"]:
                    raise ValueError(f"{name} 重复或无效引脚变更 {pin}")
                seen.add(pin)
            cases.append(dict(name=name, cmd=cmd, inputs=inputs, expected=expected, edits=mutations))
    return cases


def _edit_netlist(source: Path, edits: list, target: Path) -> None:
    data = json.loads(source.read_text(encoding="utf-8"))
    for edit in edits:
        matches = [pin for comp in data["components"].values()
                   if comp["props"].get("Designator") == edit["designator"]
                   for key, pin in comp.get("pinInfoMap", {}).items()
                   if str(pin.get("number") or key) == edit["pin"]]
        if len(matches) != 1 or matches[0].get("net", "") != edit["from"]:
            raise ValueError(f"故障注入未匹配唯一的基线端点 {edit['designator']}.{edit['pin']}={edit['from']}")
        matches[0]["net"] = edit["to"]
    target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _run_case(case, tmp: Path):
    inputs = case["inputs"].copy()
    if case["edits"]:
        # 有清单的原始导出须先通过完整性检查。临时实验副本保留全套输入与独立的来源。
        snapshots = {key: path for key, path in inputs.items() if key != "rules"}
        verify_inputs(snapshots)
        for key, source in snapshots.items():
            target = tmp / FILES[key]
            if key == "netlist":
                _edit_netlist(source, case["edits"], target)
            else:
                shutil.copyfile(source, target)
            inputs[key] = target

    args = [sys.executable, "-m", "pineye", case["cmd"]]
    for key, path in inputs.items():
        args.extend(["--" + key.replace("_", "-"), str(path)])
    if case["cmd"] == "signoff":
        args.append("--json")
    proc = subprocess.run(args, text=True, encoding="utf-8", capture_output=True, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    if proc.returncode == 2:
        raise ValueError(proc.stderr.strip() or "CLI 输入错误")
    actual = {"exit": proc.returncode}
    if case["cmd"] == "signoff":
        report = json.loads(proc.stdout)
        actual["verdict"] = report["verdict"]
        actual["rule_ids"] = sorted({row["rule_id"] for row in report["findings"] if not row["ignored"]})
    else:
        if "## 全部检查项汇总" not in proc.stdout:
            raise RuntimeError("check 缺少检查结果 " + proc.stderr.strip())
        # check 输出 Markdown。规则 ID 出现在逐条异常定位中，通过行只出现在全部检查汇总。
        actual["rule_ids"] = sorted(set(re.findall(r"^\d+\. \*\*\[([^\]]+)\]", proc.stdout, re.MULTILINE)))
        actual["pass_count"] = len(re.findall(r"^\| PASS \|", proc.stdout, re.MULTILINE))
    expected = {**case["expected"], "rule_ids": sorted(case["expected"]["rule_ids"])}
    return None if actual == expected else f"预期 {expected}，实际 {actual}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "examples/regression.json",
                        help="JSON 清单路径，输入文件相对清单解析")
    args = parser.parse_args(argv)
    try:
        cases = load_cases(args.manifest)
    except (OSError, ValueError) as exc:
        print(f"清单错误：{exc}", file=sys.stderr)
        return 2

    failures = 0
    bad_inputs = 0
    for case in cases:
        with tempfile.TemporaryDirectory(prefix="pineye_regression_") as tmp:
            try:
                mismatch = _run_case(case, Path(tmp))
            except (KeyError, IndexError, TypeError, AttributeError, OSError, ValueError) as exc:
                mismatch = str(exc)
                bad_inputs += 1
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                mismatch = str(exc)
        if mismatch:
            failures += 1
            print(f"[FAIL] {case['name']}  {mismatch}")
        else:
            print(f"[PASS] {case['name']}")
    print(f"{len(cases) - failures}/{len(cases)} 通过，{failures} 项失败（{bad_inputs} 项输入错误）")
    if bad_inputs:
        return 2
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
