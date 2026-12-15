# -*- coding: utf-8 -*-
"""
平仓方案：把回测里的退出规则算成一份「拿到就能照着做」的计划。

数据来源，一个字都不加：
    空头  kong\\kong_backtest_contract11.py     第 77~185 行（v11 = v8 + 日线 MA 止损层）
    多头  backtest_contract7_mtf_v11.py         第 316~423、479~498 行

两边的规则不一样，所以分两个函数，不要混用。

两类的止盈方向刚好相反，看代码时先记住这一点：
    空单  目标在开仓价【下方】，越跌越赚，所以均线按价格从高到低排
    多单  目标在开仓价【上方】，打到阻力就平，所以均线按价格从低到高排

本模块只负责「算价 + 描述」，不下单、不判断仓位，仓位在 journal 那边。
"""

import numpy as np
import pandas as pd

from . import params_long as PL
from . import params_short as PS
from . import rules_long as RL


def _na(v) -> bool:
    """
    NaN / None 判断。

    为什么要单独一个函数：行情表里「这一根还没算出来」的均线是 NaN（不是 None），
    而定位不到的行列给的是 None。两种「没有值」必须统一成一种判断，
    否则 NaN 参与任何比较都返回 False，会静默地漏掉整条规则（不报错、但结果全错）。

    边界：
        np.float64 是 Python float 的子类，isinstance 能拦住；
        np.float32 / Decimal 不是子类，会被当成「有值」放过去（本模块的数值
        上游都过了一遍 float()，实际到不了这种类型）。
        except 是纯兜底：正常路径不会进，留着只为奇怪类型别把整份报告炸掉。
    """
    try:
        return v is None or (isinstance(v, float) and np.isnan(v))
    except Exception:
        return v is None


def _pct(x: float | None) -> str:
    """
    带符号百分比。

    + 号是强制的（+2.31% / -4.30%），因为报告里正负是「赚/亏」，
    少个加号要读两遍才反应过来。None 渲染成破折号，不写成 0.00%。
    """
    return "—" if x is None else f"{x * 100:+.2f}%"


def _px(x: float | None) -> str:
    """
    价格显示：小数位随量级走。

    阈值链是「越小越精确」：
        >=1000 → 1 位（BTC 这种，71,320.4）
        >=100  → 2 位
        >=1    → 3 位
        >=0.01 → 5 位
        更小   → 8 位（meme 币，小数点后一堆 0，少位就丢精度）
    加千分位分隔符，长数字肉眼能数清位数。
    """
    if x is None:
        return "—"
    a = abs(x)
    p = 1 if a >= 1000 else 2 if a >= 100 else 3 if a >= 1 else 5 if a >= 0.01 else 8
    return f"{x:,.{p}f}"


# ======================================================================
# 空单（kong_backtest_contract11.py）
# ======================================================================

# ======================================================================
# 空单 · 日线 MA99/120/180/365 止损层（kong_backtest_contract11.py 新增）
#   v11 在 v8 的 3 日线规则之外，多了一层「日线长均线」止损：
#     把每天开盘价上下两侧的日线 MA99/120/180/365 各取最近一条
#     上方最近 = 止损线（价格涨到这里就买回平空）
#   DAILY_MA_MODE:
#     "close"    收盘版 —— 日线收盘站上止损线 → 下一根日线开盘平
#     "intraday" 盘中版 —— 当日 high 触及止损线 → 按止损线价平
#   DAILY_MA_SOURCE 由 mode 决定：close 用当根日线 MA，intraday 用上一根日线 MA。
# ======================================================================
def _short_daily_frame(df1d):
    """日线表补 dma{p} 列（口径同 kong_backtest_contract11.py:206-207）。"""
    d = df1d.copy()
    d["time"] = pd.to_datetime(d["time"])
    d = d.sort_values("time").drop_duplicates("time").reset_index(drop=True)
    close = pd.to_numeric(d["close"], errors="coerce")
    for p in PS.DAILY_MA_PERIODS:
        d[f"dma{p}"] = close.rolling(p).mean()
    return d


def _short_daily_ma_values(d, g):
    """v11 的 _daily_ma_values(): close 模式用当根日线 MA；intraday 用上一根（已知、无前视）。"""
    if PS.DAILY_MA_MODE == "intraday":
        if g <= 0:
            return {}
        src = d.iloc[g - 1]
    else:
        src = d.iloc[g]
    out = {}
    for p in PS.DAILY_MA_PERIODS:
        v = src.get(f"dma{p}")
        if not _na(v):
            out[p] = float(v)
    return out


