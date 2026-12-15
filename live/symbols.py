# -*- coding: utf-8 -*-
"""
币种清单 —— 唯一来源是 live/config.py 里的 SYMBOLS。

历史：以前这里会去 GetCoinKLineData/1mGroupBy3Day3.py 里用 ast 解析 SYMBOLS。
现在清单（41 个币 + 起线日期）已经搬进 config.SYMBOLS，所以这个模块很薄：
    current_symbols()  拿一份 config.SYMBOLS 的拷贝
    active()           给 run_daily 用：处理 --coins 筛选，返回 (币, 起线日期表, 来源)
    describe()         一行摘要（写日志）
    python -m live.symbols           看当前清单
    python -m live.symbols --export  扫数据目录，生成一份可贴回 config.py 的 SYMBOLS 块

清单里的值：
    "YYYY-MM-DD" -> 该币 3 日线从这天起线（锚点）
    None         -> 不设起线日，用按年锚点（每年 1 月 1 日）
"""

from __future__ import annotations

import sys

from . import config as C


# ======================================================================
# 清单
# ======================================================================
def current_symbols() -> dict[str, str | None]:
    """
    当前生效的币种清单。

    每次返回一份新拷贝：调用方如果原地改（比如临时去掉某个币），
    不会污染 config.SYMBOLS 这个"唯一来源"。
    """
    return dict(C.SYMBOLS)


def active(coins_arg: list[str] | None = None) -> tuple[list[str], dict[str, str | None], str]:
    """
    返回 (要扫描的币, 起线日期表, 来源说明)。

    规则：
      · 没给 coins_arg：按 config.SYMBOLS 的书写顺序，返回全部
      · 给了 coins_arg：先列 SYMBOLS 里也有的（仍是 SYMBOLS 顺序），
        再把 SYMBOLS 里没有的追加到后面（--coins 可以临时加一个新币）

    start_map 只收「确实写了日期」的币：值为 None 的不在里面。
    下游一律用 start_map.get(coin)，取不到就走按年锚点，不是错误。
    """
    symbols = current_symbols()
    source = f"config.SYMBOLS（{len(symbols)} 个）"
    start_map = {k: v for k, v in symbols.items() if v}

    if coins_arg:
        keep = [c for c in coins_arg if c in symbols] + [c for c in coins_arg if c not in symbols]
        return keep, start_map, source + " + --coins 覆盖"

    if not symbols:
        # 理论上不会发生（config 里写死了 41 个）；真被清空就退回 START_OVERRIDE
        return list(C.START_OVERRIDE), dict(C.START_OVERRIDE), "config.START_OVERRIDE（SYMBOLS 为空）"

    return list(symbols.keys()), start_map, source


def describe(coins: list[str], start_map: dict[str, str | None]) -> str:
    """一行摘要，写进日志方便对账：只列前 8 个带日期的币。"""
    dated = [f"{c}={start_map[c]}" for c in coins if c in start_map]
    head = f"清单 {len(coins)} 个"
    if dated:
        head += "；带起线日期的：" + "、".join(dated[:8]) + ("……" if len(dated) > 8 else "")
    return head


# ======================================================================
# 命令行
# ======================================================================
def _export_block() -> None:
    """
    --export：扫 DATA_DIR 下所有 *USDT 目录，导出一份可以直接粘回
    config.py 的 SYMBOLS 块。

    起线日期三层优先：SYMBOLS 已有的 > config.START_OVERRIDE > 3d 首根 / 1d 首日推断
    """
    import pandas as pd
    from pathlib import Path

    from . import build
    from .fetch import load_daily

    _, given_map, _ = active()

    # {COIN}USDT 目录名去掉末尾 USDT 就是币名
    cands = sorted({d.name[:-4] for d in Path(C.DATA_DIR).glob("*USDT") if d.is_dir()})
    rows = []
    for coin in cands:
        d3 = build.load_3d(coin)
        d1 = load_daily(coin)
        if (d3 is None or d3.empty) and (d1 is None or d1.empty):
            continue

        d3_first = pd.Timestamp(d3["time"].iloc[0]).date() if d3 is not None and not d3.empty else None
        d1_first = pd.Timestamp(d1["time"].iloc[0]).date() if d1 is not None and not d1.empty else None

        given = given_map.get(coin) or C.START_OVERRIDE.get(coin)
        if given:
            value, tag = pd.Timestamp(given).date(), "已有"
        elif d3_first:
            value, tag = d3_first, "文件推断"
        else:
            value, tag = d1_first, "数据首日"

        if d1_first and d1_first < value:
            tag += f" · 数据从 {d1_first} 起"
        rows.append((coin, value, len(d3) if d3 is not None and not d3.empty else 0, tag))

    rows.sort()
    width = max((len(c) for c, *_ in rows), default=8)
    print("SYMBOLS: dict[str, str | None] = {")
    for coin, value, bars, tag in rows:
        print(f'    "{coin}":{" " * (width - len(coin))} "{value}",   # {tag} · {bars} 根')
    print("}")
    print(f"# 共 {len(rows)} 个币")


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    argv = sys.argv[1:] if argv is None else argv

    if "--export" in argv:
        _export_block()
        return 0

    coins, start_map, source = active()
    print(f"来源：{source}")
    print(f"生效：{len(coins)} 个币\n")
    for i, c in enumerate(coins, 1):
        print(f"  {i:>2}. {C.coin_symbol(c):<13} 起线 {start_map.get(c) or '（按年锚点）'}")
    if len(coins) < 3:
        print("\n⚠️ 只有这么几个币 —— 检查一下 config.SYMBOLS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
