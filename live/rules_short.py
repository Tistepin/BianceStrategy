# -*- coding: utf-8 -*-
"""
开空判定 —— 逐条复刻 kong/kong_backtest_contract11.py。
（信号部分与 v8 逐字相同；v11 新增的「日线 MA 止损层」在 exit_plan.py）

原文件的结构是两段：
    ① 收盘时判信号  signal_short(i)                  -> 第 105~381 行
    ② 下一根开盘时用「开盘价」过 4 道过滤（第 639~676 行）
这里拆成 basis() + filter_chain()，两步都保留，语义不变。

⚠️ 关键差异（必须知道）：
    原回测里空单是「信号 K 收盘确认 → 下一根 3 日线开盘成交」，
    对 3 日线来说就是 3 天后才进场。盘中判定用的开盘价此刻还不知道，
    所以 live 里用「信号 K 的收盘价」做代理预演，并明确标注。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import params_short as PS

MA_PERIODS = [10, 21, 99, 120, 180, 365]


def _na(v) -> bool:
    """统一判断 NaN / None。"""
    try:
        return bool(pd.isna(v))
    except Exception:
        return v is None


# ======================================================================
# 指标准备（原文件 96~153 行）
# ======================================================================
def prepare(df3: pd.DataFrame) -> pd.DataFrame:
    """
    给 3 日线补上所有「信号要用但原始数据里没有」的列。

    一次性算完的原因：信号函数按行调用，每次都重算均线会慢几十倍；
    这里先把整张表算成列，后面 evaluate 只是按行读取。
    """
    df = df3.copy()

    # 只取这几个字段，顺便把脏数据转成 NaN（字符串、空串都会变 NaN）
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")

    # 索引重排成 0..n-1。后面大量用 iloc[i]，索引必须连续，不然会错位
    df = df.reset_index(drop=True)

    # ---- 均线：rolling(p).mean() 表示「含当前这根在内、往前数 p 根的收盘均价 ----
    for p in MA_PERIODS:
        df[f"ma{p}"] = df["close"].rolling(p).mean()

    # ---- 阴阳线判定（严格大于/小于；十字星既不阳也不阴）----
    df["is_bear"] = df["close"] < df["open"]     # 阴线：收 < 开
    df["is_bull"] = df["close"] > df["open"]     # 阳线：收 > 开

    # ---- 三个百分比，全部以「分母」各自为基准，不是同一个基数 ----
    # 收盘距最低：还差多少才收到最低点（越小越接近最低）
    df["close_to_low"] = (df["close"] - df["low"]) / df["low"]
    # 实体幅度：(开-收)/开，阴线才为正；阳线会是负数
    df["entity_pct"] = (df["open"] - df["close"]) / df["open"]
    # 下影长度：(收-低)/低，衡量从最低点被买回多少
    df["lower_shadow_pct"] = (df["close"] - df["low"]) / df["low"]

    # ---- 实体 ÷ 下影：<1 表示下影比实体还长（下方有承接，不做空）----
    # np.where 是向量化 if：下影为 0（收在最低）时分母为 0，直接用 inf 表示“无穷大”，
    # inf 永远 >= 1，等于放行。这样避免除零警告，也符合“收在最低就是好形态”的语义。
    df["entity_ratio"] = np.where(
        df["lower_shadow_pct"] > 0,
        df["entity_pct"] / df["lower_shadow_pct"],
        np.inf,
    )

    # 上影的基准是「开、收里较高的那个」（阳线用收，阴线用开）
    _upper_base = df[["open", "close"]].max(axis=1)
    df["upper_shadow_pct"] = (df["high"] - _upper_base) / _upper_base

    # ---- 前一根 K 线的字段：shift(1) 就是把整列往下挪一行 ----
    # 因此第 i 行的 prev_* 就是第 i-1 根的值，用来做“前阳吞没/前阴下影”判断
    df["prev_open"] = df["open"].shift(1)
    df["prev_close"] = df["close"].shift(1)
    df["prev_is_bull"] = df["prev_close"] > df["prev_open"]
    # 十字星：实体绝对值 / 开盘价 <= 0.2%
    df["prev_is_doji"] = (abs(df["prev_close"] - df["prev_open"]) / df["prev_open"]) <= PS.DOJI_TH

    # 前两根（1B 形态要看“死叉后第二根”）
    df["prev2_open"] = df["open"].shift(2)
    df["prev2_close"] = df["close"].shift(2)
    df["prev2_is_bull"] = df["prev2_close"] > df["prev2_open"]

    # ---- 死叉 / 金叉（必须“上根还在上方、这根掉到下方”，只认交叉那一刻）----
    # (当前 ma10 < ma21) AND (上一根 ma10 >= ma21)  →  这一根发生了死叉
    df["death_cross"] = (df["ma10"] < df["ma21"]) & (df["ma10"].shift(1) >= df["ma21"].shift(1))
    # 反过来就是金叉
    df["golden_cross"] = (df["ma10"] > df["ma21"]) & (df["ma10"].shift(1) <= df["ma21"].shift(1))

    # ---- MA180 斜率：当前值 vs N 根之前，涨跌幅 ----
    df["ma180_prev_n"] = df["ma180"].shift(PS.MA180_SLOPE_LOOKBACK)
    df["ma180_slope"] = (df["ma180"] - df["ma180_prev_n"]) / df["ma180_prev_n"]

    # ---- MA10/MA21 收缩度：(ma21-ma10)/ma21 ----
    # 越接近 0 表示两条线贴得越近（即将交叉）；负数表示已经死叉
    df["ma10_21_shrink"] = (df["ma21"] - df["ma10"]) / df["ma21"]
    return df


# ======================================================================
# 小工具（原文件 158~190 行）
# ======================================================================
def _is_death_cross_recent(df, i: int, window: int = 1) -> bool:
    """
    第 i 根（含）往前数 window 根里，有没有发生过死叉。

    逐行拆解：
        range(max(1, i - window), i + 1)
            - i 是当前下标；window=1 时区间是 [i-1, i]
            - 左端用 max(1, ...) 是防止 i-window 变成 0 或负数越界
              （第 0 根没有“上一根”，从 1 开始才有 shift 得到的值）
            - 右端 i+1 是因为 range 左闭右开，这样才能把第 i 根本身算进来
        df["death_cross"].iloc[k]
            - iloc 按「位置」取值（第 k 行），不是按索引标签
            - 这一列是布尔序列；但 pandas 里布尔列可能带 NaN（前几根算不出均线），
              所以外面再套一层 bool()，把 numpy.bool_ 转成 Python 的 True/False
        只要有一根是 True 就立刻 return True（提前退出，不用扫完）
    """
    for k in range(max(1, i - window), i + 1):
        if bool(df["death_cross"].iloc[k]):
            return True
    return False


def _recent_death_cross_idx(df, i: int, window: int = 1) -> int | None:
    """
    同上，但返回「最近一次死叉的行号」而不是布尔值。

    逐行拆解：
        range(i, max(1, i - window) - 1, -1)
            - 从当前 i 开始，倒着往前扫（步长 -1）
            - 终点写 max(1, i-window)-1，同样是 range 左闭右开，保证把 i-window 也包含进去
            - 倒序的好处：第一个命中的就是“最近的”，不用比较行号
        返回 k 而不是 True —— 调用方要拿这个行号的死叉收盘价去算距离
    """
    for k in range(i, max(1, i - window) - 1, -1):
        if bool(df["death_cross"].iloc[k]):
            return k
    return None


def _is_break_below_ma180(df, i: int) -> bool:
    """是否属于「从 MA180 上方跌破、且同时跌破 MA99/120」的形态（用于豁免距离过滤）。"""
    r = df.iloc[i]
    if _na(r["ma99"]) or _na(r["ma120"]) or _na(r["ma180"]):
        return False
    return bool(
        r["is_bear"]
        and r["open"] > r["ma180"]
        and r["close"] < r["ma180"]
        and r["close"] < r["ma99"]
        and r["close"] < r["ma120"]
        and (r["open"] - r["close"]) / r["open"] >= PS.DROP_1E_MIN
        and r["close_to_low"] < PS.CLOSE_TO_LOW_TH
    )


# ======================================================================
# 四类信号（原文件 192~381 行）
# ======================================================================
def _signal_first(df, i: int) -> tuple[bool, str]:
    """第一类：1A 刚死叉 / 1B 死叉后 / 1C 未死叉跌破双均线 / 1E 跌破 MA180"""
    r = df.iloc[i]
    if _na(r["ma10"]) or _na(r["ma21"]):
        return False, ""
    # 必须收阴，且收盘贴近最低（close_to_low < 4%）—— 收得不够低说明下方有承接
    if not (bool(r["is_bear"]) and r["close_to_low"] < PS.CLOSE_TO_LOW_TH):
        return False, ""

    # 1A：这根或前 N 根内刚死叉（MA10 从上方掉到 MA21 下方）—— 破位第一根，追空
    if _is_death_cross_recent(df, i, PS.DEATH_CROSS_WINDOW_1A):
        return True, "第一类-1A刚死叉追空"

    # 1B：早就死叉了（MA10 一直在 MA21 下方），且收盘跌破 MA10 —— 下跌中继追空
    if r["ma10"] < r["ma21"] and r["close"] < r["ma10"]:
        return True, "第一类-1B死叉后追空"

    # 1C：还没死叉（MA10 仍在 MA21 上方），但这一根同时跌破 MA10 和 MA21；
    #     open 也必须贴着 MA21（容差 OPEN_ABOVE_MA21_TOL），排除“高开在均线上方再砸下来”
    if (r["ma10"] > r["ma21"]
            and r["open"] < r["ma10"] and r["close"] < r["ma10"]
            and r["close"] < r["ma21"]
            and r["open"] < r["ma21"] * (1 + PS.OPEN_ABOVE_MA21_TOL)):
        return True, "第一类-1C未死叉跌破双均线"

    # 1E：这一根从 MA180 上方跌破、且同时跌破 MA99/MA120 —— 趋势转折，不是低位追空
    if _is_break_below_ma180(df, i):
        return True, "第一类-1E跌破MA180多均线"

    return False, ""


def _signal_touch_ma_upper_shadow(df, i: int) -> tuple[bool, str]:
    """追空：下跌周期反弹触碰 MA10/21 后长上影回落"""
    r = df.iloc[i]
    if _na(r["ma10"]) or _na(r["ma21"]):
        return False, ""
    if not (r["ma10"] < r["ma21"]):
        return False, ""
    if not bool(r["is_bear"]):
        return False, ""
    # 盘中必须真的碰到 MA10 或 MA21（用最高价判断，影线也算“碰到”）
    if not (r["high"] >= r["ma10"] or r["high"] >= r["ma21"]):
        return False, ""
    # 碰到了不算数，收盘还得跌回 MA10 下方，否则叫“站上去”
    if not (r["close"] < r["ma10"]):
        return False, ""
    # 上影要够长（默认 >=5%），说明冲高被打回来；影子短就是普通震荡
    if r["upper_shadow_pct"] < PS.LONG_UPPER_SHADOW_TH:
        return False, ""
    return True, "第二类-追空:反弹触碰MA10/21长上影"


def _signal_second(df, i: int) -> tuple[bool, str]:
    """第二类：下跌周期中的小反弹做空"""
    r = df.iloc[i]
    if _na(r["ma10"]) or _na(r["ma21"]):
        return False, ""
    if not (r["ma10"] < r["ma21"]):
        return False, ""

    # 开盘价必须贴着 MA10 或 MA21（距离 <= DIST_MA10_21，默认 15%），
    # 离太远说明已经跑掉了，不是“反弹到均线附近”
    near_ma10 = abs(r["open"] - r["ma10"]) / r["ma10"] <= PS.DIST_MA10_21
    near_ma21 = abs(r["open"] - r["ma21"]) / r["ma21"] <= PS.DIST_MA10_21
    if not (near_ma10 or near_ma21):
        return False, ""

    if not (bool(r["is_bear"]) and r["close_to_low"] < PS.CLOSE_TO_LOW_TH):
        return False, ""

    prev_bull = bool(r["prev_is_bull"])
    # 条件A：前一根是阳线，被这根阴线吞掉（收盘 < 前阳的开盘价）
    cond_a = prev_bull and (r["close"] < r["prev_open"])

    if prev_bull and r["prev_open"] > 0:
        # 条件B：这根跌幅 >= 前一根阳线涨幅 × 80%（阴包阳的量化版）
        prev_gain = (r["prev_close"] - r["prev_open"]) / r["prev_open"]
        cur_drop = (r["open"] - r["close"]) / r["open"]
        cond_b = cur_drop >= prev_gain * PS.BEAR_ENGULF_80
    else:
        cond_b = False

    # 条件C：前一根是十字星（涨不动了），前两根是阳线，且收盘跌破前两根的开盘价
    cond_c = bool(r["prev_is_doji"]) and bool(r["prev2_is_bull"]) and (r["close"] < r["prev2_open"])

    if not (cond_a or cond_b or cond_c):
        return False, ""

    # 如果是贴着 MA21 开的，收盘还必须跌破 MA10，否则只是碰一下没破
    if near_ma21 and not (r["close"] < r["ma10"]):
        return False, ""

    return True, "第二类-下跌周期小反弹做空"


def _signal_third(df, i: int) -> tuple[bool, str]:
    """第三类：MA180 型 3a/3b/3c"""
    r = df.iloc[i]
    if _na(r["ma10"]) or _na(r["ma21"]) or _na(r["ma180"]):
        return False, ""
    # 前提：MA180 还在 MA10/MA21 上方 —— 大级别没转多，才有做空的基础
    if not (r["ma180"] > r["ma10"] and r["ma180"] > r["ma21"]):
        return False, ""
    if not (bool(r["is_bear"]) and r["close_to_low"] < PS.CLOSE_TO_LOW_TH):
        return False, ""

    # 这根阴线的实体跌幅（开 → 收），后面 3a/3b/3c 都用它
    drop = (r["open"] - r["close"]) / r["open"]

    # 3a：开盘就在 MA180 下方 3% 以内，且跌幅 >= DROP_3A（3%）
    if r["open"] < r["ma180"] and (r["ma180"] - r["open"]) / r["ma180"] <= PS.MA180_NEAR_3A:
        if drop >= PS.DROP_3A:
            return True, "第三类-3a MA180下方开大阴线"

    # 3b：开盘在 MA180 附近 5% 内，跌幅 >= DROP_3B（8%），且收盘跌破 MA180
    if abs(r["open"] - r["ma180"]) / r["ma180"] <= PS.MA180_NEAR_3B:
        if drop >= PS.DROP_3B and r["close"] < r["ma180"]:
            return True, "第三类-3b 反弹到MA180附近大阴线"

    # 3c：收盘正好落在 MA180 附近 1% 内、收在 MA180 下方、跌幅 >= 3%，
    #     并且 MA10 还在 MA21 下方或刚死叉
    if abs(r["close"] - r["ma180"]) / r["ma180"] <= PS.MA180_NEAR_3C:
        if r["close"] < r["ma180"] and drop >= PS.DROP_3C:
            if (r["ma10"] < r["ma21"]) or bool(r["death_cross"]):
                return True, "第三类-3c 大阴线跌破MA180"

    return False, ""


def basis(df, i: int) -> tuple[bool, str]:
    """总信号入口（原文件 361~381 行）。"""
    r = df.iloc[i]
    # 第一道闸（最严）：阴线的实体必须 >= 下影线长度。
    # 0.93 < 1 就是“下影比实体还长”，说明盘中被打下去又买回来，不做空
    if bool(r["is_bear"]) and r["entity_ratio"] < PS.ENTITY_TO_LOWER_MIN_RATIO:
        return False, ""
    # 依次试：第一类(1A/1B/1C/1E) → 第二类(长上影) → 第二类(小反弹) → 第三类(3a/3b/3c)
    # 哪个先成立就用哪个当“信号类型”，后面的不再判
    for fn in (_signal_first, _signal_touch_ma_upper_shadow, _signal_second, _signal_third):
        ok, reason = fn(df, i)
        if ok:
            return True, reason
    return False, ""


# ======================================================================
# 开盘前的 4 道过滤（原文件 384~500 行）
# ======================================================================
def _pass_prev_kline(df, i: int) -> tuple[bool, str]:
    """前一根 K 线质量：前阳要吞没，前阴下影不能太长。"""
    # 第 0 根没有“前一根”，没法判断前K质量，直接挡
    if i < 1:
        return False, "没有前一根 K 线"
    r = df.iloc[i]
    prev = df.iloc[i - 1]
    # 前一根是阳线：这一根必须把它吞掉（收盘 < 前阳开盘），否则算多头还有力
    if bool(prev["is_bull"]):
        if r["close"] < prev["open"]:
            return True, ""
        return False, f"前一根阳线未吞没（收盘 {r['close']:.6g} ≥ 前阳开 {prev['open']:.6g}）"
    # 前一根是阴线：两个条件满足任意一个就放行
    #   cond_low  ：前一根收得够低（距最低 <= 4%）
    #   cond_ratio：前一根实体 >= 下影（卖压是真的）
    cond_low = prev["close_to_low"] <= PS.PREV_CLOSE_TO_LOW_TH
    cond_ratio = prev["entity_ratio"] >= PS.PREV_ENTITY_TO_LOWER_MIN_RATIO
    if cond_low or cond_ratio:
        return True, ""
    return False, (f"前一根阴线下影过长（收距低 {prev['close_to_low'] * 100:.2f}% > "
                   f"{PS.PREV_CLOSE_TO_LOW_TH * 100:.0f}% 且实体/下影 < "
                   f"{PS.PREV_ENTITY_TO_LOWER_MIN_RATIO:g}）")


def _pass_ma180(df, i: int, open_price: float) -> tuple[bool, str]:
    """MA180 距离与斜率：太近不开，下方太远不开（刚破位可豁免）。"""
    ma180 = df["ma180"].iloc[i]
    if not _na(ma180) and ma180 > 0:
        dist = abs(open_price - ma180) / open_price
        # 太近（< MIN_DIST_MA180=3%）：贴着均线开空，没有缓冲，不开
        if PS.MIN_DIST_MA180 > 0 and dist < PS.MIN_DIST_MA180:
            return False, (f"开仓价距 MA180 仅 {dist * 100:.2f}% < "
                           f"{PS.MIN_DIST_MA180 * 100:.0f}%，太近")
        if PS.MAX_DIST_MA180 > 0 and open_price < ma180:
            below = (ma180 - open_price) / open_price
            # 太远（下方 > MAX_DIST_MA180=16%）：已经在低位，追空风险大；
            # 但如果是“刚从上方跌破”的形态（_is_break_below_ma180）就豁免
            if below > PS.MAX_DIST_MA180 and not _is_break_below_ma180(df, i):
                return False, (f"开仓价在 MA180 下方 {below * 100:.2f}% > "
                               f"{PS.MAX_DIST_MA180 * 100:.0f}%，追得太深")
    if PS.MA180_SLOPE_MAX_UP is not None:
        slope = df["ma180_slope"].iloc[i]
        # MA180 还在快速上行：大级别没转空，不做空
        if not _na(slope) and slope > PS.MA180_SLOPE_MAX_UP:
            return False, f"MA180 斜率 {slope * 100:.2f}% 仍在上行"
    return True, ""


def _pass_tp_distance(df, i: int, open_price: float) -> tuple[bool, str]:
    """止盈空间：距 MA99/120/180/365 任一条太近就不开。"""
    if PS.MIN_DIST_TP_MA_PCT <= 0:
        return True, ""
    for p in PS.MA_TP_LIST:
        v = df[f"ma{p}"].iloc[i]
        if _na(v):
            continue
        dist = abs(open_price - v) / open_price
        if dist < PS.MIN_DIST_TP_MA_PCT:
            return False, (f"距止盈均线 MA{p} 仅 {dist * 100:.2f}% < "
                           f"{PS.MIN_DIST_TP_MA_PCT * 100:.0f}%，止盈空间不足")
    return True, ""


def _pass_death_cross_near(df, i: int, open_price: float) -> tuple[bool, str]:
    """开仓价离死叉收盘价太远，就不算「刚死叉追空」。"""
    if PS.DEATH_CROSS_NEAR_PCT <= 0:
        return True, ""
    idx = _recent_death_cross_idx(df, i, PS.DEATH_CROSS_WINDOW_1A)
    if idx is None:
        return False, "附近没有死叉"
    ref = df["close"].iloc[idx]
    if _na(ref) or ref <= 0:
        return False, "死叉参考价无效"
    dist = abs(open_price - ref) / ref
    if dist <= PS.DEATH_CROSS_NEAR_PCT:
        return True, ""
    return False, (f"开仓价距死叉收盘价 {dist * 100:.2f}% > "
                   f"{PS.DEATH_CROSS_NEAR_PCT * 100:.0f}%，已走远")


def _is_death_cross_strong_break(df, i: int) -> bool:
    """死叉后收盘距均线够远，算强势破位（可跳过死叉距离检查）。"""
    if PS.DEATH_CROSS_1A_STRONG_BREAK_PCT <= 0:
        return False
    r = df.iloc[i]
    if _na(r["ma10"]) or _na(r["ma21"]):
        return False
    d10 = abs(r["close"] - r["ma10"]) / r["ma10"]
    d21 = abs(r["close"] - r["ma21"]) / r["ma21"]
    return min(d10, d21) >= PS.DEATH_CROSS_1A_STRONG_BREAK_PCT


# ======================================================================
# 组合求值
# ======================================================================
def evaluate(df, i: int, open_price: float) -> dict:
    """
    完整判定：先看信号，再用 open_price 过过滤链。

    open_price 在回测里是"下一根 3 日线开盘价"；live 里拿信号 K 收盘价代理，
    结果字段 proxy=True 会标明这一点。
    """
    res = {
        "ok": False,
        "reason": "",
        "filters": [],
        "blocked": None,
        "price": None,
        "ma": {},
    }
    if i < 1 or i >= len(df):
        res["blocked"] = "历史不足"
        return res

    row = df.iloc[i]
    res["price"] = float(row["close"])
    res["ma"] = {f"MA{p}": (None if _na(row[f"ma{p}"]) else float(row[f"ma{p}"])) for p in MA_PERIODS}

    ok, reason = basis(df, i)
    if not ok:
        res["blocked"] = _why_no_basis(df, i)
        return res
    res["reason"] = reason

    # ---- 过滤链：与原文件 646~676 行同序 ----
    if reason.startswith("第三类-3b"):
        ma180 = df["ma180"].iloc[i]
        if not (open_price < ma180):
            res["blocked"] = f"3b 要求开仓价 < MA180（{open_price:.6g} ≥ {ma180:.6g}）"
            return res
        res["filters"].append("3b 开仓价在 MA180 下方 ✓")
        res["ok"] = True
        return res

    if reason.startswith("第一类-1A"):
        strong = _is_death_cross_strong_break(df, i)
        if strong:
            res["filters"].append(f"1A 强势破位（距均线 ≥ {PS.DEATH_CROSS_1A_STRONG_BREAK_PCT * 100:.0f}%）✓ 跳过死叉距离")
        else:
            ok2, why = _pass_death_cross_near(df, i, open_price)
            if not ok2:
                res["blocked"] = why
                return res
            res["filters"].append("1A 死叉附近 ✓")

        ok3, why = _pass_ma180(df, i, open_price)
        if not ok3:
            res["blocked"] = why
            return res
        res["filters"].append("MA180 距离/斜率 ✓")

        if not PS.DEATH_CROSS_1A_IGNORE_RESISTANCE:
            ok4, why = _pass_tp_distance(df, i, open_price)
            if not ok4:
                res["blocked"] = why
                return res
            res["filters"].append("止盈均线距离 ✓")
        else:
            res["filters"].append("1A 跳过止盈均线距离（优先级豁免）")
        res["ok"] = True
        return res

    ok2, why = _pass_prev_kline(df, i)
    if not ok2:
        res["blocked"] = why
        return res
    res["filters"].append("前一根 K 线质量 ✓")

    ok3, why = _pass_ma180(df, i, open_price)
    if not ok3:
        res["blocked"] = why
        return res
    res["filters"].append("MA180 距离/斜率 ✓")

    ok4, why = _pass_tp_distance(df, i, open_price)
    if not ok4:
        res["blocked"] = why
        return res
    res["filters"].append("止盈均线距离 ✓")

    res["ok"] = True
    return res


def _why_no_basis(df, i: int) -> str:
    """没触发信号时，说清楚卡在哪（原文件直接返回 False）。"""
    r = df.iloc[i]
    if bool(r["is_bear"]) and r["entity_ratio"] < PS.ENTITY_TO_LOWER_MIN_RATIO:
        return (f"阴线实体/下影 {r['entity_ratio']:.2f} < "
                f"{PS.ENTITY_TO_LOWER_MIN_RATIO:g}，下影太长不做空")
    if not bool(r["is_bear"]):
        return "不是阴线"
    if r["close_to_low"] >= PS.CLOSE_TO_LOW_TH:
        return (f"收盘距最低 {r['close_to_low'] * 100:.2f}% ≥ "
                f"{PS.CLOSE_TO_LOW_TH * 100:.0f}%，没收到最低附近")
    return "阴线收在低位，但不满足 1A/1B/1C/1E、长上影、小反弹、MA180 任一形态"


# ======================================================================
# 止盈参考（原文件 505~567 行）
# ======================================================================
def tp_reference(row, entry: float) -> tuple[int | None, float | None]:
    """空单止盈：开仓价下方最近的 MA99/120/180/365（且距离 > 8% 才算有效空间）。"""
    cands = []
    for p in PS.MA_TP_LIST:
        v = row.get(f"ma{p}", np.nan)
        if _na(v) or entry <= v:
            continue
        if (entry - v) / entry <= PS.MA_TP_ENABLE_MIN_DIST:
            continue
        cands.append((float(v), p))
    if not cands:
        return None, None
    cands.sort(key=lambda x: x[0], reverse=True)
    v, p = cands[0]
    return p, v
