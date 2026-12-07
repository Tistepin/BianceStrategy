# -*- coding: utf-8 -*-
"""
开多判定 —— 逐条复刻 backtest_contract7_mtf_v11.py 的信号段（第 126~239 行）。

原文件把"生成信号"写成对整个 df 的循环，再把结果喂给回测主循环。
这里只做同一件事的"单根求值"版本：给一根 3 日线，告诉我会不会开多、为什么。
判定顺序、阈值、短路条件与原文件一致，未做任何放宽或删减。
"""

from __future__ import annotations

import pandas as pd

from . import params_long as PL

MA_COLS = [f"MA{p}" for p in PL.LOOKBACK_MA]


# ======================================================================
# 指标准备（对应原文件 126~141 行）
# ======================================================================
def prepare(df3: pd.DataFrame) -> pd.DataFrame:
    """算 6 条均线和 K 线形态列，供 evaluate 使用。"""
    df = df3.copy()
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.reset_index(drop=True)

    for ma in PL.LOOKBACK_MA:
        df[f"MA{ma}"] = df["close"].rolling(window=ma).mean()

    df["is_bull"] = df["close"] > df["open"]
    df["upper_shadow_pct"] = (df["high"] - df["close"]) / df["close"]
    df["body_pct"] = (df["close"] - df["open"]) / df["open"]
    df["is_body_strong"] = df["body_pct"] >= (df["upper_shadow_pct"] * PL.BODY_SHADOW_MULTIPLIER)
    df["bullish_pattern"] = (
        df["is_bull"]
        & (df["upper_shadow_pct"] < PL.CLOSE_NEAR_HIGH_PCT)
        & df["is_body_strong"]
    )
    df["is_big_bull"] = df["bullish_pattern"] & (df["body_pct"] >= PL.BIG_BULL_CANDLE)
    df["is_big_bear"] = (df["open"] - df["close"]) / df["open"] >= PL.NO_BIG_BEAR_CANDLE
    return df


def _na(v) -> bool:
    """统一判断 NaN / None。"""
    return v is None or (isinstance(v, float) and pd.isna(v)) or pd.isna(v)


def _shape_reason(row) -> str:
    """把 K 线形态不达标的原因说清楚（原文件这里是 continue，不解释）。"""
    if not row["is_bull"]:
        return f"不是阳线（收 {row['close']:.6g} ≤ 开 {row['open']:.6g}）"
    if row["upper_shadow_pct"] >= PL.CLOSE_NEAR_HIGH_PCT:
        return f"上影 {row['upper_shadow_pct'] * 100:.2f}% ≥ {PL.CLOSE_NEAR_HIGH_PCT * 100:.1f}%，收得不够高"
    need = row["upper_shadow_pct"] * PL.BODY_SHADOW_MULTIPLIER
    return (f"实体 {row['body_pct'] * 100:.2f}% < 上影×{PL.BODY_SHADOW_MULTIPLIER:g}"
            f"（{need * 100:.2f}%），力度不够")


