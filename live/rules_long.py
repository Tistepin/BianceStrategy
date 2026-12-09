# -*- coding: utf-8 -*-
"""
开多判定 —— 逐条复刻 backtest_contract7_mtf_v11.py 的信号段（第 126~239 行）。

原文件把"生成信号"写成对整个 df 的循环，再把结果喂给回测主循环。
这里只做同一件事的"单根求值"版本：给一根 3 日线，告诉我会不会开多、为什么。
判定顺序、阈值、短路条件与原文件一致，未做任何放宽或删减。

读之前先记住三条约定：
    1. 所有阈值都来自 params_long.PL，这里不写任何魔法数字；
    2. 每道"闸门"都是「不满足就 return」，等价于原文件的 continue ——
       被挡掉的原因写进 blocked，终端能直接打印"为什么没开"；
    3. 参与比较的价格一律 float() 成 Python 原生浮点，避免 numpy 标量
       在格式化 / JSON 序列化 / 相等比较时出现意外行为。
"""

from __future__ import annotations

import pandas as pd

from . import params_long as PL

# 均线列名在模块级算一次就够；放进函数会在每次调用时重建列表
MA_COLS = [f"MA{p}" for p in PL.LOOKBACK_MA]


# ======================================================================
# 指标准备（对应原文件 126~141 行）
# ======================================================================
def prepare(df3: pd.DataFrame) -> pd.DataFrame:
    """
    算 6 条均线和 K 线形态列，供 evaluate 使用。

    为什么一次性把整张表算成列：evaluate 是「一根一根」调用的，
    如果每根都重算 rolling，复杂度会变成 O(n²)；先整列算好，
    后面 evaluate 每根只做 O(1) 的取值。
    """
    # copy() 必须先做：下面要往表里加列，直接改调用方的 df 会污染上游数据
    df = df3.copy()
    # to_numeric + errors="coerce"：空串、"--" 这类脏值统一变 NaN。
    # 变成 NaN 之后，比较运算（NaN 参与恒为 False）自然走到"不通过"，
    # 而不是中途抛 ValueError 把整轮扫盘打断
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    # 索引压平成 0..n-1：后面大量用 iloc[i] 按位置取，
    # 原始索引若带空洞（比如 concat 过），位置和标签就会错位
    df = df.reset_index(drop=True)

    # rolling(window=ma) 的窗口是「含当前这根、往前数 ma 根」的均值；
    # 前 ma-1 根凑不满窗口 → 结果是 NaN 而不是 0，这正是后面 _na() 要判的东西
    for ma in PL.LOOKBACK_MA:
        df[f"MA{ma}"] = df["close"].rolling(window=ma).mean()

    # 阳线用严格大于：收 == 开（十字星）既不算阳也不算阴
    df["is_bull"] = df["close"] > df["open"]
    # 上影用「最高 - 收盘」再除以收盘价 —— 只对阳线有意义，衡量收得离最高点多近
    df["upper_shadow_pct"] = (df["high"] - df["close"]) / df["close"]
    # 实体幅度以开盘价为基准，只有阳线时才是正数
    df["body_pct"] = (df["close"] - df["open"]) / df["open"]
    # 实体要"够强"：至少是上影的 BODY_SHADOW_MULTIPLIER 倍。
    # 上影越长门槛越高，防止"盘中冲高回落、只剩一根小实体"的假突破混进来
    df["is_body_strong"] = df["body_pct"] >= (df["upper_shadow_pct"] * PL.BODY_SHADOW_MULTIPLIER)
    # 三个布尔列按元素相与得到形态列。
    # 注意 & 的优先级高于比较运算，每个子条件都要自己带括号，
    # 而且不能写成 and —— and 会把整列当成一个整体去求布尔值，直接报错
    df["bullish_pattern"] = (
        df["is_bull"]
        & (df["upper_shadow_pct"] < PL.CLOSE_NEAR_HIGH_PCT)
        & df["is_body_strong"]
    )
    # 大阳线 = 形态合格 且 实体达到 BIG_BULL_CANDLE，两者缺一不可
    df["is_big_bull"] = df["bullish_pattern"] & (df["body_pct"] >= PL.BIG_BULL_CANDLE)
    # 大阴线只看跌幅够不够深，不要求任何形态 —— 它只用来回答
    # "最近有没有砸过大坑"，砸过就不认 MA180 的干净支撑
    df["is_big_bear"] = (df["open"] - df["close"]) / df["open"] >= PL.NO_BIG_BEAR_CANDLE
    return df


