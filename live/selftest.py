# -*- coding: utf-8 -*-
"""
离线自检：不联网、不写数据，几秒钟跑完。

改完代码先跑这个，确认没把核心逻辑碰坏：

    python -m live.selftest

结构说明（读代码前先知道这一点）：
    · 每个 test_* 函数上面的 @case 是装饰器，它在**模块导入时**就跑一次用例，
      把结果追加到 _RESULTS；所以 `python -m live.selftest` 打印时，
      所有用例其实已经跑完了，main() 只负责汇总和返回退出码。
    · 用例失败不抛出去，统一记成 (False, 名字, 原因)，保证一次能看到全部结果。
    · 测试数据全是内存里现造的，不碰 live/data 下的真实文件。
"""

from __future__ import annotations

import sys
import tempfile          # 造临时目录，用完自动删（写入类用例需要真文件）
from pathlib import Path

import pandas as pd

from . import build, config as C, fetch as F, report, rules_long
from . import symbols as SYM

# 用例结果收集器：元素是 (是否通过, 用例名, 说明或错误原因)
_RESULTS: list[tuple[bool, str, str]] = []


def case(fn):
    """把函数包成一个测试用例。"""
    # test_3d分组 -> "3d分组"：去掉 test_ 前缀、下划线换成空格，纯为打印好看
    name = fn.__name__.replace("test_", "").replace("_", " ")
    try:
        # 约定：用例正常返回一句“验证了什么”；返回 None 也接受（or "" 兜住）
        detail = fn() or ""
        _RESULTS.append((True, name, detail))
    except AssertionError as e:
        # 断言失败：assert 后面那句消息就是给人看的结论，直接用；
        # 裸 assert 没有消息时 str(e) 为空，补一句默认文案，免得结果表出现空白
        _RESULTS.append((False, name, str(e) or "断言失败"))
    except Exception as e:
        # 用例自己写挂了（KeyError / 类型错）也算失败，但把异常类型带出来，
        # 否则只会看到一句“失败”，分不清是逻辑错还是测试写错
        _RESULTS.append((False, name, f"{type(e).__name__}: {e}"))
    # 装饰器必须把原函数还回去，否则模块里这个名字会变成 None；
    # 注意这里**不包装**成新函数 —— 用例已经执行过了，返回值没人用
    return fn


def _bars(days: list[str], base: float = 1.0) -> pd.DataFrame:
    """造一段 3 日线测试数据。"""
    # 时间口径和真实数据一致：time = 日期 + 8 小时（北京 08:00 那根）。
    # pd.to_datetime(list) 一次转成 DatetimeIndex，再加 Timedelta 平移
    t = pd.to_datetime(days) + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
    n = len(days)
    # 造一组单调递增的 OHLC：第 i 根的 open = base+i，close = base+i+0.5，
    # high/low 各上下 1。数值都是 0.5 的整数倍，二进制可精确表示 ——
    # 后面可以放心用 == 断言，不怕浮点误差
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
    # 01-01 ~ 01-06 共 6 天；anchors 传空 dict 表示“没有人工锚点”，
    # build_3d 会退回按年 1 月 1 日锚定 —— 1/1 起线，6 天正好 2 组
    df = _bars([f"2024-01-0{d}" for d in range(1, 7)])
    out = build.build_3d(df, {})
    # 不足 3 天的尾巴也允许成一根，所以这里必须是精确的 2 根（不是 >=2）
    assert len(out) == 2, f"6 天应合成 2 根，得到 {len(out)}"
    # iloc[0] 按位置取第一行（返回 Series），再用列名取值；
    # 不用 loc[0] 是为了表明“我要第 0 行”，跟索引标签无关
    b = out.iloc[0]
    # 开 = 组内第一根的开（1/1 的 open=1.0）
    assert b["open"] == 1.0, f"首根 open 应为 1.0，得到 {b['open']}"
    # 收 = 组内最后一根的收（1/3 的 close=3.5）
    assert b["close"] == 3.5, f"首根 close 应为 3.5，得到 {b['close']}"
    # 高 = 组内最高（1/3 的 high=4.0）；低同理取 min
    assert b["high"] == 4.0, f"首根 high 应为 4.0，得到 {b['high']}"
    # 量 = 三根求和：10+10+10。这里同时验证了不是取平均、也没漏根
    assert b["volume"] == 30.0, f"首根 volume 应为 30，得到 {b['volume']}"
    return "6 天 → 2 根，OHLC/成交量正确"


