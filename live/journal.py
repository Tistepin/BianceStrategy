# -*- coding: utf-8 -*-
"""
我的单子：手工记录实际开仓/平仓，算浮动盈亏和总览。

为什么单独一个模块：
    面板只是"看信号"，真正开没开、开多少、什么时候平的，只有你自己知道。
    这里把"实际持仓"落到一个 json 文件里，面板读它来算账。

存储：live/out/journal.json（纯文本，可直接备份/手改）

价格口径：
    浮动盈亏用该币最新一根 3 日线的收盘价（和信号系统同一份数据），
    不是实时盘口价 —— 所以它反映的是"按收盘价结算"的账面值。

几条隐含约定，改代码前先看一眼：
    · 一笔一个 dict，id 自增且删除后不回收，历史对不上时以 id 为准
    · 金额一律 USDT；qty 是"币的数量"，不是张数
    · 不含手续费和滑点：这里算的是理论盈亏，不是交易所账单
    · 单用户账本，没加锁；面板和命令行同时写，有极小概率互相覆盖
"""

import json
import os
import sys
from datetime import datetime

import pandas as pd

from . import config as C

# 用 pathlib 的 / 运算符拼路径：Windows 下自动用反斜杠，不需要手写路径分隔符
# 落点是 live/out/journal.json，和每日报告同目录
PATH = C.OUT_DIR / "journal.json"


