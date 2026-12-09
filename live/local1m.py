# -*- coding: utf-8 -*-
"""
从你本地的 1m 数据现场合成日线 —— 断网 / 币安不可用时的兜底。

口径与你 `1mGroupBy3Day3.py` 完全一致：
    date = (time - 8h).date          # UTC 日界
    日线 = 当天 first(open) / max(high) / min(low) / last(close) / sum(volume)
    time = date + 8h

数据来源按速度排序：
    csvYear_All/<币>_YYYY.csv    每年一个文件，7 个读完就够（快）
    1m/<币>_1m_futures_YYYY-MM.csv  按月，缺年份文件时才用（慢）

用法：
    python -m live.local1m AVAX            # 重建 AVAX 的 1d 并落盘
    python -m live.local1m AVAX --dry-run  # 只算不写，顺便和现有 1d 对比
"""

# 本模块是纯本地兜底：不联网、不依赖 requests，只有 pandas + config。
# 输入是 1m CSV，输出与 fetch.py 完全同构的日线 DataFrame（列名、列序、时间口径都一致）。
from __future__ import annotations

# sys 只用于 CLI 的 stdout 编码修正和取 argv；Path 负责目录/文件名拼接
# （用 "/" 运算符而不是字符串相加，Windows 上也能得到正确分隔符）。
import sys
from pathlib import Path

import pandas as pd

from . import config as C

# COLS 约束输出：必须和 fetch.COLUMNS 完全一致——ensure_daily 会把两边 concat，
# 列序不同会凭空多出一堆 NaN 列。
# USECOLS 约束输入：1m 文件可能有十几列（taker_* 等），按需读列能省一半内存和解析时间。
COLS = ["time", "open", "high", "low", "close", "volume"]
USECOLS = ["time", "open", "high", "low", "close", "volume"]


# ======================================================================
# 单个文件 -> 日线
# ======================================================================
def _one_file_to_daily(path: Path) -> pd.DataFrame:
    """单个 1m 文件聚合成日线（按 UTC 日界）。"""
    # usecols 按列名取列，缺列会抛 ValueError——正好被 _collect 捕获并跳过这个文件，
    # 而不是读进来一堆 NaN 再猜缺了哪一列。
    df = pd.read_csv(path, usecols=USECOLS)
    # 只有表头、没有数据行的空文件：直接返回空表，避免后面 .dt 访问器在空表上报错。
    if df.empty:
        return pd.DataFrame(columns=COLS)

    # 1m 文件里的 time 是字符串（"2024-01-01 00:00:00"），转成 datetime64 才能做减法、
    # 分组和格式化。errors 用默认的 raise：格式坏了就让异常冒出去、由 _collect 跳过整个文件，
    # 免得把半截数据默默算进日线。
    df["time"] = pd.to_datetime(df["time"])
    # 有些导出的 CSV 会把数字写成带空格/引号的字符串；统一转数值，
    # 转不了的变 NaN，下面 dropna 丢掉，避免 max/min 在字符串和浮点之间比较时报错。
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    # 缺价格的分钟线无法合成 OHLC，直接丢；volume 缺失不丢——sum 会按 0 处理（skipna），
    # 少一分钟的量比少一整根 K 线影响小得多。
    df = df.dropna(subset=["open", "high", "low", "close"])
    # 所有行都被丢掉（文件里只有脏数据）时也返回空表，让上层当作"这个文件没贡献"。
    if df.empty:
        return pd.DataFrame(columns=COLS)

    # 当天 = (time - 8h) 的日期
    # 关键口径：先把时间整体减 8 小时，再 normalize() 取当天 00:00
    #（等价于 (time - 8h).date）。这样 UTC 00:00~23:59 的分钟线刚好落进同一个"UTC 日"。
    # normalize() 把时分秒清零、不是四舍五入，所以同一根日线的所有分钟点必落在同一个 key。
    # 边界：北京时间 00:00~07:59（= UTC 前一天 16:00~23:59）会被算进前一个 UTC 日，
    # 这正是该口径要求的。
    df["date"] = (df["time"] - pd.Timedelta(hours=C.TZ_OFFSET_HOURS)).dt.normalize()

    g = (
        # sort=True 保证输出按日期升序；不排序的话，行序取决于日期在文件里首次出现的顺序，
        # 后面 iloc[-1] 取"最新一根"就会取错。
        df.groupby("date", sort=True)
        # 命名聚合：每个源列只写一次，避免写成列表时长度对不上导致列名错位。
        # first/last 依赖组内原始行顺序（pandas groupby 默认不按值重排），而 1m 文件本身
        # 按时间升序，所以 first 就是当天第一根、last 就是最后一根。
        # 不能用 min/max 代替 open/close：那会捏造出"最有利"的 OHLC，跟币安官方日线对不上。
        # volume 是当天所有分钟量求和；分钟有缺口时只加实际有的部分，不做补齐。
        .agg(open=("open", "first"), high=("high", "max"),
             low=("low", "min"), close=("close", "last"),
             volume=("volume", "sum"))
        .reset_index()
    )
    # 日线时间戳 = 该 UTC 日的北京 08:00，也就是币安日线的 open_time，
    # 这样本地合成的日线和 fetch.py 抓的 1d 可以直接按 time 对齐 / 去重。
    g["time"] = g["date"] + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
    # 固定列序，顺便丢掉中间的 date 列；列名/列序与 fetch.COLUMNS 一致，concat 时才不会错位。
    return g[COLS]


