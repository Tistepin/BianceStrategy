# -*- coding: utf-8 -*-
"""
每天 08:00 的主流程。

    1. 自检（代理 / 币安可达）
    2. 逐币：增量拉 1d -> 重建 3d
    3. 只对「今天 08:00 刚收完一根 3 日线」的币做开多/开空判定
    4. 出 CSV / MD / JSON / QQ 文本
    5. 推送（默认控制台+落盘，配好就是 QQ）

读代码前先知道三个约定：

    · 时间基准：全程用 C.now_cn() 给的北京时间（naive datetime），不读本机时区。
      3 日线的时间口径是「UTC 日期 + 8 小时」，所以换线永远卡在北京时间 08:00。
    · 复盘（--asof）和实盘走的是同一条代码路径，只差两处：now 换成过去某个时点、
      且 write_data=False —— 只读已有 CSV 重算、绝不回写 3d 文件，
      所以复盘多少次都不会污染正式数据（幂等）。
    · 每次运行都会把进度写进 out/last_run.json 当心跳，live.status 只读这个文件；
      因此进程半路崩掉也能查出来"跑过、但失败了"，不会被误当成"还没到点"。

用法：
    python -m live.run_daily                      # 正常跑
    python -m live.run_daily --no-fetch           # 不联网，用本地数据重算
    python -m live.run_daily --asof 2026-12-05    # 指定日期复盘
    python -m live.run_daily --coins BTC,ETH      # 只跑几个币
    python -m live.run_daily --notify console+file+onebot
"""

# 让类型注解延迟求值（PEP 563）：下面 _review_positions 用了 pd.Timestamp | None
# 这种写法，在 Python 3.9 及以下直接求值会报错；加了这行就只是字符串，不执行。
from __future__ import annotations

import argparse
import sys
import time
import traceback

import pandas as pd

# Windows 控制台默认 GBK，日志里带图标（🟢🔴），直接 print 会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    # 被重定向到不支持 reconfigure 的流（IDE、被别的程序包住）时没有这个方法，
    # 这种情况说明对面自己负责编码，直接放过，不能让编码问题拖垮主流程
    pass

# 平铺导入各子模块：config 别名为 C，后面 C.OUT_DIR / C.now_cn() 都指它
from . import build, config as C, exit_plan, notify, report, rules_long, rules_short
from . import fetch as F
from . import symbols as SYM


# ======================================================================
# 日志
# ======================================================================
class Tee:
    """
    同时写 stdout 和日志文件。

    用「可调用对象」而不是普通函数，是为了让调用方写 log("…") 就行，
    而且构造时就把文件句柄打开 / 退出时 close()，整个运行期只开一次文件。
    """

    def __init__(self, path):
        """打开日志文件，同时保留内存副本。"""
        self.path = path
        # 内存里另存一份全量文本：目前没有别处消费，纯属留档，
        # 以后要在同一次运行里回看日志、或者把日志拼进消息，不用再读盘
        self.buf = []
        # parents=True 会自动补齐 live/logs 这类不存在的父目录；
        # exist_ok=True 表示目录已在就静默跳过（多次运行、并发运行都不会报错）
        path.parent.mkdir(parents=True, exist_ok=True)
        # 固定 utf-8：Windows 默认 GBK 写不了 emoji；"w" 覆盖写，
        # 因为文件名带了到秒的时间戳，每次运行本来就是新文件
        self.fh = open(path, "w", encoding="utf-8")

    def __call__(self, msg: str = ""):
        """同时输出到终端和日志文件。"""
        print(msg)
        self.buf.append(msg)
        self.fh.write(msg + "\n")
        # 立刻 flush：计划任务被强杀 / 断电时，缓冲区里没落盘的行就丢了，
        # 而排查"跑到一半没了"恰恰最需要最后几行
        self.fh.flush()

    def close(self):
        """关闭日志文件句柄。"""
        # 在 main() 的 finally 里调用，保证异常退出时也关得掉
        self.fh.close()


