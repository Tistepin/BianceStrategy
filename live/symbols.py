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

实现要点（改之前先看这三条）：
    · 用 ast 解析而不是 import/exec —— 只读语法树，绝不执行你那边的代码；
      顺带的好处是注释天然被丢弃，所以“注释掉哪个币就不扫哪个”自动成立。
    · 只有一份文件级缓存 _CACHE，按文件 mtime 判断要不要重新解析。
    · `python -m live.symbols` 查看当前生效清单；加 --export 会扫数据目录，
      打印一份可直接粘回源文件的完整 SYMBOLS 块。
"""

from __future__ import annotations

import ast                       # 只用它解析语法树 + 安全求字面量
from pathlib import Path

from . import config as C         # 别名 C：本文件里 config 常量出现很频繁


# ======================================================================
# 解析
# ======================================================================
def parse_symbols(path: Path) -> dict[str, str | None]:
    """
    把脚本里的 SYMBOLS 字典用 AST 抠出来（注释天然被忽略）。

    返回 {币名: 起线日期或 None}；任何读不了/解析不了的情况都返回 {}，
    由调用方决定退回全量，这里不抛异常打断当天任务。
    """
    # 文件不存在不算异常：调用方把空 dict 当作“没有清单”，退回全量即可
    if not path.exists():
        return {}

    try:
        # utf-8-sig：兼容带 BOM 的文件（PowerShell/记事本另存常带 BOM）。
        # 注意 ast.parse 只建语法树，脚本里任何一行都不会被执行
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except SyntaxError as e:
        # 正改到一半、或脚本本身有别的语法错：提示一句，按空清单处理，
        # 让当天的扫描用兜底清单继续跑，而不是整个任务崩掉
        print(f"[SYMBOLS] 解析失败（{path.name}: {e}），本次退回全量清单")
        return {}

    # 只看模块顶层的语句：缩进在 if/try/函数里的同名赋值一概不管
    for node in tree.body:
        # 只要 NAME = ... 这种普通赋值；带类型注解的 AnnAssign、元组赋值都跳过
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            # 多目标（a = b = {...}）时 targets 会有多个，任一命中即可
            if isinstance(target, ast.Name) and target.id == "SYMBOLS":
                try:
                    # literal_eval 只认字面量，不会执行函数调用或变量引用：
                    # 所以 SYMBOLS = dict(...) / 拼接出来的值会抛 ValueError
                    raw = ast.literal_eval(node.value)
                except ValueError:
                    print(f"[SYMBOLS] {path.name} 里的 SYMBOLS 不是纯字面量，无法读取")
                    return {}
                out: dict[str, str | None] = {}
                for k, v in raw.items():
                    # 币名统一大写 + 去空格：源文件里写 "avax " 也能对上目录名
                    coin = str(k).upper().strip()
                    # 允许直接写交易对（AVAXUSDT），剥掉后缀统一存成 AVAX，
                    # 和 config.COINS、数据目录名保持同一种写法
                    if coin.endswith("USDT"):
                        coin = coin[:-4]
                    # 假值（None / "" / 0）统一成 None = 不设起线日、走按年锚点；
                    # 有值时转 str，避免源文件里写成 date/datetime 对象时类型不一致
                    out[coin] = str(v) if v else None
                return out
    # 语法没问题、但顶层压根没有 SYMBOLS 赋值 -> 同样按空清单处理
    return {}


# 文件级缓存：{"mtime": 上次解析时的修改时间, "data": 上次解析结果}
# 只缓存一份（一个进程内 SYMBOLS_FILE 是固定路径），不做多路径 LRU
_CACHE: dict = {"mtime": None, "data": {}}


def current_symbols() -> dict[str, str | None]:
    """
    带缓存的读取（文件没改就不重复解析）。任何模块都可以用它拿到"当前清单"。

    “没改”靠 st_mtime 判断：同一进程里反复调用只有第一次真正解析。
    """
    p = Path(C.SYMBOLS_FILE)
    try:
        # st_mtime 是文件修改时间（float 秒）。拿它当版本号比每次重新
        # AST 解析便宜得多；这个文件一天最多改几次，缓存命中率接近 100%
        mtime = p.stat().st_mtime
    except OSError:
        # 文件不存在 / 没权限：直接给空清单，且**不写缓存** ——
        # 下次文件出现了还能正常读到
        return {}
    # 只比 mtime 是否相等，不比时间差：所以跟进程跑了多久、调用几次无关。
    # 极端情况（改文件但 mtime 没变，比如手工回拨时间戳）会读到旧值，
    # 重启进程即可，不值得为此加哈希开销
    if _CACHE["mtime"] != mtime:
        _CACHE["data"] = parse_symbols(p)
        _CACHE["mtime"] = mtime
    # 返回的是缓存里的同一个 dict 对象：调用方只读，别原地改它
    return _CACHE["data"]


# ======================================================================
# 生效清单
# ======================================================================
def active(coins_arg: list[str] | None = None) -> tuple[list[str], dict[str, str | None], str]:
    """
    返回 (要扫描的币, 起线日期表, 来源说明)。

    优先级：
        --coins 命令行  >  SYMBOLS（非空时）  >  config.COINS

    第二个返回值 start_map 只收“确实写了日期”的币：值为 None 的、以及走
    兜底清单的币都不在里面。下游一律用 start_map.get(coin) 取，取不到就
    按按年锚点处理，所以“缺席”是正常状态，不是错误。
    """
    path = Path(C.SYMBOLS_FILE)
    symbols = current_symbols()

    if symbols:
        source = f"{path.name} 的 SYMBOLS（{len(symbols)} 个）"
        # 过滤掉值为 None 的条目：于是 `coin in start_map` 就等于“这个币
        # 钉了起线日”。None 的语义是“按年锚点”，交给下游自己补
        start_map = {k: v for k, v in symbols.items() if v}
        if coins_arg:
            # --coins 只当“筛选 + 追加”，不改 SYMBOLS 的顺序：
            # 第一段保留命令行里 SYMBOLS 也有的币（按 SYMBOLS 顺序），
            # 第二段是命令行多给的、SYMBOLS 里没有的币，追加到最后。
            # 拆两次推导就是为了不破坏源文件里的书写顺序
            keep = [c for c in coins_arg if c in symbols] + [c for c in coins_arg if c not in symbols]
            return keep, start_map, source + " + --coins 覆盖"
        # 没给 --coins：按源文件里的书写顺序返回（dict 保留插入顺序）
        return list(symbols.keys()), start_map, source

    # SYMBOLS 空/读不到 -> 全量
    # `coins_arg or list(...)`：coins_arg 为 None 或空列表时都取兜底清单
    source = f"config.COINS 全量（{len(C.COINS)} 个）"
    # dict(...) 复制一份：别把 config 里的 START_OVERRIDE 原对象漏给调用方改
    return (coins_arg or list(C.COINS)), dict(C.START_OVERRIDE), source


def describe(coins: list[str], start_map: dict[str, str | None]) -> str:
    """一行摘要，写进日志方便对账。"""
    # 只有同时出现在 coins 和 start_map 里的币才算“带日期”的
    dated = [f"{c}={start_map[c]}" for c in coins if c in start_map]
    head = f"清单 {len(coins)} 个"
    if dated:
        # 最多列 8 个，超出用省略号 —— 40 个币全列出来会把日志撑爆
        head += "；带起线日期的：" + "、".join(dated[:8]) + ("……" if len(dated) > 8 else "")
    return head


if __name__ == "__main__":
    import sys
    # 只在直接运行时才动 stdout：Windows 控制台默认 GBK，下面的 emoji/中文
    # 会直接 UnicodeEncodeError。reconfigure 是 3.7+ 才有，老环境就忽略
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    # python -m live.symbols  -> 看看现在到底读到了哪些币、起线日期是什么
    import sys
    # 跳过 argv[0]（模块路径），后面只认 --export 这个开关
    argv = sys.argv[1:]

    # python -m live.symbols --export  -> 输出可直接粘贴的 SYMBOLS 块
    if "--export" in argv:
        from pathlib import Path
        import pandas as pd
        from . import build
        from .fetch import load_daily

        # 当前 SYMBOLS 里已经写了的日期（最高优先级）
        # 第三个返回值（来源说明）这里用不上，用 _ 丢掉
        _, given_map, _ = active()

        # 数据目录下所有 {COIN}USDT 子目录 = 手上有数据的币。
        # d.name[:-4] 去掉末尾的 "USDT"；set 去重，sorted 让输出顺序稳定
        cands = sorted({d.name[:-4] for d in Path(C.DATA_DIR).glob("*USDT") if d.is_dir()})
        rows = []
        for coin in cands:
            # 3 日线可能是本系统重建的，日线是原始增量数据：两边都看一眼，
            # 只要有一边有数据，这个币就值得列出来
            d3 = build.load_3d(coin)
            d1 = load_daily(coin)
            # 两边都空/不存在 -> 空目录，跳过（否则会导出无意义的条目）
            if (d3 is None or d3.empty) and (d1 is None or d1.empty):
                continue

            # 首根 K 线的时间 -> date()。用 iloc[0] 取第一行，前提是读进来时
            # 已经按时间排好序；pd.Timestamp(...) 包一层是为了兼容 time 列
            # 可能是 str / datetime / Timestamp 三种读入结果
            d3_first = pd.Timestamp(d3["time"].iloc[0]).date() if d3 is not None and not d3.empty else None
            d1_first = pd.Timestamp(d1["time"].iloc[0]).date() if d1 is not None and not d1.empty else None

            # 起线日期三层优先：SYMBOLS 里已有的 > config 人工补钉 > 推断值
            given = given_map.get(coin) or C.START_OVERRIDE.get(coin)
            if given:
                value, tag = pd.Timestamp(given).date(), "你给的"
            elif d3_first:
                value, tag = d3_first, "文件推断"
            else:
                value, tag = d1_first, "数据首日"

            # 日线起点比 3 日线还早：提示一句，直接照抄这个日期会漏掉前面那段
            if d1_first and d1_first < value:
                tag += f" · 数据从 {d1_first} 起"
            # 第三列是现有 3 日线根数，打印出来方便判断这个日期靠不靠谱
            # （根数太少说明这个起点太晚，或者数据本身刚上市）
            rows.append((coin, value, len(d3) if d3 is not None and not d3.empty else 0, tag))

        # 按 (币名, 日期, ...) 整体排序；width = 最长币名，用于把日期列对齐。
        # default=8 兜住“一个币都没有”的边界（max() 对空序列会抛异常）
        rows.sort()
        width = max((len(c) for c, *_ in rows), default=8)
        print("SYMBOLS = {")
        for coin, value, bars, tag in rows:
            # 币名后补空格到统一宽度，日期就能对齐成一列，方便肉眼比对
            print(f'    "{coin}":{" " * (width - len(coin))} "{value}",   # {tag} · {bars} 根')
        print("}")
        print(f"# 共 {len(rows)} 个币")
        # 导出完就退出：不继续往下打普通清单。SystemExit(0) = 成功退出码
        raise SystemExit(0)

    # 没带 --export：打一份人类可读的清单，用来确认到底读了哪些币
    coins, start_map, source = active()
    print(f"来源：{source}")
    print(f"文件：{C.SYMBOLS_FILE}")
    print(f"生效：{len(coins)} 个币\n")
    # enumerate(coins, 1)：序号从 1 开始（默认从 0）；:>2 右对齐两位
    # `start_map.get(c) or '（按年锚点）'`：值是 None/空串时显示后者，
    # 所以这里能同时覆盖“钉了日期”和“走锚点”两种情况
    for i, c in enumerate(coins, 1):
        print(f"  {i:>2}. {C.coin_symbol(c):<13} 起线 {start_map.get(c) or '（按年锚点）'}")
    # 少于 3 个通常意味着源文件里大部分条目还被注释着，提醒一句
    if len(coins) < 3:
        print("\n⚠️ 只有这么几个币 —— 是不是 SYMBOLS 里大部分还被注释着？")
        print("   生成完整清单：python -m live.symbols --export")
