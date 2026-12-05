# -*- coding: utf-8 -*-
"""
从你的策略源文件里自动提取参数，生成 params_long.py / params_short.py。

为什么这么做：
    每天跑的信号判定必须和回测用同一套阈值。手抄一份参数，早晚会漂移；
    这里每次运行都从源文件重新生成，源文件永远是唯一真相。

用法：
    python -m live.sync_params          # 生成
    python -m live.sync_params --check  # 只检查有没有漂移，不写文件
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

from . import config as C

LONG_SRC = C.STRATEGY_DIR / "backtest_contract7_mtf_v11.py"
SHORT_SRC = C.STRATEGY_DIR / "kong" / "kong_backtest_contract8.py"

# 顶层赋值：行首没有缩进，名字全大写
ASSIGN_RE = re.compile(r"^([A-Z][A-Z0-9_]*)\s*=\s*(.+?)\s*(?:#.*)?$")


def extract(path: Path) -> dict[str, str]:
    """抽取所有顶层常量赋值，返回 {名字: 源码里的字面量文本}。"""
    if not path.exists():
        raise FileNotFoundError(f"找不到策略源文件：{path}")

    out: dict[str, str] = {}
    dup: dict[str, list[str]] = {}

    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = ASSIGN_RE.match(line)
        if not m:
            continue
        name, raw = m.group(1), m.group(2).strip()
        if name in out and out[name] != raw:
            dup.setdefault(name, [out[name]]).append(raw)
        out[name] = raw

    for name, vals in dup.items():
        print(f"  [警告] {path.name} 里 {name} 被多次赋值：{vals}，取最后一次", file=sys.stderr)

    return out


def render(module: str, source: Path, params: dict[str, str]) -> str:
    lines = [
        "# -*- coding: utf-8 -*-",
        f'"""【自动生成，请勿手改】参数来自 {source.name}',
        "",
        "改参数 -> 改源文件 -> 跑 python -m live.sync_params",
        '"""',
        "",
    ]
    for name, raw in params.items():
        try:
            ast.literal_eval(raw)
        except Exception:
            lines.append(f"# (跳过非常量) {name} = {raw}")
            continue
        lines.append(f"{name} = {raw}")
    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="同步策略参数")
    ap.add_argument("--check", action="store_true", help="只检查差异，不写文件")
    args = ap.parse_args(argv)

    report = []
    for module, src in (("params_long", LONG_SRC), ("params_short", SHORT_SRC)):
        params = extract(src)
        text = render(module, src, params)
        dst = Path(__file__).with_name(f"{module}.py")
        old = dst.read_text(encoding="utf-8") if dst.exists() else ""
        changed = old.strip() != text.strip()
        report.append((module, src.name, len(params), changed))
        if changed and not args.check:
            dst.write_text(text, encoding="utf-8")

    for module, srcname, n, changed in report:
        flag = "已更新" if changed else "无变化"
        print(f"  {module:<14} <- {srcname:<34} {n:>2} 个参数  [{flag}]")

    if args.check and any(c for *_, c in report):
        print("\n参数已漂移，跑一次 python -m live.sync_params 同步。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
