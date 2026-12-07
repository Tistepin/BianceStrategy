# -*- coding: utf-8 -*-
"""
每天 08:00 的主流程。

    1. 自检（代理 / 币安可达）
    2. 逐币：增量拉 1d -> 重建 3d
    3. 只对「今天 08:00 刚收完一根 3 日线」的币做开多/开空判定
    4. 出 CSV / MD / JSON / QQ 文本
    5. 推送（默认控制台+落盘，配好就是 QQ）

用法：
    python -m live.run_daily                      # 正常跑
    python -m live.run_daily --no-fetch           # 不联网，用本地数据重算
    python -m live.run_daily --asof 2026-12-05    # 指定日期复盘
    python -m live.run_daily --coins BTC,ETH      # 只跑几个币
    python -m live.run_daily --notify console+file+onebot
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback

import pandas as pd

# Windows 控制台默认 GBK，报告里带图标，统一转 UTF-8 输出
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from . import build, config as C, exit_plan, notify, report, rules_long, rules_short
from . import fetch as F
from . import symbols as SYM


# ======================================================================
# 日志
# ======================================================================
class Tee:
    """同时写 stdout 和日志文件。"""

    def __init__(self, path):
        """打开日志文件，同时保留内存副本。"""
        self.path = path
        self.buf = []
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(path, "w", encoding="utf-8")

    def __call__(self, msg: str = ""):
        """同时输出到终端和日志文件。"""
        print(msg)
        self.buf.append(msg)
        self.fh.write(msg + "\n")
        self.fh.flush()

    def close(self):
        """关闭日志文件句柄。"""
        self.fh.close()


# ======================================================================
# 单币处理
# ======================================================================
def process_coin(client, coin: str, now: pd.Timestamp, do_fetch: bool,
                 force_full: bool, log, write_data: bool = True,
                 use_local_1m: bool = False) -> dict:
    """单币全流程：拉日线 → 重建 3 日线 → 判状态 → 出信号。"""
    sym = C.coin_symbol(coin)
    try:
        # ---- 1. 日线 ----
        from . import local1m
        if use_local_1m:
            # 完全不联网：拿你本地的 1m 现场合成日线
            df1d = local1m.ensure_daily(coin, write=write_data, verbose=False)
        elif do_fetch:
            df1d = F.sync_daily(client, coin, force_full=force_full, verbose=False)
        else:
            df1d = F.load_daily(coin)
            if df1d.empty:      # 没有 1d 时，用本地 1m 兜底
                df1d = local1m.ensure_daily(coin, write=write_data, verbose=False)

        if df1d is None or df1d.empty:
            return {"coin": sym, "status": "empty", "error": "没有日线数据",
                    "long": {}, "short": {}, "ma": {}, "decision": "NONE"}

        # 当天的日线还没走完，不能参与 3 日线合成（否则最后一根会随分钟抖动）
        df1d = df1d[df1d["time"].dt.date < now.date()].reset_index(drop=True)
        if df1d.empty:
            return {"coin": sym, "status": "empty", "error": "没有完整日线",
                    "long": {}, "short": {}, "ma": {}, "decision": "NONE"}

        # ---- 2. 3 日线（历史复盘时只算不写，避免改写正式数据）----
        df3, _, hist = build.sync_3d(coin, df1d, verbose=False, write_back=write_data)
        if df3.empty or len(df3) < C.MIN_BARS_3D:
            return {"coin": sym, "status": "empty", "error": f"3日线只有 {len(df3)} 根，历史不足",
                    "long": {}, "short": {}, "ma": {}, "decision": "NONE",
                    "history_changes": hist}

        last_daily_date = pd.Timestamp(df1d["time"].iloc[-1]).date()
        st = build.bar_state(df3, last_daily_date, now)

        base = {
            "coin": sym,
            "status": st["status"],
            "bar_start": st["start"],
            "closed_at": st["closed_at"],
            "days_to_close": st["days_to_close"],
            "d1_last": last_daily_date,
            "close": float(df3["close"].iloc[st["idx"]]) if st["idx"] >= 0 else None,
            "chg_3d": None,
            "ma": {},
            "long": {},
            "short": {},
            "decision": "NONE",
            "history_changes": hist,
        }

        if st["idx"] < 0:
            return base

        row = df3.iloc[st["idx"]]
        base["chg_3d"] = float(row["close"] / row["open"] - 1) if row["open"] else None

        # 均线随时算（不换线的日子也要看，汇总数据里才有值）
        dl = rules_long.prepare(df3)
        ds = rules_short.prepare(df3)
        base["ma"] = {f"MA{p}": (None if pd.isna(dl[f"MA{p}"].iloc[st["idx"]])
                                 else float(dl[f"MA{p}"].iloc[st["idx"]]))
                      for p in rules_long.PL.LOOKBACK_MA}

        # 只有今天刚换线才做判定
        if st["status"] == "fresh":
            i = st["idx"]

            long_res = rules_long.evaluate(dl, i)
            base["long"] = {
                "ok": long_res["ok"],
                "reasons": long_res["reasons"],
                "blocked": long_res["blocked"],
            }

            # 空单：用信号 K 收盘价代理"下一根开盘价"过过滤链
            short_res = rules_short.evaluate(ds, i, open_price=float(ds["close"].iloc[i]))
            base["short"] = {
                "ok": short_res["ok"],
                "reason": short_res["reason"],
                "filters": short_res["filters"],
                "blocked": short_res["blocked"],
                "price_proxy": True,
            }

            base["decision"] = report.decide(base)

            # 出场参考
            if base["decision"] == "LONG":
                label, val = rules_long.stop_reference(df1d, base["close"])
                if val:
                    base["stop"] = {"label": label, "value": val,
                                    "dist": val / base["close"] - 1}
                p, v = rules_long.resistance_reference(dl.iloc[i])
                if v:
                    base["resistance"] = {"period": p, "value": v, "dist": v / base["close"] - 1}
            elif base["decision"] == "SHORT":
                p, v = rules_short.tp_reference(ds.iloc[i], base["close"])
                if v:
                    base["tp"] = {"period": p, "value": v, "dist": v / base["close"] - 1}

            # 平仓方案：完全复刻回测的退出规则（止盈均线 + 止损条件）
            try:
                if base["decision"] == "SHORT":
                    base["exit_plan"] = exit_plan.short_plan(ds.iloc[i], base["close"])
                elif base["decision"] == "LONG":
                    base["exit_plan"] = exit_plan.long_plan(dl.iloc[i], base["close"], df1d)
            except Exception as e:
                base["exit_plan_error"] = f"{type(e).__name__}: {e}"

        return base

    except Exception as e:
        log(f"  ❌ {sym} 失败：{type(e).__name__}: {e}")
        log("     " + traceback.format_exc().replace("\n", "\n     ")[-800:])
        return {"coin": sym, "status": "error", "error": f"{type(e).__name__}: {e}",
                "long": {}, "short": {}, "ma": {}, "decision": "NONE"}


def _write_status(path, data: dict) -> None:
    """写心跳文件，无论成功失败都留痕，供 live.status 读取。"""
    try:
        import json
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _prune_logs(keep: int = None) -> None:
    """日志太多会拖慢目录浏览，只保留最近 N 份。"""
    keep = keep or C.LOG_KEEP_RUNS
    try:
        files = sorted(C.LOG_DIR.glob("run_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        for f in files[keep:]:
            f.unlink(missing_ok=True)
    except Exception:
        pass


# ======================================================================
# 主流程
# ======================================================================
def main(argv=None) -> int:
    """解析参数、准备日志、调用 _run，并负责异常兜底（失败也发信）。"""
    ap = argparse.ArgumentParser(description="币安 3 日线信号 · 每日扫描")
    ap.add_argument("--coins", help="逗号分隔的币种，覆盖 SYMBOLS / COINS")
    ap.add_argument("--asof", help="把'现在'当成这个日期（YYYY-MM-DD 或完整时间），用于复盘；不会改写数据")
    ap.add_argument("--no-fetch", action="store_true", help="不联网，只用本地已有数据")
    ap.add_argument("--force-full", action="store_true", help="日线全量重拉")
    ap.add_argument("--from-1m", action="store_true",
                    help="不联网，用本地 1m 数据现场合成日线（离线兜底）")
    ap.add_argument("--notify", help="推送通道，如 console+file+onebot")
    ap.add_argument("--quiet", action="store_true", help="少打印")
    args = ap.parse_args(argv)

    t0 = time.time()

    # ---- 时间基准（显式用北京时间，不受本机时区影响）----
    today = pd.Timestamp(C.now_cn()).normalize()
    is_replay = False
    if args.asof:
        now = pd.Timestamp(pd.to_datetime(args.asof))
        if now.hour == 0 and now.minute == 0:
            now = now + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)   # 只给日期 -> 当天 08:00
        is_replay = now.normalize() < today
    else:
        now = pd.Timestamp(C.now_cn())
        # 万一被提前几秒触发（07:55~08:00），等过了 08:00 再取数，避免拿到"昨天那根"
        boundary = now.normalize() + pd.Timedelta(hours=C.TZ_OFFSET_HOURS)
        if boundary - pd.Timedelta(minutes=5) <= now < boundary:
            wait = (boundary - now).total_seconds() + 5
            print(f"距 08:00 还有 {wait:.0f}s，等待 K 线收盘…")
            time.sleep(wait)
            now = pd.Timestamp(C.now_cn())

    _prune_logs()
    log = Tee(C.LOG_DIR / f"run_{now:%Y-%m-%d_%H%M%S}.log")
    status_path = C.OUT_DIR / "last_run.json"
    _write_status(status_path, {"status": "running", "started": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
                                "asof": f"{now:%Y-%m-%d %H:%M}", "replay": is_replay})
    try:
        rc = _run(args, now, is_replay, t0, log)
        _write_status(status_path, {
            "status": "ok" if rc == 0 else "partial",
            "started": f"{now:%Y-%m-%d %H:%M:%S}",
            "finished": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
            "elapsed": round(time.time() - t0, 1),
            "returncode": rc,
            "replay": is_replay,
        })
        return rc
    except Exception as e:
        tb = traceback.format_exc()
        log(f"❌ 运行失败：{type(e).__name__}: {e}")
        log(tb[-1500:])
        _write_status(status_path, {
            "status": "failed",
            "started": f"{now:%Y-%m-%d %H:%M:%S}",
            "finished": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
            "error": f"{type(e).__name__}: {e}",
        })
        # 失败也要发出去 —— 否则你只会看到"没收到"，分不清是没信号还是挂了
        try:
            notify.send(f"【运行失败】币安3日线 {pd.Timestamp(C.now_cn()):%m-%d %H:%M}\n\n"
                        f"{type(e).__name__}: {e}\n\n{tb[-900:]}",
                        channels=C.NOTIFY_CHANNEL, subject="【失败】币安3日线信号")
        except Exception:
            pass
        return 2
    finally:
        log.close()


def _run(args, now: pd.Timestamp, is_replay: bool, t0: float, log) -> int:
    """主流程实体（日志已就绪后执行）。"""
    log(f"=== 币安 3 日线扫描 @ {now:%Y-%m-%d %H:%M:%S} ===")
    if is_replay:
        log("[模式] 历史复盘：只算不写，不会改动 3d 数据文件")

    arg_coins = ([c.strip().upper() for c in args.coins.split(",") if c.strip()]
                 if args.coins else None)
    coins, start_map, coins_src = SYM.active(arg_coins)
    # 去重保序
    seen = set()
    coins = [c for c in coins if not (c in seen or seen.add(c))]

    # SYMBOLS 里的起线日期生效（config.START_OVERRIDE 作为临时覆盖，优先级更高）
    C.START_OVERRIDE = {**start_map, **C.START_OVERRIDE}
    log(f"[清单] {coins_src}")
    log(f"[清单] {SYM.describe(coins, start_map)}")
    if arg_coins and start_map:
        extra = [c for c in arg_coins if c not in start_map]
        if extra:
            log(f"[清单] {extra} 不在 SYMBOLS 里，按「无数值起线」处理")
    if len(coins) < 3:
        log(f"[清单] ⚠️ 只扫到 {len(coins)} 个币，确认 SYMBOLS 是不是还有一大堆被注释掉了")

    # ---- 自检 ----
    client = None
    fetch_failed = False
    if args.from_1m:
        do_fetch = False
        log("[模式] --from-1m：完全不联网，用本地 1m 合成日线")
    elif not args.no_fetch:
        ok, msg, client = F.preflight()
        log(f"[自检] {msg}")
        if not ok:
            log("网络不通，改用本地数据继续（结果可能不是最新）")
            args.no_fetch = True
            do_fetch = False
            fetch_failed = True
        else:
            do_fetch = True
    else:
        do_fetch = False
        log("[自检] --no-fetch，跳过网络检查")

    # ---- 参数同步检查（防漂移）----
    try:
        from . import sync_params as SP
        if SP.main(["--check"]) != 0:
            log("[警告] 策略参数已与 live/params_*.py 不一致，信号可能不是最新规则！"
                " 跑 python -m live.sync_params 同步")
    except Exception as e:
        log(f"[警告] 参数同步检查失败：{e}")

    # ---- 逐币 ----
    log(f"扫描 {len(coins)} 个币种…")
    results = []
    for n, coin in enumerate(coins, 1):
        r = process_coin(client, coin, now, do_fetch, args.force_full, log,
                         write_data=not is_replay, use_local_1m=args.from_1m)
        results.append(r)
        if not args.quiet:
            mark = {"LONG": "🟢", "SHORT": "🔴", "CONFLICT": "🟡"}.get(r["decision"], "·")
            tag = {"fresh": "换线", "upcoming": "待换", "stale": "落后",
                   "empty": "空", "error": "错"}.get(r["status"], r["status"])
            extra = (f" {r['decision']}" if r["decision"] != "NONE" else "")
            log(f"  [{n:>2}/{len(coins)}] {mark} {r['coin']:<12} {tag}{extra}")

    # ---- 汇总 ----
    by = lambda s: [r for r in results if r["status"] == s]
    hist_total = sum(len(r.get("history_changes") or []) for r in results)
    hist_coins = [r["coin"] for r in results if r.get("history_changes")]
    for r in results:
        for t, col, ov, nv in (r.get("history_changes") or []):
            if col.startswith("起点"):
                log(f"  [历史变动] {r['coin']} {t:%Y-%m-%d} {col}：{ov:.0f} 根 → {nv:.0f} 根")
            else:
                log(f"  [历史变动] {r['coin']} {t:%Y-%m-%d} {col}: {ov:g} -> {nv:g}")

    d1_dates = [r["d1_last"] for r in results if r.get("d1_last")]
    # 真正"日线滞后"的判定：最后一根日线比昨天还旧（不能用换线状态判断，
    # 因为 00:00~08:00 之间"今天收盘"还没到，那是正常的 upcoming）
    today_d = now.date()
    lag_coins = [r["coin"] for r in results
                 if r.get("d1_last") and (today_d - r["d1_last"]).days > 1]
    meta = {
        "asof": now,
        "replay": is_replay,
        "proxy": F.route_desc() if do_fetch else "未联网（本地数据）",
        "n_total": len(results),
        "n_fresh": len(by("fresh")),
        "n_upcoming": len(by("upcoming")),
        "n_stale": len(by("stale")) + len(by("empty")) + len(by("error")),
        "elapsed": time.time() - t0,
        "coins": [r["coin"] for r in results],
        "fetch": do_fetch,
        "fetch_failed": fetch_failed,
        "history_changed": hist_total,
        "history_coins": hist_coins,
        "coins_src": coins_src,
        "d1_through": max(d1_dates).isoformat() if d1_dates else None,
        "n_lag": len(lag_coins),
        "lag_coins": lag_coins[:10],
    }

    print()
    print(report.render_console(results, meta))

    paths = report.save_all(results, meta)
    log("")
    log("产出：")
    for k, p in paths.items():
        log(f"  {k:<5} {p}")

    # ---- 推送 ----
    # QQ/控制台用短文本；邮件额外带一份 HTML 正文（含完整结果表）
    text = report.render_qq(results, meta)
    email_html = report.render_email_html(results, meta)
    for s in notify.send(text, channels=args.notify, html=email_html):
        log(f"[推送] {s}")

    n_err = len([r for r in results if r["status"] == "error"])
    if client is not None and getattr(client, "calls", 0):
        log(f"[权重] 本次 {client.calls} 次请求（1d K线每次约 1 权重）· "
            f"当前窗口峰值 {client.used_weight} / 2400")
    log(f"=== 完成，耗时 {time.time() - t0:.1f}s ===")
    return 0 if results and n_err < len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
