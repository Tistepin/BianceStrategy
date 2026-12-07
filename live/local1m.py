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

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from . import config as C

COLS = ["time", "open", "high", "low", "close", "volume"]
USECOLS = ["time", "open", "high", "low", "close", "volume"]


# ======================================================================
# 单个文件 -> 日线
# ======================================================================
def _one_file_to_daily(path: Path) -> pd.DataFrame:
    """单个 1m 文件聚合成日线（按 UTC 日界）。"""
    df = pd.read_csv(path, usecols=USECOLS)
    if df.empty:
        return pd.DataFrame(columns=COLS)

    df["time"] = pd.to_datetime(df["time"])
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"])
    if df.empty:
        return pd.DataFrame(columns=COLS)

    # 当天 = (time - 8h) 的日期
    df["date"] = (df["time"] - pd.Timedelta(hours=C.TZ_OFFSET_HOURS)).dt.normalize()

    g = (
        df.groupby("date", sort=True)
        .agg(open=("open", "first"), high=("high", "max"),
             low=("low", "min"), close=("close", "last"),
             volume=("volume", "sum"))
        .reset_index()
    )
    g["time"] = g["date"] + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
    return g[COLS]


def _collect(paths: list[Path]) -> pd.DataFrame:
    """把多个文件的结果合并去重。"""
    parts = []
    for p in paths:
        try:
            d = _one_file_to_daily(p)
        except Exception as e:
            print(f"  [跳过] {p.name}: {e}")
            continue
        if not d.empty:
            parts.append(d)
    if not parts:
        return pd.DataFrame(columns=COLS)
    out = pd.concat(parts, ignore_index=True)
    return out.drop_duplicates(subset="time", keep="last").sort_values("time").reset_index(drop=True)


# ======================================================================
# 一个币 -> 日线
# ======================================================================
def build_daily(coin: str, verbose: bool = True) -> pd.DataFrame:
    """优先用 csvYear_All（快），没有就用按月 1m 文件（慢）。"""
    p = C.paths_for(coin)
    base = p["base"]

    yearly = sorted((base / "csvYear_All").glob(f"{p['sym']}_*.csv"))
    if yearly:
        if verbose:
            print(f"  [1m→1d] {p['sym']} 读 {len(yearly)} 个年度文件…")
        out = _collect(yearly)
        if not out.empty:
            return out

    monthly = sorted((base / "1m").glob(f"{p['sym']}_1m_futures_*.csv"))
    if monthly:
        if verbose:
            print(f"  [1m→1d] {p['sym']} 没有年度文件，改读 {len(monthly)} 个月度文件（较慢）…")
        return _collect(monthly)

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
    from . import fetch as F

    local = build_daily(coin, verbose=verbose)
    existing = F.load_daily(coin)

    if local.empty and existing.empty:
        return pd.DataFrame(columns=COLS)

    parts = [d for d in (local, existing) if d is not None and not d.empty]
    merged = pd.concat(parts, ignore_index=True)
    # keep="last" -> 同一时间戳以 existing（币安官方日线）为准，本地只补它没有的
    merged = (merged.drop_duplicates(subset="time", keep="last")
              .sort_values("time").reset_index(drop=True))

    if verbose:
        src = []
        if not existing.empty:
            src.append(f"现有 1d {len(existing)} 根（到 {existing['time'].max():%Y-%m-%d}）")
        if not local.empty:
            src.append(f"本地 1m {len(local)} 根（到 {local['time'].max():%Y-%m-%d}）")
        print(f"  [1m→1d] {C.coin_symbol(coin)} 合并后 {len(merged)} 根"
              f"（{merged['time'].min():%Y-%m-%d} ~ {merged['time'].max():%Y-%m-%d}）")
        print(f"          来源：{'；'.join(src)}")

    if write and not local.empty:
        path = C.paths_for(coin)["d1"]
        path.parent.mkdir(parents=True, exist_ok=True)
        from . import fetch as F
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
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    argv = list(sys.argv[1:] if argv is None else argv)
    dry = "--dry-run" in argv
    coins = [a.upper().replace("USDT", "") for a in argv if not a.startswith("--")]

    if not coins:
        from . import symbols as SYM
        coins, _, _ = SYM.active()

    print(f"从本地 1m 合成日线 · {len(coins)} 个币 · {'只算不写' if dry else '写回 1d 文件'}")
    for c in coins:
        try:
            if dry:
                from . import fetch as F
                local = build_daily(c)
                cur = F.load_daily(c)
                if local.empty:
                    print(f"  ⚠️  {C.coin_symbol(c)} 本地没有 1m 数据")
                    continue
                m = cur.merge(local, on="time", suffixes=("_now", "_1m"))
                if not len(m):
                    print(f"  ✅ {C.coin_symbol(c):<13} 本地合成 {len(local)} 根"
                          f"（到 {local['time'].max():%Y-%m-%d}）｜现有 1d 无重叠")
                    continue
                rel = (m["close_now"].astype(float) - m["close_1m"].astype(float)).abs() \
                    / m["close_now"].astype(float).abs().clip(lower=1e-12)
                n_bad = int((rel > 1e-6).sum())
                flag = "✅" if n_bad == 0 else ("✅" if n_bad <= 2 else "⚠️ ")
                print(f"  {flag} {C.coin_symbol(c):<13} 本地合成 {len(local)} 根"
                      f"（到 {local['time'].max():%Y-%m-%d}）"
                      f"｜重叠 {len(m)} 天，收盘不一致 {n_bad} 天"
                      + ("" if not n_bad else f"（最大差 {rel.max() * 100:.3f}%）"))
            else:
                df = ensure_daily(c)
                if df.empty:
                    print(f"  ⚠️  {C.coin_symbol(c)} 没有可用数据")
        except Exception as e:
            print(f"  ❌ {C.coin_symbol(c)} 失败：{type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
