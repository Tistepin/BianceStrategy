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

# ======================================================================
# 兜底说明：源文件里既没有行尾注释、也没有紧邻上方注释的参数
# 只在这些位置生效；源文件一旦补了注释，以源文件为准（这里会被忽略）
# ======================================================================
EXTRA_DOCS = {
    # ---- 多头 ----
    "INITIAL_CAPITAL": "初始资金（USDT）",
    "LEVERAGE": "杠杆倍数",
    "POSITION_SIZE_PCT": "每笔保证金占当前余额的比例",
    "FEE_RATE": "手续费率（单边）",
    "SLIPPAGE": "滑点（单边）",
    "DISTANCE_TO_MA": "回踩判定：开盘距 MA10/MA21 的阈值",
    "CHASE_DISTANCE_TO_MA": "追多判定：开盘距 MA10/MA21 的阈值",
    "GOLDEN_CROSS_DISTANCE": "即将金叉：MA10 与 MA21 的最大差距",
    "DEATH_CROSS_DISTANCE": "死叉距离阈值（本文件未直接使用）",
    "NO_BIG_BEAR_CANDLE": "大阴线阈值（实体跌幅）",
    "LOOKBACK_MA": "参与计算的均线周期",
    "MMR": "维持保证金率（爆仓判断用）",
    "UNI_MMR_LIMIT": "全仓维持保证金安全系数",
    "ENABLE_DEATH_CROSS_EXIT": "死叉时是否平多",
    "ENABLE_BREAKDOWN_EXIT": "跌破均线时是否平多",
    "ENABLE_GOLDEN_CROSS_CHASE": "是否允许「即将金叉」时提前买入",
    "STOP_MA_MUST_BELOW_TREND": "日线止损均线须同时低于 MA10/MA21 才算有效支撑",
    "DAILY_TREND_MA": "判断趋势用的日线均线周期",
    "DAILY_WIN": "运行时按窗口缓存的日线数据（内部变量）",
    # ---- 空头 ----
    "OUT_PATH": "交易明细导出路径（仅回测用）",
    "MA_TP_LIST": "可作为止盈位的均线周期",
    "MIN_DIST_TP_MA_PCT": "开仓价距止盈均线的最小距离（否则止盈空间不足）",
    "PREV_CLOSE_TO_LOW_TH": "前一根阴线「收盘距最低」的容差",
    "PREV_ENTITY_TO_LOWER_MIN_RATIO": "前一根阴线「实体/下影」的最小比例",
    "HOLD_MA99_NEAR_TH": "持仓期收盘距 MA99 的警戒距离",
    "HOLD_LONG_LOWER_SHADOW_TH": "持仓期长下影止损阈值",
    "DROP_1E_MIN": "1E 跌破形态的最小跌幅",
}


def _split_comment(text: str) -> tuple[str, str]:
    """
    把 `10000.0     # 初始资金 USDT` 拆成 (值, 注释)。

    不能简单 split("#")：字符串里可能含 #（比如 "commit#1"），
    所以这里按引号状态扫描。
    """
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#":
            return text[:i].strip(), text[i + 1:].strip()
    return text.strip(), ""


def extract(path: Path) -> dict[str, tuple[str, str, str]]:
    """
    抽取所有顶层常量赋值，返回 {名字: (字面量, 行尾注释, 紧邻上方的注释行)}。

    - 行尾注释原样带到生成的 params_*.py
    - 没有行尾注释时，用它正上方紧挨着的那行注释当说明（源文件里常写成
      「# --- 形态与距离阈值 ---」这种分段标题）
    参数的说明永远以源文件为准，不手写、不漂移。
    """
    if not path.exists():
        raise FileNotFoundError(f"找不到策略源文件：{path}")

    out: dict[str, tuple[str, str, str]] = {}
    dup: dict[str, list[str]] = {}
    pending_comment = ""        # 正上方紧邻的注释（遇到非注释行就清空）

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()

        # 只认行首无缩进的顶层赋值，避免把循环体里的临时变量当成参数
        m = re.match(r"^([A-Z][A-Z0-9_]*)\s*=\s*(.+)$", line)
        if m:
            name = m.group(1)
            raw, comment = _split_comment(m.group(2))
            if name in out and out[name][0] != raw:
                dup.setdefault(name, [out[name][0]]).append(raw)
            out[name] = (raw, comment, pending_comment)
            pending_comment = ""
            continue

        if stripped.startswith("#"):
            pending_comment = stripped
        elif stripped:
            pending_comment = ""

    for name, vals in dup.items():
        print(f"  [警告] {path.name} 里 {name} 被多次赋值：{vals}，取最后一次", file=sys.stderr)

    return out


def render(module: str, source: Path, params: dict[str, tuple[str, str, str]]) -> str:
    """把参数字典渲染成可执行的 Python 模块文本（保留源文件的注释）。"""
    lines = [
        "# -*- coding: utf-8 -*-",
        f'"""【自动生成，请勿手改】参数来自 {source.name}',
        "",
        "改参数 -> 改源文件 -> 跑 python -m live.sync_params",
        "每条后面的注释、以及分组的标题，都是从源文件原样带过来的。",
        '"""',
        "",
    ]

    ok_items = []
    for name, (raw, comment, lead) in params.items():
        try:
            ast.literal_eval(raw)
        except Exception:
            lines.append(f"# (跳过非常量) {name} = {raw}")
            continue
        ok_items.append((name, raw, comment, lead))

    if not ok_items:
        lines.append("")
        return "\n".join(lines)

    name_w = max(len(n) for n, _, _, _ in ok_items)
    val_w = max(len(r) for _, r, _, _ in ok_items)
    last_lead = None
    for name, raw, comment, lead in ok_items:
        # 没有行尾注释时，把紧邻的上方注释当作分组标题打出来（同样内容只打一次）
        if not comment and lead and lead != last_lead:
            lines.append("")
            lines.append(lead)
            last_lead = lead
        if not comment:
            comment = EXTRA_DOCS.get(name, "")
        line = f"{name:<{name_w}} = {raw:<{val_w}}"
        if comment:
            line += f"  # {comment}"
        lines.append(line.rstrip())

    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    """扫描两个源文件，生成或校验 params_*.py。"""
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
