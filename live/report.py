# -*- coding: utf-8 -*-
"""
报告渲染：控制台 / Markdown / CSV / QQ 纯文本。

一份扫描结果同时出四种形态：
    out/scan_YYYY-MM-DD.csv    ← 全量指标（Excel 可开，就是你要的"汇总数据"）
    out/report_YYYY-MM-DD.md   ← 人看的详细版
    out/report_YYYY-MM-DD.json ← 程序/后续推送用
    QQ 纯文本                   ← 手机一屏能看完的结论
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import config as C

ICON = {"LONG": "🟢", "SHORT": "🔴", "NONE": "⚪", "CONFLICT": "🟡"}


# ======================================================================
# 数字格式化
# ======================================================================
def fmt_price(v) -> str:
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1000:
        return f"{v:,.1f}"
    if a >= 100:
        return f"{v:.2f}"
    if a >= 1:
        return f"{v:.3f}"
    if a >= 0.01:
        return f"{v:.5f}"
    return f"{v:.8f}".rstrip("0")


def fmt_pct(v, digits: int = 1) -> str:
    if v is None:
        return "—"
    return f"{v * 100:+.{digits}f}%"


# ======================================================================
# 单币结论
# ======================================================================
def decide(r: dict) -> str:
    lg = bool(r.get("long", {}).get("ok"))
    sh = bool(r.get("short", {}).get("ok"))
    if lg and sh:
        return "CONFLICT"
    if lg:
        return "LONG"
    if sh:
        return "SHORT"
    return "NONE"


# ======================================================================
# 控制台
# ======================================================================
def render_console(results: list[dict], meta: dict) -> str:
    lines = []
    lines.append("=" * 78)
    lines.append(f"  币安 3 日线信号扫描  |  {meta['asof']:%Y-%m-%d %H:%M}  |  通道 {meta['proxy']}")
    lines.append(f"  扫描 {meta['n_total']} 币 · 今日换线 {meta['n_fresh']} · "
                 f"待换线 {meta['n_upcoming']} · 数据落后 {meta['n_stale']} · 耗时 {meta['elapsed']:.1f}s")
    if meta.get("coins_src"):
        lines.append(f"  清单来源：{meta['coins_src']}")
    if meta.get("d1_through"):
        lines.append(f"  日线截至：{meta['d1_through']}（UTC 日界，北京 08:00 收盘）")
    if meta.get("replay"):
        lines.append("  模式：历史复盘（只算不写，未改动数据文件）")
    if meta.get("fetch_failed"):
        lines.append("  ⚠️ 网络异常，本次未更新数据（结论基于旧数据）")
    if meta.get("history_changed"):
        lines.append(f"  ⚠️ {len(meta.get('history_coins') or [])} 个币的历史 K 线被改动 "
                     f"{meta['history_changed']} 根（明细见日志，上一版已存 3d/_prev/）")
    lines.append("=" * 78)

    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    if act:
        lines.append("")
        lines.append("【该开吗】")
        for r in act:
            d = r["decision"]
            dname = {"LONG": "开多", "SHORT": "开空", "CONFLICT": "多空冲突·不做"}[d]
            lines.append("")
            lines.append(f"  {ICON[d]} {r['coin']:<11} {dname}   收盘 {fmt_price(r['close'])}")
            lines.append(f"     换线 {r['bar_start']:%m-%d %H:%M} -> {r['closed_at']:%m-%d %H:%M}")
            ma = r["ma"]
            lines.append(f"     MA10 {fmt_price(ma.get('MA10'))}  MA21 {fmt_price(ma.get('MA21'))}  "
                         f"MA99 {fmt_price(ma.get('MA99'))}  MA180 {fmt_price(ma.get('MA180'))}")
            if d == "LONG":
                for x in r["long"]["reasons"]:
                    lines.append(f"     理由: {x}")
                st = r.get("stop") or {}
                if st.get("value"):
                    lines.append(f"     止损参考: {st['label']} {fmt_price(st['value'])} "
                                 f"({fmt_pct(st['dist'])})")
                rs = r.get("resistance") or {}
                if rs.get("value"):
                    lines.append(f"     上方阻力: 3日线MA{rs['period']} {fmt_price(rs['value'])} "
                                 f"({fmt_pct(rs['dist'])})")
            elif d == "SHORT":
                lines.append(f"     理由: {r['short']['reason']}")
                if r["short"].get("filters"):
                    lines.append(f"     过滤: {' / '.join(r['short']['filters'])}")
                tp = r.get("tp") or {}
                if tp.get("value"):
                    lines.append(f"     止盈参考: 3日线MA{tp['period']} {fmt_price(tp['value'])} "
                                 f"({fmt_pct(tp['dist'])})")
            lines.append(f"     仓位: {C.LEVERAGE}x · 保证金 {C.POSITION_PCT * 100:.0f}%")

    fresh_none = [r for r in results if r["status"] == "fresh" and r["decision"] == "NONE"]
    if fresh_none:
        lines.append("")
        lines.append(f"【今日换线但不开 · {len(fresh_none)} 个】")
        for r in fresh_none:
            why = r["long"].get("blocked") or ""
            why2 = r["short"].get("blocked") or ""
            lines.append(f"  ⚪ {r['coin']:<11} 多:{why[:34]}")
            lines.append(f"     {'':<11} 空:{why2[:34]}")

    upcoming = [r for r in results if r["status"] == "upcoming"]
    if upcoming:
        lines.append("")
        lines.append(f"【今日不换线 · {len(upcoming)} 个】")
        nxts = [r["closed_at"] for r in upcoming if r.get("closed_at") is not None]
        if nxts:
            nxt = min(nxts)
            days = (nxt.normalize() - meta["asof"].normalize()).days
            when = "今天" if days == 0 else f"{days} 天后"
            lines.append(f"  下次换线 {nxt:%Y-%m-%d %H:%M}（{when}）")

    # 日线滞后：最后那根日线比昨天还旧
    lag = meta.get("n_lag") or 0
    if lag:
        lines.append("")
        lines.append(f"【⚠️ 日线滞后 · {lag} 个】最后一根日线比昨天还旧，"
                     f"稍后重跑或加 --force-full")

    stale = [r for r in results if r["status"] in ("stale", "empty")]
    if stale:
        lines.append("")
        lines.append(f"【⚠️ 数据落后 · {len(stale)} 个】")
        for r in stale:
            lines.append(f"  {r['coin']:<11} 最新 3 日线 {r.get('bar_start')}")

    err = [r for r in results if r.get("error")]
    if err:
        lines.append("")
        lines.append(f"【❌ 失败 · {len(err)} 个】")
        for r in err:
            lines.append(f"  {r['coin']:<11} {r['error']}")

    lines.append("")
    lines.append("=" * 78)
    return "\n".join(lines)


# ======================================================================
# QQ 纯文本（一屏看完，不超过 ~1500 字）
# ======================================================================
def render_qq(results: list[dict], meta: dict) -> str:
    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    lines = [f"【币安3日线 {meta['asof']:%m-%d %H:%M}】",
             f"扫 {meta['n_total']} 币 · 今日换线 {meta['n_fresh']} 个"]
    if meta.get("fetch_failed"):
        lines.insert(0, "⚠️ 网络异常，本次没更新数据，以下结论基于旧数据")

    if not act:
        lines.append("")
        lines.append("结论：今天没有该开的仓 😴")
        fresh_none = [r for r in results if r["status"] == "fresh"]
        if fresh_none:
            lines.append(f"（{len(fresh_none)} 个币今天换线，但都不满足入场条件）")
        up = [r for r in results if r["status"] == "upcoming" and r.get("closed_at") is not None]
        if up:
            nxt = min(r["closed_at"] for r in up)
            days = (nxt.normalize() - meta["asof"].normalize()).days
            when = "今天" if days == 0 else f"{days} 天后"
            lines.append(f"下次换线：{nxt:%m-%d %H:%M}（{when}）")
    else:
        for r in act[:C.MAX_ROWS_IN_MESSAGE]:
            d = r["decision"]
            head = {"LONG": "🟢 开多", "SHORT": "🔴 开空", "CONFLICT": "🟡 冲突不做"}[d]
            lines.append("")
            lines.append(f"{head} {r['coin']}")
            lines.append(f"现价 {fmt_price(r['close'])}")
            if d == "LONG":
                lines.append(f"理由 {r['long']['reasons'][0] if r['long']['reasons'] else ''}")
                st = r.get("stop") or {}
                if st.get("value"):
                    lines.append(f"止损 {st['label']} {fmt_price(st['value'])} ({fmt_pct(st['dist'])})")
                rs = r.get("resistance") or {}
                if rs.get("value"):
                    lines.append(f"目标 3日MA{rs['period']} {fmt_price(rs['value'])}")
            elif d == "SHORT":
                lines.append(f"理由 {r['short']['reason']}")
                tp = r.get("tp") or {}
                if tp.get("value"):
                    lines.append(f"目标 3日MA{tp['period']} {fmt_price(tp['value'])}")
                lines.append("⚠️ 回测口径是下一根开盘进场（+3天）")
            lines.append(f"仓位 {C.LEVERAGE}x/{C.POSITION_PCT * 100:.0f}%")

        rest = len(act) - C.MAX_ROWS_IN_MESSAGE
        if rest > 0:
            lines.append(f"……另有 {rest} 个信号，看完整报告")

    stale = [r for r in results if r["status"] in ("stale", "empty")]
    if stale:
        lines.append("")
        lines.append(f"⚠️ {len(stale)} 个币数据落后，未参与判定")

    lag = meta.get("n_lag") or 0
    if lag:
        lines.append("")
        lines.append(f"⚠️ {lag} 个币日线滞后（最后一根比昨天还旧），稍后重跑")

    if meta.get("history_changed"):
        lines.append("")
        lines.append(f"⚠️ 历史K线改动 {meta['history_changed']} 根，明细见日志")

    lines.append("")
    lines.append("（自动生成，不构成投资建议）")
    return "\n".join(lines)


# ======================================================================
# Markdown
# ======================================================================
def render_markdown(results: list[dict], meta: dict) -> str:
    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    md = [f"# 币安 3 日线信号 · {meta['asof']:%Y-%m-%d %H:%M}", ""]
    md.append(f"- 扫描：**{meta['n_total']}** 币种（今日换线 {meta['n_fresh']}，待换线 {meta['n_upcoming']}，"
              f"数据落后 {meta['n_stale']}）")
    md.append(f"- 数据源：Binance U 本位合约 1d K 线 → 3 日线（口径同 `1mGroupBy3Day3.py`）")
    md.append(f"- 通道：`{meta['proxy']}` · 耗时 {meta['elapsed']:.1f}s")
    if meta.get("d1_through"):
        md.append(f"- 日线截至：`{meta['d1_through']}`")
    if meta.get("replay"):
        md.append("- ⚠️ 本次为**历史复盘**，只算不写，未改动任何数据文件")
    md.append("")

    if act:
        md.append("## 结论")
        md.append("")
        for r in act:
            d = r["decision"]
            dname = {"LONG": "🟢 开多", "SHORT": "🔴 开空", "CONFLICT": "🟡 多空冲突（不做）"}[d]
            md.append(f"### {dname} · {r['coin']}")
            md.append("")
            md.append(f"- 收盘：`{fmt_price(r['close'])}`")
            md.append(f"- 本根 3 日线：`{r['bar_start']:%Y-%m-%d %H:%M}` → `{r['closed_at']:%Y-%m-%d %H:%M}`")
            m = r["ma"]
            md.append(f"- 均线：MA10 `{fmt_price(m.get('MA10'))}` · MA21 `{fmt_price(m.get('MA21'))}` · "
                      f"MA99 `{fmt_price(m.get('MA99'))}` · MA180 `{fmt_price(m.get('MA180'))}`")
            if d == "LONG":
                md.append(f"- 触发：{'；'.join(r['long']['reasons'])}")
                st = r.get("stop") or {}
                if st.get("value"):
                    md.append(f"- 止损参考：`{st['label']}` {fmt_price(st['value'])}（{fmt_pct(st['dist'])}）")
                rs = r.get("resistance") or {}
                if rs.get("value"):
                    md.append(f"- 上方阻力：3日线 MA{rs['period']} {fmt_price(rs['value'])}（{fmt_pct(rs['dist'])}）")
            elif d == "SHORT":
                md.append(f"- 触发：{r['short']['reason']}")
                if r["short"].get("filters"):
                    md.append(f"- 过滤：{' / '.join(r['short']['filters'])}")
                tp = r.get("tp") or {}
                if tp.get("value"):
                    md.append(f"- 止盈参考：3日线 MA{tp['period']} {fmt_price(tp['value'])}（{fmt_pct(tp['dist'])}）")
                md.append("- ⚠️ 回测口径：信号在收盘确认，**下一根 3 日线开盘**成交（即 3 天后）")
            md.append("")
    else:
        md.append("## 结论：今天没有该开的仓")
        md.append("")

    if results:
        md.append("## 全量明细")
        md.append("")
        md.append("| 币种 | 状态 | 收盘 | MA10 | MA21 | 多 | 空 | 结论 | 拦截原因 |")
        md.append("|---|---|---|---|---|---|---|---|---|")
        for r in results:
            if r.get("error"):
                md.append(f"| {r['coin']} | 失败 | — | — | — | — | — | — | {r['error'][:40]} |")
                continue
            m = r["ma"]
            lg = "✅" if r["long"].get("ok") else "—"
            sh = "✅" if r["short"].get("ok") else "—"
            why = r["long"].get("blocked") or r["short"].get("blocked") or ""
            st = STATUS_CN.get(r["status"], r["status"])
            if r["status"] == "upcoming":
                st = f"{r['days_to_close']}天后"
            md.append(f"| {r['coin']} | {st} | {fmt_price(r['close'])} | {fmt_price(m.get('MA10'))} | "
                      f"{fmt_price(m.get('MA21'))} | {lg} | {sh} | "
                      f"{DECISION_CN.get(r['decision'], r['decision'])} | {why[:40]} |")
        md.append("")

    return "\n".join(md)


STATUS_CN = {"fresh": "换线", "upcoming": "待换", "stale": "落后", "empty": "无数据", "error": "失败"}
DECISION_CN = {"LONG": "开多", "SHORT": "开空", "CONFLICT": "冲突", "NONE": "不开"}


# ======================================================================
# 数据汇总 CSV —— "我指定数据"
# ======================================================================
def results_to_frame(results: list[dict]) -> pd.DataFrame:
    rows = []
    for r in results:
        if r.get("error"):
            rows.append({"币种": r["coin"], "状态": "失败", "错误": r["error"]})
            continue
        m = r["ma"]
        row = {
            "币种": r["coin"],
            "状态": STATUS_CN.get(r["status"], r["status"]),
            "3日线起始": r["bar_start"].strftime("%Y-%m-%d %H:%M") if r.get("bar_start") is not None else "",
            "3日线收盘时刻": r["closed_at"].strftime("%Y-%m-%d %H:%M") if r.get("closed_at") is not None else "",
            "收盘": r["close"],
            "3日涨跌%": round(r["chg_3d"] * 100, 3) if r.get("chg_3d") is not None else None,
            "MA10": m.get("MA10"),
            "MA21": m.get("MA21"),
            "MA99": m.get("MA99"),
            "MA120": m.get("MA120"),
            "MA180": m.get("MA180"),
            "MA365": m.get("MA365"),
            "开多信号": bool(r["long"].get("ok")),
            "开多理由": "；".join(r["long"].get("reasons") or []) or (r["long"].get("blocked") or ""),
            "开空信号": bool(r["short"].get("ok")),
            "开空理由": r["short"].get("reason") or (r["short"].get("blocked") or ""),
            "结论": DECISION_CN.get(r["decision"], r["decision"]),
            "止损参考": r.get("stop", {}).get("value"),
            "止损均线": r.get("stop", {}).get("label"),
            "止盈参考": (r.get("resistance") or r.get("tp") or {}).get("value"),
        }
        rows.append(row)
    return pd.DataFrame(rows)


# ======================================================================
# 落地
# ======================================================================
def save_all(results: list[dict], meta: dict, tag: str | None = None) -> dict[str, Path]:
    tag = tag or f"{meta['asof']:%Y-%m-%d}"
    out = {
        "csv": C.OUT_DIR / f"scan_{tag}.csv",
        "md": C.OUT_DIR / f"report_{tag}.md",
        "json": C.OUT_DIR / f"report_{tag}.json",
        "qq": C.OUT_DIR / f"qq_{tag}.txt",
    }

    df = results_to_frame(results)
    df.to_csv(out["csv"], index=False, encoding="utf-8-sig")

    out["md"].write_text(render_markdown(results, meta), encoding="utf-8")

    payload = {
        "meta": {k: (str(v) if isinstance(v, (datetime, pd.Timestamp)) else v) for k, v in meta.items()},
        "results": [
            {k: (str(v) if isinstance(v, (datetime, pd.Timestamp)) else v) for k, v in r.items()}
            for r in results
        ],
    }
    out["json"].write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    out["qq"].write_text(render_qq(results, meta), encoding="utf-8")
    return out
