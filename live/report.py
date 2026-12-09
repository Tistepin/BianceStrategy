# -*- coding: utf-8 -*-
"""
报告渲染：控制台 / Markdown / CSV / QQ 纯文本。

一份扫描结果同时出四种形态：
    out/scan_YYYY-MM-DD.csv    ← 全量指标（Excel 可开，就是你要的"汇总数据"）
    out/report_YYYY-MM-DD.md   ← 人看的详细版
    out/report_YYYY-MM-DD.json ← 程序/后续推送用
    QQ 纯文本                   ← 手机一屏能看完的结论

读法：
    render_* 都是纯函数：只接收 results/meta、返回字符串，不读写文件；
    唯一落盘入口是 save_all()，同一天重跑会覆盖同名文件（幂等）。
"""

# 延迟求值注解（PEP 563）：`str | None` 这种写法在 3.10 以下直接求值会 TypeError，
# 加了这句，注解只当字符串保存，函数实际运行不受影响。
from __future__ import annotations

# JSON 产出用：把 meta/results 序列化后落盘，供后续程序读取。
import json
# 只用来从拦截原因里抠「上影 8.69%」这类百分比，不解析整段文本。
import re
# 只用于类型判断：datetime / pd.Timestamp 不能直接进 JSON，落盘前要转字符串。
from datetime import datetime
# 输出路径统一用 Path 的 / 运算符拼接，跨平台且不用手写反斜杠。
from pathlib import Path

# DataFrame 只用于 CSV 汇总；另外 pd.Timestamp 是 JSON 序列化前要识别的类型。
import pandas as pd

# 相对导入：本文件属于 live 包，config 里是 OUT_DIR / LEVERAGE 等运行参数。
from . import config as C

# 结论码 → 图标。key 必须与 decide() 的四种返回值一致，
# 调用方只对合法的 decision 取图标，所以这里不做兜底。
ICON = {"LONG": "🟢", "SHORT": "🔴", "NONE": "⚪", "CONFLICT": "🟡"}


# ======================================================================
# 数字格式化
# ======================================================================
def fmt_price(v) -> str:
    """价格按量级自动选小数位（大币 2 位、小币 8 位）。"""
    # None 只来自缺失字段（如新币没有 MA180），不能当 0，否则会画出假价格。
    if v is None:
        return "—"
    # 按绝对值分档：负价属于异常数据，也走同一套精度，不用额外分支。
    a = abs(v)
    # 千元以上：千分位 + 1 位小数，BTC 这类大数看着不刺眼。
    if a >= 1000:
        return f"{v:,.1f}"
    # 100~1000：2 位小数，足够分辨常见价位。
    if a >= 100:
        return f"{v:.2f}"
    # 1~100：3 位小数。
    if a >= 1:
        return f"{v:.3f}"
    # 0.01~1：5 位小数；小币粒度细，少一位就可能四舍五入成同一个数。
    if a >= 0.01:
        return f"{v:.5f}"
    # 更小的币给 8 位并去掉尾零；边界：v=0 会得到「0.」，当前行情不会出现 0 价。
    return f"{v:.8f}".rstrip("0")


def fmt_pct(v, digits: int = 1) -> str:
    """百分比，带正负号。"""
    # 缺失值显示破折号，避免和真实的 0.0% 混淆。
    if v is None:
        return "—"
    # 先乘 100 转百分比；+ 号强制带符号，涨是 +、跌自带 -；位数由调用方控制。
    return f"{v * 100:+.{digits}f}%"


# ======================================================================
# 单币结论
# ======================================================================
def decide(r: dict) -> str:
    """多空都成立记冲突，否则取成立的那个，都不成立记 NONE。"""
    # 两层 .get：long 字段可能整个缺失，也可能存在但里面没有 ok；bool() 把 numpy 布尔归一。
    lg = bool(r.get("long", {}).get("ok"))
    # 空头同理；包一层 bool 后，and / if 不会碰到 numpy.bool_ 的怪行为。
    sh = bool(r.get("short", {}).get("ok"))
    # 先判冲突：多空同时成立时宁可不做，不能二选一赌方向。
    if lg and sh:
        return "CONFLICT"
    # 只有多头成立。
    if lg:
        return "LONG"
    # 只有空头成立。
    if sh:
        return "SHORT"
    # 两边都不成立。
    return "NONE"


# ======================================================================
# 控制台
# ======================================================================
def _position_lines(meta: dict, compact: bool = False) -> list[str]:
    """已有持仓的平仓复查（报告最上面那块）。"""
    # 函数内导入：exit_plan 会连带加载 rules_long/rules_short，只有真有持仓时才值得付这个开销。
    from . import exit_plan as EP
    # positions 可能缺失或为 None；or [] 统一成可迭代的空列表。
    items = meta.get("positions") or []
    # 没有持仓直接返回空，调用方据此跳过整块，不占版面。
    if not items:
        return []
    # 返回「一行一个字符串」，缩进和标题由外层决定，控制台和邮件格式才能复用。
    out = []
    # 每笔持仓拆成 trade（开仓信息）+ review（按当前价复查的结果）。
    for it in items:
        # coin 缺失时用空串占位，避免 f-string 直接抛 KeyError。
        coin = it.get("coin", "")
        # trade 为 None 时用空字典兜底，后面 .get 才不会炸。
        t = it.get("trade") or {}
        # 单笔复查失败只影响这一笔，不能让整份报告失败。
        if it.get("error"):
            # 错误原文带出，方便定位是网络问题还是数据缺失。
            out.append(f"{coin}  复查失败：{it['error']}")
            # 跳过这笔后面的渲染。
            continue
        # 复查结果：close / triggered / hits / plan / pnl_pct。
        rev = it.get("review") or {}
        # 只有明确 SHORT 才显示空，其余（含缺失）按多处理。
        side = "空" if t.get("side") == "SHORT" else "多"
        # 一行讲清现状：开仓价 → 现价 → 浮动盈亏；pnl_pct 缺失时按 0 显示。
        head = (f"{coin}  {side}单  开 {fmt_price(t.get('entry'))} → "
                f"现 {fmt_price(rev.get('close'))}  "
                f"浮动 {rev.get('pnl_pct', 0) * 100:+.2f}%")
        # QQ 版只留一句结论 + 首个止盈位，控制一屏长度。
        if compact:
            # triggered 时把命中的平仓条件用「；」拼起来，否则只写「持有」。
            # 条件表达式太长，用续行符拆成两行，结果仍是单个字符串。
            state = ("⚠️该平：" + "；".join(rev.get("hits") or [])) if rev.get("triggered") \
                else "✅持有"
            # plan 里可能有多条止盈，手机只显示最近的第一条。
            tps = (rev.get("plan") or {}).get("tp") or []
            # 有目标写「MA周期 + 价格」，没有就明确写「无止盈位」，避免空白让人误解。
            tgt = f" · 目标 MA{tps[0]['period']} {fmt_price(tps[0]['price'])}" if tps else " · 无止盈位"
            # 拼成一行：现状 + 状态 + 目标。
            out.append(head + "  " + state + tgt)
        else:
            # 详细版先出头行。
            out.append(head)
            # render_review 的第 0 行是它自己的表头，语义与 head 重复，所以从 [1:] 开始。
            for ln in EP.render_review(coin, t, rev)[1:]:
                # 统一缩进两格，嵌进外层报告。
                out.append("  " + ln.strip())
    return out