@case
def test_跨年重新锚定():
    """跨年时旧年收尾、新年 1 月 1 日重新起线。"""
    # 4 天横跨年界：2023-12-30/31 + 2024-01-01/02。
    # 按“逐年分组”的规则，这两段不可能合并成一根
    df = _bars(["2023-12-30", "2023-12-31", "2024-01-01", "2024-01-02"])
    out = build.build_3d(df, {})
    # 旧年剩 2 天也收成一根（不足 3 天允许成根），新年再起一根 -> 2 根
    assert len(out) == 2, f"跨年应断成 2 根，得到 {len(out)}"
    # 第一根还属于 2023：不能被新年的锚点“吸”过去
    assert out["time"].iloc[0].year == 2023, "第一根应属 2023"
    # 第二根的 time 是“首日 + 8h”，所以是 2024-01-01 08:00 而不是 00:00。
    # 用反斜杠续行只是为了不被行宽截断，语义上是一整句 assert
    assert out["time"].iloc[1] == pd.Timestamp("2024-01-01 08:00"), \
        f"第二根应从 2024-01-01 起，得到 {out['time'].iloc[1]}"
    return "2023 尾部与 2024 头部分开，年初重新起线"


@case
def test_晚上市吸附():
    # 2024 年数据从 6 月才开始 -> 锚点应吸附到 06-01
    """晚上线的币，锚点吸附到数据首日。"""
    # 这里显式传了 {2024: 2024-01-01} 作为锚点，模拟“缓存/人工说 1 月 1 日”
    df = _bars(["2024-06-01", "2024-06-02", "2024-06-03"])
    # 但数据首日是 06-01，与锚点差 152 天（> 3 天容差）-> 锚点吸附到数据首日。
    # 不吸附的话，前 5 个月的空档会被算成“缺数据的 3 日线”
    out = build.build_3d(df, {2024: pd.Timestamp("2024-01-01").date()})
    # 首根 time 必须等于吸附后的首日 08:00
    assert out["time"].iloc[0] == pd.Timestamp("2024-06-01 08:00"), \
        f"应吸附到 06-01，得到 {out['time'].iloc[0]}"
    return "晚上线的币自动从数据首日起线"


@case
def test_换线状态判定():
    """fresh / stale / upcoming 三态判定。"""
    # 只有一根 3 日线，起点 01-01 08:00 -> 收盘时刻固定是 01-04 08:00。
    # 三个用例共用这份数据，只改“日线最新到哪天”和“现在几点”
    df3 = pd.DataFrame({"time": [pd.Timestamp("2024-01-01 08:00")]})
    # ① 日线已到 01-03（三天凑齐）、现在 01-04 09:00（刚过收盘时刻）-> fresh：
    #    这根就是今天 08:00 刚收出来的新线，可以拿它出信号
    fresh = build.bar_state(df3, last_daily_date=pd.Timestamp("2024-01-03").date(),
                            now_ts=pd.Timestamp("2024-01-04 09:00"))
    assert fresh["status"] == "fresh", f"应为 fresh，得到 {fresh['status']}"

    # ② 日线只到 01-03 但现在已经 01-06 -> stale：
    #    收盘日（01-04）早已过去，数据没跟上，不能拿它当“今天”的信号
    stale = build.bar_state(df3, last_daily_date=pd.Timestamp("2024-01-03").date(),
                            now_ts=pd.Timestamp("2024-01-06 09:00"))
    assert stale["status"] == "stale", f"应为 stale，得到 {stale['status']}"

    # ③ 日线只到 01-02（第三天还没数据）-> upcoming：
    #    这根 3 日线还没走完，此时任何结论都只是预演
    waiting = build.bar_state(df3, last_daily_date=pd.Timestamp("2024-01-02").date(),
                              now_ts=pd.Timestamp("2024-01-03 09:00"))
    assert waiting["status"] == "upcoming", f"应为 upcoming，得到 {waiting['status']}"
    return "fresh / stale / upcoming 三态正确"