def _short_daily_lines(d, g):
    """v11 check_daily_ma_tp_sl() 的划线部分：以该日开盘价分两侧，各取最近一条。

    返回 {"open", "stop": {"price","period"}|None, "tp": {...}|None}；
    该侧没有均线时该侧为 None（回测里那一侧当天不触发）。
    """
    vals = _short_daily_ma_values(d, g)
    if not vals:
        return None
    o = float(d.iloc[g]["open"])
    above = sorted((v, p) for p, v in vals.items() if v > o)          # 升序：取最低的上方均线
    below = sorted(((v, p) for p, v in vals.items() if v < o), reverse=True)  # 取最高的下方均线
    return {
        "open": o,
        "stop": {"price": above[0][0], "period": above[0][1]} if above else None,
        "tp": {"price": below[0][0], "period": below[0][1]} if below else None,
    }



def short_plan(row, entry: float, df1d=None) -> dict:
    """
    空单平仓方案。

    止盈：MA99/120/180/365 里，位于开仓价下方且距离 > 8% 的那几条，
          按价格从高到低（最先触及的在前）。
    止损：回测里的 5 条收盘规则 + 1 条盘中止盈，按回测的优先级排列。

    返回的 dict 是固定结构，render()/report 直接按字段读：
        side / entry / tp[list] / stops[list] / tp_rule / source
    tp 每条是 {"period","price","dist"}，stops 每条是 {"rule","price","when"}。
    """
    # 统一转成 Python float：上游可能给 numpy 标量或 Decimal，
    # 直接拿去格式化/比较会出别扭的结果，先归一。
    entry = float(entry)

    # ds（空头 prepare）用小写 ma10，dl（多头 prepare）用大写 MA10，两个都试
    def _get(p):
        """
        取第 p 条均线：先找小写 ma{p}，没有（None）再退回大写 MA{p}。

        边界：只有「列整个不存在」才返回 None 并回退；列存在但值是 NaN 时
        不回退 —— 这种 NaN 是真的没算出来，交给调用方的 _na() 当缺口跳过。
        """
        v = row.get(f"ma{p}")
        return row.get(f"MA{p}") if v is None else v

    # 六条均线一次取完，后面各处都用这份，不再重复写回退逻辑
    ma = {p: _get(p) for p in (10, 21, 99, 120, 180, 365)}

    # ---------- 止盈候选 ----------
    tps = []
    # PS.MA_TP_LIST = [99,120,180,365]：回测里只有这四条均线能当止盈
    for p in PS.MA_TP_LIST:
        v = ma.get(p)
        if _na(v) or entry <= float(v):
            # 均线还没算出来（前 p 根没有值），或均线在开仓价上方 —— 空单不能把上方当目标
            continue
        # 开仓价到均线的跌幅（正数）
        dist = (entry - float(v)) / entry
        if dist <= PS.MA_TP_ENABLE_MIN_DIST:
            # 距离 <= 8% 不启用：回测认为空间不够，扣掉手续费滑点没肉
            continue
        # dist 存成负数：渲染时按「相对开仓价的涨跌幅」显示，空单目标在下方就是负的
        tps.append({"period": p, "price": float(v), "dist": -dist})
    # 价格从高到低：空单是往下走，先碰到的就是最上面那条
    tps.sort(key=lambda x: x["price"], reverse=True)

    # ---------- 止损规则（复刻步骤4 的 elif 链） ----------
    # 回测里是一串 elif：同一根 K 线只有第一条命中的规则生效。
    # 这里把所有可能触发的都列出来，顺序 = 优先级；读报告时从第一条往下看，
    # 第一条满足的就是实际会执行的那条。
    stops = []
    m21, m10 = ma.get(21), ma.get(10)
    if not _na(m21):
        # 单条均线就够：只要 MA21 有值这条规则就能成立
        stops.append({
            "rule": f"阳线收盘 > MA21 × (1+{PS.BULL_BREAK_MA21_PCT:.0%})",
            # 这条线之上才算「破了」，所以价格是乘出来的，不是 MA21 本身
            "price": float(m21) * (1 + PS.BULL_BREAK_MA21_PCT),
            "when": "收盘确认，下一根 3 日线开盘平",
        })
    if not _na(m10) and not _na(m21):
        # 两条都得有值才判：少一条就没法比「收缩」和「同时站上」
        stops.append({
            "rule": f"阳线站上 MA10 且 MA10/MA21 收缩 ≤ {PS.MA_SHRINK_TH:.0%}",
            "price": float(m10),
            "when": "收盘确认，下一根开盘平",
        })
        stops.append({
            "rule": "收盘同时站上 MA10 和 MA21（即将金叉）",
            # 要同时站上两条，门槛就是高的那条：max(m10, m21)
            "price": max(float(m10), float(m21)),
            "when": "收盘确认，下一根开盘平",
        })
    if not _na(ma.get(99)):
        stops.append({
            "rule": f"持仓 K 线长下影 ≥{PS.HOLD_LONG_LOWER_SHADOW_TH:.0%} 且收盘贴近 MA99",
            # 形态型止损：触发看「下影够长 + 收盘离 MA99 够近」，
            # MA99 只是参考位，不等于真能按这个价成交
            "price": float(ma[99]),
            "when": "收盘确认，下一根开盘平",
        })
    # 最后一条没有价位：金叉是「两条线交叉」这个事件本身，
    # 没法提前折算成一个价格，只能写「触发即平」
    stops.append({
        "rule": "MA10 真上穿 MA21（金叉）",
        "price": None,
        "when": "收盘确认，下一根开盘平",
    })

    # ---------- v11 日线 MA99/120/180/365 止损层（优先级最高，插到 stops 最前） ----------
    # 回测里这层在「步骤 2.5」执行，早于 3 日线的盘中止盈/收盘规则：
    # 它一旦触发，本根 3 日线后面的规则都不再执行。
    if PS.DAILY_MA_ENABLED and PS.DAILY_MA_SL_ENABLED and df1d is not None and len(df1d):
        try:
            _dd = _short_daily_frame(df1d)
            _ln = _short_daily_lines(_dd, len(_dd) - 1)
        except Exception:
            _ln = None
        if _ln and _ln.get("stop"):
            _s = _ln["stop"]
            _close_mode = PS.DAILY_MA_MODE == "close"
            stops.insert(0, {
                "rule": (f"日线收盘站上 MA{_s['period']}" if _close_mode
                         else f"日线 high 触及 MA{_s['period']}"),
                "price": float(_s["price"]),
                "when": ("日线收盘确认，下一根日线开盘平" if _close_mode
                         else "日线 high 触及即平"),
            })

    # tp_rule 是「口径说明」，会原样印在报告里：
    # 让人一眼知道止盈到底按哪个价成交（均线价 / low / 下一根开盘价）
    return {
        "side": "SHORT",
        "entry": entry,
        "tp": tps,
        "stops": stops,
        "tp_rule": (f"均线盘中止盈：开仓价距均线 > {PS.MA_TP_ENABLE_MIN_DIST:.0%} 才启用；"
                    f"盘中 low 触及即按均线价平，low 在 {PS.MA_TP_LOW_DIST:.0%} 内按 low 平；"
                    f"收盘距均线 ≤ {PS.MA_TP_DIST:.0%} 则下一根开盘平"),
        "source": "kong_backtest_contract11.py",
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

    df1d 是日线行情，只用来算止损；传 None 就退化成「没有均线止损」而不是报错
    —— 报告里少一条止损，比整篇报告出不来要好。
    """
    entry = float(entry)
    tps = []
    # 这里只认大写 MA{p}：多头 prepare 生成的就是大写列，没有小写变体可退
    for p in (99, 120, 180, 365):
        v = row.get(f"MA{p}")
        if _na(v) or float(v) <= entry:
            # 均线缺失，或均线在开仓价下方 —— 多单的止盈必须在头上
            continue
        tps.append({"period": p, "price": float(v), "dist": float(v) / entry - 1})
    # 升序：离现价最近（最先打到）的排最前，和空单的降序刚好相反
    tps.sort(key=lambda x: x["price"])

    # 止损参考价交给 rules_long：哪条均线合格、是否要求低于 MA10/21，规则都在那边
    label, sl = RL.stop_reference(df1d, entry) if df1d is not None else (None, None)

    stops = [{
        # label 为空说明「开仓价下方没有合格均线」→ 回测里这类单只能靠形态退出。
        # 文案要把这件事说清楚，别让人误以为止损价还没算出来
        "rule": (f"{label} 跌破止损" if label else
                 "日线 MA99/120/180/365 都在开仓价上方 → 回测里没有均线止损，只能靠死叉/破位退出"),
        # 用 `if sl` 而不是 `is not None`：价格不可能是 0，顺手挡掉 0.0
        "price": float(sl) if sl else None,
        # DAILY_STOP_MODE 决定口径：close=收盘确认后下一根开盘平；
        # 否则按 intraday，日线 low 一触及就平（两者差一根日线，止损价可能差很远）
        "when": ("日线收盘跌破，下一根日线开盘平" if label and PL.DAILY_STOP_MODE == "close"
                 else "日线 low 触及即平" if label else "—"),
    }]
    # 下面两条同样没有价位：形态成立就平，成交价要等那天开盘才知道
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

    # 结构和 short_plan 完全一致，调用方不需要按方向分支处理
    return {
        "side": "LONG",
        "entry": entry,
        "tp": tps,
        "stops": stops,
        "tp_rule": "3 日线阻力止盈：价格触及上方最近一条 MA99/120/180/365 即平",
        "source": "backtest_contract7_mtf_v11.py",
    }


# ======================================================================
# 已有持仓的平仓复查
# ======================================================================

def _short_daily_checks(row, dd):
    """v11 日线 MA99/120/180/365 止损层：检查当前 3 日线窗口内（到最新一根）有没有触发。

    返回 (hits, watching)。
    """
    hits, watching = [], []
    t = row.get("time")
    if t is None:
        return hits, watching
    start = pd.Timestamp(t)
    gs = [g for g in range(len(dd)) if dd["time"].iloc[g] >= start]
    if not gs:
        return hits, watching

    for g in gs:
        drow = dd.iloc[g]
        ln = _short_daily_lines(dd, g)
        if not ln:
            continue
        d_h = float(drow["high"]); d_l = float(drow["low"]); d_c = float(drow["close"])
        st, tp = ln.get("stop"), ln.get("tp")
        if PS.DAILY_MA_MODE == "intraday":
            sl_hit = bool(PS.DAILY_MA_SL_ENABLED and st and d_h >= st["price"])
            tp_hit = bool(PS.DAILY_MA_TP_ENABLED and tp and d_l <= tp["price"])
        else:
            sl_hit = bool(PS.DAILY_MA_SL_ENABLED and st and d_c > st["price"])
            tp_hit = bool(PS.DAILY_MA_TP_ENABLED and tp and d_c < tp["price"])
        if sl_hit and tp_hit:
            tp_hit = False          # 同日双触：止损优先（v11 保守口径）
        if sl_hit:
            hits.append(f"日线MA{st['period']} 止损（{_px(st['price'])}）→ 日线层已触发")
            return hits, watching
        if tp_hit:
            hits.append(f"日线MA{tp['period']} 止盈（{_px(tp['price'])}）→ 日线层已触发")
            return hits, watching

    # 没触发：把最新一根的止损线列为观察
    ln = _short_daily_lines(dd, gs[-1])
    if ln and ln.get("stop") and PS.DAILY_MA_SL_ENABLED:
        st = ln["stop"]
        watching.append(f"日线止损线 MA{st['period']} {_px(st['price'])}")
    return hits, watching



def review_position(trade: dict, row, df1d=None) -> dict:
    """
    复查一笔已有持仓：按当前这根 3 日线，回测规则会不会平？

    trade: {"coin","side","entry","qty","opened_at",...}
    row:   该币最新一根 3 日线（含均线列）

    返回：
        {"triggered": bool,
         "hits": [触发的原因...],
         "watching": [还没触发但需要盯的条件...],
         "plan": 平仓方案}

    为什么 hits / watching 要分开：
        面板只关心「要不要现在动手」，但人也想知道「离动手还差多少」；
        所以已触发的进 hits，快触发但还差一点的进 watching，两者互斥。
    """
    entry = float(trade["entry"])
    side = trade["side"]
    # 方案按方向二选一；side 不做校验，非 "SHORT" 一律当多单处理
    plan = short_plan(row, entry, df1d) if side == "SHORT" else long_plan(row, entry, df1d)

    def _g(p):
        """取均线：小写 ma{p} 优先、大写 MA{p} 兜底，逻辑同 short_plan 里的 _get。"""
        v = row.get(f"ma{p}")
        return row.get(f"MA{p}") if v is None else v

    # close 是必须有的字段：缺失时 float(None) 直接抛 TypeError，由调用方保证
    close = float(row.get("close"))
    # low 允许缺失（有的表只有聚合后的收盘），缺失置 None，后面用 is not None 挡住
    low = float(row.get("low")) if row.get("low") is not None else None
    hits, watching = [], []

    if side == "SHORT":
        ma = {p: _g(p) for p in (10, 21, 99, 120, 180, 365)}
        hit_done = False
        for t in plan["tp"]:
            v = t["price"]
            if hit_done:
                # 回测里止盈只执行「最先触及的那一条」，
                # 命中后后面的均线即使也满足也不再算，所以直接跳过
                continue
            if low is not None and low <= v:
                # 回测里这条最先触发，后面的均线即便也满足了也不会执行
                # 盘中最低已经压到均线下方 → 按盘中止盈处理
                hits.append(f"盘中先触及 MA{t['period']}（{_px(v)}）→ 盘中止盈")
                hit_done = True
            elif abs(close - v) / close <= PS.MA_TP_DIST:
                # 收盘已经贴到均线 5% 以内：下一根开盘平（回测的「距离止盈」）
                hits.append(f"收盘距 MA{t['period']} 仅 {abs(close - v) / close:.2%} "
                            f"≤ {PS.MA_TP_DIST:.0%} → 距离止盈")
                hit_done = True
            else:
                # 还差得远：只记「离这条线还有多少」，正数表示现价还在均线上方
                watching.append(f"MA{t['period']} {_px(v)}（距 {((close - v) / close):+.2%}）")

        m10, m21 = ma[10], ma[21]
        if not _na(m10) and not _na(m21):
            # 收盘同时站上两条，且 MA10 还没真正穿上去（<= 含刚好交叉那一天）
            # → 回测判「即将金叉」，先止损
            if close > m10 and close > m21 and float(m10) <= float(m21):
                hits.append("收盘同时站上 MA10/MA21 且未金叉 → 即将金叉止损")
            # 阳线且超出 MA21 的 3%：破位确认，比「即将金叉」更硬。
            # row.get("is_bull") 缺列时是 None（假），不会误触发
            if close > float(m21) * (1 + PS.BULL_BREAK_MA21_PCT) and row.get("is_bull"):
                hits.append(f"阳线收盘 > MA21×{1 + PS.BULL_BREAK_MA21_PCT:.2f} → 阳线破 MA21 止损")
            watching.append(f"止损线：收盘站上 MA21({_px(m21)}) / MA10({_px(m10)})")
        if not _na(ma[99]):
            # 形态型止损（长下影+贴 MA99）没有固定价位，只提示、不参与触发判断
            watching.append(f"长下影 + 贴近 MA99({_px(ma[99])}) 也会止损")

        # ---------- v11：日线 MA99/120/180/365 止损层（优先级最高）----------
        if PS.DAILY_MA_ENABLED and df1d is not None and not df1d.empty:
            try:
                _dd = _short_daily_frame(df1d)
                _h, _w = _short_daily_checks(row, _dd)
                hits.extend(_h)
                watching.extend(_w)
            except Exception:
                pass   # 日线缺失/格式不对，不影响原有 3 日线复查

    else:  # LONG
        for t in plan["tp"]:
            v = t["price"]
            if close >= v:
                # tps 已按价格升序，第一条命中的就是最近的阻力，后面的不再看
                hits.append(f"收盘已触及 MA{t['period']}（{_px(v)}）→ 阻力止盈")
                break
            watching.append(f"MA{t['period']} {_px(v)}（距 {(v - close) / close:+.2%}）")
        # 多单只有 stops[0] 可能带价位（日线均线止损），后两条是形态止损、没有价格
        sl = plan["stops"][0]
        if sl.get("price") and close < float(sl["price"]):
            hits.append(f"已跌破 {sl['rule']} → 该止损")
        elif sl.get("price"):
            # 有价位、只是还没跌破：算一下离止损线还有多远
            watching.append(f"止损线 {_px(sl['price'])}（距 {(close - float(sl['price'])) / close:+.2%}）")

    # triggered 只看「有没有任意一条命中」；pnl_pct 按方向取符号，
    # 多单 (close/entry-1)、空单反过来，这样正数永远代表赚
    return {"triggered": bool(hits), "hits": hits, "watching": watching,
            "plan": plan, "close": close, "entry": entry,
            "pnl_pct": (close / entry - 1) * (1 if side == "LONG" else -1)}


def render_review(coin: str, trade: dict, rev: dict) -> list[str]:
    """
    把持仓复查渲染成几行，放在报告最上面。

    返回「行列表」而不是一整段字符串：调用方自己决定怎么拼、要不要加分隔线，
    单测也能逐行断言。
    """
    side = "空" if trade["side"] == "SHORT" else "多"
    # 一行放完：币种、方向、开仓价 → 现价、浮动百分比（带符号）
    head = (f"{coin}  {side}单  开仓 {_px(trade['entry'])} → 现价 {_px(rev['close'])}  "
            f"浮动 {rev['pnl_pct'] * 100:+.2f}%")
    out = [head]

    if rev["triggered"]:
        out.append("  ⚠️ 按回测规则，这笔**该平了**：")
        for h in rev["hits"]:
            out.append(f"     · {h}")
    else:
        out.append("  ✅ 还没触发平仓条件，继续持有")

    if rev["watching"]:
        # 只取前 3 条：盯盘条件列太多，读的人反而抓不住重点
        out.append("  盯：" + "；".join(rev["watching"][:3]))

    # tp/stops 可能整个键缺失，也可能为空列表，统一 get + or 兜成 []
    tps = rev["plan"].get("tp") or []
    if tps:
        # 已按「最先触及」排好序，第一条就是首选目标
        t0 = tps[0]
        out.append(f"  目标 MA{t0['period']} {_px(t0['price'])}（{t0['dist'] * 100:+.2f}%）")
    else:
        out.append("  目标 无（均线在反向，回测里没有均线止盈位）")

    stops = rev["plan"].get("stops") or []
    if stops:
        # 同一条 elif 链，第一条就是优先级最高的止损
        s0 = stops[0]
        # 形态止损没有价位，这里不要硬凑数字，留空
        price = f" {_px(s0['price'])}" if s0.get("price") else ""
        out.append(f"  止损 {s0['rule']}{price}")
    return out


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

    纯展示层：只读 plan，不重算、不补值；参数怎么来的看上面两个 plan 函数。
    """
    # 空计划（没数据 / 没算出来）返回空列表，调用方 extend 时天然安全
    if not plan:
        return []
    # 开仓价这里拿到但没直接用到（距离都已算进 dist），留着便于以后扩展
    entry = plan["entry"]
    lines = []

    tps = plan.get("tp") or []
    if not tps:
        # 一条止盈都没有：多空原因不一样，文案必须分开写，否则会误导
        # （多单是均线全在下方，空单是开仓价已经跌到均线下方）
        if plan.get("side") == "LONG":
            lines.append("  止盈  ⚠️ 上方没有可用的目标均线"
                         "（MA99/120/180/365 都在开仓价下方），回测里这类多单"
                         "没有均线止盈位，只能靠止损退出")
        else:
            lines.append("  止盈  ⚠️ 开仓价已在目标均线下方，回测里这类空单"
                         "没有均线止盈位，只能靠止损退出")
    for k, t in enumerate(tps[:4]):
        # tps 已排序，k==0 就是最先触及的那条；[:4] 是防御（回测最多 4 条均线）
        tag = "← 首选（最先触及）" if k == 0 else ""
        # <4 / >12 是列宽：均线名左对齐、价格右对齐，几行叠起来才对齐好读
        lines.append(f"  止盈{k + 1}  MA{t['period']:<4} {_px(t['price']):>12}   "
                     f"距开仓 {_pct(t['dist'])}   {tag}")

    # 止损按优先级顺序全列出（不截断：一共就几条，每条都是要记住的）
    for k, s in enumerate(plan.get("stops") or []):
        # 形态止损没有价位，写「触发即平」而不是留空或写 0
        price = _px(s["price"]) if s.get("price") else "触发即平"
        # <38 左对齐规则名，让后面「参考」那一列起头能对齐
        lines.append(f"  止损{k + 1}  {s['rule']:<38} 参考 {price}")

    # 最后两行是「口径」和「来源」：出问题时能立刻知道按的哪套规则、来自哪个回测文件
    lines.append(f"  口径  {plan.get('tp_rule', '')}")
    lines.append(f"  来源  {plan.get('source', '')}")
    return lines