def _collect(paths: list[Path]) -> pd.DataFrame:
    """把多个文件的结果合并去重。"""
    parts = []
    for p in paths:
        try:
            d = _one_file_to_daily(p)
        except Exception as e:
            # 单个文件坏掉（缺列、时间格式变了、磁盘读失败）不该让整个币失败：
            # 这条路径本来就是断网兜底，宁可少一段历史，也要把能用的部分合成出来。
            print(f"  [跳过] {p.name}: {e}")
            continue
        # 空结果不进 parts：空表参与 concat 只会干扰 dtype，没有任何贡献。
        if not d.empty:
            parts.append(d)
    # 全部文件都失败/为空时返回空表而不是抛异常：
    # ensure_daily 会据此走"只用现有 1d"的分支。
    if not parts:
        return pd.DataFrame(columns=COLS)
    out = pd.concat(parts, ignore_index=True)
    # 相邻年份/月份文件的切分点可能压到同一根日线（跨年那天的分钟线可能被两个文件都包含）；
    # keep="last" 让后读到的覆盖先读到的，而 sorted(glob) 的文件名顺序就是时间顺序。
    # 最后排序保证整体有序：下游按 iloc[-1] 取最新一根，写盘也期望时间升序。
    return out.drop_duplicates(subset="time", keep="last").sort_values("time").reset_index(drop=True)


# ======================================================================
# 一个币 -> 日线
# ======================================================================
def build_daily(coin: str, verbose: bool = True) -> pd.DataFrame:
    """优先用 csvYear_All（快），没有就用按月 1m 文件（慢）。"""
    # 路径全走 paths_for：base = <DATA_DIR>/<SYM>/，下面的 csvYear_All、1m 都是它的子目录。
    # 用 Path 的 "/" 拼目录（不是字符串加 "/"），Windows 上也能得到正确分隔符。
    p = C.paths_for(coin)
    base = p["base"]

    # glob 模式带 sym 前缀，避免把别的币的文件卷进来；sorted 按文件名排序：
    # 年度文件按年份、月度文件按 YYYY-MM，定宽命名下字典序就是时间序，
    # 读入顺序稳定，_collect 里 keep="last" 的覆盖顺序也就稳定。
    # 目录不存在时 glob 直接返回空序列、不会抛错，所以不用先 exists() 判断。
    yearly = sorted((base / "csvYear_All").glob(f"{p['sym']}_*.csv"))
    if yearly:
        # 年度文件优先：7 个文件 vs 几十个月度文件，IO 少一个数量级。
        if verbose:
            print(f"  [1m→1d] {p['sym']} 读 {len(yearly)} 个年度文件…")
        out = _collect(yearly)
        # 年度文件全坏/全空时 out 为空，继续往下试月度文件，而不是直接返回空表。
        if not out.empty:
            return out

    # 月度兜底：真正的慢路径，只有缺年度文件（或年度文件全读不出东西）时才走。
    monthly = sorted((base / "1m").glob(f"{p['sym']}_1m_futures_*.csv"))
    if monthly:
        if verbose:
            print(f"  [1m→1d] {p['sym']} 没有年度文件，改读 {len(monthly)} 个月度文件（较慢）…")
        return _collect(monthly)

    # 两个来源都没有：返回带列名的空表，由调用方提示"本地没有 1m 数据"。
    return pd.DataFrame(columns=COLS)


