# -*- coding: utf-8 -*-
"""
规则一致性验收：把原策略文件里"生成信号"的那段代码原样 exec 出来，
和 live.rules_* 逐根比对。

    python -m live.parity_check            # 默认跑几个有 3d 的币
    python -m live.parity_check BTC ETH SOL

比对通过 = live 用的就是你的规则，没有悄悄改阈值。

做法（为什么要 exec 而不是 import）：
    · import 整个策略文件会连带执行回测主循环、画图、写文件，跑一遍几分钟；
    · 这里只截取“信号计算”那一段（用文件里的分节注释当切点），把它塞进
      一个隔离的命名空间里执行，于是拿到的是“原封不动的原规则”；
    · 原代码里读 CSV 的那行会被替换成一份内存 DataFrame，不碰磁盘。
    两个源文件都用了同一个套路，只是切点不同（多头是分节标题，空头是主循环标题）。

注意：切点字符串必须和源文件一字不差。源文件改了标题，切点就失效 ——
表现是 exec 到主循环、或者读不到 df，报错会很直接，不会静默算错。
"""

from __future__ import annotations

import sys

import pandas as pd

from . import config as C, rules_long, rules_short

# 两个“原规则”源文件，和 sync_params 用的是同一对（路径来自 config.STRATEGY_DIR）
LONG_SRC = C.STRATEGY_DIR / "backtest_contract7_mtf_v11.py"
SHORT_SRC = C.STRATEGY_DIR / "kong" / "kong_backtest_contract11.py"


def load3(coin: str) -> pd.DataFrame:
    """读某个币的 3 日线。"""
    p = C.paths_for(coin)["d3"]
    # 没有文件是硬错误：对拍必须有真数据，不能跳过（上层会 catch 后打印“跳过”）
    if not p.exists():
        raise FileNotFoundError(f"没有 3d 文件：{p}")
    df = pd.read_csv(p)
    # CSV 里的 time 是字符串（"2024-01-01 08:00:00"），必须转成 datetime，
    # 否则下面按时间排序会变成字典序，输出里的时间也难看
    df["time"] = pd.to_datetime(df["time"])
    # sort_values 保证按时间升序；reset_index(drop=True) 把索引压回 0..n-1 ——
    # 后面大量用 iloc[i] / 下标 i 直接对位，索引不连续就会错位
    return df.sort_values("time").reset_index(drop=True)


def load1(coin: str):
    """读某个币的 1 日线（v11 的日线 MA 止损层要用）。"""
    p = C.paths_for(coin)["d1"]
    if not p.exists():
        raise FileNotFoundError(f"没有 1d 文件：{p}")
    df = pd.read_csv(p)
    df["time"] = pd.to_datetime(df["time"])
    return df.sort_values("time").reset_index(drop=True)


def _quiet(*a, **k):
    """吞掉被 exec 的原文件里的 print，避免刷屏。"""
    # 原文件里会有大量进度打印，这里用一个什么都收的签名（*a, **k）接住
    pass


def original_long_signals(df3: pd.DataFrame) -> pd.Series:
    """把原文件信号段 exec 出来，取 df['signal']。"""
    src = LONG_SRC.read_text(encoding="utf-8")
    # 用分节标题当切点：只取标题之前的部分（数据加载 + 指标 + 逐行判信号）；
    # 标题之后是回测循环/绩效统计，跟本轮对拍无关
    head = src.split("# ================= 🆕 3.5 日线数据加载")[0]
    # 把“从磁盘读 CSV”换成“用传进来的内存表”。只替换这一行原文，
    # 源文件若改了这行的写法（空格/变量名），替换会落空 —— 那时 exec 会去
    # 读真实的 DATA_PATH，报错会直接暴露出来，不会假装通过
    head = head.replace("df = pd.read_csv(DATA_PATH)", "df = _DF.copy()")
    # 隔离命名空间：_DF 是数据副本，print 换成空函数。
    # 传 copy() 是因为下面 exec 的代码会直接改 df（加列/排序），别污染入参
    ns = {"_DF": df3.copy(), "print": _quiet}
    # compile(..., "exec") 带上真实文件名：万一报错，traceback 能指到源文件行号。
    # exec 时 ns 同时当 globals 和 locals，所以执行完可以直接从 ns 里取 df
    exec(compile(head, str(LONG_SRC), "exec"), ns)
    return ns["df"]["signal"]


def original_short_ns(df3: pd.DataFrame, df1d: pd.DataFrame | None = None) -> dict:
    """把原文件到回测循环之前的代码 exec 出来，拿到各信号函数。

    v11 的头部会读一份日线 CSV（日线 MA 止损层要用），这里同样替换成内存表。
    """
    src = SHORT_SRC.read_text(encoding="utf-8")
    # 切点是两行：一行分节线 + 一行"回测主循环"标题（中间带 \n，必须原样匹配）。
    # 空头源文件的信号函数全都定义在主循环之前，所以取前半段就够
    head = src.split("# ======================================================================\n# 回测主循环")[0]
    # 同样把读 CSV 换成内存表；空头源文件里变量叫 CSV_PATH 而不是 DATA_PATH
    head = head.replace("df = pd.read_csv(CSV_PATH)", "df = _DF.copy()")
    # v11 新增的日线读取（DAILY_MA 止损层用）也换成内存表
    head = head.replace("daily = pd.read_csv(DAILY_CSV_PATH)", "daily = _D1.copy()")
    # v11 头部用 __file__ 推 OUT_PATH，exec 命名空间里也要有
    ns = {"_DF": df3.copy(), "_D1": df1d.copy() if df1d is not None else pd.DataFrame(),
          "__file__": str(SHORT_SRC), "print": _quiet}
    exec(compile(head, str(SHORT_SRC), "exec"), ns)
    # 这里返回整个命名空间：调用方要的是里面那几个函数
    # （signal_short / pass_prev_kline_filter / pass_ma180_filters ...）
    return ns