# ======================================================================
# 单币处理
# ======================================================================
def process_coin(client, coin: str, now: pd.Timestamp, do_fetch: bool,
                 force_full: bool, log, write_data: bool = True,
                 use_local_1m: bool = False) -> dict:
    """
    单币全流程：拉日线 → 重建 3 日线 → 判状态 → 出信号。

    返回的 dict 是"丑但稳"的契约：不管中间死在哪一步，都保证有 coin/status/
    long/short/ma/decision 这几个键，后面的 report / notify 才敢于直接下标取用。

    参数：
        now          —— 本次运行的"现在"（北京时间 naive）。--asof 复盘时是过去某个时点
        do_fetch     —— 走不走网络。False 时只读本地 CSV
        force_full   —— 日线全量重拉（怀疑本地数据被截断时才用）
        write_data   —— 是否回写 3d 文件。复盘传 False，保证只读、可反复执行
        use_local_1m —— 用本地 1m 数据现场合成日线，完全不联网的兜底
    """
    # 统一成 XXXUSDT 写进结果的 coin 字段（报告/对账/推送都用这个写法）；
    # 下面调 F.* 时仍传原始 coin，那些函数内部自己会归一化
    sym = C.coin_symbol(coin)
    try:
        # ---- 1. 日线 ----
        # 放在函数内 import：local1m 只在离线兜底时才用，顶层导入会连带它的依赖，
        # 正常联网跑时白白增加启动开销
        from . import local1m
        if use_local_1m:
            # 完全不联网：拿你本地的 1m 现场合成日线
            df1d = local1m.ensure_daily(coin, write=write_data, verbose=False)
        elif do_fetch:
            # 增量同步：从本地最后一根往前 2 天开始补（重叠一小段用来核验），
            # 只有 force_full 才从上市日全量重拉
            df1d = F.sync_daily(client, coin, force_full=force_full, verbose=False)
        else:
            df1d = F.load_daily(coin)
            if df1d.empty:      # 没有 1d 时，用本地 1m 兜底
                df1d = local1m.ensure_daily(coin, write=write_data, verbose=False)

        # 两种空都当"没数据"：None 是接口层拿不到，empty 是读了但 0 行。
        # 提前 return 是为了不走后面的 .dt 日期过滤 / iloc[-1] / 3 日线合成 ——
        # 空表走到那里只会抛 IndexError 或算出一堆无意义的空值
        if df1d is None or df1d.empty:
            return {"coin": sym, "status": "empty", "error": "没有日线数据",
                    "long": {}, "short": {}, "ma": {}, "decision": "NONE"}

        # 当天的日线还没走完，不能参与 3 日线合成（否则最后一根会随分钟抖动）
        # 这一行是布尔掩码：.dt.date 把时间列降成纯日期再和 now.date() 比，
        # 等价于"只留日期严格早于今天"的行；< 而不是 <=，所以今天那根被整根扔掉
        df1d = df1d[df1d["time"].dt.date < now.date()].reset_index(drop=True)
        # reset_index(drop=True)：过滤后旧索引会断档（0,2,5…），重排成 0..n-1 连续的
        # 位置下标，后面按 iloc 取数、按行号对齐都从 0 开始；drop=True 表示不把旧索引留成新列
        if df1d.empty:
            return {"coin": sym, "status": "empty", "error": "没有完整日线",
                    "long": {}, "short": {}, "ma": {}, "decision": "NONE"}

        # ---- 2. 3 日线（历史复盘时只算不写，避免改写正式数据）----
        # 第三个返回值 hist 是本次重建发现的历史改动明细
        # （已收盘 K 线的 OHLC 被改、或整段网格平移导致起点变化），用来发现上游数据被动过。
        # write_back=write_data 就是"复盘不落盘"的开关，保证复盘幂等
        df3, _, hist = build.sync_3d(coin, df1d, verbose=False, write_back=write_data)
        # 少于 MIN_BARS_3D 根时历史太短：长周期均线（MA365 要 365 根）还是 NaN，
        # 信号没意义，直接报"历史不足"，不要硬算出一堆空值
        if df3.empty or len(df3) < C.MIN_BARS_3D:
            return {"coin": sym, "status": "empty", "error": f"3日线只有 {len(df3)} 根，历史不足",
                    "long": {}, "short": {}, "ma": {}, "decision": "NONE",
                    "history_changes": hist}

        # iloc[-1] 取"位置上的最后一行"（不是按索引标签），得到最后一根完整日线的日期；
        # 再包一层 pd.Timestamp(...).date() 是为了拿纯 date 去和 now/3d 的日期比
        last_daily_date = pd.Timestamp(df1d["time"].iloc[-1]).date()
        # bar_state 判断现在这根 3 日线是 fresh(今天刚收) / upcoming(还在走) / stale；
        # 返回的 idx 是"最后一根"在 df3 里的行号，-1 表示表是空的、一根都没有
        st = build.bar_state(df3, last_daily_date, now)

        # 先把"面板通用字段"一次性摆好，后面无论有没有信号都原样返回。
        # 这样 report 侧不用写一堆 .get() 兜底，结构也稳定
        base = {
            "coin": sym,
            "status": st["status"],
            "bar_start": st["start"],
            "closed_at": st["closed_at"],
            "days_to_close": st["days_to_close"],
            "d1_last": last_daily_date,
            # 防御性判断：Python 负索引会把 -1 当"最后一行"，如果 idx 真的是 -1，
            # 直接 iloc 会静默取到最后一根（语义完全错），所以先挡住给 None。
            # 前面已排除空表，实际运行中这里 idx 恒 >= 0
            "close": float(df3["close"].iloc[st["idx"]]) if st["idx"] >= 0 else None,
            "chg_3d": None,
            "ma": {},
            "long": {},
            "short": {},
            "decision": "NONE",
            "history_changes": hist,
        }

        # 防御分支：idx=-1 的语义是"没有当前 bar"，此时只回通用字段、不判信号
        if st["idx"] < 0:
            return base

        # iloc[i] 取第 i 行（Series，字段可用 row["close"] 按名字取）
        row = df3.iloc[st["idx"]]
        # 3 日涨跌幅 = 收/开 - 1；分母用 `if row["open"] else None` 防 0 除，
        # 注意 NaN 是"真值"，这种行会算出 NaN（pandas 不会抛错），后面报告按 NaN 处理
        base["chg_3d"] = float(row["close"] / row["open"] - 1) if row["open"] else None

        # 均线随时算（不换线的日子也要看，汇总数据里才有值）
        # prepare 一次性把整张表的指标列算出来，后面按行读就行，不用每行重算
        dl = rules_long.prepare(df3)
        ds = rules_short.prepare(df3)
        # 字典推导式逐周期取 MA；pd.isna 必须先判 —— 前面不足周期的位置是 NaN，
        # 直接 float() 不会报错，但 NaN 不是合法 JSON 数值，前端 JSON.parse 会整个失败，
        # 所以这里显式换成 None
        base["ma"] = {f"MA{p}": (None if pd.isna(dl[f"MA{p}"].iloc[st["idx"]])
                                 else float(dl[f"MA{p}"].iloc[st["idx"]]))
                      for p in rules_long.PL.LOOKBACK_MA}

        # 只有今天刚换线才做判定
        # fresh = 恰好 08:00 收完一根 3 日线；其余状态（upcoming/stale）
        # 只是"盘中预览"，不产生开仓决策，避免同一根 K 线被反复报信号
        if st["status"] == "fresh":
            i = st["idx"]

            long_res = rules_long.evaluate(dl, i)
            # 这里只挑报告要用的三个键，不整个透传，避免把内部中间变量带进 JSON
            base["long"] = {
                "ok": long_res["ok"],
                "reasons": long_res["reasons"],
                "blocked": long_res["blocked"],
            }

            # 空单：用信号 K 收盘价代理"下一根开盘价"过过滤链
            # 因为真实开盘价要 3 天后才知道，此刻只能用收盘价预演，
            # 所以下面这个 price_proxy=True 是在明示"这条结论是代理价算的"
            short_res = rules_short.evaluate(ds, i, open_price=float(ds["close"].iloc[i]))
            base["short"] = {
                "ok": short_res["ok"],
                "reason": short_res["reason"],
                "filters": short_res["filters"],
                "blocked": short_res["blocked"],
                "price_proxy": True,
            }

            # 多空合并成最终决策（LONG / SHORT / CONFLICT / NONE）
            base["decision"] = report.decide(base)

            # 出场参考
            if base["decision"] == "LONG":
                # 止损参考：开仓价下方最近的日线 MA99/120/180/365（找不到就 None）
                label, val = rules_long.stop_reference(df1d, base["close"])
                if val:
                    # dist 是相对现价的百分比距离（负数=止损在现价下方），
                    # 用 val / close - 1 而不是 (close-val)/close，是为了直接带方向
                    base["stop"] = {"label": label, "value": val,
                                    "dist": val / base["close"] - 1}
                # 阻力位：3 日线上方最近的 MA99/120/180/365（以开盘价为基准量）
                p, v = rules_long.resistance_reference(dl.iloc[i])
                if v:
                    base["resistance"] = {"period": p, "value": v, "dist": v / base["close"] - 1}
            elif base["decision"] == "SHORT":
                # 空单止盈参考：跌到哪条均线附近就平（返回值可能是 None）
                p, v = rules_short.tp_reference(ds.iloc[i], base["close"])
                if v:
                    base["tp"] = {"period": p, "value": v, "dist": v / base["close"] - 1}

            # 平仓方案：完全复刻回测的退出规则（止盈均线 + 止损条件）
            # 单独 try/except：出场方案只是"附加信息"，算挂了也不能让整个币变成 error，
            # 所以把异常降级成 base["exit_plan_error"] 字段
            try:
                if base["decision"] == "SHORT":
                    base["exit_plan"] = exit_plan.short_plan(ds.iloc[i], base["close"])
                elif base["decision"] == "LONG":
                    base["exit_plan"] = exit_plan.long_plan(dl.iloc[i], base["close"], df1d)
            except Exception as e:
                # 带类名（KeyError/ZeroDivisionError…）比只留 message 好定位
                base["exit_plan_error"] = f"{type(e).__name__}: {e}"

        return base

    except Exception as e:
        # 单币级兜底：任何一个币炸掉都只影响它自己，其余币照常跑完。
        # 这里用返回 error 状态而不是重新抛出，是为了让报告里能看到"哪个币错了"
        log(f"  ❌ {sym} 失败：{type(e).__name__}: {e}")
        # 只留栈尾 800 字：日志别被一个长栈刷屏，末尾才是真正抛出的位置；
        # 把栈里每一行都缩进对齐，混在日志里也看得出层次
        log("     " + traceback.format_exc().replace("\n", "\n     ")[-800:])
        return {"coin": sym, "status": "error", "error": f"{type(e).__name__}: {e}",
                "long": {}, "short": {}, "ma": {}, "decision": "NONE"}