def _exit_lines(plan: dict) -> list[str]:
    """把平仓方案渲染成文本行（实现在 live/exit_plan.py）。"""
    # 同一个函数内导入，避免顶部导入链过长。
    from . import exit_plan as EP
    # 渲染失败不能让整份报告挂掉：平仓方案只是附加信息，主结论缺了它也能看。
    try:
        # 正常路径：交给 exit_plan 统一格式，报告这边不重复实现。
        return EP.render(plan)
    # 字段缺失、类型不对等任何异常都降级成空列表，不向上冒泡。
    except Exception:
        # 返回空列表，调用方按「没有方案」渲染。
        return []


def render_console(results: list[dict], meta: dict) -> str:
    """终端报告：先结论（该开吗），再列每个币的拦截原因。"""
    # 按行收集再统一 join，避免几十次字符串相加。
    lines = []
    # 78 列是终端常见宽度，分隔线刚好不折行。
    lines.append("=" * 78)
    # asof 是 naive 北京时间（由 C.now_cn 生成），这里只格式化，不再做时区转换。
    lines.append(f"  币安 3 日线信号扫描  |  {meta['asof']:%Y-%m-%d %H:%M}  |  通道 {meta['proxy']}")
    # 一行给出四个计数；n_stale 在 run_daily 里已包含 empty/error。
    lines.append(f"  扫描 {meta['n_total']} 币 · 今日换线 {meta['n_fresh']} · "
                 f"待换线 {meta['n_upcoming']} · 数据落后 {meta['n_stale']} · 耗时 {meta['elapsed']:.1f}s")
    # 清单来源只在有值（例如自定义文件）时显示。
    if meta.get("coins_src"):
        lines.append(f"  清单来源：{meta['coins_src']}")
    # 日线截止日：解释「UTC 日界、北京 08:00 收盘」的换算口径。
    if meta.get("d1_through"):
        lines.append(f"  日线截至：{meta['d1_through']}（UTC 日界，北京 08:00 收盘）")
    # 复盘提示：只算不写，避免用户以为数据被更新。
    if meta.get("replay"):
        lines.append("  模式：历史复盘（只算不写，未改动数据文件）")
    # 网络失败但流程继续，用的是旧数据，必须显著标出来。
    if meta.get("fetch_failed"):
        lines.append("  ⚠️ 网络异常，本次未更新数据（结论基于旧数据）")
    # 历史 K 线被修正的告警；顺带说明上一版备份在 3d/_prev/。
    if meta.get("history_changed"):
        lines.append(f"  ⚠️ {len(meta.get('history_coins') or [])} 个币的历史 K 线被改动 "
                     f"{meta['history_changed']} 根（明细见日志，上一版已存 3d/_prev/）")
    lines.append("=" * 78)

    # 持仓检查放最前：先处理已有仓位，再考虑要不要开新仓。
    pos_lines = _position_lines(meta)
    # 有持仓才加标题和空行，没持仓完全不占版面。
    if pos_lines:
        lines.append("")
        # 标题里带笔数，方便和正文交叉核对。
        lines.append(f"【持仓检查 · {len(meta.get('positions') or [])} 笔】")
        for ln in pos_lines:
            lines.append("  " + ln)
        lines.append("")

    # 只挑需要动作的结论；NONE 留到后面「今日换线但不开」区展开。
    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    if act:
        lines.append("")
        # 标题用「该开吗」而不是「信号」，强调这是决策提示。
        lines.append("【该开吗】")
        # 每个信号一块：结论 → 换线时间 → 均线 → 理由/止损/止盈 → 仓位。
        for r in act:
            d = r["decision"]
            # 结论中文名；CONFLICT 明确写「不做」，不给人二选一的错觉。
            dname = {"LONG": "开多", "SHORT": "开空", "CONFLICT": "多空冲突·不做"}[d]
            lines.append("")
            # 币种列左对齐 11 列，保证多行之间币种列对得齐。
            lines.append(f"  {ICON[d]} {r['coin']:<11} {dname}   收盘 {fmt_price(r['close'])}")
            # bar_start 是本根 3 日线起点，closed_at 是收盘确认时刻（北京时间）。
            lines.append(f"     换线 {r['bar_start']:%m-%d %H:%M} -> {r['closed_at']:%m-%d %H:%M}")
            # 均线字典；缺列的币用 .get 取到 None，再交给 fmt_price 显示 —。
            ma = r["ma"]
            # 四条均线一行排开；MA120/365 不上控制台，避免行太宽。
            lines.append(f"     MA10 {fmt_price(ma.get('MA10'))}  MA21 {fmt_price(ma.get('MA21'))}  "
                         f"MA99 {fmt_price(ma.get('MA99'))}  MA180 {fmt_price(ma.get('MA180'))}")
            # 多头：理由可能多条（形态/均线/量能），逐条列。
            if d == "LONG":
                for x in r["long"]["reasons"]:
                    lines.append(f"     理由: {x}")
                # 止损参考可能不存在（例如只给形态不给止损位）。
                st = r.get("stop") or {}
                # value 为 None 或 0 都不显示，0 价没有参考意义。
                if st.get("value"):
                    # 标签 + 价格 + 距离百分比；dist 是相对开仓价的带符号比例。
                    lines.append(f"     止损参考: {st['label']} {fmt_price(st['value'])} "
                                 f"({fmt_pct(st['dist'])})")
                # 上方阻力只对多头有意义；空头看的是下方目标均线。
                rs = r.get("resistance") or {}
                # 没有可用均线时整行省略。
                if rs.get("value"):
                    lines.append(f"     上方阻力: 3日线MA{rs['period']} {fmt_price(rs['value'])} "
                                 f"({fmt_pct(rs['dist'])})")
            # 空头：一条形态原因 + 可选过滤链 + 可选止盈。
            elif d == "SHORT":
                lines.append(f"     理由: {r['short']['reason']}")
                # filters 是信号成立后还要过的关卡，被拦下的原因也一并列出。
                if r["short"].get("filters"):
                    lines.append(f"     过滤: {' / '.join(r['short']['filters'])}")
                # tp 是旧版单目标字段；已有 exit_plan 时以方案为准，避免两个止盈数字打架。
                tp = r.get("tp") or {}
                # 只在没有平仓方案时回退到 tp。
                if tp.get("value") and not r.get("exit_plan"):
                    lines.append(f"     止盈参考: 3日线MA{tp['period']} {fmt_price(tp['value'])} "
                                 f"({fmt_pct(tp['dist'])})")
            # 新版权威方案（多止盈 + 多止损），优先级高于 stop/tp 单值。
            plan = r.get("exit_plan")
            # 有方案才加「平仓方案」标题。
            if plan:
                lines.append("     平仓方案:")
                # 方案本身是多行文本，再缩进 7 格嵌进信号块。
                for ln in _exit_lines(plan):
                    lines.append("       " + ln)
            # 杠杆/保证金比例来自 config，改参数不用改报告代码。
            lines.append(f"     仓位: {C.LEVERAGE}x · 保证金 {C.POSITION_PCT * 100:.0f}%")

    # 今天刚换线、但多空都没过的币：列出拦截原因，回答「为什么没开」。
    fresh_none = [r for r in results if r["status"] == "fresh" and r["decision"] == "NONE"]
    if fresh_none:
        lines.append("")
        lines.append(f"【今日换线但不开 · {len(fresh_none)} 个】")
        # 多空各一行：为什么多头不开 / 为什么空头不开。
        for r in fresh_none:
            # blocked 是第一条未通过的原因；空串或缺失都显示 —。
            why = r["long"].get("blocked") or "—"
            why2 = r["short"].get("blocked") or "—"
            # 不再截断：像「收盘距最低 8.69% ≥ 4%」这种，砍掉数字就失去意义了
            # 币种左对齐 11 列，两行原因都保持完整。
            lines.append(f"  ⚪ {r['coin']:<11} 多: {why}")
            # 第二行用 11 个空格占位，让「空:」与上一行「多:」对齐。
            lines.append(f"     {'':<11} 空: {why2}")

    # 今天不换线的币：只报最近一次换线时间，不逐个列。
    upcoming = [r for r in results if r["status"] == "upcoming"]
    if upcoming:
        lines.append("")
        lines.append(f"【今日不换线 · {len(upcoming)} 个】")
        # 过滤掉 closed_at 为 None 的，min() 才不会因为 None 报错。
        nxts = [r["closed_at"] for r in upcoming if r.get("closed_at") is not None]
        if nxts:
            # 取最早的下次收盘时刻。
            nxt = min(nxts)
            # normalize() 把时间截到 0 点再相减，避免「差 23 小时」被算成 0 天或 1 天。
            days = (nxt.normalize() - meta["asof"].normalize()).days
            # 0 天说「今天」，否则「N 天后」，比裸日期好读。
            when = "今天" if days == 0 else f"{days} 天后"
            # 绝对时间 + 相对天数一起给。
            lines.append(f"  下次换线 {nxt:%Y-%m-%d %H:%M}（{when}）")

    # 日线滞后：最后那根日线比昨天还旧
    # 与 stale 的区别：数据没缺，只是最后一根偏旧，所以单独统计、单独提示。
    lag = meta.get("n_lag") or 0
    if lag:
        lines.append("")
        # 建议重跑或 --force-full（跳过增量缓存、强制全量拉取）。
        lines.append(f"【⚠️ 日线滞后 · {lag} 个】最后一根日线比昨天还旧，"
                     f"稍后重跑或加 --force-full")

    # stale=数据落后，empty=没数据；两种都不参与判定。
    stale = [r for r in results if r["status"] in ("stale", "empty")]
    if stale:
        lines.append("")
        lines.append(f"【⚠️ 数据落后 · {len(stale)} 个】")
        # 只报最新 bar_start，让用户知道数据停在哪天。
        for r in stale:
            # bar_start 可能缺失，f-string 会显示 None，属于异常数据。
            lines.append(f"  {r['coin']:<11} 最新 3 日线 {r.get('bar_start')}")

    # 单币异常集中在最后，避免打断正文。
    err = [r for r in results if r.get("error")]
    if err:
        lines.append("")
        lines.append(f"【❌ 失败 · {len(err)} 个】")
        # 错误原文照搬，便于排查。
        for r in err:
            # 币种列同样左对齐 11 列。
            lines.append(f"  {r['coin']:<11} {r['error']}")

    # 收尾空行 + 分隔线，与控制台后续输出隔开。
    lines.append("")
    lines.append("=" * 78)
    return "\n".join(lines)