# ======================================================================
# 单根求值（对应原文件 146~239 行）
# ======================================================================
def evaluate(df: pd.DataFrame, i: int) -> dict:
    """i 为 3 日线序号。返回是否开多 + 依据。"""
    res = {
        "ok": False,
        "reasons": [],
        "blocked": None,
        "suppressed_by": None,
        "price": None,
        "ma": {},
    }
    if i < 1 or i >= len(df):
        res["blocked"] = "历史不足（至少需要前一根）"
        return res

    # 防呆：用户可能改了源文件的 LOOKBACK_MA，缺列时给出人话而不是 KeyError
    need = [10, 21, 99, 120, 180, 365]
    miss = [p for p in need if f"MA{p}" not in df.columns]
    if miss:
        res["blocked"] = f"参数 LOOKBACK_MA 里缺少 {miss}，无法判定（检查 backtest_contract7_mtf_v11.py）"
        return res

    row = df.iloc[i]
    prev = df.iloc[i - 1]
    res["price"] = float(row["close"])
    res["ma"] = {f"MA{p}": (None if _na(row[f"MA{p}"]) else float(row[f"MA{p}"]))
                 for p in PL.LOOKBACK_MA}

    # 第一道闸：MA21 必须成形
    if _na(row["MA21"]):
        res["blocked"] = f"MA21 未成形（只有 {i + 1} 根 3 日线）"
        return res

    # 第二道闸：强势阳线形态
    if not row["bullish_pattern"]:
        res["blocked"] = _shape_reason(row)
        return res

    close_price = float(row["close"])
    open_price = float(row["open"])
    ma10, ma21, ma180 = row["MA10"], row["MA21"], row["MA180"]

    # 第三道闸：收盘必须站上 MA10 与 MA21
    if close_price < ma10 or close_price < ma21:
        bad = []
        if close_price < ma10:
            bad.append(f"收盘 {close_price:.6g} < MA10 {ma10:.6g}")
        if close_price < ma21:
            bad.append(f"收盘 {close_price:.6g} < MA21 {ma21:.6g}")
        res["blocked"] = "；".join(bad) + "，没站上均线"
        return res

    cond1 = cond2 = cond3 = cond4 = False
    ma_trend_up = ma10 > ma21

    if ma_trend_up:
        is_full_breakout = (
            (open_price > ma10) and (open_price > ma21)
            and (close_price > ma10) and (close_price > ma21)
            and bool(row["is_bull"])
        )

        # 防线1：MA21 必须走平或向上（全悬空突破可豁免）
        if not is_full_breakout and (ma21 < prev["MA21"]):
            res["blocked"] = f"MA21 仍在向下（{ma21:.6g} < 前值 {prev['MA21']:.6g}）"
            return res

        # 防线2：MA10/MA21 贴脸死叉过滤（>=8% 大阳线可豁免）
        ma_diff_up = (ma10 - ma21) / ma21
        if not is_full_breakout and (ma_diff_up <= 0.01):
            is_super_powerful = bool(row["bullish_pattern"]) and (row["body_pct"] >= PL.POWERFUL_BULL_CANDLE)
            if not is_super_powerful:
                res["blocked"] = (f"MA10 与 MA21 贴脸（差 {ma_diff_up * 100:.2f}% ≤ 1%），"
                                  f"且实体不足 {PL.POWERFUL_BULL_CANDLE * 100:.0f}%")
                return res

        # cond1：开盘贴近 MA10 / MA21（追多）
        cond1 = (
            (abs(open_price - ma10) / ma10 <= PL.CHASE_DISTANCE_TO_MA)
            or (abs(open_price - ma21) / ma21 <= PL.CHASE_DISTANCE_TO_MA)
        )

        # cond2：大阳线回踩贴脸 MA10 / MA21
        is_strong_close = bool(row["is_big_bull"]) or is_full_breakout
        cond2 = is_strong_close and (
            (abs(open_price - ma10) / ma10 <= PL.DISTANCE_TO_MA)
            or (abs(open_price - ma21) / ma21 <= PL.DISTANCE_TO_MA)
        )

        # cond3：MA180 在 MA10 下方时的支撑起爆
        if not _na(ma180) and ma180 < ma10:
            has_big_bear = bool(df["is_big_bear"].iloc[max(0, i - 3):i + 1].any())
            if not has_big_bear:
                near_180 = abs(open_price - ma180) / ma180 <= PL.DISTANCE_TO_MA
                break_180 = bool(row["is_big_bull"])
                cond3 = near_180 or break_180
    else:
        # 空头排列：只认"即将金叉 + 强力破位"
        if PL.ENABLE_GOLDEN_CROSS_CHASE:
            ma_diff = (ma21 - ma10) / ma21
            is_ma_close = ma_diff <= PL.GOLDEN_CROSS_DISTANCE
            is_powerful_bull = bool(row["is_big_bull"])
            is_valid_breakout = (close_price > ma10 * 1.015) and (close_price > ma21 * 1.015)
            if is_ma_close and is_powerful_bull and is_valid_breakout:
                cond4 = True

    hit = cond1 or cond2 or cond3 or cond4
    if not hit:
        if ma_trend_up:
            res["blocked"] = (f"均线多头但开仓价不贴近均线"
                              f"（开 {open_price:.6g}，MA10 {ma10:.6g}，MA21 {ma21:.6g}）")
        else:
            ma_diff = (ma21 - ma10) / ma21
            res["blocked"] = (f"空头排列且未满足即将金叉三条件"
                              f"（差 {ma_diff * 100:.2f}%，大阳 {bool(row['is_big_bull'])}，"
                              f"强破 {close_price > ma21 * 1.015}）")
        return res

    # 终极拦截：上方长线均线压制
    for p in [99, 120, 180, 365]:
        v = row[f"MA{p}"]
        if _na(v):
            continue
        if v > close_price and (v - close_price) / close_price <= 0.05:
            res["suppressed_by"] = (p, float(v))
            res["blocked"] = (f"上方 MA{p} {v:.6g} 距离仅 {(v - close_price) / close_price * 100:.2f}%"
                              f"（<5%），压制太近")
            return res

    if cond1:
        res["reasons"].append(f"追多：开盘距 MA10/MA21 ≤ {PL.CHASE_DISTANCE_TO_MA * 100:.0f}%")
    if cond2:
        res["reasons"].append(f"强势回踩：大阳线贴脸 MA10/MA21（≤{PL.DISTANCE_TO_MA * 100:.0f}%）")
    if cond3:
        res["reasons"].append("MA180 支撑起爆")
    if cond4:
        res["reasons"].append(f"即将金叉 + 强力破位（实体 ≥ {PL.BIG_BULL_CANDLE * 100:.0f}%）")

    res["ok"] = True
    return res