# ======================================================================
# 与现有 1d 合并（本地补历史，币安补最新）
# ======================================================================
def ensure_daily(coin: str, write: bool = True, verbose: bool = True) -> pd.DataFrame:
    """
    把「本地 1m 合成的日线」和「现有 1d 文件」合并后写回。

    时间戳冲突时**以现有 1d（币安官方）为准**，本地 1m 只负责补它没有的早期数据。
    （早期版本写反了优先级，会让本地那份半截数据盖掉币安的最新日线，已修）
    """
    # 延迟导入 fetch：本模块是断网兜底，顶层就把 requests/urllib3 拉进来没必要；
    # 放在函数里也能避开包内模块互相引用时的导入顺序问题。
    from . import fetch as F

    local = build_daily(coin, verbose=verbose)
    existing = F.load_daily(coin)

    # 两边都没数据：返回空表、不写文件（写出来会是个只有表头的空 CSV）。
    if local.empty and existing.empty:
        return pd.DataFrame(columns=COLS)

    # 过滤掉 None/空表再 concat：空表参与合并只会制造 dtype 告警，没有实际贡献。
    parts = [d for d in (local, existing) if d is not None and not d.empty]
    merged = pd.concat(parts, ignore_index=True)
    # keep="last" -> 同一时间戳以 existing（币安官方日线）为准，本地只补它没有的
    # 顺序是 local 在前、existing 在后，所以"后出现"的正是 existing。
    merged = (merged.drop_duplicates(subset="time", keep="last")
              .sort_values("time").reset_index(drop=True))

    if verbose:
        # 只在 verbose 时构建来源描述，避免每个币白算几次 max()。
        src = []
        if not existing.empty:
            src.append(f"现有 1d {len(existing)} 根（到 {existing['time'].max():%Y-%m-%d}）")
        if not local.empty:
            src.append(f"本地 1m {len(local)} 根（到 {local['time'].max():%Y-%m-%d}）")
        # 格式化里的 {…:%Y-%m-%d} 直接作用于 Timestamp，等价于 strftime；
        # "；".join 把两个来源拼成一行，省一条日志。
        print(f"  [1m→1d] {C.coin_symbol(coin)} 合并后 {len(merged)} 根"
              f"（{merged['time'].min():%Y-%m-%d} ~ {merged['time'].max():%Y-%m-%d}）")
        print(f"          来源：{'；'.join(src)}")

    if write and not local.empty:
        # 只有本地真的合成出数据才写：否则等于把 existing 原样重写一遍，
        # existing 为空时还会写出空文件。write=False 用于只想看结果、不落盘的场景。
        path = C.paths_for(coin)["d1"]
        # 1d 目录可能还不存在（从没抓过），先建；exist_ok=True 让重复运行不报错。
        path.parent.mkdir(parents=True, exist_ok=True)
        from . import fetch as F
        # 复用 fetch 的幂等判断：以磁盘上的 existing 为基准，内容没变就不重写，
        # 避免每次跑都把文件 mtime 改掉（会惊动同步盘 / 杀毒软件）。
        if F._needs_write(path, existing, merged):
            merged.to_csv(path, index=False, encoding="utf-8-sig")
            if verbose:
                print(f"          已写入 {path.name}")
        elif verbose:
            print("          内容没变，不重写")

    return merged


