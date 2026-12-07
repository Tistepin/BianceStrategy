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
import re
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import config as C

ICON = {"LONG": "🟢", "SHORT": "🔴", "NONE": "⚪", "CONFLICT": "🟡"}


# ======================================================================
# 数字格式化
# ======================================================================
def fmt_price(v) -> str:
    """价格按量级自动选小数位（大币 2 位、小币 8 位）。"""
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
    """百分比，带正负号。"""
    if v is None:
        return "—"
    return f"{v * 100:+.{digits}f}%"


# ======================================================================
# 单币结论
# ======================================================================
def decide(r: dict) -> str:
    """多空都成立记冲突，否则取成立的那个，都不成立记 NONE。"""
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
def _exit_lines(plan: dict) -> list[str]:
    """把平仓方案渲染成文本行（实现在 live/exit_plan.py）。"""
    from . import exit_plan as EP
    try:
        return EP.render(plan)
    except Exception:
        return []


def render_console(results: list[dict], meta: dict) -> str:
    """终端报告：先结论（该开吗），再列每个币的拦截原因。"""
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
                if tp.get("value") and not r.get("exit_plan"):
                    lines.append(f"     止盈参考: 3日线MA{tp['period']} {fmt_price(tp['value'])} "
                                 f"({fmt_pct(tp['dist'])})")
            plan = r.get("exit_plan")
            if plan:
                lines.append("     平仓方案:")
                for ln in _exit_lines(plan):
                    lines.append("       " + ln)
            lines.append(f"     仓位: {C.LEVERAGE}x · 保证金 {C.POSITION_PCT * 100:.0f}%")

    fresh_none = [r for r in results if r["status"] == "fresh" and r["decision"] == "NONE"]
    if fresh_none:
        lines.append("")
        lines.append(f"【今日换线但不开 · {len(fresh_none)} 个】")
        for r in fresh_none:
            why = r["long"].get("blocked") or "—"
            why2 = r["short"].get("blocked") or "—"
            # 不再截断：像「收盘距最低 8.69% ≥ 4%」这种，砍掉数字就失去意义了
            lines.append(f"  ⚪ {r['coin']:<11} 多: {why}")
            lines.append(f"     {'':<11} 空: {why2}")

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
    """推送到手机/邮件的短文本；超长会被截断。"""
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
                plan = r.get("exit_plan") or {}
                tps = plan.get("tp") or []
                if tps:
                    t0 = tps[0]
                    lines.append(f"止盈 MA{t0['period']} {fmt_price(t0['price'])}"
                                 f" ({t0['dist']*100:+.1f}%)")
                elif plan:
                    lines.append("止盈 无（均线都在上方，只能等止损）")
                else:
                    tp = r.get("tp") or {}
                    if tp.get("value"):
                        lines.append(f"目标 3日MA{tp['period']} {fmt_price(tp['value'])}")
                stops = plan.get("stops") or []
                if stops:
                    lines.append(f"止损 {stops[0]['rule']}" + (f"（+{len(stops)-1} 条）" if len(stops) > 1 else ""))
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
# 拦截原因压缩成短标签（给表格和摘要用）
# ======================================================================
def short_reason(s: str) -> str:
    """把拦截原因压成 4~10 个字的分类标签，只用于「今日摘要」的计数。"""
    if not s:
        return ""
    t = str(s)
    # 多头
    if "不是阳线" in t:
        return "非阳线"
    if "上影" in t and "收得不够高" in t:
        m = re.search(r"上影 ([\d.]+)%", t)
        return f"上影{m.group(1)}%" if m else "上影过长"
    if "力度不够" in t:
        return "实体弱于上影"
    if "没站上均线" in t:
        return "未站上MA10/21"
    if "MA21 仍在向下" in t:
        return "MA21向下"
    if "贴脸" in t:
        return "均线贴脸"
    if "压制" in t:
        return "上方均线压制"
    if "不贴近均线" in t:
        return "开盘离均线远"
    if "缺少" in t:
        return "缺均线列"
    # 空头
    if "不是阴线" in t:
        return "非阴线"
    if "下影太长" in t:
        return "下影长于实体"
    if "没收到最低附近" in t:
        return "未收在最低附近"
    if "不满足 1A" in t:
        return "无空头形态"
    if "距止盈均线" in t:
        return "止盈空间不足"
    if "MA180 下方" in t:
        return "离MA180太远"
    if "MA180 仅" in t:
        return "离MA180太近"
    if "前一根阳线未吞没" in t:
        return "前阳未吞没"
    if "前一根阴线下影过长" in t:
        return "前阴下影过长"
    if "死叉" in t:
        return "离死叉太远"
    return t[:14]