def _na(v) -> bool:
    """
    统一判断 NaN / None。

    为什么不直接 pd.isna(v)：对 list / ndarray 它会返回数组，在 if 里会抛
    "truth value is ambiguous"；对 pandas 的 NA 标量各版本行为也不一致。
    这里先用 is None 和 isinstance(float) 挡掉最常见的两种，
    最后才交给 pd.isna 兜底（numpy.float64 是 float 的子类，能被 isinstance 命中）。
    """
    return v is None or (isinstance(v, float) and pd.isna(v)) or pd.isna(v)


def _shape_reason(row) -> str:
    """
    把 K 线形态不达标的原因说清楚（原文件这里是 continue，不解释）。

    调用前已确认 row["bullish_pattern"] 为 False，所以三个分支必中其一；
    判断顺序照抄 prepare 里的短路顺序：先阳线，再上影，最后实体。
    """
    # 第一层：连阳线都不是（收 <= 开），后面两条根本不用看
    if not row["is_bull"]:
        return f"不是阳线（收 {row['close']:.6g} ≤ 开 {row['open']:.6g}）"
    # 第二层：收得不够高，上影已经超过上限 —— 盘中冲高回落的形态
    if row["upper_shadow_pct"] >= PL.CLOSE_NEAR_HIGH_PCT:
        return f"上影 {row['upper_shadow_pct'] * 100:.2f}% ≥ {PL.CLOSE_NEAR_HIGH_PCT * 100:.1f}%，收得不够高"
    # 剩下只可能是"实体不够强"。need 是把当前上影代回公式后，实体至少要到多少
    need = row["upper_shadow_pct"] * PL.BODY_SHADOW_MULTIPLIER
    return (f"实体 {row['body_pct'] * 100:.2f}% < 上影×{PL.BODY_SHADOW_MULTIPLIER:g}"
            f"（{need * 100:.2f}%），力度不够")