# ======================================================================
# CLI
# ======================================================================
def main(argv=None) -> int:
    """CLI：重建某个币的日线，或只做对比不写盘。"""
    try:
        # Windows 控制台默认 GBK，直接打印 ✅/⚠️ 会 UnicodeEncodeError。
        # 把 stdout 切成 UTF-8；失败就 pass——stdout 被重定向到不支持 reconfigure
        # 的对象时，不该因此中断整个任务。
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    # 允许测试/调用方直接传 argv；复制成 list 再处理，不动调用方传进来的序列。
    argv = list(sys.argv[1:] if argv is None else argv)
    # 只认这一个开关，其它 -- 开头的参数一律忽略。
    dry = "--dry-run" in argv
    # 支持 AVAX / avax / AVAXUSDT 三种写法：先转大写，再去掉 USDT 后缀。
    # 用 replace 而不是判断后缀，是为了两种写法都能吃（币种名里不会出现 USDT 子串）。
    coins = [a.upper().replace("USDT", "") for a in argv if not a.startswith("--")]

    if not coins:
        # 没给币种时用主流程的活跃币清单；只取第一个返回值，
        # 其余是权重/来源之类的信息，这里不需要。
        from . import symbols as SYM
        coins, _, _ = SYM.active()

    print(f"从本地 1m 合成日线 · {len(coins)} 个币 · {'只算不写' if dry else '写回 1d 文件'}")
    # 每个币单独 try：一个币失败不影响后面的币，批量任务要尽量跑完。
    for c in coins:
        try:
            if dry:
                from . import fetch as F
                local = build_daily(c)
                cur = F.load_daily(c)
                if local.empty:
                    print(f"  ⚠️  {C.coin_symbol(c)} 本地没有 1m 数据")
                    continue
                # 内连接（merge on time）= 只有两套数据都有的日期才比较；
                # 后缀 _now 是现有 1d，_1m 是本地合成。
                m = cur.merge(local, on="time", suffixes=("_now", "_1m"))
                if not len(m):
                    print(f"  ✅ {C.coin_symbol(c):<13} 本地合成 {len(local)} 根"
                          f"（到 {local['time'].max():%Y-%m-%d}）｜现有 1d 无重叠")
                    continue
                # 相对误差 = |两方差| / |现有收盘|；分母先 abs() 是为脏数据兜底，
                # clip(lower=1e-12) 防止 close_now 为 0 时除出 inf。
                rel = (m["close_now"].astype(float) - m["close_1m"].astype(float)).abs() \
                    / m["close_now"].astype(float).abs().clip(lower=1e-12)
                # 1e-6 是浮点/CSV 精度级别的容差；bool Series 的 sum() 就是 True 的个数，
                # int() 转成 Python int 方便格式化。NaN 比较会得到 False、被算作"一致"，
                # 这里可以接受——缺失行在抓取阶段就已经 dropna 掉了。
                n_bad = int((rel > 1e-6).sum())
                # 0 天不同 → ✅；1~2 天仍算通过（容忍少量舍入差异）；再多才 ⚠️。
                flag = "✅" if n_bad == 0 else ("✅" if n_bad <= 2 else "⚠️ ")
                # {…:<13} 左对齐占 13 格，多个币的输出能对齐成一列。
                print(f"  {flag} {C.coin_symbol(c):<13} 本地合成 {len(local)} 根"
                      f"（到 {local['time'].max():%Y-%m-%d}）"
                      f"｜重叠 {len(m)} 天，收盘不一致 {n_bad} 天"
                      # 只有确实存在不一致时才追加"最大差"，避免正常情况刷出一堆 0.000%。
                      + ("" if not n_bad else f"（最大差 {rel.max() * 100:.3f}%）"))
            else:
                df = ensure_daily(c)
                # 空表说明现有 1d 和本地 1m 都没有数据。
                if df.empty:
                    print(f"  ⚠️  {C.coin_symbol(c)} 没有可用数据")
        except Exception as e:
            # 单币失败只打印、不改变退出码：批量任务要尽量跑完，失败信息留在日志里。
            print(f"  ❌ {C.coin_symbol(c)} 失败：{type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    # main() 的返回值直接当进程退出码（0 = 成功），等价于 sys.exit(main())。
    raise SystemExit(main())