# ======================================================================
# QQ 纯文本（一屏看完，不超过 ~1500 字）
# ======================================================================
def render_qq(results: list[dict], meta: dict) -> str:
    """推送到手机/邮件的短文本；超长会被截断。"""
    # 短文本只展开有动作的信号；NONE 用一句话概括。
    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    # 标题 + 计数两行；asof 只到分钟，手机一行放得下。
    lines = [f"【币安3日线 {meta['asof']:%m-%d %H:%M}】",
             f"扫 {meta['n_total']} 币 · 今日换线 {meta['n_fresh']} 个"]
    # 网络失败插到最前面（insert(0)），标题也要让位，确保第一眼看到。
    if meta.get("fetch_failed"):
        lines.insert(0, "⚠️ 网络异常，本次没更新数据，以下结论基于旧数据")

    # 持仓用 compact 版：每笔只留一行。
    pos_compact = _position_lines(meta, compact=True)
    if pos_compact:
        lines.append("")
        lines.append("【持仓检查】")
        for ln in pos_compact:
            lines.append(ln)

    # 没有信号：给结论 + 换线数 + 下次换线，不留悬念。
    if not act:
        lines.append("")
        lines.append("结论：今天没有该开的仓 😴")
        # act 为空 ⇒ 今天换线的币必然都不满足入场条件，这里只报个数。
        fresh_none = [r for r in results if r["status"] == "fresh"]
        if fresh_none:
            lines.append(f"（{len(fresh_none)} 个币今天换线，但都不满足入场条件）")
        # 只保留有收盘时刻的，避免 min(None)。
        up = [r for r in results if r["status"] == "upcoming" and r.get("closed_at") is not None]
        if up:
            # 取最近一次换线。
            nxt = min(r["closed_at"] for r in up)
            # 同控制台：按日界 normalize 后再算天数。
            days = (nxt.normalize() - meta["asof"].normalize()).days
            when = "今天" if days == 0 else f"{days} 天后"
            lines.append(f"下次换线：{nxt:%m-%d %H:%M}（{when}）")
    else:
        # 只展开前 MAX_ROWS_IN_MESSAGE 个（默认 50），防止消息超长被截断。
        for r in act[:C.MAX_ROWS_IN_MESSAGE]:
            d = r["decision"]
            # 手机端用带色 emoji 区分方向。
            head = {"LONG": "🟢 开多", "SHORT": "🔴 开空", "CONFLICT": "🟡 冲突不做"}[d]
            lines.append("")
            lines.append(f"{head} {r['coin']}")
            lines.append(f"现价 {fmt_price(r['close'])}")
            if d == "LONG":
                # 只取第一条理由；reasons 为空时给空串，避免 IndexError。
                lines.append(f"理由 {r['long']['reasons'][0] if r['long']['reasons'] else ''}")
                # exit_plan 是权威方案；空字典兜底，后面 .get 才不会炸。
                plan = r.get("exit_plan") or {}
                # 首选止盈 = 列表第一个，也就是最近的目标均线。
                tps = plan.get("tp") or []
                if tps:
                    t0 = tps[0]
                    # dist 是相对开仓价的比例，×100 后带符号显示。
                    lines.append(f"止盈 MA{t0['period']} {fmt_price(t0['price'])}"
                                 f" ({t0['dist']*100:+.1f}%)")
                # 有方案但没有止盈位：明确写出来，别让人以为漏渲染。
                elif plan:
                    lines.append("止盈 无（上方没有目标均线）")
                # 没有 exit_plan 的旧结果，退回用 resistance 单字段。
                else:
                    rs = r.get("resistance") or {}
                    if rs.get("value"):
                        lines.append(f"目标 3日MA{rs['period']} {fmt_price(rs['value'])}")
                # 止损可能多条，手机只显示第一条规则。
                stops = plan.get("stops") or []
                if stops:
                    # rule 是文本规则（如「阳线收盘 > MA21×1.03」），不是价格；其余条数折叠。
                    lines.append(f"止损 {stops[0]['rule']}"
                                 + (f"（+{len(stops)-1} 条）" if len(stops) > 1 else ""))
                # 没有方案时退回 stop 单字段。
                else:
                    st = r.get("stop") or {}
                    if st.get("value"):
                        lines.append(f"止损 {st['label']} {fmt_price(st['value'])}"
                                     f" ({fmt_pct(st['dist'])})")
            elif d == "SHORT":
                # 空头只有一条形态原因。
                lines.append(f"理由 {r['short']['reason']}")
                # 同多头：优先用完整方案。
                plan = r.get("exit_plan") or {}
                tps = plan.get("tp") or []
                if tps:
                    t0 = tps[0]
                    lines.append(f"止盈 MA{t0['period']} {fmt_price(t0['price'])}"
                                 f" ({t0['dist']*100:+.1f}%)")
                # 空单没有均线止盈位很常见，说明只能等止损。
                elif plan:
                    lines.append("止盈 无（均线都在上方，只能等止损）")
                # 旧结果用 tp 字段兜底。
                else:
                    tp = r.get("tp") or {}
                    if tp.get("value"):
                        lines.append(f"目标 3日MA{tp['period']} {fmt_price(tp['value'])}")
                # 止损同样只显示第一条。
                stops = plan.get("stops") or []
                if stops:
                    lines.append(f"止损 {stops[0]['rule']}" + (f"（+{len(stops)-1} 条）" if len(stops) > 1 else ""))
                # 防误读：信号今天收盘确认，实际下一根开盘才成交，不是现价立刻进。
                lines.append("⚠️ 回测口径是下一根开盘进场（+3天）")
            # 仓位按 config 固定，只报杠杆和保证金比例。
            lines.append(f"仓位 {C.LEVERAGE}x/{C.POSITION_PCT * 100:.0f}%")

        # 超出上限的部分折叠成一行，引导去看完整报告。
        rest = len(act) - C.MAX_ROWS_IN_MESSAGE
        if rest > 0:
            lines.append(f"……另有 {rest} 个信号，看完整报告")

    # 数据落后的币不参与判定，单独提示，避免被当成「没信号」。
    stale = [r for r in results if r["status"] in ("stale", "empty")]
    if stale:
        lines.append("")
        lines.append(f"⚠️ {len(stale)} 个币数据落后，未参与判定")

    # 日线滞后与 stale 分开：数据没缺，只是最后一根偏旧。
    lag = meta.get("n_lag") or 0
    if lag:
        lines.append("")
        lines.append(f"⚠️ {lag} 个币日线滞后（最后一根比昨天还旧），稍后重跑")

    # 历史 K 线改动会影响回测可信度，给个告警。
    if meta.get("history_changed"):
        lines.append("")
        lines.append(f"⚠️ 历史K线改动 {meta['history_changed']} 根，明细见日志")

    # 固定免责声明，与正文用空行隔开。
    lines.append("")
    lines.append("（自动生成，不构成投资建议）")
    return "\n".join(lines)