@case
def test_历史改动只报非尾部():
    """只报警历史区间；末尾没走完的那根允许变。"""
    # 4 根 3 日线，时间间隔 3 天，用来看“改了不同位置”分别会被怎么处理
    old = _bars(["2024-01-01", "2024-01-04", "2024-01-07", "2024-01-10"])
    # copy() 造一份新表：直接改 old 的话，两边引用同一份数据，比对就没意义了
    new = old.copy()
    # loc 按**索引标签**定位（这里默认 RangeIndex，标签 1 = 第 2 行）；
    # 改中间那根已收盘的 K 线 -> 属于历史被篡改，必须报出来
    new.loc[1, "close"] = 99.0     # 历史中间被改
    # 改最后一根（标签 3）：它可能还没走完，价格变是正常的，不该报警。
    # 注意 _history_diff 默认 drop_tail=2，所以末尾**两根**其实都不参与比对
    new.loc[3, "close"] = 88.0     # 尾巴被改（允许，通常是没走完）
    changes = build._history_diff(old, new)
    # 只应有 1 处：第 1 行那根。尾部那根被 drop_tail 过滤掉了
    assert len(changes) == 1, f"应只报 1 处，得到 {len(changes)}：{changes}"
    # 每条是 (时间, 列名, 旧值, 新值)；第二项必须是 "close" 而不是 "open" 等
    assert changes[0][1] == "close", f"应报 close 列，得到 {changes[0][1]}"
    return "只报警历史区间，末尾那根按允许处理"


@case
def test_SYMBOLS解析():
    """注释行被忽略，None 保留。"""
    # 一小段“跟你脚本里同款”的源码：一个注释掉的币、一个 None、一个带日期
    src = (
        "SYMBOLS = {\n"
        '    "AVAX": "2020-09-24",\n'
        '    # "SOL": "2020-09-24",\n'
        '    "BCH": None,\n'
        "}\n"
    )
    # 为什么真写文件：parse_symbols 的入参是 Path，它自己负责读盘。
    # TemporaryDirectory 退出 with 时递归删除，Windows 上也不用手工清
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "x.py"
        f.write_text(src, encoding="utf-8")
        got = SYM.parse_symbols(f)
    # 注释掉的 SOL 不出现；None 原样保留（表示“按年锚点”）；
    # 字典相等不关心顺序，正好符合“顺序无关”的语义
    assert got == {"AVAX": "2020-09-24", "BCH": None}, f"解析结果不对：{got}"
    return "注释行被忽略，None 保留"


@case
def test_时间戳换算():
    """北京时间 08:00 应等于 UTC 00:00。"""
    # to_ms 内部先 tz_localize("Asia/Shanghai") 再取 epoch，
    # 所以入参是 naive 的北京时间也能得到正确的绝对时刻
    ms = F.to_ms(pd.Timestamp("2024-01-01 08:00"))
    # 写死 epoch 数值（2024-01-01T00:00:00Z）是故意的：
    # 一旦机器时区/夏令时改动影响了换算，这里立刻红
    assert ms == 1704067200000, f"北京 08:00 应等于 UTC 00:00，得到 {ms}"
    return "北京时间 → epoch 换算正确（不受本机时区影响）"


@case
def test_缺均线列不崩():
    """改了 LOOKBACK_MA 也只给提示，不抛 KeyError。"""
    # 只有 OHLCV 的原始两行，**没有**先跑 prepare —— 等于模拟“均线列不存在”
    df = _bars(["2024-01-01", "2024-01-04"])
    # i=1 是最后一根，合法（规则要求 i>=1，因为要看前一根）
    res = rules_long.evaluate(df, 1)
    # ok 必须是布尔 False；用 is False 顺便确认没返回 None / numpy 假值
    assert res["ok"] is False
    # blocked 里要有人话提示（"缺少 [10, 21, ...]"），而不是直接抛 KeyError
    assert "缺少" in (res["blocked"] or ""), f"应提示缺列，得到 {res['blocked']}"
    return "改了 LOOKBACK_MA 也只给提示，不抛 KeyError"


@case
def test_价格格式化():
    """小币/大币/百分比的显示格式。"""
    # 小于 0.01 的价格固定 8 位小数，再把末尾的 0 去掉 ->
    # "0.00459340" -> "0.0045934"（既不丢有效位，也不拖一串零）
    assert report.fmt_price(0.0045934) == "0.0045934"
    # >= 1000 用千分位 + 1 位小数，方便一眼看出量级
    assert report.fmt_price(1308.7) == "1,308.7"
    # fmt_pct 的入参是**小数**不是百分数：-0.1462 要显示成 -14.6%；
    # 正数会带 + 号，负数自带 - 号
    assert report.fmt_pct(-0.1462) == "-14.6%"
    return "小币/大币/百分比格式正常"


