# -*- coding: utf-8 -*-
"""
日线 -> 3 日线，严格复用你 1mGroupBy3Day3.py 的口径：

    1. date = (time - 8h).date            # 以 UTC 日界切日
    2. 每年一个锚点：默认 1 月 1 日；晚上线的币用该年首日
    3. group_id = (date - anchor).days // 3
    4. 3 日线 time = 该组首日 + 8h

与原脚本唯一区别：起点不靠手写 SYMBOLS，而是从"现有 3d 文件里每年的第一根"
反推锚点。这样重建出来的历史逐根不变，且换年份时自动回到 1 月 1 日。

两个容易忽略的设计点：
    · 全量重建而不是增量追加 —— 追加会踩"上一根没走完 / 跨年重新锚定"两个坑，
      这点数据量（38 币 × 千余根）全量重算只要几十毫秒，换来的是幂等：
      同样的输入永远得到同样的输出，重复跑不会把历史改坏。
    · 锚点有三层来源（人工配置 > 旧文件 > 缓存 > 1/1 兜底），
      优先级在 resolve_anchors 里实现，写进 cache/anchors.json 后随时可查。
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from . import config as C

# 3 日线的标准列。落盘、比对、空表返回都用这一份定义，避免各处写得不一致
COLS = ["time", "open", "high", "low", "close", "volume"]


# ======================================================================
# 锚点推断
# ======================================================================
def infer_anchors(existing_3d: pd.DataFrame | None) -> dict[int, date]:
    """
    从现有 3 日线推断每年的锚点：每年第一根 K 线的日期就是该年的锚点。

    为什么这样做而不是写死开局日期：
      你的 3 日线是"逐年重新锚定"的（get_anchor 默认该年 1 月 1 日），
      而每个币的起线日不同（AVAX 2020-09-24、BTC 2019-11-27 …）。
      直接读旧文件的首根日期，能 100% 还原当年用的锚点，不用维护映射表。

    边界：existing_3d 为 None 或空表时返回空字典，
    调用方（build_3d）会退回"该年 1 月 1 日 + 晚上线吸附"的兜底逻辑。
    """
    anchors: dict[int, date] = {}
    if existing_3d is None or existing_3d.empty:
        return anchors
    # 3d 文件里的 time 是 ISO 时间字符串；先统一解析成时间戳再算日期
    ts = pd.to_datetime(existing_3d["time"])
    # 减 TZ_OFFSET_HOURS（8 小时）才是 UTC 日界：3 日线的 time 记的是"首日 08:00"，
    # 减 8h 后正好落回 UTC 的 00:00，取 .date 就得到它代表的那个 UTC 交易日
    df = pd.DataFrame({"date": (ts - pd.Timedelta(hours=C.TZ_OFFSET_HOURS)).dt.date})
    # 再转回 datetime 只为取年份 —— 纯 python 的 date 没有 .dt.year
    df["year"] = pd.to_datetime(df["date"]).dt.year
    # 按年分组取最小日期 = 该年第一根 = 当年的锚点。
    # int(y) 做键：groupby 给的是 numpy.int64，和 int 直接混用会出现"查不到"
    for y, g in df.groupby("year", sort=True):
        anchors[int(y)] = g["date"].min()
    return anchors


# ======================================================================
# 核心聚合
# ======================================================================
def build_3d(df1d: pd.DataFrame, anchors: dict[int, date] | None = None) -> pd.DataFrame:
    """
    把日线聚合成 3 日线。df1d 的 time 为北京时间 naive。

    anchors 为 None 时每年退回 1 月 1 日，并做"晚上线吸附"（见第 2 步）。
    返回列固定为 COLS + days；days 是内部用的"这根里有几天"，落盘前会被丢掉。
    """
    # anchors or {}：把 None 归一成空 dict，避免后面 .get 抛 AttributeError
    anchors = anchors or {}
    # 空表返回"带列名的空表"：下游能直接 df["time"] 而不 KeyError
    if df1d is None or df1d.empty:
        return pd.DataFrame(columns=COLS)

    # 只取这 6 列：日线文件里可能还带别的辅助列，混进来会污染聚合结果
    df = df1d[COLS].copy()
    df["time"] = pd.to_datetime(df["time"])
    # 排序是必须的：聚合时 first/last 取决于行的先后，乱序会让开收盘价对调
    df = df.sort_values("time").reset_index(drop=True)

    # 1. 以 UTC 日界取日期（08:00 的 K 线 -> 当天）。
    # 减 8 小时 = 把北京时间 08:00 还原成 UTC 00:00，于是 date 就是 UTC 交易日
    df["date"] = (df["time"] - pd.Timedelta(hours=C.TZ_OFFSET_HOURS)).dt.date
    # 年份单独成列，下面要按年分组做"逐年重新锚定"
    df["year"] = pd.to_datetime(df["date"]).dt.year

    # 逐年的聚合结果先攒在 parts 里，最后一次性 concat —— 比循环 append 快得多
    parts = []
    for y, g in df.groupby("year", sort=True):
        # 优先级：推断出来的锚点 > 该年 1 月 1 日。
        # 用 or 而不是 if/else：anchors 里存的是 date，None 才会走到右边
        anchor = anchors.get(int(y)) or date(int(y), 1, 1)

        # 2. 晚上线的币：数据首日明显晚于锚点（>3 天）→ 锚点吸附到数据首日。
        # 3 天是容差：1 月 1~3 日休市 / 数据断档都还算"正常在锚点上"
        year_first = g["date"].min()
        if (year_first - anchor).days > 3:
            anchor = year_first

        # 丢掉锚点之前的行（旧文件可能带着上一年尾巴）；copy 避免切片赋值告警
        g = g[g["date"] >= anchor].copy()
        if g.empty:
            continue

        # 3. 按 (date - anchor).days // 3 分组。
        # // 是整除：第 0,1,2 天 → 组 0；第 3,4,5 天 → 组 1 …… 每组正好 3 天。
        # 用 map 逐个算而不是向量化，是因为 date 列是 object，要分开取 .days；
        # 数据量很小，可读性优先
        g["group_id"] = g["date"].map(lambda d: (d - anchor).days // 3)

        # 聚合口径：开取组内第一根、收取最后一根、高低取极值、量求和；
        # days 记录组里实际有几天（<3 说明这根还没走完，或者中间缺数据）
        agg = (
            g.groupby("group_id", sort=True)
            .agg(
                date=("date", "first"),
                open=("open", "first"),
                high=("high", "max"),
                low=("low", "min"),
                close=("close", "last"),
                volume=("volume", "sum"),
                days=("date", "count"),
            )
            .reset_index(drop=True)
        )
        parts.append(agg)

    if not parts:
        return pd.DataFrame(columns=COLS)

    # 各年分别聚合后拼起来：跨年处两段可能落到同一个 time，下面统一去重
    out = pd.concat(parts, ignore_index=True)
    # 该组首日 + 8h 变回北京时间，对齐原脚本口径：3 日线的 time = 首日 08:00
    out["time"] = pd.to_datetime(out["date"]) + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
    out = (
        out[["time", "open", "high", "low", "close", "volume", "days"]]
        # 跨年边界可能出现相同的 time：keep="last" 保留后一年重新锚定后的那根，
        # 与"逐年重新锚定"的语义一致（也保证重复跑结果稳定）
        .drop_duplicates(subset="time", keep="last")
        .sort_values("time")
        .reset_index(drop=True)
    )
    return out


# ======================================================================
# 读写
# ======================================================================
def load_3d(coin: str) -> pd.DataFrame:
    """
    读本地 3 日线；不存在返回空表。

    故意不抛异常：首次运行、新加币种时文件本来就不存在，
    这是正常路径而不是错误。返回空表让调用方自己决定要不要重建。
    """
    path = C.paths_for(coin)["d3"]
    if not path.exists():
        return pd.DataFrame(columns=COLS)
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"])
    # 统一排序 + 压平索引：保证 iloc[-1] 永远是最后一根、.iloc[:-2] 永远切的是尾部
    return df.sort_values("time").reset_index(drop=True)


def sync_3d(coin: str, df1d: pd.DataFrame | None = None,
            verbose: bool = True, write_back: bool = True) -> tuple[pd.DataFrame, bool, list]:
    """
    重建并写回 3d 文件。返回 (3d数据, 是否发生变化, 历史变动清单)。

    write_back=False 时只在内存里算，不碰磁盘 —— 历史复盘（--asof）必须用这个，
    否则会把你的正式数据文件改写成"截止到过去某天"的状态。

    安全措施（因为每次都是全量重写）：
      1. 覆盖前把上一版复制到 3d/_prev/，随时能回滚
      2. 覆盖前比对历史区间，若「已收盘」的 K 线 OHLC 被改动，返回明细并告警
         （正常情况下只会动到最后一根还没走完的，历史应当逐个字节不变）

    始终整段重建（38 币 × 千余根 = 毫秒级），避免"只追加"带来的边界错位：
    追加最容易踩的两个坑是「上一根其实没走完」和「跨年重新锚定」，
    全量重算天然免疫，代价只是几十毫秒。

    返回的 changed / history_changes 就是幂等性的证据：
    同一份日线连跑两次，第二次必然 changed=False。
    """
    # 没传日线就自己去读 —— 让调用方可以只给一个币名
    if df1d is None:
        from .fetch import load_daily
        df1d = load_daily(coin)

    # 旧文件必须在覆盖前读进内存：下面既要用它推锚点，也要拿它做历史比对
    old = load_3d(coin)
    anchors = resolve_anchors(coin, old)
    new = build_3d(df1d, anchors)

    # 日线全空（下载失败等）时不要拿空结果去覆盖旧文件，否则历史就没了
    if new.empty:
        return old, False, []

    # 落盘只写你原来那 6 列，别把内部用的 days 带进文件
    out = new.drop(columns=[c for c in ("days",) if c in new.columns])
    changed = _differs(old, out)
    history_changes: list = []

    if changed and write_back:
        path = C.paths_for(coin)["d3"]
        # parents=True：d3 目录不存在时一并建出来；exist_ok=True 避免并发时抛 FileExistsError
        path.parent.mkdir(parents=True, exist_ok=True)

        # 只有"原来就有文件"才需要备份和历史比对 —— 首次生成没有历史可保护
        if not old.empty:
            history_changes = _history_diff(old, out)
            # 起点变化也要报 —— 网格整体平移时时间戳对不上，_history_diff 会漏掉
            first_old = pd.Timestamp(old["time"].iloc[0])
            first_new = pd.Timestamp(out["time"].iloc[0])
            if first_old != first_new:
                # insert(0, ...) 放列表最前面：起点漂移比单根 OHLC 变动更严重，优先展示。
                # 元组后面两个 float 是"旧/新总根数"，便于判断是平移还是整段重算
                history_changes.insert(
                    0, (first_old, f"起点→{first_new:%Y-%m-%d}",
                        float(len(old)), float(len(out))))
            _backup_prev(path)

        try:
            # utf-8-sig：带 BOM，用 Excel 直接双击打开中文不会乱码
            out.to_csv(path, index=False, encoding="utf-8-sig")
        except OSError as e:
            # 文件被占用/只读：不阻断判定，内存里的结果仍然正确。
            # 这里只捕获 OSError —— 其它异常（比如编码、逻辑 bug）必须暴露出来
            print(f"  [3d] ⚠️ 写盘失败（{e}），本次只在内存使用，磁盘未更新")
        else:
            # for/else 语义：只有 try 没抛异常才进这里（写成功才报"已更新"）
            if verbose:
                print(f"  [3d] 已更新 {len(out)} 根 -> {path.name} "
                      f"({out['time'].iloc[0]:%Y-%m-%d} ~ {out['time'].iloc[-1]:%Y-%m-%d})")
            if history_changes:
                # 只打前 3 条：真出问题时通常一整片都错，刷屏没意义
                print(f"  [3d] ⚠️ 历史 K 线被改动 {len(history_changes)} 根："
                      + "；".join(f"{t:%Y-%m-%d} {c}" for t, c, *_ in history_changes[:3]))
    elif verbose:
        # changed=False 或 write_back=False 都会走到这里；后者是复盘模式，本来就不写盘
        print(f"  [3d] 无变化 {len(out)} 根（最新 {out['time'].iloc[-1]:%Y-%m-%d}）")

    # 注意返回的是 new（带 days），调用方要用 days 判断"最后一根走完没"
    return new, changed, history_changes


def _backup_prev(path) -> None:
    """把当前文件复制到同目录 _prev/ 下，保留最近一版。"""
    try:
        prev_dir = path.parent / "_prev"
        # exist_ok=True：目录已存在时不要报错（每次同步都会走一遍）
        prev_dir.mkdir(exist_ok=True)
        # 局部 import：shutil 只在备份时用一次，放这里减少模块加载期依赖
        import shutil
        # copy2 会连 mtime 一起保留，回滚时时间线不会乱
        shutil.copy2(path, prev_dir / path.name)
    except Exception as e:      # 备份失败不该阻断主流程
        print(f"  [3d] 备份失败（不影响结果）：{e}")


def _history_diff(old: pd.DataFrame, new: pd.DataFrame, tol: float = 1e-6,
                  drop_tail: int = 2) -> list:
    """
    比对两份 3d 在重叠时间轴上的 OHLC。

    只关心「已经走完」的历史：末尾 drop_tail 根不参与比较，
    因为旧文件的最后一根本来就可能是半天数据（下载中断留下的）。

    返回 [(时间, 列名, 旧值, 新值), ...]，最多每列 5 条 —— 出问题时往往是
    一整片同时错，给几根样本足够定位，不要刷屏。
    """
    if old.empty or new.empty:
        return []

    # 都 copy 一份：下面会改 time 列并做切片，不能动调用方的表
    o = old.copy()
    n = new.copy()
    o["time"] = pd.to_datetime(o["time"])
    n["time"] = pd.to_datetime(n["time"])
    # iloc[:-drop_tail] 扔掉尾部 2 根（左闭右开，-2 就是"除最后两根"）。
    # 长度不足 drop_tail 时 iloc[:-2] 会得到空表，所以这里显式分情况写成 iloc[0:0]
    o = o.sort_values("time").iloc[:-drop_tail] if len(o) > drop_tail else o.iloc[0:0]
    if o.empty:
        return []

    # inner merge：只比两边都有的时间点。旧文件独有的行（比如被删掉的历史）
    # 不在本次检查范围 —— 那是"长度变化"，由 _differs 负责
    m = o.merge(n, on="time", suffixes=("_o", "_n"))
    out = []
    for col in ("open", "high", "low", "close"):
        # 先算绝对差 d，再用它除以旧值得到相对差 —— 最终拿相对差去比 tol，
        # 这样 1e-6 对 0.001 和 60000 两个价位是同一个严格度
        d = (m[f"{col}_o"].astype(float) - m[f"{col}_n"].astype(float)).abs()
        # clip(lower=1e-12) 防止价格为 0 时除零；1e-12 小到不影响正常量级
        rel = d / m[f"{col}_o"].astype(float).abs().clip(lower=1e-12)
        # 只取前 5 个越界行号：index[:5] 是 pandas 索引切片，不是位置切片，
        # 但这里索引来自 merge 的 RangeIndex，两者等价
        for i in rel[rel > tol].index[:5]:
            out.append((m["time"].iloc[i], col, float(m[f"{col}_o"].iloc[i]),
                        float(m[f"{col}_n"].iloc[i])))
    return out


def _differs(old: pd.DataFrame, new: pd.DataFrame, tol: float = 1e-9) -> bool:
    # 列结构不同也算变（例如历史上被写入过额外列，需要规范化）
    """新旧 3 日线比对：列结构/长度/时间轴/数值任一不同就算变。"""
    # 列顺序也参与比较：to_csv 的列序变化会让 git diff 一片红
    if list(old.columns) != list(new.columns):
        return True
    # 长度不同直接算变（含 old 为空的新建场景）；reset_index 后才能按位置对齐
    if old.empty or len(old) != len(new):
        return True
    a = old.reset_index(drop=True)
    b = new.reset_index(drop=True)
    # 时间轴逐元素严格相等才算同一条 K 线 —— 这里不用容差，
    # 1 纳秒的偏差就意味着分组错位，必须重算
    if not a["time"].equals(b["time"]):
        return True
    for c in ("open", "high", "low", "close", "volume"):
        # 相对容差：tol*(1+|a|) 让浮点误差随数值量级放大，
        # 避免 0.1+0.2 这种表示误差被误判成"有变化"而白白重写文件
        if not (abs(a[c].astype(float) - b[c].astype(float)) <= tol * (1 + abs(a[c].astype(float)))).all():
            return True
    return False


# ======================================================================
# 锚点：反推 + 缓存 + 人工钉住
# ======================================================================
# 模块级常量：缓存路径只算一次。放在这里而不是函数里，
# 是为了 dump_anchors / __main__ 也能直接打印它
ANCHOR_CACHE = C.CACHE_DIR / "anchors.json"


def _load_anchor_cache() -> dict:
    """读 anchors.json（上次算出的锚点），读不到就当空。"""
    try:
        import json
        return json.loads(ANCHOR_CACHE.read_text(encoding="utf-8"))
    except Exception:
        # 文件不存在 / JSON 被手改坏 / 权限问题 —— 全部降级成"没有缓存"。
        # 缓存只是加速与防漂移，缺了不影响正确性，所以这里静默吞掉
        return {}


def _save_anchor_cache(data: dict) -> None:
    """写 anchors.json；失败只打印，不阻断主流程。"""
    try:
        import json
        # parents=True：CACHE_DIR 可能还没建（首次运行）
        ANCHOR_CACHE.parent.mkdir(parents=True, exist_ok=True)
        # sort_keys=True：键顺序固定，diff 时不会因为顺序抖动产生噪音；
        # ensure_ascii=False 让中文/符号原样写入，方便直接打开看
        ANCHOR_CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
                                encoding="utf-8")
    except Exception as e:
        print(f"  [锚点] 缓存写入失败（不影响结果）：{e}")


def resolve_anchors(coin: str, existing_3d: pd.DataFrame | None) -> dict[int, date]:
    """
    决定这个币每一年的起线日期。优先级：

        1. config.START_OVERRIDE（人工钉住，最高）
        2. 旧 3d 文件里每年第一根的日期（最可靠，等于你原来的 SYMBOLS）
        3. 缓存 live/cache/anchors.json（上次算过什么，保证删文件也不漂）
        4. 兜底：该年 1 月 1 日，上市首年吸附到数据首日

    结果会写回 anchors.json，随时能打开看"这个币到底从哪天起线"。
    """
    sym = C.coin_symbol(coin)
    cache = _load_anchor_cache()
    # JSON 的键一定是字符串（json 不支持 int 键），这里转回 int 再转 date；
    # 缓存缺这一项时 (cache.get(sym) or {}) 会得到空 dict
    cached = {int(k): date.fromisoformat(v) for k, v in (cache.get(sym) or {}).items()}

    inferred = infer_anchors(existing_3d)          # 文件里的真相
    # 先铺缓存、再盖推断值：update 是"右边的覆盖左边"，
    # 所以同一年的锚点永远是文件优先于缓存（文件是事实，缓存只是记忆）
    merged = dict(cached)
    merged.update(inferred)                        # 文件优先于缓存

    override = C.START_OVERRIDE.get(coin) or C.START_OVERRIDE.get(sym)
    if not override:
        # 其次听 SYMBOLS 的 —— 你在 1mGroupBy3Day3.py 里写的日期永远是第一优先级。
        # 用 try/except 因为 symbols 模块可能不存在（裁剪过的部署），
        # 这时直接跳过这一层而不是让整个同步失败
        try:
            from . import symbols as SYM
            override = SYM.current_symbols().get(coin)
        except Exception:
            override = None
    if override:
        d = pd.Timestamp(override).date()
        # max(date(d.year,1,1), d)：锚点不允许早于该年 1 月 1 日，
        # 否则 group_id 会把上一年尾巴也圈进来；写死的日期若跨年也只取当年部分
        merged[d.year] = max(date(d.year, 1, 1), d)

    # 缓存用"字符串键 + ISO 日期"存，既好读又和 json 的类型限制兼容
    new_cache = {str(k): v.isoformat() for k, v in sorted(merged.items())}
    # 只有内容变了才写盘 —— 避免每次扫盘都刷一次文件时间戳（幂等）
    if cache.get(sym) != new_cache:
        cache[sym] = new_cache
        _save_anchor_cache(cache)

    return merged


def dump_anchors(coins: list[str] | None = None) -> pd.DataFrame:
    """把每个币的起线日期列成表（给 CLI 用）。"""
    if coins is None:
        # 没指定就用当前激活的币种列表；active() 返回 (币种, 起, 止) 三元组
        from . import symbols as SYM
        coins, _, _ = SYM.active()
    rows = []
    for coin in coins:
        sym = C.coin_symbol(coin)
        old = load_3d(coin)
        anchors = resolve_anchors(coin, old)
        # 取最小年份 = 首年；字典为空时给 None 而不是抛 min() 的空序列异常
        first_year = min(anchors) if anchors else None
        rows.append({
            "币种": sym,
            "3日线根数": len(old),
            "首年": first_year,
            # 三元表达式的 else 分支要能容下 None —— 这一格里给的是人话而不是报错
            "首年起线": anchors[first_year].isoformat() if first_year else "（默认 1/1）",
            "后续各年": "1月1日" if len(anchors) > 1 else "—",
            # old 可能为空表（不是 None），所以两个条件都要判
            "来源": "旧文件反推" if old is not None and not old.empty else "数据首日吸附 / 人工配置",
        })
    return pd.DataFrame(rows)


# ======================================================================
# 判断"哪根 3 日线今天 08:00 刚收盘"
# ======================================================================
def bar_state(df3: pd.DataFrame, last_daily_date: date | None, now_ts: pd.Timestamp) -> dict:
    """
    判断最后一根 3 日线的状态。

    前提：传进来的 df3 只用「已经走完的日线」构建，所以最后一根要么刚收盘，
    要么还在走（比如只凑了 2 天）。

    返回：
        idx            该根在 df3 里的位置（-1 表示没有）
        start          该根 time（= 首日 08:00）
        closed_at      该根收盘时刻 = start + 3 天
        status         fresh（今天 08:00 刚收） / upcoming（还没收） / stale（落后了） / empty
        days_to_close  距离收盘还有几天（status=upcoming 时有用）
    """
    # 局部 import：timedelta 只在这个函数里用一次，放函数内可减少模块加载期依赖
    from datetime import timedelta

    # 空数据的统一返回值：所有键都给齐，调用方不用再判 None
    empty = {"idx": -1, "start": None, "closed_at": None,
             "status": "empty", "days_to_close": None}
    if df3 is None or df3.empty:
        return empty

    # iloc[-1] 取最后一根；len-1 是它的位置，直接当返回值给出去
    idx = len(df3) - 1
    start = pd.Timestamp(df3["time"].iloc[idx])
    # 收盘时刻 = 首日 08:00 + 3 天。注意这里是"3 天"而不是"3 根"，
    # 周末/缺数据不影响，因为它只跟日历有关
    closed_at = start + pd.Timedelta(days=3)
    # normalize() 把时间截到当天 00:00：下面只比日期，不比时分秒
    today = now_ts.normalize()

    # 「覆盖到最后一根」的判定：首日 + 2 天 <= 最新日线日期，
    # 说明首日、次日、第三日这三天的日线都到齐了。
    # last_daily_date 为 None 表示"不知道"，此时保守地认为已覆盖
    covered = (last_daily_date is None) or (start.date() + timedelta(days=2) <= last_daily_date)

    if not covered:                     # 最后一根还没走满 3 天
        status = "upcoming"
    elif closed_at <= now_ts:
        # 已过收盘时刻：如果收盘日就是今天 → fresh（今天 08:00 刚收出新信号）；
        # 早于今天 → stale（日线没更新，数据落后了，不能拿它当今天的信号）
        status = "fresh" if closed_at.normalize() == today else "stale"
    else:
        # closed_at 还在未来 —— 这根仍在走，等它收
        status = "upcoming"

    return {
        "idx": idx,
        "start": start,
        "closed_at": closed_at,
        "status": status,
        # 负数 = 已过期几天，0 = 今天收盘，正数 = 还有几天收
        "days_to_close": int((closed_at.normalize() - today).days),
    }


if __name__ == "__main__":
    # python -m live.build            -> 列出所有币的起线日期
    # python -m live.build BTC AVAX   -> 只看几个
    import sys
    # Windows 控制台默认 GBK，打印特殊字符会 UnicodeEncodeError；
    # reconfigure 在重定向/老版本上可能不支持，失败也无所谓，直接 pass
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    # 命令行参数统一转大写并去掉 USDT 后缀：BTCUSDT / btc 都能认
    coins = [c.upper().replace("USDT", "") for c in sys.argv[1:]] or None
    df = dump_anchors(coins)
    try:
        print(df.to_string(index=False))
    except UnicodeEncodeError:
        # 兜底：先编码再解码，把无法表示的字符替换掉，而不是让脚本崩掉
        print(df.to_string(index=False).encode("utf-8", "replace").decode("utf-8"))
    print(f"\n锚点缓存：{ANCHOR_CACHE}")