def check_coin(coin: str) -> bool:
    """单币对拍：开多全量比对 + 开空形态/过滤函数比对。"""
    df3 = load3(coin)
    ok = True        # 用 &= 累积：任何一项不一致都会把它按成 False
    print(f"\n{coin}USDT  3日线 {len(df3)} 根")

    # ---------- 开多 ----------
    # 原文件：把 signal 列整列取出来转成 bool 列表（原值可能是 numpy.bool_ / 0/1）
    orig = [bool(v) for v in original_long_signals(df3).tolist()]
    # live 侧：prepare 一次算好指标，再逐行 evaluate。
    # 逐行比对的前提是两边行数/顺序一致 —— 两个实现都基于同一份 df3，成立
    dl = rules_long.prepare(df3)
    mine = [rules_long.evaluate(dl, i)["ok"] for i in range(len(dl))]
    # zip 按位置配对（不看索引），找出所有“一边 True 一边 False”的下标
    diff = [i for i, (a, b) in enumerate(zip(orig, mine)) if a != b]
    print(f"  开多：原文件 {sum(orig)} 个 / live {sum(mine)} 个 / 不一致 {len(diff)} 根")
    # 只打前 5 处：全打出来会把终端刷爆，有重复模式看 5 个足够定位
    for i in diff[:5]:
        print(f"    ! #{i} {df3['time'].iloc[i]} 原={orig[i]} live={mine[i]}")
    # `&=` 不是短路与：这里两边都要算，但 ok 一旦 False 就固定 False
    ok &= not diff

    # ---------- 开空 ----------
    # 空头侧比对两层：基础信号 basis()，以及开仓后那 4 道过滤函数
    ns = original_short_ns(df3, load1(coin))
    ds = rules_short.prepare(df3)
    diff_b = []
    diff_f = {"prev": [], "ma180": [], "tp": [], "near": []}
    n_basis = 0

    for i in range(len(ds)):
        # 原函数返回 (bool, reason)；reason 是字符串原因，也要求一致 ——
        # 只比布尔值会漏掉“结论相同但走的另一条分支”这种偏差
        o_ok, o_reason = ns["signal_short"](i)
        m_ok, m_reason = rules_short.basis(ds, i)
        if bool(o_ok) != bool(m_ok) or o_reason != m_reason:
            diff_b.append((i, o_ok, o_reason, m_ok, m_reason))
        # 基础信号不成立就没有“过滤”可言，原文件也是这个顺序：先 basis 再过滤
        if not o_ok:
            continue
        n_basis += 1
        # 盘中/收盘时拿不到“下一根开盘价”，和 rules_short 一致用信号 K 的
        # 收盘价做代理价 —— 两边用同一个代理价，比的就是过滤逻辑本身
        px = float(ds["close"].iloc[i])

        # [0] 取元组的第一个元素（布尔结果），第二个是原因文本，这里不参与比对
        if bool(ns["pass_prev_kline_filter"](i)) != rules_short._pass_prev_kline(ds, i)[0]:
            diff_f["prev"].append(i)
        if bool(ns["pass_ma180_filters"](i, px)) != rules_short._pass_ma180(ds, i, px)[0]:
            diff_f["ma180"].append(i)
        if bool(ns["pass_ma_tp_distance_filter"](i, px)) != rules_short._pass_tp_distance(ds, i, px)[0]:
            diff_f["tp"].append(i)
        if bool(ns["pass_death_cross_near"](i, px)) != rules_short._pass_death_cross_near(ds, i, px)[0]:
            diff_f["near"].append(i)

    # 四类过滤的不一致处数求和（每个 value 是下标列表）
    n_f = sum(len(v) for v in diff_f.values())
    print(f"  开空：原文件基础信号 {n_basis} 个 / 形态不一致 {len(diff_b)} 根 / 过滤函数不一致 {n_f} 处")
    for i, a, ar, b, br in diff_b[:5]:
        print(f"    ! #{i} {df3['time'].iloc[i]} 原={a}({ar}) live={b}({br})")
    # 只打有问题的类别，空的类别不占一行
    for k, v in diff_f.items():
        if v:
            print(f"    ! 过滤 {k} 不一致：{v[:5]}")
    # 两块都干净才算这个币通过；`not diff_b and n_f == 0` 先算右边再 &=
    ok &= not diff_b and n_f == 0
    return ok


def main(argv=None) -> int:
    """批量对拍并汇总 PASS/FAIL。"""
    # 没给参数就用内置的 4 个币（都要求本地已有 3d 文件）；给了就按给的来
    coins = (argv if argv is not None else sys.argv[1:]) or ["BTC", "ETH", "SOL", "AVAX"]
    res = {}
    for c in coins:
        # 统一写法：大小写随意、带不带 USDT 都行（BTCUSDT -> BTC）
        c = c.upper().replace("USDT", "")
        try:
            res[c] = check_coin(c)
        except Exception as e:
            # 单个币失败（没数据/源文件切点失效）不该中断整批，记录后继续。
            # 注意失败的那个币**不会**进 res，所以最后不会被算成 PASS
            print(f"\n{c} 跳过：{type(e).__name__}: {e}")
    print("\n" + "=" * 60)
    for c, v in res.items():
        print(f"  {c:<8} {'PASS' if v else 'FAIL'}")
    # 退出码：至少要有一个币真的跑过（res 非空）且全部 PASS 才算成功。
    # 空 res（全跳过）返回 1 —— 一个都没验过不能当通过
    return 0 if res and all(res.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