# ======================================================================
# 单根求值（对应原文件 146~239 行）
# ======================================================================
def evaluate(df: pd.DataFrame, i: int) -> dict:
    """
    i 为 3 日线序号。返回是否开多 + 依据。

    返回字段（调用方按需取，缺省都有值，不会 KeyError）：
        ok            True 表示这根 3 日线可以开多
        reasons       命中的入场逻辑描述（可能同时命中多条，用于日志）
        blocked       被挡掉的人话原因（ok=True 时为 None）
        suppressed_by 被哪条长均线压制的 (周期, 值)
        price / ma    这根收盘价与各均线快照，方便日志对账
    """
    # 先搭一个"全否"的结果骨架：所有分支都往同一个 dict 上填，
    # 这样每个 return 点返回的结构都一致，调用方不用判 None
    res = {
        "ok": False,
        "reasons": [],
        "blocked": None,
        "suppressed_by": None,
        "price": None,
        "ma": {},
    }
    # 边界：i 必须落在 [1, len) 内。i=0 时下面 prev = iloc[i-1] 会取到 iloc[-1]，
    # Python 负索引会静默从尾部取一根，拿到"未来数据"却不报错；
    # i>=len 则是真越界。两种情况都在这里一次性挡掉
    if i < 1 or i >= len(df):
        res["blocked"] = "历史不足（至少需要前一根）"
        return res

    # 防呆：用户可能改了源文件的 LOOKBACK_MA，缺列时给出人话而不是 KeyError。
    # 这里把 evaluate 真正会用到的 6 条周期写死，等于对 prepare 的输出做一次契约断言
    need = [10, 21, 99, 120, 180, 365]
    miss = [p for p in need if f"MA{p}" not in df.columns]
    if miss:
        res["blocked"] = f"参数 LOOKBACK_MA 里缺少 {miss}，无法判定（检查 backtest_contract7_mtf_v11.py）"
        return res

    # iloc 按「位置」取行（第 i 行），不是按索引标签 —— 索引被重排过也不会取错。
    # prev 是前一根，所有"均线拐头 / 前一根如何"的判断都靠它
    row = df.iloc[i]
    prev = df.iloc[i - 1]
    # 价格转 float：numpy 标量向下游传时，格式化与 JSON 的细节会不一样
    res["price"] = float(row["close"])
    # MA 快照：缺值统一写 None（JSON 里是 null），绝不能留 NaN ——
    # NaN 序列化出来是非法 JSON，会毒化整份输出
    res["ma"] = {f"MA{p}": (None if _na(row[f"MA{p}"]) else float(row[f"MA{p}"]))
                 for p in PL.LOOKBACK_MA}

    # 第一道闸：MA21 必须成形。
    # rolling(21) 的前 20 根是 NaN，所以历史不足时这里拿到的是 NaN。
    # 没有中期趋势可依就一律不开；原因里带上"现在有几根"，方便排查数据缺失
    if _na(row["MA21"]):
        res["blocked"] = f"MA21 未成形（只有 {i + 1} 根 3 日线）"
        return res

    # 第二道闸：强势阳线形态（阳线 + 收得够高 + 实体够强，prepare 里已按列算好）
    if not row["bullish_pattern"]:
        res["blocked"] = _shape_reason(row)
        return res

    # 下面全程用局部 float：要做除法和多次比较，混着 numpy 标量容易踩坑
    close_price = float(row["close"])
    open_price = float(row["open"])
    # 三条均线只读一次；注意 ma180 在早期数据里可能是 NaN，所有用到它的地方都要先判
    ma10, ma21, ma180 = row["MA10"], row["MA21"], row["MA180"]

    # 第三道闸：收盘必须站上 MA10 与 MA21 —— 多头排列的前提。
    # 条件用 or 短路，但要报出"具体差哪条"，所以下面用 bad 列表逐条收集
    if close_price < ma10 or close_price < ma21:
        bad = []
        if close_price < ma10:
            bad.append(f"收盘 {close_price:.6g} < MA10 {ma10:.6g}")
        if close_price < ma21:
            bad.append(f"收盘 {close_price:.6g} < MA21 {ma21:.6g}")
        res["blocked"] = "；".join(bad) + "，没站上均线"
        return res

    # 四类入场逻辑，最后只要命中任意一个就开多。
    # 先全部初始化成 False，避免某个分支没走到时变量未定义
    cond1 = cond2 = cond3 = cond4 = False
    # 均线方向只看相对位置（MA10 是否在 MA21 上方），不看斜率
    ma_trend_up = ma10 > ma21

    if ma_trend_up:
        # 全体悬空突破：开盘、收盘、阳线四条全在 MA10 与 MA21 上方 —— 最强形态。
        # 后面两条防线（MA21 未走平 / 贴脸死叉）都给它开豁免
        is_full_breakout = (
            (open_price > ma10) and (open_price > ma21)
            and (close_price > ma10) and (close_price > ma21)
            and bool(row["is_bull"])
        )

        # 防线1：MA21 必须走平或向上（全悬空突破可豁免）。
        # ma21 比前一根还低，说明中期均线仍在往下拐，此时价格站上均线多半只是反抽
        if not is_full_breakout and (ma21 < prev["MA21"]):
            res["blocked"] = f"MA21 仍在向下（{ma21:.6g} < 前值 {prev['MA21']:.6g}）"
            return res

        # 防线2：MA10/MA21 贴脸死叉过滤（>=8% 大阳线可豁免）。
        # ma_diff_up 是两线的相对间距（正数表示还没死叉），除以 ma21 做归一化，
        # 这样"1%"对任何价位的币都是同一个含义
        ma_diff_up = (ma10 - ma21) / ma21
        if not is_full_breakout and (ma_diff_up <= 0.01):
            # 豁免条件：形态合格 且 实体达到 POWERFUL_BULL_CANDLE（一根大阳线直接把两线拉开）
            is_super_powerful = bool(row["bullish_pattern"]) and (row["body_pct"] >= PL.POWERFUL_BULL_CANDLE)
            if not is_super_powerful:
                res["blocked"] = (f"MA10 与 MA21 贴脸（差 {ma_diff_up * 100:.2f}% ≤ 1%），"
                                  f"且实体不足 {PL.POWERFUL_BULL_CANDLE * 100:.0f}%")
                return res

        # cond1：开盘贴近 MA10 / MA21（追多）。
        # 用 abs() 是因为允许开在均线下方一点点；除以均线自身做归一化，
        # 两条线命中任意一条即可（贴合哪条算哪条）
        cond1 = (
            (abs(open_price - ma10) / ma10 <= PL.CHASE_DISTANCE_TO_MA)
            or (abs(open_price - ma21) / ma21 <= PL.CHASE_DISTANCE_TO_MA)
        )

        # cond2：大阳线回踩贴脸 MA10 / MA21。
        # 与 cond1 的区别：门槛用更严的 DISTANCE_TO_MA，但要求 K 线本身更强 ——
        # 要么是大阳线，要么是全体悬空突破
        is_strong_close = bool(row["is_big_bull"]) or is_full_breakout
        cond2 = is_strong_close and (
            (abs(open_price - ma10) / ma10 <= PL.DISTANCE_TO_MA)
            or (abs(open_price - ma21) / ma21 <= PL.DISTANCE_TO_MA)
        )

        # cond3：MA180 在 MA10 下方时的支撑起爆。
        # 先判 _na：早期数据没有 MA180 时它是 NaN，NaN 参与大小比较恒为 False，
        # 会静默变成"不成立"，显式挡掉可读性更好
        if not _na(ma180) and ma180 < ma10:
            # 回看最近 4 根（i-3 .. i）。切片右端写 i+1 是因为左闭右开；
            # 左端 max(0, ...) 是防 i<3 时切出负下标 —— 负下标会被当成"从尾部数"，
            # 静默拿到别处的数据，比报错还危险
            has_big_bear = bool(df["is_big_bear"].iloc[max(0, i - 3):i + 1].any())
            if not has_big_bear:
                # 开盘贴着 MA180 算回踩；或者这根本身就是大阳线（直接起爆）
                near_180 = abs(open_price - ma180) / ma180 <= PL.DISTANCE_TO_MA
                break_180 = bool(row["is_big_bull"])
                cond3 = near_180 or break_180
    else:
        # 空头排列：只认"即将金叉 + 强力破位"。
        # 属于左侧抄底，条件最苛刻，而且受开关控制（默认可能关着）
        if PL.ENABLE_GOLDEN_CROSS_CHASE:
            # ma_diff > 0 表示 MA21 仍在 MA10 上方；距离够小才算"即将金叉"
            ma_diff = (ma21 - ma10) / ma21
            is_ma_close = ma_diff <= PL.GOLDEN_CROSS_DISTANCE
            # 必须是货真价实的大阳线（形态合格 + 实体够大），不是随便一根阳线
            is_powerful_bull = bool(row["is_big_bull"])
            # 收盘要站到两条均线上方 1.5% 以上，确认破位不是插针假突破
            is_valid_breakout = (close_price > ma10 * 1.015) and (close_price > ma21 * 1.015)
            if is_ma_close and is_powerful_bull and is_valid_breakout:
                cond4 = True

    # 四类逻辑取"或"：任意一条成立就算有信号。
    # 注意这里先不置 ok —— 后面还有一道长均线压制要过
    hit = cond1 or cond2 or cond3 or cond4
    if not hit:
        # 没命中时按"多头 / 空头排列"分别给原因，盘中盯着终端就能知道差在哪
        if ma_trend_up:
            res["blocked"] = (f"均线多头但开仓价不贴近均线"
                              f"（开 {open_price:.6g}，MA10 {ma10:.6g}，MA21 {ma21:.6g}）")
        else:
            # 空头排列下把三个子条件都打出来，方便判断是"离金叉太远"还是"阳线不够大"
            ma_diff = (ma21 - ma10) / ma21
            res["blocked"] = (f"空头排列且未满足即将金叉三条件"
                              f"（差 {ma_diff * 100:.2f}%，大阳 {bool(row['is_big_bull'])}，"
                              f"强破 {close_price > ma21 * 1.015}）")
        return res

    # 终极拦截：上方长线均线压制。
    # 放在信号成立之后才查 —— 头顶 5% 内就是长期均线，等于第一个目标位就是压力，
    # 追多的盈亏比不够，宁可错过
    for p in [99, 120, 180, 365]:
        v = row[f"MA{p}"]
        # 该周期还没成形（NaN）就跳过，继续看下一条
        if _na(v):
            continue
        # v > close 才算"在头顶"；距离除以 close 归一到价格量级，<=5% 视为压制太近
        if v > close_price and (v - close_price) / close_price <= 0.05:
            res["suppressed_by"] = (p, float(v))
            res["blocked"] = (f"上方 MA{p} {v:.6g} 距离仅 {(v - close_price) / close_price * 100:.2f}%"
                              f"（<5%），压制太近")
            return res

    # 逐条记录命中的理由（可能同时命中多条，日志里能看出是哪种叠加形态）
    if cond1:
        res["reasons"].append(f"追多：开盘距 MA10/MA21 ≤ {PL.CHASE_DISTANCE_TO_MA * 100:.0f}%")
    if cond2:
        res["reasons"].append(f"强势回踩：大阳线贴脸 MA10/MA21（≤{PL.DISTANCE_TO_MA * 100:.0f}%）")
    if cond3:
        res["reasons"].append("MA180 支撑起爆")
    if cond4:
        res["reasons"].append(f"即将金叉 + 强力破位（实体 ≥ {PL.BIG_BULL_CANDLE * 100:.0f}%）")

    # 走到这里：四道闸全过、四类逻辑至少命中一条、头顶没有压得太近的均线
    res["ok"] = True
    return res