# ======================================================================
# 拦截原因压缩成短标签（给表格和摘要用）
# ======================================================================
def short_reason(s: str) -> str:
    """把拦截原因压成 4~10 个字的分类标签，只用于「今日摘要」的计数。"""
    # 空串/None 直接返回空串，调用方用 `or "—"` 兜底。
    if not s:
        return ""
    # 统一转字符串，兼容非 str 输入。
    t = str(s)
    # 多头
    # 先判最基础的形态，形态不对后面都不用看。
    if "不是阳线" in t:
        # 固定短标签，统计时所有「不是阳线(开…收…)」都归到一起。
        return "非阳线"
    # 两个关键词同时命中才算这一类，避免误伤其他含「上影」的原因。
    if "上影" in t and "收得不够高" in t:
        # 从原文抠出具体百分比；格式对不上就退回固定文案。
        m = re.search(r"上影 ([\d.]+)%", t)
        # 保留数字：8% 和 12% 的上影严重程度完全不同。
        return f"上影{m.group(1)}%" if m else "上影过长"
    # 实体相对上影太短。
    if "力度不够" in t:
        return "实体弱于上影"
    # 收盘没站上 MA10/21。
    if "没站上均线" in t:
        return "未站上MA10/21"
    # 均线方向过滤。
    if "MA21 仍在向下" in t:
        return "MA21向下"
    # 开盘离均线太近，容易被一根影线扫损。
    if "贴脸" in t:
        return "均线贴脸"
    # 上方有均线压制。
    if "压制" in t:
        return "上方均线压制"
    # 开盘离均线太远，属于追高。
    if "不贴近均线" in t:
        return "开盘离均线远"
    # 数据缺列，无法判定。
    if "缺少" in t:
        return "缺均线列"
    # 空头
    # 空头同样先判形态：不是阴线就没有后续。
    if "不是阴线" in t:
        # 固定短标签。
        return "非阴线"
    # 下影比实体还长，说明下方有承接；对应开空的第一道闸。
    if "下影太长" in t:
        return "下影长于实体"
    # 收盘没落在最低附近，杀跌力度不够。
    if "没收到最低附近" in t:
        return "未收在最低附近"
    # 1A/1B/1C/1E 四类空头形态都不满足。
    if "不满足 1A" in t:
        return "无空头形态"
    # 离目标止盈均线太近，盈亏比不够。
    if "距止盈均线" in t:
        return "止盈空间不足"
    # 离 MA180 太远（已经跌了一大段，追空风险高）。
    if "MA180 下方" in t:
        return "离MA180太远"
    # 离 MA180 太近（空间不够）。
    if "MA180 仅" in t:
        return "离MA180太近"
    # 前一根阳线没有被完全吞没。
    if "前一根阳线未吞没" in t:
        return "前阳未吞没"
    # 前一根阴线的下影过长，下方有支撑。
    if "前一根阴线下影过长" in t:
        return "前阴下影过长"
    # 死叉发生得太久远，形态失效。
    if "死叉" in t:
        return "离死叉太远"
    # 兜底：截前 14 个字，避免超长原因撑破表格，同时保留主要信息。
    return t[:14]


def detail_reason(s: str) -> str:
    """
    表格里显示的拦截原因：保留完整说明和具体数字。

    只有「非阳线 / 非阴线」这种一眼就懂、且括号里只是重复开收盘价的，才简化；
    其余一律原文照搬——因为像「收盘距最低 8.69% ≥ 4%」这种，压成「未贴低」
    就看不出差多少了。
    """
    # 空值返回空串。
    if not s:
        return ""
    # 统一成字符串，后面才能 startswith。
    t = str(s)
    # 只简化两种一眼就懂的；用 startswith 而非 in，避免误伤复合原因。
    if t.startswith("不是阳线"):
        return "非阳线"
    if t.startswith("不是阴线"):
        return "非阴线"
    # 其余原文返回：数字是判断距离的关键（如 8.69% ≥ 4%），压掉就看不出差多少。
    return t


def _reason_counts(rows: list[dict], side: str) -> list[tuple[str, int]]:
    """按压缩后的标签统计，返回 [(标签, 次数)] 降序。"""
    # 函数内导入：很小的标准库，放这里让「只统计时才有开销」一目了然。
    from collections import Counter
    # Counter 累加标签出现次数，省掉手写 dict.setdefault。
    c = Counter()
    # side 是 long/short；对应字段可能缺失。
    for r in rows:
        # or {} 兜底 None，后面 .get 才安全。
        info = r.get(side) or {}
        # 通过的不看 blocked，统一归到「✅ 通过」。
        if info.get("ok"):
            # 这个标签也参与降序，会排在前面。
            c["✅ 通过"] += 1
        else:
            # 压缩成短标签；空串（没有原因）不计数。
            tag = short_reason(info.get("blocked") or "")
            if tag:
                c[tag] += 1
    # 次数降序；同次数时按首次出现顺序，输出稳定。
    return c.most_common()