@case
def test_1m转日线():
    # 北京时间 08:00 是 UTC 日界：07:59 属于前一天
    """1m 聚合成日线时按 UTC 日界切分。"""
    # 4 根 1 分钟线，故意把 07:59 和 08:00 放在相邻位置，
    # 用来验证“日界在 08:00 而不是 00:00”
    rows = [
        ("2024-01-01 08:00", 1.0, 2.0, 0.5, 1.5, 10),
        ("2024-01-01 08:01", 1.5, 3.0, 1.0, 2.0, 20),
        ("2024-01-02 07:59", 2.0, 2.5, 1.8, 2.2, 5),
        ("2024-01-02 08:00", 2.2, 2.8, 2.0, 2.6, 7),
    ]
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "AVAXUSDT_2024.csv"
        # utf-8-sig 模拟真实文件带 BOM 的情况（读取端必须能吃）。
        # 反斜杠续行只是排版，语义上是链式调用
        pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"]) \
            .to_csv(f, index=False, encoding="utf-8-sig")
        # 局部 import：这个模块只在跑这条用例时才需要，放函数里减少导入期依赖
        from . import local1m
        daily = local1m._one_file_to_daily(f)

    # 断言写在 with 外面：daily 已经是内存里的 DataFrame，
    # 临时目录删掉不影响它，这样代码也少缩进一层
    assert len(daily) == 2, f"应合成 2 天，得到 {len(daily)}"
    # iloc[0]/iloc[1] 按位置取两根，返回 Series
    d1, d2 = daily.iloc[0], daily.iloc[1]
    # 第一天 = 01-01 08:00 起 ~ 01-02 07:59（UTC 日界之前的都算 01-01）；
    # 首日时间写的是“那天的 08:00”，和 3 日线口径一致
    assert d1["time"] == pd.Timestamp("2024-01-01 08:00"), f"首日时间错：{d1['time']}"
    # 元组整体比较：开=第一根开 1.0，高=三根最大 3.0，低=三根最小 0.5，
    # 收=最后一根收 2.2，量=10+20+5=35。任何一项错都会一起报出来
    assert (d1["open"], d1["high"], d1["low"], d1["close"], d1["volume"]) == (1.0, 3.0, 0.5, 2.2, 35.0), \
        f"首日聚合错：{d1.to_dict()}"
    # 第二天只有 08:00 一根：开/收/量都直接来自它；
    # 重点验证 07:59 那根**没有**被算进第二天
    assert (d2["open"], d2["close"], d2["volume"]) == (2.2, 2.6, 7.0), f"次日聚合错：{d2.to_dict()}"
    return "1m→日线按 UTC 日界切分，OHLC/量聚合正确"


@case
def test_覆盖保护():
    """已收盘 K 线突变会被拦下，最后一根放行。"""
    # 局部再导入一次同名模块：和文件顶部是同一个模块对象，
    # 这里只是让“F 是 fetch”在这段里更明确，不产生额外开销
    from . import fetch as F

    # 三根已收盘日线，价格 1/2/3，量都是 10
    old = pd.DataFrame({
        "time": pd.to_datetime(["2024-01-01 08:00", "2024-01-02 08:00", "2024-01-03 08:00"]),
        "open": [1.0, 2.0, 3.0], "high": [1.1, 2.1, 3.1],
        "low": [0.9, 1.9, 2.9], "close": [1.0, 2.0, 3.0], "volume": [10.0, 10.0, 10.0],
    })
    new = old.copy()
    # 已经收盘的第一根收盘价从 1.0 变 9.9（偏离 890% >> 5% 容差）-> 必须拦
    new.loc[0, "close"] = 9.9      # 已收盘的 K 线被改（异常）
    # 最后一根还在走，变多少都正常 -> 放行
    new.loc[2, "close"] = 3.3      # 最后一根还在走（正常）

    # 返回 (过滤后的新数据, 异常清单)；异常清单每条是 (时间, 列名, 旧值, 新值)
    filtered, bad, fixes = F._guard_overwrites(old, new)
    # 只抓到第 1 根那一处（第二根没改、第三根被 iloc[:-1] 排除）
    assert len(bad) == 1, f"应抓到 1 处异常，得到 {len(bad)}"
    assert bad[0][1] == "close", f"应报 close，得到 {bad[0][1]}"
    # 3 根新数据里剔掉异常那根 -> 剩 2 根；这里证明保护是“丢弃”而不是只告警
    assert len(filtered) == 2, f"异常那根应被剔除，剩 {len(filtered)} 根新数据"

    # 再验一档：最近 3 天内的小幅修正要被采纳并记进 fixes（不再当异常拦掉）
    new2 = old.copy()
    new2.loc[1, "close"] = 2.2          # 第二根（近期）偏离 10% < 20% 上限
    filtered2, bad2, fixes2 = F._guard_overwrites(old, new2)
    assert not bad2, f"近期小幅修正不该算异常，得到 {bad2}"
    assert len(fixes2) == 1, f"应记 1 条修正，得到 {len(fixes2)}"

    return "已收盘 K 线突变会被拦下；近期小幅修正会被采纳并记录"