def detail_reason(s: str) -> str:
    """
    表格里显示的拦截原因：保留完整说明和具体数字。

    只有「非阳线 / 非阴线」这种一眼就懂、且括号里只是重复开收盘价的，才简化；
    其余一律原文照搬——因为像「收盘距最低 8.69% ≥ 4%」这种，压成「未贴低」
    就看不出差多少了。
    """
    if not s:
        return ""
    t = str(s)
    if t.startswith("不是阳线"):
        return "非阳线"
    if t.startswith("不是阴线"):
        return "非阴线"
    return t


def _reason_counts(rows: list[dict], side: str) -> list[tuple[str, int]]:
    """按压缩后的标签统计，返回 [(标签, 次数)] 降序。"""
    from collections import Counter
    c = Counter()
    for r in rows:
        info = r.get(side) or {}
        if info.get("ok"):
            c["✅ 通过"] += 1
        else:
            tag = short_reason(info.get("blocked") or "")
            if tag:
                c[tag] += 1
    return c.most_common()


# ======================================================================
# Markdown
# ======================================================================
def render_markdown(results: list[dict], meta: dict) -> str:
    """详细报告：今日摘要、形态命中、开仓信号、全量明细。"""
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
                if tp.get("value") and not r.get("exit_plan"):
                    md.append(f"- 止盈参考：3日线 MA{tp['period']} {fmt_price(tp['value'])}（{fmt_pct(tp['dist'])}）")
                md.append("- ⚠️ 回测口径：信号在收盘确认，**下一根 3 日线开盘**成交（即 3 天后）")

            plan = r.get("exit_plan")
            if plan:
                md.append("")
                md.append("**平仓方案**（复刻回测退出规则）")
                md.append("")
                md.append("```")
                for ln in _exit_lines(plan):
                    md.append(ln)
                md.append("```")
            md.append("")
    fresh_rows = [r for r in results if r["status"] == "fresh"]
    if not act:
        md.append("## 结论：今天没有该开的仓")
        md.append("")

    # ---------- 今日摘要：拦截分布 ----------
    if fresh_rows:
        md.append("## 今日摘要")
        md.append("")
        md.append(f"换线 **{len(fresh_rows)}** 个币，开仓 **{len(act)}** 个。")
        md.append("")
        for side, name in (("long", "多头"), ("short", "空头")):
            counts = _reason_counts(fresh_rows, side)
            if counts:
                md.append(f"**{name}**：" + " · ".join(f"`{k}` ×{v}" for k, v in counts))
                md.append("")

    # ---------- 形态命中但被过滤（最接近开仓的） ----------
    near = [r for r in fresh_rows
            if (r.get("short") or {}).get("reason") and not (r["short"] or {}).get("ok")]
    if near:
        md.append("## 形态命中但被过滤")
        md.append("")
        md.append("空头形态成立、但被后续过滤拦下（这部分最值得盯）：")
        md.append("")
        md.append("| 币种 | 收盘 | 命中的形态 | 被拦原因 |")
        md.append("|---|---|---|---|")
        for r in near:
            s = r["short"]
            md.append(f"| {r['coin']} | {fmt_price(r['close'])} | {s.get('reason', '')} | {s.get('blocked') or '—'} |")
        md.append("")

    # ---------- 开仓信号 ----------
    if act:
        md.append("## 开仓信号")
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

    # ---------- 全量明细 ----------
    if results:
        md.append("## 全量明细")
        md.append("")
        md.append("| 币种 | 状态 | 收盘 | 3日% | MA10 | MA21 | 结论 | 多头 | 空头 |")
        md.append("|---|---|---|---|---|---|---|---|---|")
        for r in results:
            if r.get("error"):
                md.append(f"| {r['coin']} | 失败 | — | — | — | — | — | — | {r['error'][:40]} |")
                continue
            m = r["ma"]
            lg_info, sh_info = r["long"], r["short"]
            lg = "✅ 开多" if lg_info.get("ok") else detail_reason(lg_info.get("blocked") or "")
            if sh_info.get("ok"):
                sh = "✅ 开空"
            elif sh_info.get("reason"):
                sh = f"命中·{detail_reason(sh_info.get('blocked') or '')}"
            else:
                sh = detail_reason(sh_info.get("blocked") or "")
            st = STATUS_CN.get(r["status"], r["status"])
            if r["status"] == "upcoming":
                st = f"{r['days_to_close']}天后"
            chg = "—" if r.get("chg_3d") is None else f"{r['chg_3d'] * 100:+.1f}"
            md.append(f"| {r['coin']} | {st} | {fmt_price(r['close'])} | {chg} | "
                      f"{fmt_price(m.get('MA10'))} | {fmt_price(m.get('MA21'))} | "
                      f"{DECISION_CN.get(r['decision'], r['decision'])} | {lg or '—'} | {sh or '—'} |")
        md.append("")

    return "\n".join(md)


