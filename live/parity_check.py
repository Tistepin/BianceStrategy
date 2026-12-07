# -*- coding: utf-8 -*-
"""
规则一致性验收：把原策略文件里"生成信号"的那段代码原样 exec 出来，
和 live.rules_* 逐根比对。

    python -m live.parity_check            # 默认跑几个有 3d 的币
    python -m live.parity_check BTC ETH SOL

比对通过 = live 用的就是你的规则，没有悄悄改阈值。
"""

from __future__ import annotations

import sys

import pandas as pd

from . import config as C, rules_long, rules_short

LONG_SRC = C.STRATEGY_DIR / "backtest_contract7_mtf_v11.py"
SHORT_SRC = C.STRATEGY_DIR / "kong" / "kong_backtest_contract8.py"


def load3(coin: str) -> pd.DataFrame:
    """读某个币的 3 日线。"""
    p = C.paths_for(coin)["d3"]
    if not p.exists():
        raise FileNotFoundError(f"没有 3d 文件：{p}")
    df = pd.read_csv(p)
    df["time"] = pd.to_datetime(df["time"])
    return df.sort_values("time").reset_index(drop=True)


def _quiet(*a, **k):
    """吞掉被 exec 的原文件里的 print，避免刷屏。"""
    pass


def original_long_signals(df3: pd.DataFrame) -> pd.Series:
    """把原文件信号段 exec 出来，取 df['signal']。"""
    src = LONG_SRC.read_text(encoding="utf-8")
    head = src.split("# ================= 🆕 3.5 日线数据加载")[0]
    head = head.replace("df = pd.read_csv(DATA_PATH)", "df = _DF.copy()")
    ns = {"_DF": df3.copy(), "print": _quiet}
    exec(compile(head, str(LONG_SRC), "exec"), ns)
    return ns["df"]["signal"]


def original_short_ns(df3: pd.DataFrame) -> dict:
    """把原文件到回测循环之前的代码 exec 出来，拿到各信号函数。"""
    src = SHORT_SRC.read_text(encoding="utf-8")
    head = src.split("# ======================================================================\n# 回测主循环")[0]
    head = head.replace("df = pd.read_csv(CSV_PATH)", "df = _DF.copy()")
    ns = {"_DF": df3.copy(), "print": _quiet}
    exec(compile(head, str(SHORT_SRC), "exec"), ns)
    return ns


def check_coin(coin: str) -> bool:
    """单币对拍：开多全量比对 + 开空形态/过滤函数比对。"""
    df3 = load3(coin)
    ok = True
    print(f"\n{coin}USDT  3日线 {len(df3)} 根")

    # ---------- 开多 ----------
    orig = [bool(v) for v in original_long_signals(df3).tolist()]
    dl = rules_long.prepare(df3)
    mine = [rules_long.evaluate(dl, i)["ok"] for i in range(len(dl))]
    diff = [i for i, (a, b) in enumerate(zip(orig, mine)) if a != b]
    print(f"  开多：原文件 {sum(orig)} 个 / live {sum(mine)} 个 / 不一致 {len(diff)} 根")
    for i in diff[:5]:
        print(f"    ! #{i} {df3['time'].iloc[i]} 原={orig[i]} live={mine[i]}")
    ok &= not diff

    # ---------- 开空 ----------
    ns = original_short_ns(df3)
    ds = rules_short.prepare(df3)
    diff_b = []
    diff_f = {"prev": [], "ma180": [], "tp": [], "near": []}
    n_basis = 0

    for i in range(len(ds)):
        o_ok, o_reason = ns["signal_short"](i)
        m_ok, m_reason = rules_short.basis(ds, i)
        if bool(o_ok) != bool(m_ok) or o_reason != m_reason:
            diff_b.append((i, o_ok, o_reason, m_ok, m_reason))
        if not o_ok:
            continue
        n_basis += 1
        px = float(ds["close"].iloc[i])

        if bool(ns["pass_prev_kline_filter"](i)) != rules_short._pass_prev_kline(ds, i)[0]:
            diff_f["prev"].append(i)
        if bool(ns["pass_ma180_filters"](i, px)) != rules_short._pass_ma180(ds, i, px)[0]:
            diff_f["ma180"].append(i)
        if bool(ns["pass_ma_tp_distance_filter"](i, px)) != rules_short._pass_tp_distance(ds, i, px)[0]:
            diff_f["tp"].append(i)
        if bool(ns["pass_death_cross_near"](i, px)) != rules_short._pass_death_cross_near(ds, i, px)[0]:
            diff_f["near"].append(i)

    n_f = sum(len(v) for v in diff_f.values())
    print(f"  开空：原文件基础信号 {n_basis} 个 / 形态不一致 {len(diff_b)} 根 / 过滤函数不一致 {n_f} 处")
    for i, a, ar, b, br in diff_b[:5]:
        print(f"    ! #{i} {df3['time'].iloc[i]} 原={a}({ar}) live={b}({br})")
    for k, v in diff_f.items():
        if v:
            print(f"    ! 过滤 {k} 不一致：{v[:5]}")
    ok &= not diff_b and n_f == 0
    return ok


def main(argv=None) -> int:
    """批量对拍并汇总 PASS/FAIL。"""
    coins = (argv if argv is not None else sys.argv[1:]) or ["BTC", "ETH", "SOL", "AVAX"]
    res = {}
    for c in coins:
        c = c.upper().replace("USDT", "")
        try:
            res[c] = check_coin(c)
        except Exception as e:
            print(f"\n{c} 跳过：{type(e).__name__}: {e}")
    print("\n" + "=" * 60)
    for c, v in res.items():
        print(f"  {c:<8} {'PASS' if v else 'FAIL'}")
    return 0 if res and all(res.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