# ======================================================================
# Markdown
# ======================================================================
def render_markdown(results: list[dict], meta: dict) -> str:
    """详细报告：今日摘要、形态命中、开仓信号、全量明细。"""
    # 先筛出有动作的结论，后面多处复用。
    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    # Markdown 行列表；标题后空一行再接正文。
    md = [f"# 币安 3 日线信号 · {meta['asof']:%Y-%m-%d %H:%M}", ""]
    # 扫描计数用括号补充，摘要保持一行。
    md.append(f"- 扫描：**{meta['n_total']}** 币种（今日换线 {meta['n_fresh']}，待换线 {meta['n_upcoming']}，"
              f"数据落后 {meta['n_stale']}）")
    # 注明口径与原始脚本同名，方便和回测对照。
    md.append(f"- 数据源：Binance U 本位合约 1d K 线 → 3 日线（口径同 `1mGroupBy3Day3.py`）")
    # proxy 是本次实际走的网络通道；耗时保留 1 位。
    md.append(f"- 通道：`{meta['proxy']}` · 耗时 {meta['elapsed']:.1f}s")
    # 日线截止日只在有数据时出现。
    if meta.get("d1_through"):
        md.append(f"- 日线截至：`{meta['d1_through']}`")
    # 复盘声明用粗体，避免被当成实盘新数据。
    if meta.get("replay"):
        md.append("- ⚠️ 本次为**历史复盘**，只算不写，未改动任何数据文件")
    md.append("")

    # 持仓检查依旧排在结论之前。
    pos_lines = _position_lines(meta)
    if pos_lines:
        md.append("## 持仓检查")
        # 标题和正文之间空行。
        md.append("")
        # 一句话交代阅读顺序。
        md.append("先看已有仓位该不该平，再看要不要开新仓。")
        md.append("")
        # 用代码块包住：控制台文本靠空格对齐，Markdown 正文会吃掉连续空格。
        md.append("```")
        for ln in pos_lines:
            md.append(ln)
        md.append("```")
        md.append("")

    # 结论区：每个信号一张卡片。
    if act:
        md.append("## 结论")
        md.append("")
        for r in act:
            d = r["decision"]
            # 标题带 emoji；CONFLICT 明确写「不做」。
            dname = {"LONG": "🟢 开多", "SHORT": "🔴 开空", "CONFLICT": "🟡 多空冲突（不做）"}[d]
            md.append(f"### {dname} · {r['coin']}")
            md.append("")
            # 数字用行内代码包住，复制时不会带格式。
            md.append(f"- 收盘：`{fmt_price(r['close'])}`")
            # 起止时间都给，说明信号是哪根 K 线确认的。
            md.append(f"- 本根 3 日线：`{r['bar_start']:%Y-%m-%d %H:%M}` → `{r['closed_at']:%Y-%m-%d %H:%M}`")
            # 均线字典；缺失列由 fmt_price 显示 —。
            m = r["ma"]
            md.append(f"- 均线：MA10 `{fmt_price(m.get('MA10'))}` · MA21 `{fmt_price(m.get('MA21'))}` · "
                      f"MA99 `{fmt_price(m.get('MA99'))}` · MA180 `{fmt_price(m.get('MA180'))}`")
            # 多头触发理由可能多条，用中文分号连成一句。
            if d == "LONG":
                # reasons 是列表，直接 join；空列表会得到空串。
                md.append(f"- 触发：{'；'.join(r['long']['reasons'])}")
                # 止损可选。
                st = r.get("stop") or {}
                if st.get("value"):
                    md.append(f"- 止损参考：`{st['label']}` {fmt_price(st['value'])}（{fmt_pct(st['dist'])}）")
                rs = r.get("resistance") or {}
                if rs.get("value"):
                    md.append(f"- 上方阻力：3日线 MA{rs['period']} {fmt_price(rs['value'])}（{fmt_pct(rs['dist'])}）")
            # 空头：原因 + 可选过滤链 + 可选止盈。
            elif d == "SHORT":
                # 空头 reason 是单个字符串。
                md.append(f"- 触发：{r['short']['reason']}")
                if r["short"].get("filters"):
                    md.append(f"- 过滤：{' / '.join(r['short']['filters'])}")
                tp = r.get("tp") or {}
                # 已有 exit_plan 时不再显示旧 tp，避免两个止盈数字打架。
                if tp.get("value") and not r.get("exit_plan"):
                    md.append(f"- 止盈参考：3日线 MA{tp['period']} {fmt_price(tp['value'])}（{fmt_pct(tp['dist'])}）")
                # 固定提示：信号收盘确认，实际下一根开盘才成交。
                md.append("- ⚠️ 回测口径：信号在收盘确认，**下一根 3 日线开盘**成交（即 3 天后）")

            # 平仓方案用代码块逐行原样展示。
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
    # 今日换线的全集，用于摘要和「被过滤」列表。
    fresh_rows = [r for r in results if r["status"] == "fresh"]
    # 没有信号也要给明确结论，不能只剩空表。
    if not act:
        md.append("## 结论：今天没有该开的仓")
        md.append("")

    # ---------- 今日摘要：拦截分布 ----------
    if fresh_rows:
        # 只有今天换线的币才计入；stale/upcoming 不参与。
        md.append("## 今日摘要")
        md.append("")
        # 分母是 fresh，不是 n_total。
        md.append(f"换线 **{len(fresh_rows)}** 个币，开仓 **{len(act)}** 个。")
        md.append("")
        # 多空分开统计，标签不会互相污染。
        for side, name in (("long", "多头"), ("short", "空头")):
            counts = _reason_counts(fresh_rows, side)
            if counts:
                # 标签用反引号包住，次数写 ×N，分隔符用 · 更清爽。
                md.append(f"**{name}**：" + " · ".join(f"`{k}` ×{v}" for k, v in counts))
                md.append("")

    # ---------- 形态命中但被过滤（最接近开仓的） ----------
    # 条件：形态原因非空（形态成立）且 ok 为假（后续过滤没过）。
    near = [r for r in fresh_rows
            if (r.get("short") or {}).get("reason") and not (r["short"] or {}).get("ok")]
    if near:
        md.append("## 形态命中但被过滤")
        md.append("")
        md.append("空头形态成立、但被后续过滤拦下（这部分最值得盯）：")
        md.append("")
        # 四列表格：币种/收盘/形态/被拦原因。
        md.append("| 币种 | 收盘 | 命中的形态 | 被拦原因 |")
        md.append("|---|---|---|---|")
        # 这里用 detail_reason 保留数字，表格宽一点没关系。
        for r in near:
            s = r["short"]
            # 原因可能为空，s.get 取不到时给空串。
            md.append(f"| {r['coin']} | {fmt_price(r['close'])} | {s.get('reason', '')} | {s.get('blocked') or '—'} |")
        md.append("")

    # ---------- 开仓信号 ----------
    if act:
        md.append("## 开仓信号")
        md.append("")
        # 与结论块结构相同；这里空头 tp 不再排除 exit_plan。
        for r in act:
            d = r["decision"]
            # 重复的方向中文名，邮件/报告各区块各自组装。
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
                # 旧字段兜底：没有 exit_plan 的结果用 tp 单值；有方案时也可能显示，属于历史结果兼容。
                if tp.get("value"):
                    md.append(f"- 止盈参考：3日线 MA{tp['period']} {fmt_price(tp['value'])}（{fmt_pct(tp['dist'])}）")
                md.append("- ⚠️ 回测口径：信号在收盘确认，**下一根 3 日线开盘**成交（即 3 天后）")
            md.append("")

    # ---------- 全量明细 ----------
    # 失败行也保留，避免某个币出问题就整行消失。
    if results:
        md.append("## 全量明细")
        md.append("")
        # 9 列固定顺序，与邮件表格保持一致。
        md.append("| 币种 | 状态 | 收盘 | 3日% | MA10 | MA21 | 结论 | 多头 | 空头 |")
        md.append("|---|---|---|---|---|---|---|---|---|")
        # 失败币走简化行，避免访问 r[ma] 抛 KeyError。
        for r in results:
            if r.get("error"):
                # 错误截 40 字符，防止一条堆栈把表格撑爆。
                md.append(f"| {r['coin']} | 失败 | — | — | — | — | — | — | {r['error'][:40]} |")
                continue
            # 正常结果：ma/long/short 在 run_daily 里保证存在。
            m = r["ma"]
            lg_info, sh_info = r["long"], r["short"]
            # 多头：通过就 ✅，否则用带数字的详细原因。
            lg = "✅ 开多" if lg_info.get("ok") else detail_reason(lg_info.get("blocked") or "")
            # 空头三态：通过 / 形态命中但被过滤 / 根本没形态。
            if sh_info.get("ok"):
                sh = "✅ 开空"
            elif sh_info.get("reason"):
                sh = f"命中·{detail_reason(sh_info.get('blocked') or '')}"
            else:
                sh = detail_reason(sh_info.get("blocked") or "")
            # 状态码转中文；未知状态原样显示。
            st = STATUS_CN.get(r["status"], r["status"])
            # 待换线的币用「N天后」替换状态，信息量更大。
            if r["status"] == "upcoming":
                st = f"{r['days_to_close']}天后"
            # chg_3d 可能为 None（新币/数据不足），显示 —。
            chg = "—" if r.get("chg_3d") is None else f"{r['chg_3d'] * 100:+.1f}"
            # 数值列统一过 fmt_price，结论/多空用中文映射。
            md.append(f"| {r['coin']} | {st} | {fmt_price(r['close'])} | {chg} | "
                      f"{fmt_price(m.get('MA10'))} | {fmt_price(m.get('MA21'))} | "
                      f"{DECISION_CN.get(r['decision'], r['decision'])} | {lg or '—'} | {sh or '—'} |")
        md.append("")

    # join 成整份 Markdown。
    return "\n".join(md)