# ----------------------------------------------------------------------
# 存取
# ----------------------------------------------------------------------
def _now() -> str:
    """
    当前北京时间，格式统一成 YYYY-MM-DD HH:MM。

    实现上直接取本机时间（datetime.now()），没有像 config.now_cn 那样显式 +8，
    所以前提是这台机器的时区就是北京时间。
    定长补零的字符串还有个副作用好处：后面排序可以直接按字符串比大小。
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def load() -> dict:
    """
    读 journal.json；不存在或损坏就返回空账本。

    三种"没有账本"的情况都归一到同一个空结构：
        文件不存在（第一次运行）
        文件读不出来（权限/被占用）
        json 解析失败（手改出语法错、或上次写到一半断电）
    这里故意吞掉异常而不是往上抛：面板宁可显示"还没有单子"，也不能整页崩。
    """
    if not PATH.exists():
        return {"next_id": 1, "trades": []}
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"next_id": 1, "trades": []}
    # setdefault：老版本文件缺字段时补默认值，但绝不覆盖已有的值
    data.setdefault("next_id", 1)
    data.setdefault("trades", [])
    return data


def save(data: dict) -> None:
    """
    原子写入：先写临时文件再替换，避免面板读到写了一半的 json。

    Windows 上 os.replace 对同目录文件是原子的。

    为什么临时文件必须放在同一目录：os.replace 只有在同一个卷内才是原子的重命名，
    跨盘会退化成"复制 + 删除"，中途崩了照样留下半个文件。
    代价：没做 fsync，断电那一瞬间可能丢掉最后一次写入（账本能接受）。
    """
    # parents=True 连不存在的上级目录一起建；exist_ok=True 让"已存在"不报错
    PATH.parent.mkdir(parents=True, exist_ok=True)
    # with_suffix 把最后一个后缀 .json 换成 .json.tmp → 同目录的 journal.json.tmp
    tmp = PATH.with_suffix(".json.tmp")
    # ensure_ascii=False：中文/emoji 原样写出，方便手改；indent=2 多行缩进，人也读得懂
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    # 原子替换：读者要么看到旧文件、要么看到新文件，不会读到写了一半的 JSON
    os.replace(tmp, PATH)


# ----------------------------------------------------------------------
# 行情
# ----------------------------------------------------------------------
def latest_price(coin: str) -> float | None:
    """
    该币最新一根 3 日线的收盘价；没有数据返回 None。

    任何异常路径都返回 None 而不是抛错 —— 调用方（面板/总览）只需要知道
    "这个价暂时拿不到"，不该因为某个币的数据坏了就整页失败。
    """
    # 容错：None/空串先当空；去掉 USDT 是因为 paths_for 内部会自己补回来，
    # 不先去掉就会拼成 BTCUSDTUSDT
    coin = (coin or "").upper().replace("USDT", "")
    try:
        f = C.paths_for(coin)["d3"]
    except Exception:
        # 符号不合法 / 配置缺失时 paths_for 会抛，别让它冒到面板层
        return None
    if not f.exists():
        return None
    try:
        # 只读 close 一列：省内存也快；列名不存在会抛 ValueError，被下面兜住
        df = pd.read_csv(f, usecols=["close"])
    except Exception:
        return None
    if df.empty:
        return None
    # iloc[-1] 按「位置」取最后一行（负数从末尾数）。
    # 这里不能用 loc[-1]：那是按索引标签找，索引是日期时直接 KeyError
    v = df["close"].iloc[-1]
    # 最后一根可能还没收盘或缺值 → NaN，统一成 None 交给上层走"现价缺失"分支
    return None if pd.isna(v) else float(v)


def _rel(coin: str) -> str:
    """统一的币种展示名：BTCUSDT。"""
    # upper + strip 容忍 " btc " 这种脏输入；endswith 判断避免重复追加后缀
    coin = (coin or "").upper().strip()
    return coin if coin.endswith("USDT") else coin + "USDT"


# ----------------------------------------------------------------------
# 盈亏
# ----------------------------------------------------------------------
def _pnl(trade: dict, price: float | None) -> float | None:
    """按给定价格算这笔的盈亏（空头反向）。"""
    if price is None:
        # 没有现价就算不出来，返回 None 而不是 0 —— 0 在报表里代表"打平"，会误导
        return None
    entry = float(trade["entry"])
    qty = float(trade["qty"])
    # 多单涨了赚、空单跌了赚：把方向折成一个 ±1 的符号，公式只写一遍
    sign = 1 if trade["side"] == "LONG" else -1
    return (price - entry) * qty * sign


# ----------------------------------------------------------------------
# 增删改
# ----------------------------------------------------------------------
def open_trade(coin: str, side: str, entry: float, margin: float,
               leverage: float = 5.0, note: str = "",
               opened_at: str | None = None, qty: float | None = None) -> dict:
    """
    记一笔开仓。

    qty 不填就按 保证金 × 杠杆 ÷ 开仓价 推算（和回测口径一致）。

    两种记法二选一：
        回测口径 → 只给 margin/leverage，qty 由公式推
        真实成交 → 直接给 qty（币的数量），leverage 只用于展示名义价值
    注意这不是幂等的：同参数调两次会记成两笔，防重复提交要靠上层做。
    """
    # 方向先归一并卡白名单：脏数据一旦进账本，后续所有盈亏计算都会跟着错
    side = (side or "").upper()
    if side not in ("LONG", "SHORT"):
        raise ValueError("方向只能是 LONG 或 SHORT")
    # 价格、保证金、杠杆三者都必须为正，否则 qty 会算出负数或触发除零
    entry = float(entry)
    if entry <= 0:
        raise ValueError("开仓价必须大于 0")
    margin = float(margin)
    if margin <= 0:
        raise ValueError("保证金必须大于 0")
    # `or 5`：不传(None)或传 0 都会回落到默认 5 倍，所以下面只剩负数会被拦
    leverage = float(leverage or 5)
    if leverage <= 0:
        raise ValueError("杠杆必须大于 0")

    if qty is None:
        # 回测口径：保证金 × 杠杆 = 名义价值，再除以开仓价换成币的数量
        qty = margin * leverage / entry

    data = load()
    # 字段一次写全（包括还没发生的 exit/closed_at/pnl 占位 None），
    # 这样前端和 CSV 导出不用到处判断"键存不存在"
    trade = {
        # id 自增且删除后不回收：复用会让历史记录对不上
        "id": int(data["next_id"]),
        "coin": _rel(coin),
        "side": side,
        "entry": entry,
        "qty": float(qty),
        "margin": margin,
        "leverage": leverage,
        "opened_at": opened_at or _now(),
        "note": note or "",
        "status": "open",
        "exit": None,
        "closed_at": None,
        "exit_reason": None,
        "pnl": None,
    }
    data["trades"].append(trade)
    data["next_id"] = trade["id"] + 1
    save(data)
    return trade


def close_trade(trade_id: int, price: float, reason: str = "",
                closed_at: str | None = None) -> dict:
    """
    平掉一笔：写入平仓价、平仓时间、结算盈亏。

    幂等性：只有 status == "open" 的能平，重复调用会抛错而不是把第一次的
    结算覆盖掉（也不会重复计一次盈亏）。
    """
    data = load()
    for t in data["trades"]:
        # 两边都转 int：json 里是 int，调用方可能传 str 或 3.0 这种 float
        if int(t["id"]) != int(trade_id):
            continue
        if t["status"] != "open":
            raise ValueError(f"这笔已经平过了（id={trade_id}）")
        price = float(price)
        if price <= 0:
            raise ValueError("平仓价必须大于 0")
        # 盈亏统一走 _pnl，保证开平两边用的是同一个公式
        pnl = _pnl(t, price)
        # 一次 update 写回终态：状态和结算值必须同时落盘，不能只写一半
        t.update({
            "status": "closed",
            "exit": price,
            "exit_reason": reason or "",
            "closed_at": closed_at or _now(),
            "pnl": pnl,
        })
        save(data)
        return t
    # 循环完整跑完才会走到这：说明整份账本里没有这个 id
    raise ValueError(f"找不到 id={trade_id}")


def delete_trade(trade_id: int) -> None:
    """删掉一笔（记错了用的，正常应该平仓而不是删除）。"""
    data = load()
    before = len(data["trades"])
    # 列表推导只保留 id 不同的：顺序不变，其余字段原样
    data["trades"] = [t for t in data["trades"] if int(t["id"]) != int(trade_id)]
    if len(data["trades"]) == before:
        # 长度没变 = 一条都没删掉，说明 id 不存在；这时 save 也没意义
        raise ValueError(f"找不到 id={trade_id}")
    save(data)


# ----------------------------------------------------------------------
# 总览
# ----------------------------------------------------------------------
def snapshot() -> dict:
    """
    给面板用的完整视图：持仓（含浮动盈亏）、已平仓、汇总。

    只读：不写文件，可以随便调。
    每笔返回的是"展开后的副本"（原字段 + 现价 + 盈亏 + 百分比），
    前端不用再自己算。
    """
    data = load()
    # 同一个币可能有好几笔，这里做个缓存：一次 snapshot 只读一次 CSV
    price_cache: dict[str, float | None] = {}

    open_list, closed_list = [], []
    for t in data["trades"]:
        coin = t["coin"]
        # 用 `not in` 而不是判断值是否为空：没数据时缓存里存的是 None，
        # 那也代表"查过了"，不该每笔都重新读盘
        if coin not in price_cache:
            price_cache[coin] = latest_price(coin)
        cur = price_cache[coin]

        # 浅拷贝一份再挂展示字段：绝不能往 data 里加 price/float_pnl，
        # 否则下次 save 会把它们一起写进 journal.json
        item = dict(t)
        item["price"] = cur
        if t["status"] == "open":
            item["float_pnl"] = _pnl(t, cur)
            # margin 为 0/None 时没法算百分比（除零），给 None 让前端显示占位符
            item["float_pct"] = (item["float_pnl"] / t["margin"] * 100
                                 if item["float_pnl"] is not None and t["margin"] else None)
            open_list.append(item)
        else:
            # 有平仓价就按当前公式重算（以价格为准，兼容手改过 pnl 的旧账），
            # 没有平仓价才退回存档里的值
            item["pnl"] = _pnl(t, float(t["exit"])) if t.get("exit") else t.get("pnl")
            item["pnl_pct"] = (item["pnl"] / t["margin"] * 100
                               if item["pnl"] is not None and t["margin"] else None)
            closed_list.append(item)

    # 汇总时 None 一律当 0：直接 sum 会因为 None + int 抛 TypeError
    closed_pnl = sum((x["pnl"] or 0) for x in closed_list)
    float_pnl = sum((x["float_pnl"] or 0) for x in open_list)
    # 严格 >0 / <0：正好 0 算打平，胜负数都不含它，但胜率分母仍是全部已平仓
    wins = [x for x in closed_list if (x["pnl"] or 0) > 0]
    losses = [x for x in closed_list if (x["pnl"] or 0) < 0]

    return {
        # opened_at 是定长 "YYYY-MM-DD HH:MM"，字典序 = 时间序，倒序即最新在前
        "open": sorted(open_list, key=lambda x: x["opened_at"], reverse=True),
        # 老数据可能没有 closed_at，`or ""` 兜底让它们排到最后而不是报错
        "closed": sorted(closed_list, key=lambda x: x["closed_at"] or "", reverse=True),
        "summary": {
            "open_count": len(open_list),
            "open_margin": sum(x["margin"] for x in open_list),
            # 名义价值 = 保证金 × 杠杆，衡量实际敞口（价格每波动 1%，盈亏按名义价值算）
            "open_notional": sum(x["margin"] * x["leverage"] for x in open_list),
            "float_pnl": float_pnl,
            "closed_count": len(closed_list),
            "closed_pnl": closed_pnl,
            "win": len(wins),
            "loss": len(losses),
            # 没有已平仓时给 None 而不是 0：前端要能区分"没交易"和"胜率 0%"
            "win_rate": (len(wins) / len(closed_list) * 100) if closed_list else None,
            # default=None：列表为空时 max/min 会抛 ValueError，这是 Python 的老坑
            "best": max((x["pnl"] for x in closed_list), default=None),
            "worst": min((x["pnl"] for x in closed_list), default=None),
            # 总盈亏 = 已实现 + 浮动（浮动那部分还没落袋，看的时候要心里有数）
            "total_pnl": closed_pnl + float_pnl,
        },
    }


def main(argv=None) -> int:
    """
    命令行看总览（python -m live.journal）。

    返回值当进程退出码：0 = 正常；异常留给上层抛。
    """
    try:
        # Windows 控制台默认 GBK，打印中文/emoji 可能 UnicodeEncodeError；
        # 失败就算了（比如 stdout 被重定向到不支持 reconfigure 的对象）
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    s = snapshot()
    m = s["summary"]
    print("=" * 64)
    print(f"  我的单子 · 持仓 {m['open_count']} 笔 · 已平 {m['closed_count']} 笔")
    print("=" * 64)
    if s["open"]:
        print("\n【持仓中】")
        for t in s["open"]:
            p = t["float_pnl"]
            # 注意这个三元表达式作用在整个 print 参数上（不是只作用于"浮盈"那一段）：
            # p 为 None 时整行换成"现价缺失"，否则 :+,.0f 会对 None 抛 TypeError
            print(f"  #{t['id']:<3} {t['coin']:<11} {'空' if t['side']=='SHORT' else '多'} "
                  f"开 {t['entry']:.6g}  现 {t['price']:.6g}  "
                  f"浮盈 {p:+,.0f}" if p is not None else
                  f"  #{t['id']:<3} {t['coin']:<11} 现价缺失")
    if s["closed"]:
        print("\n【已平仓】")
        # 只显示最近 10 笔（已按平仓时间倒序），命令行不刷屏
        for t in s["closed"][:10]:
            # :.6g 是 6 位有效数字：价格从 0.000001 到 100000 都看得清，不用写死小数位
            print(f"  #{t['id']:<3} {t['coin']:<11} 开 {t['entry']:.6g} → 平 {t['exit']:.6g}  "
                  f"{t['pnl']:+,.0f}  {t.get('exit_reason') or ''}")
    print(f"\n  已平盈亏 {m['closed_pnl']:+,.2f} · 浮动 {m['float_pnl']:+,.2f}"
          f" · 合计 {m['total_pnl']:+,.2f}")
    if m["win_rate"] is not None:
        # None 时不打印这一行，而不是显示 "None%"
        print(f"  胜率 {m['win_rate']:.1f}%（{m['win']} 胜 / {m['loss']} 负）")
    return 0


if __name__ == "__main__":
    # 用 main() 的返回值当进程退出码；SystemExit 比 sys.exit 更直接
    raise SystemExit(main())
