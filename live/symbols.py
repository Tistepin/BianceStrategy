# -*- coding: utf-8 -*-
"""
从你自己的脚本里读 SYMBOLS —— 清单和起线日期的唯一真相。

默认读 GetCoinKLineData/1mGroupBy3Day3.py 顶部的 SYMBOLS 字典：

    SYMBOLS = {
        "AVAX": "2020-09-24",
        # "SOL": "2020-09-24",
    }

规则（和你脚本里的行为一致）：
    · 只有**取消注释**的条目算数，注释掉的一律忽略
    · 值是 "YYYY-MM-DD" -> 该币 3 日线从这天起线
    · 值是 None          -> 不设起线日，用按年锚点（每年 1 月 1 日）

想换文件：改 config.SYMBOLS_FILE，或设环境变量 BS_SYMBOLS_FILE。
读不到文件时自动退回 config.COINS 全量清单，不会让当天任务停摆。
"""

from __future__ import annotations

import ast
from pathlib import Path

from . import config as C


# ======================================================================
# 解析
# ======================================================================
def parse_symbols(path: Path) -> dict[str, str | None]:
    """把脚本里的 SYMBOLS 字典用 AST 抠出来（注释天然被忽略）。"""
    if not path.exists():
        return {}

    try:
        # utf-8-sig：兼容带 BOM 的文件（PowerShell/记事本另存常带 BOM）
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except SyntaxError as e:
        print(f"[SYMBOLS] 解析失败（{path.name}: {e}），本次退回全量清单")
        return {}

    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "SYMBOLS":
                try:
                    raw = ast.literal_eval(node.value)
                except ValueError:
                    print(f"[SYMBOLS] {path.name} 里的 SYMBOLS 不是纯字面量，无法读取")
                    return {}
                out: dict[str, str | None] = {}
                for k, v in raw.items():
                    coin = str(k).upper().strip()
                    if coin.endswith("USDT"):
                        coin = coin[:-4]
                    out[coin] = str(v) if v else None
                return out
    return {}


_CACHE: dict = {"mtime": None, "data": {}}


def current_symbols() -> dict[str, str | None]:
    """带缓存的读取（文件没改就不重复解析）。任何模块都可以用它拿到"当前清单"。"""
    p = Path(C.SYMBOLS_FILE)
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["mtime"] != mtime:
        _CACHE["data"] = parse_symbols(p)
        _CACHE["mtime"] = mtime
    return _CACHE["data"]


# ======================================================================
# 生效清单
# ======================================================================
def active(coins_arg: list[str] | None = None) -> tuple[list[str], dict[str, str | None], str]:
    """
    返回 (要扫描的币, 起线日期表, 来源说明)。

    优先级：
        --coins 命令行  >  SYMBOLS（非空时）  >  config.COINS
    """
    path = Path(C.SYMBOLS_FILE)
    symbols = current_symbols()

    if symbols:
        source = f"{path.name} 的 SYMBOLS（{len(symbols)} 个）"
        start_map = {k: v for k, v in symbols.items() if v}
        if coins_arg:
            keep = [c for c in coins_arg if c in symbols] + [c for c in coins_arg if c not in symbols]
            return keep, start_map, source + " + --coins 覆盖"
        return list(symbols.keys()), start_map, source

    # SYMBOLS 空/读不到 -> 全量
    source = f"config.COINS 全量（{len(C.COINS)} 个）"
    return (coins_arg or list(C.COINS)), dict(C.START_OVERRIDE), source


def describe(coins: list[str], start_map: dict[str, str | None]) -> str:
    """一行摘要，写进日志方便对账。"""
    dated = [f"{c}={start_map[c]}" for c in coins if c in start_map]
    head = f"清单 {len(coins)} 个"
    if dated:
        head += "；带起线日期的：" + "、".join(dated[:8]) + ("……" if len(dated) > 8 else "")
    return head


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    # python -m live.symbols  -> 看看现在到底读到了哪些币、起线日期是什么
    import sys
    argv = sys.argv[1:]

    # python -m live.symbols --export  -> 输出可直接粘贴的 SYMBOLS 块
    if "--export" in argv:
        from pathlib import Path
        import pandas as pd
        from . import build
        from .fetch import load_daily

        # 当前 SYMBOLS 里已经写了的日期（最高优先级）
        _, given_map, _ = active()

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
                value, tag = pd.Timestamp(given).date(), "你给的"
            elif d3_first:
                value, tag = d3_first, "文件推断"
            else:
                value, tag = d1_first, "数据首日"

            if d1_first and d1_first < value:
                tag += f" · 数据从 {d1_first} 起"
            rows.append((coin, value, len(d3) if d3 is not None and not d3.empty else 0, tag))

        rows.sort()
        width = max((len(c) for c, *_ in rows), default=8)
        print("SYMBOLS = {")
        for coin, value, bars, tag in rows:
            print(f'    "{coin}":{" " * (width - len(coin))} "{value}",   # {tag} · {bars} 根')
        print("}")
        print(f"# 共 {len(rows)} 个币")
        raise SystemExit(0)

    coins, start_map, source = active()
    print(f"来源：{source}")
    print(f"文件：{C.SYMBOLS_FILE}")
    print(f"生效：{len(coins)} 个币\n")
    for i, c in enumerate(coins, 1):
        print(f"  {i:>2}. {C.coin_symbol(c):<13} 起线 {start_map.get(c) or '（按年锚点）'}")
    if len(coins) < 3:
        print("\n⚠️ 只有这么几个币 —— 是不是 SYMBOLS 里大部分还被注释着？")
        print("   生成完整清单：python -m live.symbols --export")