# 状态码 → 中文；本文件三个渲染函数和 CSV 共用。定义在函数之后没关系：模块加载完才调用，运行时按全局名查找。
STATUS_CN = {"fresh": "换线", "upcoming": "待换", "stale": "落后", "empty": "无数据", "error": "失败"}
# 结论码 → 中文；CONFLICT 在表里写「冲突」，正文里写「不做」。
DECISION_CN = {"LONG": "开多", "SHORT": "开空", "CONFLICT": "冲突", "NONE": "不开"}


# ======================================================================
# 数据汇总 CSV —— "我指定数据"
# ======================================================================
def results_to_frame(results: list[dict]) -> pd.DataFrame:
    """把扫描结果摊平成 CSV 行，就是「汇总数据」。"""
    # 逐币摊平成 dict，再由 pandas 一次性转 DataFrame；列顺序就是插入顺序。
    rows = []
    # 失败行只留 3 个字段，其余列自然是 NaN（CSV 里为空）。
    for r in results:
        if r.get("error"):
            # 失败行也要落 CSV，否则汇总数和控制台对不上。
            rows.append({"币种": r["coin"], "状态": "失败", "错误": r["error"]})
            continue
        # 正常行的均线字典。
        m = r["ma"]
        # 多头理由是多条，用中文分号拼成一个单元格。
        long_why = "；".join(r["long"].get("reasons") or [])
        # 第一条未通过的原因；没有就空串。
        long_block = r["long"].get("blocked") or ""
        # 空头形态描述，只有形态成立才有。
        short_why = r["short"].get("reason") or ""
        # 空头被过滤的原因。
        short_block = r["short"].get("blocked") or ""
        # 字典插入顺序就是 CSV 列顺序，所以字段按想要的列序排。
        row = {
            "币种": r["coin"],
            "状态": STATUS_CN.get(r["status"], r["status"]),
            # 先判 None 再 strftime：None/NaT 直接格式化会抛异常。
            "3日线起始": r["bar_start"].strftime("%Y-%m-%d %H:%M") if r.get("bar_start") is not None else "",
            # 同上。
            "3日线收盘时刻": r["closed_at"].strftime("%Y-%m-%d %H:%M") if r.get("closed_at") is not None else "",
            "收盘": r["close"],
            # 比例转百分比并保留 3 位；None 保持 None，pandas 会写成空单元格。
            "3日涨跌%": round(r["chg_3d"] * 100, 3) if r.get("chg_3d") is not None else None,
            # 均线保留原始数值，CSV 还要能被后续脚本继续计算。
            "MA10": m.get("MA10"),
            "MA21": m.get("MA21"),
            "MA99": m.get("MA99"),
            "MA120": m.get("MA120"),
            "MA180": m.get("MA180"),
            "MA365": m.get("MA365"),
            # bool() 把 numpy 布尔/None 统一成 Python 布尔，CSV 里是 True/False。
            "开多信号": bool(r["long"].get("ok")),
            # 有理由给理由，没有给拦截原因，至少能看出为什么没开。
            "开多理由": long_why or long_block,
            "开空信号": bool(r["short"].get("ok")),
            # 命中形态但被过滤链拦下时，两段都要给 —— 只写形态会让人以为"该开却没开"
            "开空理由": (f"{short_why} → 被拦：{short_block}"
                        if short_why and short_block else short_why or short_block),
            # 结论转中文。
            "结论": DECISION_CN.get(r["decision"], r["decision"]),
            # stop / resistance / tp 是可选字段，用 .get 链兜底；缺失时得到 None。
            "止损参考": r.get("stop", {}).get("value"),
            "止损均线": r.get("stop", {}).get("label"),
            # 止盈可能是 resistance（多头）或 tp（空头），取先存在的那个。
            "止盈参考": (r.get("resistance") or r.get("tp") or {}).get("value"),
        }
        rows.append(row)
    # rows 为空时 DataFrame 没有列名，CSV 会是空文件；正常扫描至少有一个币，不会走到这条边界。
    return pd.DataFrame(rows)


