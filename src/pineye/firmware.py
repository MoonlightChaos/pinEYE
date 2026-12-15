"""Compare declarative pin assignments with physical netlist endpoints, without running code."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from pineye.models import NetlistData

SOURCE_TYPES = (".h", ".hpp", ".c", ".cpp", ".ioc")
PAD = re.compile(r"(?:P[A-Z]?\d+|GPIO_[A-Z][A-Z0-9_]*_\d+|GPIO_?\d+)", re.I)
DEFINE = re.compile(r"^\s*#\s*define\s+(\w+)\s+(.+?)\s*$")
PIN = re.compile(r"(?:DL_)?GPIO_PIN_?(\d+)(?:U[L]?)?", re.I)
PORT = re.compile(r"(?:GPIO|DL_GPIO_PORT_)([A-Z])", re.I)


def _pad(token: str) -> str:
    token = token.strip().upper()
    n = re.fullmatch(r"(?:GP)?IO_?(\d+)", token)
    if n:
        return "P" + n.group(1)
    return token if PAD.fullmatch(token) else ""


def _load_json(path: Path) -> dict:
    def mapping(pairs):
        result = {}
        for key, val in pairs:
            if key in result:
                raise ValueError(f"固件映射重复字段 {key}")
            result[key] = val
        return result
    result = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=mapping)
    if not isinstance(result, dict) or set(result) - {"mcu", "pins", "aliases", "required"}:
        raise ValueError("固件 JSON 仅支持 mcu、pins、aliases、required")
    for k in ("pins", "aliases"):
        value = result.get(k, {})
        if not isinstance(value, dict) or not all(isinstance(v, str) and v.strip() and name.strip()
                                                 for name, v in value.items()):
            raise ValueError(f"{k} 需要非空的信号名与字符串映射")
    required = result.get("required", [])
    if not isinstance(required, list) or not all(isinstance(s, str) and s.strip() for s in required):
        raise ValueError("required 应为信号名列表")
    if "mcu" in result and (not isinstance(result["mcu"], str) or not result["mcu"].strip()):
        raise ValueError("mcu 必须是位号")
    return result


def _static_lines(text):
    """Only literal 0/1 conditions and conventional header guards are deterministic here."""
    text = re.sub(r"//[^\n]*", "", text)
    guard = re.match(r"\s*#\s*ifndef\s+(\w+)\s+#\s*define\s+\1\b", text)
    stack = []
    for i, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        directive = re.match(r"^#\s*(if|ifdef|ifndef|elif|else|endif)\b(.*)$", line)
        if directive:
            op, condition = directive[1], directive[2].strip()
            value = {"0": False, "1": True}.get(condition.strip("() "))
            if op in {"if", "ifdef", "ifndef"}:
                if not stack and op == "ifndef" and guard and guard[1] == condition:
                    value = True
                    guard = None
                stack.append((value, value))
            elif not stack:
                raise ValueError("固件条件编译指令不配对")
            elif op == "endif":
                stack.pop()
            else:
                _, taken = stack.pop()
                if op == "else":
                    value = True
                current = False if taken is True else None if taken is None else value
                stack.append((current, taken if taken is not False else value))
            continue
        if any(active is False for active, _ in stack):
            continue
        yield i, line, any(active is None for active, _ in stack)
    if stack:
        raise ValueError("固件条件编译缺少 #endif")


def _from_sources(paths, signals):
    macros = defaultdict(list)
    for path in paths:
        text = path.read_text(encoding="utf-8-sig")
        if path.suffix.lower() == ".ioc":
            for i, line in enumerate(text.splitlines(), 1):
                match = re.fullmatch(r"(P[A-Z]\d+)(?:-[^.]+)?\.GPIO_Label\s*=\s*(\w+)", line.strip(), re.I)
                if match:
                    yield match[2], _pad(match[1]), f"{path.name}:{i}"
            continue
        text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
        # Reject uncertain combinations instead of treating one branch as the active build.
        active_pins = {}
        for i, line, conditional in _static_lines(text):
            loc = f"{path.name}:{i}"
            if match := DEFINE.fullmatch(line):
                macros[match[1].upper()].append(("" if conditional else match[2].strip(" ()\t"), loc))
            elif match := re.fullmatch(
                r"(?:static\s+)?(?:constexpr\s+|const\s+)(?:\w+)\s+(\w+)\s*=\s*(\w+)\s*;", line
            ):
                macros[match[1].upper()].append(("" if conditional else match[2], loc))
            else:
                for item in line.split(";"):
                    if init := re.fullmatch(r"(\w+)\.Pin\s*=\s*(?:DL_)?GPIO_PIN_?(\d+)", item.strip(), re.I):
                        active_pins[init[1]] = "" if conditional else init[2]
                    elif call := re.fullmatch(r"HAL_GPIO_Init\(\s*GPIO([A-Z])\s*,\s*&(\w+)\s*\)", item.strip(), re.I):
                        if (number := active_pins.pop(call[2], None)) is not None:
                            yield call[2], ("P" + call[1].upper() + number) if number and not conditional else "", loc
                    elif changed := re.match(r"(\w+)\.Pin\s*=", item.strip()):
                        active_pins.pop(changed[1], None)

    def resolve(token, seen=()):
        key = token.upper()
        if key in macros and key not in seen and len(seen) < 8:
            vals = {value for value, _ in macros[key]}
            if len(vals) == 1:
                return resolve(next(iter(vals)), seen + (key,))
            return ""
        return key if key not in seen else ""

    for key, rows in macros.items():
        if not (match := re.fullmatch(r"(.+?)(?:_GPIO)?_(?:PIN|PAD|GPIO)", key)):
            continue
        signal = match[1]
        if key.endswith("_GPIO_PIN") and key[:-4] in signals and signal not in signals:
            signal = key[:-4]
        ports = {p[1] for suffix in ("_GPIO_PORT", "_PORT")
                 for raw, _ in macros.get(signal + suffix, [])
                 if (p := PORT.fullmatch(resolve(raw)))}
        for val, loc in rows:
            token = resolve(val)
            pin = PIN.fullmatch(token)
            named = _pad(token)
            if pin and len(ports) == 1:
                named = "P" + next(iter(ports)) + pin[1]
            if token.startswith("IOMUXC_GPIO_"):
                pad = re.match(r"IOMUXC_(GPIO_[A-Z0-9_]+?_\d+)_", token)
                named = pad[1] if pad else ""
            yield signal, named, loc


def compare_firmware(netlist: NetlistData, files: list[Path], mcu: str | None = None) -> dict:
    """Explicit JSON mapping plus a conservative subset of CMSIS, C/C++ and CubeMX declarations."""
    maps = [p for p in files if p.suffix.lower() == ".json"]
    if len(maps) > 1 or any(p.suffix.lower() not in (*SOURCE_TYPES, ".json") for p in files):
        raise ValueError("请选择一个 JSON 映射及可选的 C/C++ 源码或 .ioc 文件")
    cfg = _load_json(maps[0]) if maps else {}
    if mcu and "mcu" in cfg and cfg["mcu"] != mcu:
        raise ValueError("固件映射与命令行指定位号不一致")
    mcu = mcu or cfg.get("mcu") or "U1"
    if mcu not in netlist.components:
        raise ValueError(f"网表找不到 {mcu}，请指定正确 MCU 位号")
    names = defaultdict(set)
    numbers = defaultdict(set)
    for pin in netlist.components[mcu].pins_by_number.values():
        if pin.net:
            names[pin.net.upper()].update(filter(None, map(_pad, pin.name.split("/"))))
            numbers[pin.net.upper()].add(pin.number)

    aliases = {k.upper(): v.strip().upper() for k, v in cfg.get("aliases", {}).items()}
    required = {x.upper() for x in cfg.get("required", [])}
    entries = defaultdict(list)
    for signal, pin, loc in _from_sources([p for p in files if p not in maps], set(names) | set(aliases)):
        signal = aliases.get(signal.upper(), signal.upper())
        entries[signal].append((pin, loc))
    for signal, pin in cfg.get("pins", {}).items():
        if not _pad(pin):
            raise ValueError(f"{signal} 的引脚 {pin} 无法识别")
        entries[signal.upper()].append((_pad(pin), maps[0].name))
    if not entries and not required:
        raise ValueError("未识别到静态引脚定义，请提供 firmware.json 映射或信号名对应的 GPIO 宏")
    comparisons, findings = [], []
    for signal in sorted(set(entries) | required):
        rows = entries[signal]
        expected, actual = names[signal], {p for p, _ in rows if p}
        if not rows:
            status, reason = "error", "缺少要求核对的固件信号"
        elif len(actual) > 1:
            status, reason = "warning", "固件包含多个候选，请提供本次编译配置"
        elif not actual or any(not p for p, _ in rows):
            status, reason = "warning", "端口、宏、条件编译或表达式无法静态解析"
        elif not expected or len(numbers[signal]) != 1:
            status, reason = "warning", "网表端点缺失、未命名或不唯一，请指定实际 MCU 和信号别名"
        elif actual.isdisjoint(expected):
            status, reason = "error", "固件引脚与原理图网络不匹配"
        else:
            status, reason = "pass", "声明一致"
        left, right = " / ".join(sorted(expected)) or "未知", " / ".join(sorted(actual)) or "未知"
        loc = ", ".join(l for _, l in rows)
        physical = ",".join(sorted(numbers[signal]))
        comparisons.append(dict(signal=signal, expected=left, actual=right, source=loc, status=status,
                                reason=reason, designator=mcu, pin=physical))
        if status != "pass":
            findings.append(dict(rule_id="firmware_pin_" + signal, severity=status, title=reason,
                                 designator=mcu, pin=physical, net=signal, expected=f"{signal} 连接 {left}",
                                 actual=f"{signal} 声明 {right}（{loc or '未定义'}）",
                                 hint="核对当前编译目标、封装脚号和 GPIO 复用表，再检查固件映射。"))
    return dict(mcu=mcu, comparisons=comparisons, findings=findings,
                summary={key: sum(c["status"] == status for c in comparisons)
                         for key, status in (("passed", "pass"), ("warnings", "warning"), ("errors", "error"))})