# ======================================================================
# v11：空单日线 MA99/120/180/365 止损层
# ======================================================================
@case
def test_日线MA划线():
    """v11 日线 MA 层：止损=开盘价上方最近(最低)那条，止盈=下方最近(最高)那条。"""
    from . import exit_plan as EP
    d = pd.DataFrame({
        "time": pd.to_datetime(["2024-01-01 08:00", "2024-01-02 08:00"]),
        "open": [25.0, 25.0], "high": [26.0, 26.0], "low": [24.0, 24.0], "close": [24.5, 24.5],
        "dma99": [10.0, 10.0], "dma120": [20.0, 20.0],
        "dma180": [30.0, 30.0], "dma365": [40.0, 40.0],
    })
    ln = EP._short_daily_lines(d, 1)
    assert ln["stop"] == {"price": 30.0, "period": 180}, ln["stop"]
    assert ln["tp"] == {"price": 20.0, "period": 120}, ln["tp"]
    return "止损/止盈各取开盘价两侧最近的一条"


@case
def test_空单日线止损层():
    """short_plan 把 v11 的日线 MA 止损放在 stops[0]（优先级最高）；不传 df1d 退回 v8 原规则。"""
    from . import exit_plan as EP
    n = 420
    t = pd.date_range("2023-01-01", periods=n, freq="D") + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
    close = [200.0 - i * 0.1 for i in range(n)]
    d1 = pd.DataFrame({"time": t,
                       "open": [c + 0.05 for c in close],
                       "high": [c + 1.0 for c in close],
                       "low": [c - 1.0 for c in close],
                       "close": close, "volume": [1.0] * n})
    row = pd.Series({"ma10": 165.0, "ma21": 166.0, "ma99": 170.0,
                     "ma120": 172.0, "ma180": 175.0, "ma365": 178.0})
    plan = EP.short_plan(row, 160.0, d1)
    assert plan["stops"][0]["rule"].startswith("日线"), plan["stops"][0]
    assert plan["source"] == "kong_backtest_contract11.py", plan["source"]
    plan0 = EP.short_plan(row, 160.0)          # 不传 df1d：退化成 v8 原规则
    assert plan0["stops"][0]["rule"].startswith("阳线"), plan0["stops"][0]
    return "日线 MA 止损置顶；不传 df1d 退回 v8 规则"


# ======================================================================
def main() -> int:
    """跑全部用例并汇总。"""
    # Windows 控制台默认 GBK，下面的 ✅/❌ 和中文会编码失败；
    # 老版本/重定向场景不支持 reconfigure，失败就保持原样
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    print("=" * 62)
    print("  离线自检（不联网、不写数据）")
    print("=" * 62)
    # 用例在导入阶段就跑完了，这里只是按定义顺序把结果打出来
    for ok, name, detail in _RESULTS:
        # 名字列左对齐 14 格，让后面的说明对齐成一列
        print(f"  {'✅' if ok else '❌'} {name:<14} {detail}")

    # `*_` 把中间字段全部吃掉，只留第一个（ok）
    n_bad = sum(1 for ok, *_ in _RESULTS if not ok)
    print("-" * 62)
    print(f"  {len(_RESULTS) - n_bad}/{len(_RESULTS)} 通过")
    # 有任何一条失败就返回 1，方便直接当门禁用
    return 1 if n_bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