# ======================================================================
# 邮件 HTML 正文（比 QQ 那条消息详细得多，带完整结果表）
# ======================================================================
def render_email_html(results: list[dict], meta: dict) -> str:
    """邮件正文：结论 + 今日摘要 + 形态命中 + 全量明细表。"""
    # 标准库 html 做转义；币种/原因里可能有 < > &，直接拼会破坏标签。别名 _h 让行内调用更短。
    import html as _h

    # 有动作的结论。
    act = [r for r in results if r["decision"] in ("LONG", "SHORT", "CONFLICT")]
    # 今天换线的全集，摘要用。
    fresh = [r for r in results if r["status"] == "fresh"]

    # 样式串复用：数字列右对齐、不换行，表格才整齐。
    css_td = "padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:right;white-space:nowrap"
    # 表头灰色加粗，下边框更粗。
    css_th = ("padding:6px 10px;border-bottom:2px solid #d1d5db;text-align:right;"
              "color:#6b7280;font-weight:600;white-space:nowrap")
    # 第一列（币种/名称）改成左对齐，其余列保持右对齐。
    css_first = "text-align:left"

    # 邮件客户端大多会剥掉 <style> 和外部 CSS，所以样式全部内联；
    # 这一段是三引号 f-string，里面直接嵌 meta；末尾的条件表达式控制「日线截至」半句是否出现。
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

    # ---- 持仓检查（放在结论上面）----
    # positions 可能缺失；or [] 同控制台。
    items = meta.get("positions") or []
    if items:
        # 持仓块：浅黄底 + 橙色左边框，提示「需要处理」。
        p.append('<h3 style="font-size:14px;margin:16px 0 8px">持仓检查</h3>')
        p.append('<div style="padding:10px 14px;background:#fffbeb;border-left:4px solid #f59e0b;'
                 'border-radius:6px;margin-bottom:16px;font-size:13px">')
        # 每笔两种分支：复查失败 / 正常。
        for it in items:
            # trade/review 都可能缺失，先 or {} 兜底。
            t = it.get("trade") or {}
            rev = it.get("review") or {}
            # 失败只显示币种和原因，不显示价格。
            if it.get("error"):
                p.append(f'<div>{_h.escape(it.get("coin",""))} 复查失败：'
                         f'{_h.escape(it["error"])}</div>')
                continue
            # 只有 SHORT 才显示空，其余按多。
            side = "空" if t.get("side") == "SHORT" else "多"
            # 币种和浮动盈亏加粗，手机上一眼能看到。
            p.append(f'<div style="margin-top:6px"><b>{_h.escape(it.get("coin",""))}</b> '
                     f'{side}单 · 开 {fmt_price(t.get("entry"))} → 现 '
                     f'{fmt_price(rev.get("close"))} · 浮动 '
                     f'<b>{rev.get("pnl_pct", 0) * 100:+.2f}%</b></div>')
            # 命中平仓条件：红色提示 + 逐条列出 hits。
            if rev.get("triggered"):
                # 每条 hit 单独转义，原因里的 & 不会破坏 HTML。
                p.append('<div style="color:#b91c1c">⚠️ 按回测规则该平了：'
                         + "；".join(_h.escape(x) for x in rev.get("hits") or []) + '</div>')
            # 未触发：绿色「继续持有」。
            else:
                p.append('<div style="color:#047857">✅ 还没触发平仓条件，继续持有</div>')
            # 目标止盈：邮件里精确到 2 位，比 QQ 更细。
            tps = (rev.get("plan") or {}).get("tp") or []
            if tps:
                p.append(f'<div style="color:#6b7280">目标 MA{tps[0]["period"]} '
                         f'{fmt_price(tps[0]["price"])}（{tps[0]["dist"]*100:+.2f}%）</div>')
            # 止损只显示第一条；price 可能没有（纯规则触发）。
            stops = (rev.get("plan") or {}).get("stops") or []
            if stops:
                # 有价格才拼价格段。
                sp = f' {fmt_price(stops[0]["price"])}' if stops[0].get("price") else ""
                p.append(f'<div style="color:#6b7280">止损 {_h.escape(stops[0]["rule"])}{sp}</div>')
        # 结束持仓块。
        p.append('</div>')

    # ---- 结论 ----
    # 结论块：绿色底；没有信号时走 else 的灰色块。
    if act:
        # 绿色左边框表示「有机会」。
        p.append('<div style="padding:12px 16px;background:#ecfdf5;border-left:4px solid #10b981;'
                 'border-radius:6px;margin-bottom:18px">')
        # 信号数量加粗。
        p.append(f'<b style="font-size:15px">今天有 {len(act)} 个信号</b><br>')
        for r in act:
            # 邮件用带 emoji 的完整方向词。
            d = {"LONG": "🟢 开多", "SHORT": "🔴 开空", "CONFLICT": "🟡 冲突不做"}[r["decision"]]
            p.append(f'<div style="margin-top:8px"><b>{_h.escape(r["coin"])}</b> {d} '
                     f'· 收盘 {fmt_price(r["close"])}')
            # 理由整段转义；多条用分号连接。
            if r["decision"] == "LONG" and r["long"].get("reasons"):
                p.append(f'<br><span style="color:#6b7280">{"；".join(r["long"]["reasons"])}</span>')
            # 空头 reason 单条，也要转义。
            if r["decision"] == "SHORT" and r["short"].get("reason"):
                p.append(f'<br><span style="color:#6b7280">{_h.escape(r["short"]["reason"])}</span>')

            # 平仓方案：邮件里必须带上，否则手机上根本看不到止盈位；
            # 手机上也没法打开完整报告，所以止盈/止损明细要直接展开。
            plan = r.get("exit_plan")
            if plan:
                p.append('<div style="margin-top:8px;padding:8px 12px;background:#fff;'
                         'border:1px solid #e5e7eb;border-radius:6px;font-size:13px">')
                p.append('<b>平仓方案</b>'
                         '<span style="color:#9ca3af;font-size:12px">'
                         '（复刻回测退出规则）</span><br>')
                # 最多列 4 个止盈，排版不失控。
                tps = plan.get("tp") or []
                if tps:
                    # 第一个标「首选」，与 exit_plan 的排序语义一致。
                    for k, t in enumerate(tps[:4]):
                        tag = ('<span style="color:#059669">← 首选（最先触及）</span>'
                               if k == 0 else "")
                        # 止盈序号从 1 开始，方便口头沟通。
                        p.append(f'<div>止盈{k+1}　MA{t["period"]} '
                                 f'<b>{fmt_price(t["price"])}</b>　'
                                 f'距开仓 {t["dist"]*100:+.2f}%　{tag}</div>')
                # 没有止盈位时解释原因（均线都在反方向），不是漏渲染。
                else:
                    p.append('<div style="color:#b45309">止盈　⚠️ 开仓价已在目标均线下方，'
                             '回测里这类空单没有均线止盈位，只能靠止损退出</div>')
                # 最多 6 条止损，超出截断。
                for k, st in enumerate((plan.get("stops") or [])[:6]):
                    # 有价格才显示；纯规则止损写「触发即平」。
                    price = (f'　参考 <b>{fmt_price(st["price"])}</b>'
                             if st.get("price") else '　触发即平')
                    # 规则文本转义。
                    p.append(f'<div style="color:#374151">止损{k+1}　'
                             f'{_h.escape(st["rule"])}{price}</div>')
                # 口径/来源用小字灰色，便于追溯。
                p.append(f'<div style="color:#9ca3af;font-size:12px;margin-top:4px">'
                         f'口径：{_h.escape(plan.get("tp_rule", ""))}<br>'
                         f'来源：{_h.escape(plan.get("source", ""))}</div>')
                p.append('</div>')
            # 结束单个信号块。
            p.append("</div>")
        # 结束结论块。
        p.append("</div>")
    else:
        p.append('<div style="padding:12px 16px;background:#f3f4f6;border-left:4px solid #9ca3af;'
                 'border-radius:6px;margin-bottom:18px">'
                 f'<b>今天没有该开的仓</b>（{len(fresh)} 个币换线，都不满足入场条件）</div>')

    # ---- 今日摘要 ----
    # 摘要表：两行（多头/空头），没有条目的方向跳过。
    if fresh:
        # 小标题。
        p.append('<h3 style="font-size:14px;margin:18px 0 8px">今日摘要</h3>')
        # 表格只用于对齐，不设边框。
        p.append('<table style="border-collapse:collapse;font-size:13px">')
        # 与 Markdown 摘要共用 short_reason 标签。
        for side, name in (("long", "多头"), ("short", "空头")):
            counts = _reason_counts(fresh, side)
            if not counts:
                continue
            # 标签转义；×N 是次数。
            txt = " · ".join(f"{_h.escape(k)} ×{v}" for k, v in counts)
            p.append(f'<tr><td style="padding:3px 12px 3px 0;color:#6b7280">{name}</td>'
                     f'<td style="padding:3px 0">{txt}</td></tr>')
        p.append("</table>")

    # ---- 形态命中但被过滤 ----
    # 与 Markdown 相同的筛选条件。
    near = [r for r in fresh
            if (r.get("short") or {}).get("reason") and not (r["short"] or {}).get("ok")]
    if near:
        # 小标题。
        p.append('<h3 style="font-size:14px;margin:20px 0 8px">形态命中但被过滤（最接近开仓）</h3>')
        p.append('<table style="border-collapse:collapse;font-size:13px;width:100%">')
        # 表头第一列左对齐，其余按 css_th。
        p.append(f'<tr><th style="{css_th};{css_first}">币种</th><th style="{css_th};{css_first}">形态</th>'
                 f'<th style="{css_th};{css_first}">被拦原因</th></tr>')
        # 币种/形态/被拦原因全部转义。
        for r in near:
            s = r["short"]
            p.append(f'<tr><td style="{css_td};{css_first}">{_h.escape(r["coin"])}</td>'
                     f'<td style="{css_td};{css_first}">{_h.escape(s.get("reason", ""))}</td>'
                     f'<td style="{css_td};{css_first}">{_h.escape(s.get("blocked") or "")}</td></tr>')
        p.append("</table>")

    # ---- 全量明细 ----
    # 表头之后逐币输出，失败行也不跳过。
    p.append('<h3 style="font-size:14px;margin:20px 0 8px">全量明细</h3>')
    # 明细表：9 列，第一列左对齐。
    p.append('<table style="border-collapse:collapse;font-size:12.5px;width:100%">')
    # 用生成器拼表头；第一列额外加左对齐。f-string 里嵌了条件表达式，内外引号要错开。
    p.append("<tr>"
             + "".join(f'<th style="{css_th}{";" + css_first if i == 0 else ""}">{c}</th>'
                       for i, c in enumerate(["币种", "状态", "收盘", "3日%", "MA10", "MA21",
                                              "结论", "多头", "空头"]))
             + "</tr>")
    # 失败行：colspan=8 让错误文本横跨其余 8 列。
    for r in results:
        if r.get("error"):
            # 错误截 60 字符，避免邮件被撑宽。
            p.append(f'<tr><td style="{css_td};{css_first}">{_h.escape(r["coin"])}</td>'
                     f'<td colspan="8" style="{css_td};{css_first};color:#b91c1c">'
                     f'{_h.escape(r["error"][:60])}</td></tr>')
            continue
        # 正常行：均线/结论/多空。
        m = r["ma"]
        # 中文结论用于显示和配色。
        dec = DECISION_CN.get(r["decision"], r["decision"])
        # 开多绿、开空红、其余灰；.get 给默认色。
        color = {"开多": "#059669", "开空": "#dc2626"}.get(dec, "#6b7280")
        # 多头通过显示 ✅，否则显示带数字的拦截原因。
        lg = "✅" if r["long"].get("ok") else detail_reason(r["long"].get("blocked") or "")
        # 空头三态与 Markdown 一致。
        if r["short"].get("ok"):
            sh = "✅"
        elif r["short"].get("reason"):
            sh = "命中·" + detail_reason(r["short"].get("blocked") or "")
        else:
            sh = detail_reason(r["short"].get("blocked") or "")
        # 3 日涨跌：None 显示 —。
        chg = "—" if r.get("chg_3d") is None else f"{r['chg_3d'] * 100:+.1f}"
        # 状态转中文。
        st = STATUS_CN.get(r["status"], r["status"])
        # 一行 9 个单元格；第一列左对齐。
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
    # 结束表格。
    p.append("</table>")
    # 页脚免责声明。
    p.append('<div style="margin-top:20px;color:#9ca3af;font-size:12px">'
             "自动生成，不构成投资建议。</div>")
    # 闭合容器/body/html。
    p.append("</div></body></html>")
    # join 成完整 HTML 字符串。
    return "\n".join(p)


