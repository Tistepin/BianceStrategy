# -*- coding: utf-8 -*-
"""
日线 -> 3 日线，严格复用你 1mGroupBy3Day3.py 的口径：

    1. date = (time - 8h).date            # 以 UTC 日界切日
    2. 每年一个锚点：默认 1 月 1 日；晚上线的币用该年首日
    3. group_id = (date - anchor).days // 3
    4. 3 日线 time = 该组首日 + 8h

与原脚本唯一区别：起点不靠手写 SYMBOLS，而是从"现有 3d 文件里每年的第一根"
反推锚点。这样重建出来的历史逐根不变，且换年份时自动回到 1 月 1 日。
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from . import config as C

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
    """
    anchors: dict[int, date] = {}
    if existing_3d is None or existing_3d.empty:
        return anchors
    ts = pd.to_datetime(existing_3d["time"])
    df = pd.DataFrame({"date": (ts - pd.Timedelta(hours=C.TZ_OFFSET_HOURS)).dt.date})
    df["year"] = pd.to_datetime(df["date"]).dt.year
    for y, g in df.groupby("year", sort=True):
        anchors[int(y)] = g["date"].min()
    return anchors


# ======================================================================
# 核心聚合
# ======================================================================
def build_3d(df1d: pd.DataFrame, anchors: dict[int, date] | None = None) -> pd.DataFrame:
    """把日线聚合成 3 日线。df1d 的 time 为北京时间 naive。"""
    anchors = anchors or {}
    if df1d is None or df1d.empty:
        return pd.DataFrame(columns=COLS)

    df = df1d[COLS].copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values("time").reset_index(drop=True)

    # 1. 以 UTC 日界取日期（08:00 的 K 线 -> 当天）
    df["date"] = (df["time"] - pd.Timedelta(hours=C.TZ_OFFSET_HOURS)).dt.date
    df["year"] = pd.to_datetime(df["date"]).dt.year

    parts = []
    for y, g in df.groupby("year", sort=True):
        anchor = anchors.get(int(y)) or date(int(y), 1, 1)

        # 2. 晚上线的币：数据首日明显晚于锚点（>3 天）→ 锚点吸附到数据首日
        year_first = g["date"].min()
        if (year_first - anchor).days > 3:
            anchor = year_first

        g = g[g["date"] >= anchor].copy()
        if g.empty:
            continue

        # 3. 按 (date - anchor).days // 3 分组
        g["group_id"] = g["date"].map(lambda d: (d - anchor).days // 3)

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

    out = pd.concat(parts, ignore_index=True)
    out["time"] = pd.to_datetime(out["date"]) + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
    out = (
        out[["time", "open", "high", "low", "close", "volume", "days"]]
        .drop_duplicates(subset="time", keep="last")
        .sort_values("time")
        .reset_index(drop=True)
    )
    return out


# ======================================================================
# 读写
# ======================================================================
def load_3d(coin: str) -> pd.DataFrame:
    """读本地 3 日线；不存在返回空表。"""
    path = C.paths_for(coin)["d3"]
    if not path.exists():
        return pd.DataFrame(columns=COLS)
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"])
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
    """
    if df1d is None:
        from .fetch import load_daily
        df1d = load_daily(coin)

    old = load_3d(coin)
    anchors = resolve_anchors(coin, old)
    new = build_3d(df1d, anchors)

    if new.empty:
        return old, False, []

    # 落盘只写你原来那 6 列，别把内部用的 days 带进文件
    out = new.drop(columns=[c for c in ("days",) if c in new.columns])
    changed = _differs(old, out)
    history_changes: list = []

    if changed and write_back:
        path = C.paths_for(coin)["d3"]
        path.parent.mkdir(parents=True, exist_ok=True)

        if not old.empty:
            history_changes = _history_diff(old, out)
            # 起点变化也要报 —— 网格整体平移时时间戳对不上，_history_diff 会漏掉
            first_old = pd.Timestamp(old["time"].iloc[0])
            first_new = pd.Timestamp(out["time"].iloc[0])
            if first_old != first_new:
                history_changes.insert(
                    0, (first_old, f"起点→{first_new:%Y-%m-%d}",
                        float(len(old)), float(len(out))))
            _backup_prev(path)

        try:
            out.to_csv(path, index=False, encoding="utf-8-sig")
        except OSError as e:
            # 文件被占用/只读：不阻断判定，内存里的结果仍然正确
            print(f"  [3d] ⚠️ 写盘失败（{e}），本次只在内存使用，磁盘未更新")
        else:
            if verbose:
                print(f"  [3d] 已更新 {len(out)} 根 -> {path.name} "
                      f"({out['time'].iloc[0]:%Y-%m-%d} ~ {out['time'].iloc[-1]:%Y-%m-%d})")
            if history_changes:
                print(f"  [3d] ⚠️ 历史 K 线被改动 {len(history_changes)} 根："
                      + "；".join(f"{t:%Y-%m-%d} {c}" for t, c, *_ in history_changes[:3]))
    elif verbose:
        print(f"  [3d] 无变化 {len(out)} 根（最新 {out['time'].iloc[-1]:%Y-%m-%d}）")

    return new, changed, history_changes


def _backup_prev(path) -> None:
    """把当前文件复制到同目录 _prev/ 下，保留最近一版。"""
    try:
        prev_dir = path.parent / "_prev"
        prev_dir.mkdir(exist_ok=True)
        import shutil
        shutil.copy2(path, prev_dir / path.name)
    except Exception as e:      # 备份失败不该阻断主流程
        print(f"  [3d] 备份失败（不影响结果）：{e}")


def _history_diff(old: pd.DataFrame, new: pd.DataFrame, tol: float = 1e-6,
                  drop_tail: int = 2) -> list:
    """
    比对两份 3d 在重叠时间轴上的 OHLC。

    只关心「已经走完」的历史：末尾 drop_tail 根不参与比较，
    因为旧文件的最后一根本来就可能是半天数据（下载中断留下的）。
    """
    if old.empty or new.empty:
        return []

    o = old.copy()
    n = new.copy()
    o["time"] = pd.to_datetime(o["time"])
    n["time"] = pd.to_datetime(n["time"])
    o = o.sort_values("time").iloc[:-drop_tail] if len(o) > drop_tail else o.iloc[0:0]
    if o.empty:
        return []

    m = o.merge(n, on="time", suffixes=("_o", "_n"))
    out = []
    for col in ("open", "high", "low", "close"):
        d = (m[f"{col}_o"].astype(float) - m[f"{col}_n"].astype(float)).abs()
        rel = d / m[f"{col}_o"].astype(float).abs().clip(lower=1e-12)
        for i in rel[rel > tol].index[:5]:
            out.append((m["time"].iloc[i], col, float(m[f"{col}_o"].iloc[i]),
                        float(m[f"{col}_n"].iloc[i])))
    return out


def _differs(old: pd.DataFrame, new: pd.DataFrame, tol: float = 1e-9) -> bool:
    # 列结构不同也算变（例如历史上被写入过额外列，需要规范化）
    """新旧 3 日线比对：列结构/长度/时间轴/数值任一不同就算变。"""
    if list(old.columns) != list(new.columns):
        return True
    if old.empty or len(old) != len(new):
        return True
    a = old.reset_index(drop=True)
    b = new.reset_index(drop=True)
    if not a["time"].equals(b["time"]):
        return True
    for c in ("open", "high", "low", "close", "volume"):
        if not (abs(a[c].astype(float) - b[c].astype(float)) <= tol * (1 + abs(a[c].astype(float)))).all():
            return True
    return False


# ======================================================================
# 锚点：反推 + 缓存 + 人工钉住
# ======================================================================
ANCHOR_CACHE = C.CACHE_DIR / "anchors.json"


def _load_anchor_cache() -> dict:
    """读 anchors.json（上次算出的锚点），读不到就当空。"""
    try:
        import json
        return json.loads(ANCHOR_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_anchor_cache(data: dict) -> None:
    """写 anchors.json；失败只打印，不阻断主流程。"""
    try:
        import json
        ANCHOR_CACHE.parent.mkdir(parents=True, exist_ok=True)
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
    cached = {int(k): date.fromisoformat(v) for k, v in (cache.get(sym) or {}).items()}

    inferred = infer_anchors(existing_3d)          # 文件里的真相
    merged = dict(cached)
    merged.update(inferred)                        # 文件优先于缓存

    override = C.START_OVERRIDE.get(coin) or C.START_OVERRIDE.get(sym)
    if not override:
        # 其次听 SYMBOLS 的 —— 你在 1mGroupBy3Day3.py 里写的日期永远是第一优先级
        try:
            from . import symbols as SYM
            override = SYM.current_symbols().get(coin)
        except Exception:
            override = None
    if override:
        d = pd.Timestamp(override).date()
        merged[d.year] = max(date(d.year, 1, 1), d)

    new_cache = {str(k): v.isoformat() for k, v in sorted(merged.items())}
    if cache.get(sym) != new_cache:
        cache[sym] = new_cache
        _save_anchor_cache(cache)

    return merged


def dump_anchors(coins: list[str] | None = None) -> pd.DataFrame:
    """把每个币的起线日期列成表（给 CLI 用）。"""
    if coins is None:
        from . import symbols as SYM
        coins, _, _ = SYM.active()
    rows = []
    for coin in coins:
        sym = C.coin_symbol(coin)
        old = load_3d(coin)
        anchors = resolve_anchors(coin, old)
        first_year = min(anchors) if anchors else None
        rows.append({
            "币种": sym,
            "3日线根数": len(old),
            "首年": first_year,
            "首年起线": anchors[first_year].isoformat() if first_year else "（默认 1/1）",
            "后续各年": "1月1日" if len(anchors) > 1 else "—",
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
    from datetime import timedelta

    empty = {"idx": -1, "start": None, "closed_at": None,
             "status": "empty", "days_to_close": None}
    if df3 is None or df3.empty:
        return empty

    idx = len(df3) - 1
    start = pd.Timestamp(df3["time"].iloc[idx])
    closed_at = start + pd.Timedelta(days=3)
    today = now_ts.normalize()

    covered = (last_daily_date is None) or (start.date() + timedelta(days=2) <= last_daily_date)

    if not covered:                     # 最后一根还没走满 3 天
        status = "upcoming"
    elif closed_at <= now_ts:
        status = "fresh" if closed_at.normalize() == today else "stale"
    else:
        status = "upcoming"

    return {
        "idx": idx,
        "start": start,
        "closed_at": closed_at,
        "status": status,
        "days_to_close": int((closed_at.normalize() - today).days),
    }


if __name__ == "__main__":
    # python -m live.build            -> 列出所有币的起线日期
    # python -m live.build BTC AVAX   -> 只看几个
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    coins = [c.upper().replace("USDT", "") for c in sys.argv[1:]] or None
    df = dump_anchors(coins)
    try:
        print(df.to_string(index=False))
    except UnicodeEncodeError:
        print(df.to_string(index=False).encode("utf-8", "replace").decode("utf-8"))
    print(f"\n锚点缓存：{ANCHOR_CACHE}")