STATUS_CN = {"fresh": "换线", "upcoming": "待换", "stale": "落后", "empty": "无数据", "error": "失败"}
DECISION_CN = {"LONG": "开多", "SHORT": "开空", "CONFLICT": "冲突", "NONE": "不开"}


# ======================================================================
# 数据汇总 CSV —— "我指定数据"
# ======================================================================
def results_to_frame(results: list[dict]) -> pd.DataFrame:
    """把扫描结果摊平成 CSV 行，就是「汇总数据」。"""
    rows = []
    for r in results:
        if r.get("error"):
            rows.append({"币种": r["coin"], "状态": "失败", "错误": r["error"]})
            continue
        m = r["ma"]
        long_why = "；".join(r["long"].get("reasons") or [])
        long_block = r["long"].get("blocked") or ""
        short_why = r["short"].get("reason") or ""
        short_block = r["short"].get("blocked") or ""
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
            "开多理由": long_why or long_block,
            "开空信号": bool(r["short"].get("ok")),
            # 命中形态但被过滤链拦下时，两段都要给 —— 只写形态会让人以为"该开却没开"
            "开空理由": (f"{short_why} → 被拦：{short_block}"
                        if short_why and short_block else short_why or short_block),
            "结论": DECISION_CN.get(r["decision"], r["decision"]),
            "止损参考": r.get("stop", {}).get("value"),
            "止损均线": r.get("stop", {}).get("label"),
            "止盈参考": (r.get("resistance") or r.get("tp") or {}).get("value"),
        }
        rows.append(row)
    return pd.DataFrame(rows)