# ======================================================================
# 出场参考价（原文件 349~373、469~473 行的取值规则）
# ======================================================================
def daily_ma(df1d: pd.DataFrame, periods: list[int] | None = None) -> dict[int, float]:
    """
    日线长均线（原文件用 DMA{p} 命名，口径相同：收盘价简单均线）。

    只在最后一行取值（iloc[-1]），因为止损参考只关心"当下"的均线位置。
    样本不足 p 根时显式返回 nan，交给调用方按缺值处理，不要拿 NaN 去比大小。
    """
    # 没传 periods 就用「止损周期 ∪ 趋势均线」去重排序，保证 MA10/21 一定在内
    periods = periods or sorted(set(PL.DAILY_STOP_PERIODS) | set(PL.DAILY_TREND_MA))
    out = {}
    # 先转数值：日线 CSV 可能带脏字符，coerce 后变 NaN 而不是抛异常
    close = pd.to_numeric(df1d["close"], errors="coerce")
    for p in periods:
        # 长度不够 p 根时 rolling 全是 NaN，这里显式分情况写，
        # 免得 iloc[-1] 读到 NaN 还当成有效均线
        v = close.rolling(p).mean().iloc[-1] if len(close) >= p else float("nan")
        # 缺值统一成 None：下游要和 entry 比较，None 必须能被显式判掉
        out[p] = float(v) if pd.notna(v) else None
    return out