def _write_status(path, data: dict) -> None:
    """
    写心跳文件，无论成功失败都留痕，供 live.status 读取。

    同一个路径反复覆盖（先写 running、结束再写 ok/failed），
    所以 live.status 永远读到"最近一次运行"的结果，不会越堆越多。
    """
    try:
        # 函数内 import：这个模块只有写心跳才用得到，放顶层意义不大
        import json
        # parents=True 顺带建好 out/ 目录；exist_ok 保证重复运行不报"已存在"
        path.parent.mkdir(parents=True, exist_ok=True)
        # ensure_ascii=False 让中文原样落盘（否则会变成 \uXXXX，肉眼没法看）；
        # indent=2 方便你直接双击打开看
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        # 心跳只是辅助信息（盘满了/只读目录/被占用），
        # 绝不能让它把主流程打断，所以静默吞掉
        pass


def _prune_logs(keep: int = None) -> None:
    """
    日志太多会拖慢目录浏览，只保留最近 N 份。

    keep 传 None 时回落到 config 里的 LOG_KEEP_RUNS（默认 60 份）。
    注意 `keep or ...` 的边界：传 0 也会被当成 None 走默认值。
    """
    keep = keep or C.LOG_KEEP_RUNS
    try:
        # glob 只匹配 run_*.log，不会误删别的文件；
        # 按 mtime 倒序 = 新的在前，这样"保留前 keep 个"就是保留最新的
        files = sorted(C.LOG_DIR.glob("run_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        # 切片 [keep:] 拿到第 keep 个之后的所有文件（即最旧的那些）
        for f in files[keep:]:
            # missing_ok=True：并发跑两个实例时对方可能刚删过，避免 FileNotFoundError
            f.unlink(missing_ok=True)
    except Exception:
        # 目录不存在 / 权限不够都无所谓，清理失败不影响出信号
        pass


# ======================================================================
# 主流程
# ======================================================================
def _review_positions(asof: pd.Timestamp | None = None,
                      replay: bool = False) -> list[dict]:
    """
    复查「我的单子」里所有未平仓的持仓：按回测规则算它们现在的平仓条件。

    放在报告最上面，让你先看已有持仓该不该平，再看要不要开新仓。

    逐条持仓独立 try/except：某个币的 CSV 缺了/坏了，只让那一条带 error 字段返回，
    不影响其余持仓的复查结果。
    """
    # journal（我的单子）只有这里用，函数内 import 减少启动依赖
    from . import journal as J

    out = []
    try:
        # 只挑 status == "open" 的单子；已平的再复查没有意义。
        # .get("status") 而不是 ["status"]：老记录可能没有这个字段，缺了就跳过
        trades = [t for t in J.load()["trades"] if t.get("status") == "open"]
    except Exception:
        # 单子文件不存在/格式坏掉都是正常的（第一次用），返回空列表即可
        return out

    for t in trades:
        coin = t.get("coin", "")

        # 复盘时跳过"那天还没开"的仓位：opened_at 是 "YYYY-MM-DD HH:MM" 定长字符串，
        # 可以直接字典序比较，不用解析成 datetime
        if asof is not None and t.get("opened_at"):
            try:
                if str(t["opened_at"])[:16] > asof.strftime("%Y-%m-%d %H:%M"):
                    continue
            except Exception:
                pass
        try:
            # 单子里存的是 BTCUSDT 这类符号，去掉后缀还原成 "BTC"，
            # 再用 paths_for 拼出 .../BTCUSDT/3d/BTCUSDT_futures_3d.csv。
            # 用 replace 而不是 removesuffix：这里的符号都是 XXXUSDT，
            # 币名中间不会出现 USDT 字样，所以不会误删
            base = coin.upper().replace("USDT", "")
            p3 = C.paths_for(base)["d3"]
            # 没有 3 日线文件就跳过（这个币可能还没跑过），
            # 注意是 continue 不是 break：后面别的持仓还要看
            if not p3.exists():
                continue
            d3 = pd.read_csv(p3)
            # CSV 里时间读出来是字符串，转成真正的 datetime 才能做加减/比较
            d3["time"] = pd.to_datetime(d3["time"])
            # 只有「历史复盘」才按日期截断；实盘要用最新一根（含正在走的那根），
            # 否则现价会和面板对不上
            if replay and asof is not None:
                # 一根 3 日线从 time 起、到 time+3 天收盘，所以"已收完"= 起点+3天 <= asof。
                # 这是布尔掩码，再用 .any() 兜一下：全被截掉时别把空表交给下游
                done = d3["time"] + pd.Timedelta(days=3) <= asof
                if done.any():
                    # 截断后索引断档，重排成 0..n-1，和其余地方读 CSV 后的处理保持一致
                    d3 = d3[done].reset_index(drop=True)

            df1d = None
            if t["side"] == "LONG":
                # 多单的止损/平仓规则要用日线（日线均线、日线低点等），所以额外读 1d；
                # 文件不在就给 None，由 exit_plan 内部决定怎么退化
                p1 = C.paths_for(base)["d1"]
                df1d = pd.read_csv(p1) if p1.exists() else None
                # iloc[-1] = 位置上的最后一行，即"最新一根"3 日线，用来算现在的平仓条件
                row = rules_long.prepare(d3).iloc[-1]
            else:
                row = rules_short.prepare(d3).iloc[-1]

            rev = exit_plan.review_position(t, row, df1d)
            out.append({"coin": coin, "trade": t, "review": rev})
        except Exception as e:
            # 单个持仓算不出来也要显示出来（带 error），否则你会以为"这单没同步上"
            out.append({"coin": coin, "trade": t, "error": f"{type(e).__name__}: {e}"})
    return out


def main(argv=None) -> int:
    """
    解析参数、准备日志、调用 _run，并负责异常兜底（失败也发信）。

    argv 默认 None 时会去读 sys.argv[1:]；显式传列表是留给测试/被别的脚本调用的。
    返回值就是进程退出码：0 = 有结果且不是全错，1 = 有币失败/一个都没扫到，2 = 整体崩了。
    """
    # description 会出现在 --help 第一行
    ap = argparse.ArgumentParser(description="币安 3 日线信号 · 每日扫描")
    # 所有参数都只影响本次运行，不写配置文件，保证可重复、可回看
    ap.add_argument("--coins", help="逗号分隔的币种，覆盖 SYMBOLS / COINS")
    # asof 只用于复盘：明确写日期时会被当成"那天 08:00 收盘之后"
    ap.add_argument("--asof", help="把'现在'当成这个日期（YYYY-MM-DD 或完整时间），用于复盘；不会改写数据")
    # store_true = 出现即为 True，不出现为 False（布尔开关，不需要跟值）
    ap.add_argument("--no-fetch", action="store_true", help="不联网，只用本地已有数据")
    ap.add_argument("--force-full", action="store_true", help="日线全量重拉")
    ap.add_argument("--from-1m", action="store_true",
                    help="不联网，用本地 1m 数据现场合成日线（离线兜底）")
    ap.add_argument("--notify", help="推送通道，如 console+file+onebot")
    ap.add_argument("--quiet", action="store_true", help="少打印")
    # 解析失败（比如 --asof 传了乱码）argparse 会自己打印用法并 sys.exit(2)，
    # 所以这里不用额外 try
    args = ap.parse_args(argv)

    # 计时起点：最后的 meta.elapsed / 日志里的耗时都是相对它算的
    t0 = time.time()

    # ---- 时间基准（显式用北京时间，不受本机时区影响）----
    # normalize() 把带时分秒的时间压到当天 00:00，后面只拿它做"哪一天"的比较
    today = pd.Timestamp(C.now_cn()).normalize()
    is_replay = False
    if args.asof:
        # pd.to_datetime 兼容 "2026-12-05" 和 "2026-12-05 08:30" 两种写法
        now = pd.Timestamp(pd.to_datetime(args.asof))
        # 只给了日期（时分秒都是 0）时，补到当天 08:00 —— 因为 K 线是 08:00 收盘，
        # 否则复盘 12-05 会拿到"12-04 那根还没收"的错状态。
        # 注意：如果你手写 "00:00" 想复盘中盘之前，也会被同样抬高到 08:00
        if now.hour == 0 and now.minute == 0:
            now = now + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)   # 只给日期 -> 当天 08:00
        # 比今天早就是复盘（只读不写）；等于今天则仍按实盘处理
        is_replay = now.normalize() < today
    else:
        now = pd.Timestamp(C.now_cn())
        # 万一被提前几秒触发（07:55~08:00），等过了 08:00 再取数，避免拿到"昨天那根"
        # boundary = 今天 00:00 + 8h = 今天 08:00，也就是换线时刻
        boundary = now.normalize() + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
        # 左闭右开地框出"提前 5 分钟"这个危险窗口：
        # 提前量最多容忍 5 分钟，再早就当手动运行直接跑，不干等
        if boundary - pd.Timedelta(minutes=5) <= now < boundary:
            # +5 秒余量：保证醒来时已经过 08:00:00，K 线接口确实换线了
            wait = (boundary - now).total_seconds() + 5
            print(f"距 08:00 还有 {wait:.0f}s，等待 K 线收盘…")
            time.sleep(wait)
            # 睡醒后必须重新取一次时间：日志文件名、心跳时间都以这个 now 为准，
            # 用的是旧值就会差几分钟
            now = pd.Timestamp(C.now_cn())

    # 先清理旧日志，再开本次的日志文件 —— 顺序反了会把正在写的这份也算进去
    _prune_logs()
    # 日志文件名用下划线分隔：Windows 文件名不允许冒号，不能直接套 %H:%M:%S
    log = Tee(C.LOG_DIR / f"run_{now:%Y-%m-%d_%H%M%S}.log")
    status_path = C.OUT_DIR / "last_run.json"
    # 先立"running"心跳：万一进程被强杀，至少能看出它开始过
    _write_status(status_path, {"status": "running", "started": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
                                "asof": f"{now:%Y-%m-%d %H:%M}", "replay": is_replay})
    try:
        # 真正的活都在 _run 里（日志已就绪后才进去，保证里面能放心 log）
        rc = _run(args, now, is_replay, t0, log)
        # 用最后的返回码区分"全部成功"和"部分成功"：
        # rc != 0 说明有币失败/全失败，但流程本身没崩，所以标 partial 而不是 failed
        _write_status(status_path, {
            "status": "ok" if rc == 0 else "partial",
            "started": f"{now:%Y-%m-%d %H:%M:%S}",
            # finished 用"现在"，而不是 now：实盘等了 5 分钟、跑了 3 分钟，
            # 两者本来就不同；复盘时这里刻意显示真实完成时间
            "finished": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
            "elapsed": round(time.time() - t0, 1),
            "returncode": rc,
            "replay": is_replay,
        })
        return rc
    except Exception as e:
        # 整条流程级兜底（_run 里没接住的异常）。这里必须再写一次心跳 + 外发，
        # 否则计划任务的窗口一闪就关，你根本不知道它崩了
        tb = traceback.format_exc()
        log(f"❌ 运行失败：{type(e).__name__}: {e}")
        # 只把栈尾 1500 字写进日志：长栈在中途刷屏没意义，末尾才是抛错点
        log(tb[-1500:])
        _write_status(status_path, {
            "status": "failed",
            "started": f"{now:%Y-%m-%d %H:%M:%S}",
            "finished": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
            "error": f"{type(e).__name__}: {e}",
        })
        # 失败也要发出去 —— 否则你只会看到"没收到"，分不清是没信号还是挂了
        try:
            # 崩溃时用配置里的默认通道发，不走 --notify：保证至少有一个固定出口，
            # 不会因为命令参数写错/没传而彻底静默
            notify.send(f"【运行失败】币安3日线 {pd.Timestamp(C.now_cn()):%m-%d %H:%M}\n\n"
                        f"{type(e).__name__}: {e}\n\n{tb[-900:]}",
                        channels=C.NOTIFY_CHANNEL, subject="【失败】币安3日线信号")
        except Exception:
            # 连推送都失败（没网/没配）就算了，下面照常返回失败码
            pass
        # 返回 2 而不是 1：1 留给"跑完了但部分币失败"，2 表示"根本没跑完"
        return 2
    finally:
        # 无论正常/异常都关文件句柄，避免 Windows 上文件被占用删不掉
        log.close()


def _run(args, now: pd.Timestamp, is_replay: bool, t0: float, log) -> int:
    """
    主流程实体（日志已就绪后执行）。

    刻意把"准备日志 + 兜底"留在 main()，这里只做业务：
    清单 → 自检 → 逐币 → 汇总 → 落盘 → 推送。
    """
    log(f"=== 币安 3 日线扫描 @ {now:%Y-%m-%d %H:%M:%S} ===")
    if is_replay:
        log("[模式] 历史复盘：只算不写，不会改动 3d 数据文件")

    # 逗号分隔的币种串：split 后逐项 strip 去空格、upper 统一大小写，
    # if c.strip() 顺手丢掉 "BTC,ETH," 尾逗号产生的空串；
    # args.coins 为 None 时保持 None（表示"没指定，用清单里的"），不能传空列表
    arg_coins = ([c.strip().upper() for c in args.coins.split(",") if c.strip()]
                 if args.coins else None)
    # 返回三件套：要扫的币、只有"写了日期"的起线表、来源说明（写日志用）
    coins, start_map, coins_src = SYM.active(arg_coins)
    # 去重保序
    # 这一行同时做了"查重 + 登记 + 过滤"：
    #   命中 -> `c in seen` 为真，整组 or 短路为真，not 之后为 False，该币被丢掉；
    #   没命中 -> 执行 seen.add(c)（返回值恒为 None），not None = True，该币保留，
    # 而且 add 本身已经把它登记进去了，所以不需要第二趟循环
    seen = set()
    coins = [c for c in coins if not (c in seen or seen.add(c))]

    # SYMBOLS 里的起线日期生效（config.START_OVERRIDE 作为临时覆盖，优先级更高）
    # `{**a, **b}`：同名键 b 覆盖 a，所以人工补钉压过 SYMBOLS；
    # 赋一个新 dict 而不是 .update()，避免直接改动 config 里的原对象
    C.START_OVERRIDE = {**start_map, **C.START_OVERRIDE}
    log(f"[清单] {coins_src}")
    log(f"[清单] {SYM.describe(coins, start_map)}")
    # start_map 只收"确实写了日期"的币，所以不在表里 ≠ 没有这个币，
    # 只是它没钉起线日、交给下游按「按年锚点」处理
    if arg_coins and start_map:
        extra = [c for c in arg_coins if c not in start_map]
        if extra:
            log(f"[清单] {extra} 不在 SYMBOLS 里，按「无数值起线」处理")
    # 少于 3 个多半是源文件里条目还注释着 —— 只是提醒，不阻断
    if len(coins) < 3:
        log(f"[清单] ⚠️ 只扫到 {len(coins)} 个币，确认 SYMBOLS 是不是还有一大堆被注释掉了")

    # ---- 收盘价定稿等待 ----
    # 计划任务在 08:00:00 触发，而 3 日线正好在 08:00:00 收盘。
    # 币安要过几秒才把最后一根 K 线的 close 定稿；抓太早会拿到"结算中"的价格，
    # 和 App 显示的对不上（实测差 0.03%，如 46887.7 vs 46903.5）。
    # 只在"联网 + 非复盘 + 刚过换线点"时等，平时手动跑不会白等。
    if not args.no_fetch and not args.from_1m and not is_replay:
        _settle = getattr(C, "FETCH_SETTLE_SECONDS", 0)
        if _settle > 0:
            _boundary = now.replace(hour=8, minute=0, second=0, microsecond=0)
            _delta = (now - _boundary).total_seconds()
            if 0 <= _delta < _settle:
                _wait = _settle - _delta
                log(f"[等待] 距 08:00 收盘点 {_delta:.0f}s，等 {_wait:.0f}s 让收盘价定稿")
                time.sleep(_wait)
                now = pd.Timestamp(C.now_cn())   # 等完刷新一下当前时间

    # ---- 自检 ----
    # 三个分支互斥，优先级：--from-1m > 联网 > --no-fetch。
    # client 先置 None：离线路径下 process_coin 不联网，也不需要它
    client = None
    fetch_failed = False
    if args.from_1m:
        # 最"离线"的模式：连 preflight 都不做，直接读本地 1m 合成
        do_fetch = False
        log("[模式] --from-1m：完全不联网，用本地 1m 合成日线")
    elif not args.no_fetch:
        # preflight 返回 (是否通, 说明, 客户端)；通了才拿得到 client
        ok, msg, client = F.preflight()
        log(f"[自检] {msg}")
        if not ok:
            # 网络不通不当作失败：降级为本地数据继续跑，尽量给出当天结果
            log("网络不通，改用本地数据继续（结果可能不是最新）")
            # 顺手把 args.no_fetch 也改成 True，让参数对象里的"离线"状态自洽；
            # 真正决定后面走哪条路的是下面的 do_fetch 变量
            args.no_fetch = True
            do_fetch = False
            fetch_failed = True
        else:
            do_fetch = True
    else:
        do_fetch = False
        log("[自检] --no-fetch，跳过网络检查")

    # ---- 参数同步检查（防漂移）----
    # 函数内 import：sync_params 会去读策略文件，只在需要时才加载
    try:
        from . import sync_params as SP
        # --check 只比对不写入；返回非 0 说明 live/params_*.py 已经和源策略不一致，
        # 此时算出来的信号是按旧参数来的
        if SP.main(["--check"]) != 0:
            log("[警告] 策略参数已与 live/params_*.py 不一致，信号可能不是最新规则！"
                " 跑 python -m live.sync_params 同步")
    except Exception as e:
        # 检查本身失败（源策略文件不在、语法错）只提醒，不能让当天扫描停摆
        log(f"[警告] 参数同步检查失败：{e}")

    # ---- 逐币 ----
    log(f"扫描 {len(coins)} 个币种…")
    results = []
    # enumerate(coins, 1)：计数器从 1 开始，只用于打印进度
    for n, coin in enumerate(coins, 1):
        # write_data=not is_replay：复盘一律不落盘，这是"复盘幂等"的关键；
        # 单币内部已有 try，所以这里不会因为一个币抛异常而中断整个循环
        r = process_coin(client, coin, now, do_fetch, args.force_full, log,
                         write_data=not is_replay, use_local_1m=args.from_1m)
        results.append(r)
        if not args.quiet:
            # 决策记号：dict.get 的第二个参数是"没命中就用的默认值"，NONE 显示成 ·，
            # 避免"没信号"被误看成异常状态
            mark = {"LONG": "🟢", "SHORT": "🔴", "CONFLICT": "🟡"}.get(r["decision"], "·")
            # 状态转中文；status 万一出现没映射的值，就原样打印，不会丢信息
            tag = {"fresh": "换线", "upcoming": "待换", "stale": "落后",
                   "empty": "空", "error": "错"}.get(r["status"], r["status"])
            # 有决策才追加，否则行尾会多一个没意义的 NONE
            extra = (f" {r['decision']}" if r["decision"] != "NONE" else "")
            # {n:>2} 右对齐两位，{r['coin']:<12} 左对齐补到 12 格，纯为了列队好看
            log(f"  [{n:>2}/{len(coins)}] {mark} {r['coin']:<12} {tag}{extra}")

    # ---- 汇总 ----
    # 小工具：按 status 筛结果，下面 n_fresh / n_stale 都用它，省得重复写推导式
    by = lambda s: [r for r in results if r["status"] == s]
    # `r.get(...) or []` 同时兜住两种空：键不存在（error/empty 返回没有这个键）
    # 和值为 None；少写一个就会在 sum/len 里抛 TypeError
    hist_total = sum(len(r.get("history_changes") or []) for r in results)
    hist_coins = [r["coin"] for r in results if r.get("history_changes")]
    for r in results:
        # 每个变动是 (时间, 列名, 旧值, 新值) 四元组，直接解包
        for t, col, ov, nv in (r.get("history_changes") or []):
            # 列名以「起点」开头的是锚点平移（build 里 insert 到最前面那条），
            # 它的"旧值/新值"其实是总根数，所以按整数格式化；其余是价格，用 :g 去掉多余 0
            if col.startswith("起点"):
                log(f"  [历史变动] {r['coin']} {t:%Y-%m-%d} {col}：{ov:.0f} 根 → {nv:.0f} 根")
            else:
                log(f"  [历史变动] {r['coin']} {t:%Y-%m-%d} {col}: {ov:g} -> {nv:g}")

    # d1_last 是 date 对象（不是 Timestamp）；error/empty 的结果没有这个键，要过滤掉
    d1_dates = [r["d1_last"] for r in results if r.get("d1_last")]
    # 真正"日线滞后"的判定：最后一根日线比昨天还旧（不能用换线状态判断，
    # 因为 00:00~08:00 之间"今天收盘"还没到，那是正常的 upcoming）
    today_d = now.date()
    # date - date 得到 timedelta，.days 是整数天差；> 1 而不是 >= 1，
    # 是因为"最后一根停在昨天"在 08:00 前完全正常（今天那根还没收）
    lag_coins = [r["coin"] for r in results
                 if r.get("d1_last") and (today_d - r["d1_last"]).days > 1]
    meta = {
        "asof": now,
        "replay": is_replay,
        # route_desc 说明这次走了代理还是直连；没联网时手动写死一句，
        # 免得 report 里显示"未探测"让人误会成探测失败
        "proxy": F.route_desc() if do_fetch else "未联网（本地数据）",
        "n_total": len(results),
        "n_fresh": len(by("fresh")),
        "n_upcoming": len(by("upcoming")),
        # stale（数据落后）/empty（没数据）/error（算错）三种都归进 n_stale ——
        # 在报告口径里它们都是"今天没有可用结论"，不需要分开统计
        "n_stale": len(by("stale")) + len(by("empty")) + len(by("error")),
        "elapsed": time.time() - t0,
        "coins": [r["coin"] for r in results],
        "fetch": do_fetch,
        "fetch_failed": fetch_failed,
        "history_changed": hist_total,
        "history_coins": hist_coins,
        "coins_src": coins_src,
        # 取所有币里最新的那一天当"日线数据到哪天"；空列表时 max() 会抛异常，所以先判空
        "d1_through": max(d1_dates).isoformat() if d1_dates else None,
        "n_lag": len(lag_coins),
        # 只留前 10 个：消息长度有上限，落后币太多时列全了反而看不清
        "lag_coins": lag_coins[:10],
        # 已有持仓的平仓复查（报告最上面展示）
        # 放在 meta 里传：这样 console/CSV/QQ/HTML 各渲染器都能拿到同一份
        "positions": _review_positions(now, replay=is_replay),
    }

    # 空一行再打报告，把上面的进度刷屏和正式结论隔开
    print()
    print(report.render_console(results, meta))

    # save_all 返回 {csv/md/json/qq: 文件路径}，文件名带上了 asof 日期；
    # 同名文件直接覆盖，所以同一天重跑不会堆出一堆副本
    paths = report.save_all(results, meta)
    log("")
    log("产出：")
    for k, p in paths.items():
        log(f"  {k:<5} {p}")

    # ---- 推送 ----
    # QQ/控制台用短文本；邮件额外带一份 HTML 正文（含完整结果表）
    text = report.render_qq(results, meta)
    email_html = report.render_email_html(results, meta)
    # send 返回"每个通道各自的发送结果"字符串列表，逐条落日志；
    # args.notify 为 None 时由 notify 内部回落到 config.NOTIFY_CHANNEL
    for s in notify.send(text, channels=args.notify, html=email_html):
        log(f"[推送] {s}")

    n_err = len([r for r in results if r["status"] == "error"])
    # 权重统计只对"真联网"有意义；client 可能为 None（离线/自检失败），
    # getattr 给个默认 0 是为了属性缺失时也不抛错
    if client is not None and getattr(client, "calls", 0):
        log(f"[权重] 本次 {client.calls} 次请求（1d K线每次约 1 权重）· "
            f"当前窗口峰值 {client.used_weight} / 2400")
    log(f"=== 完成，耗时 {time.time() - t0:.1f}s ===")
    # 退出码约定：有结果且不是"全军覆没"才算成功（0）；
    # 一个币都没扫到、或所有币都 error 时返回 1，交给计划任务/预警去报警
    return 0 if results and n_err < len(results) else 1


if __name__ == "__main__":
    # raise SystemExit(main()) 等价于 sys.exit(main())：把返回码原样变成进程退出码，
    # 计划任务 / 外层 bat 就是靠这个 0/1/2 判断这次到底成没成
    raise SystemExit(main())
