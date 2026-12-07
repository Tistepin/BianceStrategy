# -*- coding: utf-8 -*-
"""
平仓方案：把回测里的退出规则算成一份「拿到就能照着做」的计划。

数据来源，一个字都不加：
    空头  kong\\kong_backtest_contract8.py      第 505~537、540~570、791~831 行
    多头  backtest_contract7_mtf_v11.py         第 316~423、479~498 行

两边的规则不一样，所以分两个函数，不要混用。
"""

import numpy as np

from . import params_long as PL
from . import params_short as PS
from . import rules_long as RL


def _na(v) -> bool:
    """NaN / None 判断。"""
    try:
        return v is None or (isinstance(v, float) and np.isnan(v))
    except Exception:
        return v is None


def _pct(x: float | None) -> str:
    """带符号百分比。"""
    return "—" if x is None else f"{x * 100:+.2f}%"


def _px(x: float | None) -> str:
    """价格显示：小数位随量级走。"""
    if x is None:
        return "—"
    a = abs(x)
    p = 1 if a >= 1000 else 2 if a >= 100 else 3 if a >= 1 else 5 if a >= 0.01 else 8
    return f"{x:,.{p}f}"


# ======================================================================
# 空单（kong_backtest_contract8.py）
# ======================================================================
def short_plan(row, entry: float) -> dict:
    """
    空单平仓方案。

    止盈：MA99/120/180/365 里，位于开仓价下方且距离 > 8% 的那几条，
          按价格从高到低（最先触及的在前）。
    止损：回测里的 5 条收盘规则 + 1 条盘中止盈，按回测的优先级排列。
    """
    entry = float(entry)

    # ds（空头 prepare）用小写 ma10，dl（多头 prepare）用大写 MA10，两个都试
    def _get(p):
        v = row.get(f"ma{p}")
        return row.get(f"MA{p}") if v is None else v

    ma = {p: _get(p) for p in (10, 21, 99, 120, 180, 365)}

    # ---------- 止盈候选 ----------
    tps = []
    for p in PS.MA_TP_LIST:
        v = ma.get(p)
        if _na(v) or entry <= float(v):
            continue
        dist = (entry - float(v)) / entry
        if dist <= PS.MA_TP_ENABLE_MIN_DIST:
            continue
        tps.append({"period": p, "price": float(v), "dist": -dist})
    tps.sort(key=lambda x: x["price"], reverse=True)

    # ---------- 止损规则（复刻步骤4 的 elif 链） ----------
    stops = []
    m21, m10 = ma.get(21), ma.get(10)
    if not _na(m21):
        stops.append({
            "rule": f"阳线收盘 > MA21 × (1+{PS.BULL_BREAK_MA21_PCT:.0%})",
            "price": float(m21) * (1 + PS.BULL_BREAK_MA21_PCT),
            "when": "收盘确认，下一根 3 日线开盘平",
        })
    if not _na(m10) and not _na(m21):
        stops.append({
            "rule": f"阳线站上 MA10 且 MA10/MA21 收缩 ≤ {PS.MA_SHRINK_TH:.0%}",
            "price": float(m10),
            "when": "收盘确认，下一根开盘平",
        })
        stops.append({
            "rule": "收盘同时站上 MA10 和 MA21（即将金叉）",
            "price": max(float(m10), float(m21)),
            "when": "收盘确认，下一根开盘平",
        })
    if not _na(ma.get(99)):
        stops.append({
            "rule": f"持仓 K 线长下影 ≥{PS.HOLD_LONG_LOWER_SHADOW_TH:.0%} 且收盘贴近 MA99",
            "price": float(ma[99]),
            "when": "收盘确认，下一根开盘平",
        })
    stops.append({
        "rule": "MA10 真上穿 MA21（金叉）",
        "price": None,
        "when": "收盘确认，下一根开盘平",
    })

    return {
        "side": "SHORT",
        "entry": entry,
        "tp": tps,
        "stops": stops,
        "tp_rule": (f"均线盘中止盈：开仓价距均线 > {PS.MA_TP_ENABLE_MIN_DIST:.0%} 才启用；"
                    f"盘中 low 触及即按均线价平，low 在 {PS.MA_TP_LOW_DIST:.0%} 内按 low 平；"
                    f"收盘距均线 ≤ {PS.MA_TP_DIST:.0%} 则下一根开盘平"),
        "source": "kong_backtest_contract8.py",
    }


# ======================================================================
# 多单（backtest_contract7_mtf_v11.py）
# ======================================================================
def long_plan(row, entry: float, df1d) -> dict:
    """
    多单平仓方案。

    止盈：上方最近的 3 日线 MA99/120/180/365（ resistencia 阻力位）。
    止损：日线 MA99/120/180/365 里，位于开仓价下方最近的一条；
          且要求它同时低于日线 MA10/MA21（STOP_MA_MUST_BELOW_TREND）。
    """
    entry = float(entry)
    tps = []
    for p in (99, 120, 180, 365):
        v = row.get(f"MA{p}")
        if _na(v) or float(v) <= entry:
            continue
        tps.append({"period": p, "price": float(v), "dist": float(v) / entry - 1})
    tps.sort(key=lambda x: x["price"])

    label, sl = RL.stop_reference(df1d, entry) if df1d is not None else (None, None)

    stops = [{
        "rule": (f"{label} 跌破止损" if label else
                 "日线 MA99/120/180/365 都在开仓价上方 → 回测里没有均线止损，只能靠死叉/破位退出"),
        "price": float(sl) if sl else None,
        "when": ("日线收盘跌破，下一根日线开盘平" if label and PL.DAILY_STOP_MODE == "close"
                 else "日线 low 触及即平" if label else "—"),
    }]
    stops.append({
        "rule": "3 日线死叉（MA10 下穿 MA21）",
        "price": None,
        "when": "收盘确认，下一根开盘平",
    })
    stops.append({
        "rule": "3 日线下破前低（破位止损）",
        "price": None,
        "when": "收盘确认，下一根开盘平",
    })

    return {
        "side": "LONG",
        "entry": entry,
        "tp": tps,
        "stops": stops,
        "tp_rule": "3 日线阻力止盈：价格触及上方最近一条 MA99/120/180/365 即平",
        "source": "backtest_contract7_mtf_v11.py",
    }


# ======================================================================
# 渲染
# ======================================================================
def render(plan: dict) -> list[str]:
    """
    把计划渲染成几行文本，直接塞进报告/邮件。

    形如：
        止盈  MA99  71,320.4（-4.30%）← 首选，盘中触及即平
        止盈  MA120 73,826.7（-3.84%）
        止损  阳线收盘 > MA21×1.03（74,090.3）
    """
    if not plan:
        return []
    entry = plan["entry"]
    lines = []

    tps = plan.get("tp") or []
    if not tps:
        lines.append("  止盈  ⚠️ 开仓价已在这些均线下方，回测里这类空单"
                     "没有均线止盈位，只能靠止损退出")
    for k, t in enumerate(tps[:4]):
        tag = "← 首选（最先触及）" if k == 0 else ""
        lines.append(f"  止盈{k + 1}  MA{t['period']:<4} {_px(t['price']):>12}   "
                     f"距开仓 {_pct(t['dist'])}   {tag}")

    for k, s in enumerate(plan.get("stops") or []):
        price = _px(s["price"]) if s.get("price") else "触发即平"
        lines.append(f"  止损{k + 1}  {s['rule']:<38} 参考 {price}")

    lines.append(f"  口径  {plan.get('tp_rule', '')}")
    lines.append(f"  来源  {plan.get('source', '')}")
    return lines