def stop_reference(df1d: pd.DataFrame, entry: float) -> tuple[str | None, float | None]:
    """
    日线止损参考：取开仓价下方最近的一条 日线 MA99/120/180/365。

    且当 STOP_MA_MUST_BELOW_TREND=True 时，这条均线还必须同时低于日线 MA10 与 MA21，
    否则视为"结构已坏"，不能当支撑止损（原文件 356~363 行）。

    返回 (均线名, 值)；一条合格均线都找不到时返回 (None, None)，
    调用方据此退回按百分比止损。
    """
    # 开关关掉、或日线压根没数据 —— 两种情况都不提供止损参考
    if not PL.DAILY_STOP_ENABLED or df1d is None or df1d.empty:
        return None, None

    m = daily_ma(df1d)
    # 日线趋势均线（默认 MA10 / MA21），用来判断长均线是否还压在它们下方
    d10, d21 = m.get(PL.DAILY_TREND_MA[0]), m.get(PL.DAILY_TREND_MA[1])

    # 在"开仓价下方"的均线里挑离价格最近的那条：
    # best_v 存当前最优（最大）的值，越接近 entry 止损越紧
    best_p, best_v = None, None
    for p in PL.DAILY_STOP_PERIODS:
        v = m.get(p)
        # v >= entry 说明均线在开仓价上方，起不到止损作用
        if v is None or v >= entry:
            continue
        if PL.STOP_MA_MUST_BELOW_TREND:
            # 结构条件：长均线必须同时在 MA10 与 MA21 下方，才算上行趋势里的真支撑
            if d10 is None or d21 is None:
                continue
            if not (v < d21 and v < d10):
                continue
        # 严格大于才替换：并列时保留先遇到的小周期，结果可复现
        if best_v is None or v > best_v:
            best_p, best_v = p, v
    # best_p 为 None 时不能拼成 "日线MANone"，所以先判空再格式化
    return (f"日线MA{best_p}" if best_p else None), best_v


def resistance_reference(df3_row: pd.Series) -> tuple[int | None, float | None]:
    """
    上方最近的 3 日线 MA99/120/180/365 —— 原文件的止盈阻力位。

    基准用「开盘价」而不是收盘价：止盈是拿持仓成本往上量，开盘价更接近实际成本。
    """
    best_p, best_v = None, None
    o = float(df3_row["open"])
    for p in [99, 120, 180, 365]:
        # 用 get 而不是 [] —— 缺列时返回 None 交给 _na 处理，
        # 不抛 KeyError 把整轮扫盘带崩
        v = df3_row.get(f"MA{p}")
        # 缺值、或均线在开盘价下方 —— 都不是"头顶的阻力"
        if _na(v) or v <= o:
            continue
        # 取最小值 = 往上最先碰到的那条（最近阻力）
        if best_v is None or v < best_v:
            best_p, best_v = p, float(v)
    return best_p, best_v