# ======================================================================
# 落地
# ======================================================================
def save_all(results: list[dict], meta: dict, tag: str | None = None) -> dict[str, Path]:
    """
    写 csv/md/json/qq 四份产出，返回各文件路径。

    同名文件直接覆盖：同一天重复运行是幂等的；需要区分批次时由调用方传 tag。
    """
    # tag 允许调用方覆盖（如复盘用 asof 命名）；默认取 asof 的日期。
    tag = tag or f"{meta['asof']:%Y-%m-%d}"
    # 四份产出统一放 OUT_DIR；同一天重跑会覆盖同名文件，内容是幂等的。
    out = {
        "csv": C.OUT_DIR / f"scan_{tag}.csv",
        "md": C.OUT_DIR / f"report_{tag}.md",
        "json": C.OUT_DIR / f"report_{tag}.json",
        "qq": C.OUT_DIR / f"qq_{tag}.txt",
    }

    # 先转 DataFrame 再写 CSV，pandas 负责转义和列顺序。
    df = results_to_frame(results)
    # utf-8-sig 带 BOM，Excel 双击打开中文不乱码；index=False 不写行号。
    df.to_csv(out["csv"], index=False, encoding="utf-8-sig")

    # 文本直接覆盖写；内容只由 results/meta 决定，重复运行结果一致。
    out["md"].write_text(render_markdown(results, meta), encoding="utf-8")

    # JSON 是给程序和后续推送用的中间产物，保留原始结构。
    payload = {
        # datetime / Timestamp 不能直接 json.dumps，先转字符串；其余原样。
        # pd.Timestamp 是 datetime 子类，所以 isinstance 一次就能命中两种。
        "meta": {k: (str(v) if isinstance(v, (datetime, pd.Timestamp)) else v) for k, v in meta.items()},
        # 每个 result 同样处理；嵌套字段里的时间由 default=str 兜底。
        "results": [
            {k: (str(v) if isinstance(v, (datetime, pd.Timestamp)) else v) for k, v in r.items()}
            for r in results
        ],
    }
    # ensure_ascii=False 保留中文；indent=2 方便人看；default=str 兜底未知类型。
    out["json"].write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # QQ 文本单独落盘，notify 可直接读。
    out["qq"].write_text(render_qq(results, meta), encoding="utf-8")
    # 返回路径字典，调用方用它打印和推送。
    return out