# ======================================================================
# 邮件 HTML 正文（比 QQ 那条消息详细得多，带完整结果表）
# ======================================================================
def render_email_html(results: list[dict], meta: dict) -> str:
    """邮件正文：结论 + 今日摘要 + 形态命中 + 全量明细表。"""
    import html as _h

    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    fresh = [r for r in results if r["status"] == "fresh"]

    css_td = "padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:right;white-space:nowrap"
    css_th = ("padding:6px 10px;border-bottom:2px solid #d1d5db;text-align:right;"
              "color:#6b7280;font-weight:600;white-space:nowrap")
    css_first = "text-align:left"

    p = [f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:18px;background:#f6f7f9;
             font:14px/1.7 -apple-system,'Microsoft YaHei',sans-serif;color:#111827">
<div style="max-width:900px;margin:0 auto;background:#fff;border-radius:10px;padding:22px 26px">

<h2 style="margin:0 0 4px;font-size:18px">币安 3 日线信号 · {meta['asof']:%Y-%m-%d %H:%M}</h2>
<div style="color:#6b7280;font-size:13px;margin-bottom:16px">
  扫描 {meta['n_total']} 币 · 今日换线 {meta['n_fresh']} · 待换线 {meta['n_upcoming']}
  · 数据落后 {meta['n_stale']} · 耗时 {meta['elapsed']:.1f}s
  {('· 日线截至 ' + meta['d1_through']) if meta.get('d1_through') else ''}
</div>"""]

    # ---- 结论 ----
    if act:
        p.append('<div style="padding:12px 16px;background:#ecfdf5;border-left:4px solid #10b981;'
                 'border-radius:6px;margin-bottom:18px">')
        p.append(f'<b style="font-size:15px">今天有 {len(act)} 个信号</b><br>')
        for r in act:
            d = {"LONG": "🟢 开多", "SHORT": "🔴 开空", "CONFLICT": "🟡 冲突不做"}[r["decision"]]
            p.append(f'<div style="margin-top:8px"><b>{_h.escape(r["coin"])}</b> {d} '
                     f'· 收盘 {fmt_price(r["close"])}')
            if r["decision"] == "LONG" and r["long"].get("reasons"):
                p.append(f'<br><span style="color:#6b7280">{"；".join(r["long"]["reasons"])}</span>')
            if r["decision"] == "SHORT" and r["short"].get("reason"):
                p.append(f'<br><span style="color:#6b7280">{_h.escape(r["short"]["reason"])}</span>')

            # 平仓方案：邮件里必须带上，否则手机上根本看不到止盈位
            plan = r.get("exit_plan")
            if plan:
                p.append('<div style="margin-top:8px;padding:8px 12px;background:#fff;'
                         'border:1px solid #e5e7eb;border-radius:6px;font-size:13px">')
                p.append('<b>平仓方案</b>'
                         '<span style="color:#9ca3af;font-size:12px">'
                         '（复刻回测退出规则）</span><br>')
                tps = plan.get("tp") or []
                if tps:
                    for k, t in enumerate(tps[:4]):
                        tag = ('<span style="color:#059669">← 首选（最先触及）</span>'
                               if k == 0 else "")
                        p.append(f'<div>止盈{k+1}　MA{t["period"]} '
                                 f'<b>{fmt_price(t["price"])}</b>　'
                                 f'距开仓 {t["dist"]*100:+.2f}%　{tag}</div>')
                else:
                    p.append('<div style="color:#b45309">止盈　⚠️ 开仓价已在目标均线下方，'
                             '回测里这类空单没有均线止盈位，只能靠止损退出</div>')
                for k, st in enumerate((plan.get("stops") or [])[:6]):
                    price = (f'　参考 <b>{fmt_price(st["price"])}</b>'
                             if st.get("price") else '　触发即平')
                    p.append(f'<div style="color:#374151">止损{k+1}　'
                             f'{_h.escape(st["rule"])}{price}</div>')
                p.append(f'<div style="color:#9ca3af;font-size:12px;margin-top:4px">'
                         f'口径：{_h.escape(plan.get("tp_rule", ""))}<br>'
                         f'来源：{_h.escape(plan.get("source", ""))}</div>')
                p.append('</div>')
            p.append("</div>")
        p.append("</div>")
    else:
        p.append('<div style="padding:12px 16px;background:#f3f4f6;border-left:4px solid #9ca3af;'
                 'border-radius:6px;margin-bottom:18px">'
                 f'<b>今天没有该开的仓</b>（{len(fresh)} 个币换线，都不满足入场条件）</div>')

    # ---- 今日摘要 ----
    if fresh:
        p.append('<h3 style="font-size:14px;margin:18px 0 8px">今日摘要</h3>')
        p.append('<table style="border-collapse:collapse;font-size:13px">')
        for side, name in (("long", "多头"), ("short", "空头")):
            counts = _reason_counts(fresh, side)
            if not counts:
                continue
            txt = " · ".join(f"{_h.escape(k)} ×{v}" for k, v in counts)
            p.append(f'<tr><td style="padding:3px 12px 3px 0;color:#6b7280">{name}</td>'
                     f'<td style="padding:3px 0">{txt}</td></tr>')
        p.append("</table>")

    # ---- 形态命中但被过滤 ----
    near = [r for r in fresh
            if (r.get("short") or {}).get("reason") and not (r["short"] or {}).get("ok")]
    if near:
        p.append('<h3 style="font-size:14px;margin:20px 0 8px">形态命中但被过滤（最接近开仓）</h3>')
        p.append('<table style="border-collapse:collapse;font-size:13px;width:100%">')
        p.append(f'<tr><th style="{css_th};{css_first}">币种</th><th style="{css_th};{css_first}">形态</th>'
                 f'<th style="{css_th};{css_first}">被拦原因</th></tr>')
        for r in near:
            s = r["short"]
            p.append(f'<tr><td style="{css_td};{css_first}">{_h.escape(r["coin"])}</td>'
                     f'<td style="{css_td};{css_first}">{_h.escape(s.get("reason", ""))}</td>'
                     f'<td style="{css_td};{css_first}">{_h.escape(s.get("blocked") or "")}</td></tr>')
        p.append("</table>")

    # ---- 全量明细 ----
    p.append('<h3 style="font-size:14px;margin:20px 0 8px">全量明细</h3>')
    p.append('<table style="border-collapse:collapse;font-size:12.5px;width:100%">')
    p.append("<tr>"
             + "".join(f'<th style="{css_th}{";" + css_first if i == 0 else ""}">{c}</th>'
                       for i, c in enumerate(["币种", "状态", "收盘", "3日%", "MA10", "MA21",
                                              "结论", "多头", "空头"]))
             + "</tr>")
    for r in results:
        if r.get("error"):
            p.append(f'<tr><td style="{css_td};{css_first}">{_h.escape(r["coin"])}</td>'
                     f'<td colspan="8" style="{css_td};{css_first};color:#b91c1c">'
                     f'{_h.escape(r["error"][:60])}</td></tr>')
            continue
        m = r["ma"]
        dec = DECISION_CN.get(r["decision"], r["decision"])
        color = {"开多": "#059669", "开空": "#dc2626"}.get(dec, "#6b7280")
        lg = "✅" if r["long"].get("ok") else detail_reason(r["long"].get("blocked") or "")
        if r["short"].get("ok"):
            sh = "✅"
        elif r["short"].get("reason"):
            sh = "命中·" + detail_reason(r["short"].get("blocked") or "")
        else:
            sh = detail_reason(r["short"].get("blocked") or "")
        chg = "—" if r.get("chg_3d") is None else f"{r['chg_3d'] * 100:+.1f}"
        st = STATUS_CN.get(r["status"], r["status"])
        p.append("<tr>"
                 f'<td style="{css_td};{css_first}">{_h.escape(r["coin"])}</td>'
                 f'<td style="{css_td};{css_first}">{st}</td>'
                 f'<td style="{css_td}">{fmt_price(r["close"])}</td>'
                 f'<td style="{css_td}">{chg}</td>'
                 f'<td style="{css_td}">{fmt_price(m.get("MA10"))}</td>'
                 f'<td style="{css_td}">{fmt_price(m.get("MA21"))}</td>'
                 f'<td style="{css_td};color:{color};font-weight:600">{dec}</td>'
                 f'<td style="{css_td};color:#6b7280">{_h.escape(lg or "—")}</td>'
                 f'<td style="{css_td};color:#6b7280">{_h.escape(sh or "—")}</td>'
                 "</tr>")
    p.append("</table>")
    p.append('<div style="margin-top:20px;color:#9ca3af;font-size:12px">'
             "自动生成，不构成投资建议。</div>")
    p.append("</div></body></html>")
    return "\n".join(p)


# ======================================================================
# 落地
# ======================================================================
def save_all(results: list[dict], meta: dict, tag: str | None = None) -> dict[str, Path]:
    """写 csv/md/json/qq 四份产出，返回各文件路径。"""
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