# ======================================================================
# 出场参考价（原文件 349~373、469~473 行的取值规则）
# ======================================================================
def daily_ma(df1d: pd.DataFrame, periods: list[int] | None = None) -> dict[int, float]:
    """日线长均线（原文件用 DMA{p} 命名，口径相同：收盘价简单均线）。"""
    periods = periods or sorted(set(PL.DAILY_STOP_PERIODS) | set(PL.DAILY_TREND_MA))
    out = {}
    close = pd.to_numeric(df1d["close"], errors="coerce")
    for p in periods:
        v = close.rolling(p).mean().iloc[-1] if len(close) >= p else float("nan")
        out[p] = float(v) if pd.notna(v) else None
    return out


def stop_reference(df1d: pd.DataFrame, entry: float) -> tuple[str | None, float | None]:
    """
    日线止损参考：取开仓价下方最近的一条 日线 MA99/120/180/365。

    且当 STOP_MA_MUST_BELOW_TREND=True 时，这条均线还必须同时低于日线 MA10 与 MA21，
    否则视为"结构已坏"，不能当支撑止损（原文件 356~363 行）。
    """
    if not PL.DAILY_STOP_ENABLED or df1d is None or df1d.empty:
        return None, None

    m = daily_ma(df1d)
    d10, d21 = m.get(PL.DAILY_TREND_MA[0]), m.get(PL.DAILY_TREND_MA[1])

    best_p, best_v = None, None
    for p in PL.DAILY_STOP_PERIODS:
        v = m.get(p)
        if v is None or v >= entry:
            continue
        if PL.STOP_MA_MUST_BELOW_TREND:
            if d10 is None or d21 is None:
                continue
            if not (v < d21 and v < d10):
                continue
        if best_v is None or v > best_v:
            best_p, best_v = p, v
    return (f"日线MA{best_p}" if best_p else None), best_v


def resistance_reference(df3_row: pd.Series) -> tuple[int | None, float | None]:
    """上方最近的 3 日线 MA99/120/180/365 —— 原文件的止盈阻力位。"""
    best_p, best_v = None, None
    o = float(df3_row["open"])
    for p in [99, 120, 180, 365]:
        v = df3_row.get(f"MA{p}")
        if _na(v) or v <= o:
            continue
        if best_v is None or v < best_v:
            best_p, best_v = p, float(v)
    return best_p, best_v
