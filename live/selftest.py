# -*- coding: utf-8 -*-
"""
离线自检：不联网、不写数据，几秒钟跑完。

改完代码先跑这个，确认没把核心逻辑碰坏：

    python -m live.selftest
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pandas as pd

from . import build, config as C, fetch as F, report, rules_long
from . import symbols as SYM

_RESULTS: list[tuple[bool, str, str]] = []


def case(fn):
    """把函数包成一个测试用例。"""
    name = fn.__name__.replace("test_", "").replace("_", " ")
    try:
        detail = fn() or ""
        _RESULTS.append((True, name, detail))
    except AssertionError as e:
        _RESULTS.append((False, name, str(e) or "断言失败"))
    except Exception as e:
        _RESULTS.append((False, name, f"{type(e).__name__}: {e}"))
    return fn


def _bars(days: list[str], base: float = 1.0) -> pd.DataFrame:
    """造一段 3 日线测试数据。"""
    t = pd.to_datetime(days) + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
    n = len(days)
    return pd.DataFrame({
        "time": t,
        "open": [base + i for i in range(n)],
        "high": [base + i + 1 for i in range(n)],
        "low": [base + i - 1 for i in range(n)],
        "close": [base + i + 0.5 for i in range(n)],
        "volume": [10.0] * n,
    })


# ======================================================================
@case
def test_3d分组():
    """6 天应合成 2 根，OHLC 和成交量正确。"""
    df = _bars([f"2024-01-0{d}" for d in range(1, 7)])
    out = build.build_3d(df, {})
    assert len(out) == 2, f"6 天应合成 2 根，得到 {len(out)}"
    b = out.iloc[0]
    assert b["open"] == 1.0, f"首根 open 应为 1.0，得到 {b['open']}"
    assert b["close"] == 3.5, f"首根 close 应为 3.5，得到 {b['close']}"
    assert b["high"] == 4.0, f"首根 high 应为 4.0，得到 {b['high']}"
    assert b["volume"] == 30.0, f"首根 volume 应为 30，得到 {b['volume']}"
    return "6 天 → 2 根，OHLC/成交量正确"


@case
def test_跨年重新锚定():
    """跨年时旧年收尾、新年 1 月 1 日重新起线。"""
    df = _bars(["2023-12-30", "2023-12-31", "2024-01-01", "2024-01-02"])
    out = build.build_3d(df, {})
    assert len(out) == 2, f"跨年应断成 2 根，得到 {len(out)}"
    assert out["time"].iloc[0].year == 2023, "第一根应属 2023"
    assert out["time"].iloc[1] == pd.Timestamp("2024-01-01 08:00"), \
        f"第二根应从 2024-01-01 起，得到 {out['time'].iloc[1]}"
    return "2023 尾部与 2024 头部分开，年初重新起线"


@case
def test_晚上市吸附():
    # 2024 年数据从 6 月才开始 -> 锚点应吸附到 06-01
    """晚上线的币，锚点吸附到数据首日。"""
    df = _bars(["2024-06-01", "2024-06-02", "2024-06-03"])
    out = build.build_3d(df, {2024: pd.Timestamp("2024-01-01").date()})
    assert out["time"].iloc[0] == pd.Timestamp("2024-06-01 08:00"), \
        f"应吸附到 06-01，得到 {out['time'].iloc[0]}"
    return "晚上线的币自动从数据首日起线"


@case
def test_换线状态判定():
    """fresh / stale / upcoming 三态判定。"""
    df3 = pd.DataFrame({"time": [pd.Timestamp("2024-01-01 08:00")]})
    fresh = build.bar_state(df3, last_daily_date=pd.Timestamp("2024-01-03").date(),
                            now_ts=pd.Timestamp("2024-01-04 09:00"))
    assert fresh["status"] == "fresh", f"应为 fresh，得到 {fresh['status']}"

    stale = build.bar_state(df3, last_daily_date=pd.Timestamp("2024-01-03").date(),
                            now_ts=pd.Timestamp("2024-01-06 09:00"))
    assert stale["status"] == "stale", f"应为 stale，得到 {stale['status']}"

    waiting = build.bar_state(df3, last_daily_date=pd.Timestamp("2024-01-02").date(),
                              now_ts=pd.Timestamp("2024-01-03 09:00"))
    assert waiting["status"] == "upcoming", f"应为 upcoming，得到 {waiting['status']}"
    return "fresh / stale / upcoming 三态正确"


@case
def test_历史改动只报非尾部():
    """只报警历史区间；末尾没走完的那根允许变。"""
    old = _bars(["2024-01-01", "2024-01-04", "2024-01-07", "2024-01-10"])
    new = old.copy()
    new.loc[1, "close"] = 99.0     # 历史中间被改
    new.loc[3, "close"] = 88.0     # 尾巴被改（允许，通常是没走完）
    changes = build._history_diff(old, new)
    assert len(changes) == 1, f"应只报 1 处，得到 {len(changes)}：{changes}"
    assert changes[0][1] == "close", f"应报 close 列，得到 {changes[0][1]}"
    return "只报警历史区间，末尾那根按允许处理"


@case
def test_SYMBOLS解析():
    """注释行被忽略，None 保留。"""
    src = (
        "SYMBOLS = {\n"
        '    "AVAX": "2020-09-24",\n'
        '    # "SOL": "2020-09-24",\n'
        '    "BCH": None,\n'
        "}\n"
    )
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "x.py"
        f.write_text(src, encoding="utf-8")
        got = SYM.parse_symbols(f)
    assert got == {"AVAX": "2020-09-24", "BCH": None}, f"解析结果不对：{got}"
    return "注释行被忽略，None 保留"


@case
def test_时间戳换算():
    """北京时间 08:00 应等于 UTC 00:00。"""
    ms = F.to_ms(pd.Timestamp("2024-01-01 08:00"))
    assert ms == 1704067200000, f"北京 08:00 应等于 UTC 00:00，得到 {ms}"
    return "北京时间 → epoch 换算正确（不受本机时区影响）"


@case
def test_缺均线列不崩():
    """改了 LOOKBACK_MA 也只给提示，不抛 KeyError。"""
    df = _bars(["2024-01-01", "2024-01-04"])
    res = rules_long.evaluate(df, 1)
    assert res["ok"] is False
    assert "缺少" in (res["blocked"] or ""), f"应提示缺列，得到 {res['blocked']}"
    return "改了 LOOKBACK_MA 也只给提示，不抛 KeyError"


@case
def test_价格格式化():
    """小币/大币/百分比的显示格式。"""
    assert report.fmt_price(0.0045934) == "0.0045934"
    assert report.fmt_price(1308.7) == "1,308.7"
    assert report.fmt_pct(-0.1462) == "-14.6%"
    return "小币/大币/百分比格式正常"


@case
def test_1m转日线():
    # 北京时间 08:00 是 UTC 日界：07:59 属于前一天
    """1m 聚合成日线时按 UTC 日界切分。"""
    rows = [
        ("2024-01-01 08:00", 1.0, 2.0, 0.5, 1.5, 10),
        ("2024-01-01 08:01", 1.5, 3.0, 1.0, 2.0, 20),
        ("2024-01-02 07:59", 2.0, 2.5, 1.8, 2.2, 5),
        ("2024-01-02 08:00", 2.2, 2.8, 2.0, 2.6, 7),
    ]
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "AVAXUSDT_2024.csv"
        pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"]) \
            .to_csv(f, index=False, encoding="utf-8-sig")
        from . import local1m
        daily = local1m._one_file_to_daily(f)

    assert len(daily) == 2, f"应合成 2 天，得到 {len(daily)}"
    d1, d2 = daily.iloc[0], daily.iloc[1]
    assert d1["time"] == pd.Timestamp("2024-01-01 08:00"), f"首日时间错：{d1['time']}"
    assert (d1["open"], d1["high"], d1["low"], d1["close"], d1["volume"]) == (1.0, 3.0, 0.5, 2.2, 35.0), \
        f"首日聚合错：{d1.to_dict()}"
    assert (d2["open"], d2["close"], d2["volume"]) == (2.2, 2.6, 7.0), f"次日聚合错：{d2.to_dict()}"
    return "1m→日线按 UTC 日界切分，OHLC/量聚合正确"


@case
def test_覆盖保护():
    """已收盘 K 线突变会被拦下，最后一根放行。"""
    from . import fetch as F

    old = pd.DataFrame({
        "time": pd.to_datetime(["2024-01-01 08:00", "2024-01-02 08:00", "2024-01-03 08:00"]),
        "open": [1.0, 2.0, 3.0], "high": [1.1, 2.1, 3.1],
        "low": [0.9, 1.9, 2.9], "close": [1.0, 2.0, 3.0], "volume": [10.0, 10.0, 10.0],
    })
    new = old.copy()
    new.loc[0, "close"] = 9.9      # 已收盘的 K 线被改（异常）
    new.loc[2, "close"] = 3.3      # 最后一根还在走（正常）

    filtered, bad = F._guard_overwrites(old, new)
    assert len(bad) == 1, f"应抓到 1 处异常，得到 {len(bad)}"
    assert bad[0][1] == "close", f"应报 close，得到 {bad[0][1]}"
    assert len(filtered) == 2, f"异常那根应被剔除，剩 {len(filtered)} 根新数据"
    return "已收盘 K 线突变会被拦下，最后一根放行"


# ======================================================================
def main() -> int:
    """跑全部用例并汇总。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    print("=" * 62)
    print("  离线自检（不联网、不写数据）")
    print("=" * 62)
    for ok, name, detail in _RESULTS:
        print(f"  {'✅' if ok else '❌'} {name:<14} {detail}")

    n_bad = sum(1 for ok, *_ in _RESULTS if not ok)
    print("-" * 62)
    print(f"  {len(_RESULTS) - n_bad}/{len(_RESULTS)} 通过")
    return 1 if n_bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
