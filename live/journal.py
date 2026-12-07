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
"""

import json
import os
import sys
from datetime import datetime

import pandas as pd

from . import config as C

PATH = C.OUT_DIR / "journal.json"


# ----------------------------------------------------------------------
# 存取
# ----------------------------------------------------------------------
def _now() -> str:
    """当前北京时间，格式统一成 YYYY-MM-DD HH:MM。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def load() -> dict:
    """读 journal.json；不存在或损坏就返回空账本。"""
    if not PATH.exists():
        return {"next_id": 1, "trades": []}
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"next_id": 1, "trades": []}
    data.setdefault("next_id", 1)
    data.setdefault("trades", [])
    return data


def save(data: dict) -> None:
    """
    原子写入：先写临时文件再替换，避免面板读到写了一半的 json。

    Windows 上 os.replace 对同目录文件是原子的。
    """
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, PATH)


# ----------------------------------------------------------------------
# 行情
# ----------------------------------------------------------------------
def latest_price(coin: str) -> float | None:
    """该币最新一根 3 日线的收盘价；没有数据返回 None。"""
    coin = (coin or "").upper().replace("USDT", "")
    try:
        f = C.paths_for(coin)["d3"]
    except Exception:
        return None
    if not f.exists():
        return None
    try:
        df = pd.read_csv(f, usecols=["close"])
    except Exception:
        return None
    if df.empty:
        return None
    v = df["close"].iloc[-1]
    return None if pd.isna(v) else float(v)


def _rel(coin: str) -> str:
    """统一的币种展示名：BTCUSDT。"""
    coin = (coin or "").upper().strip()
    return coin if coin.endswith("USDT") else coin + "USDT"


# ----------------------------------------------------------------------
# 盈亏
# ----------------------------------------------------------------------
def _pnl(trade: dict, price: float | None) -> float | None:
    """按给定价格算这笔的盈亏（空头反向）。"""
    if price is None:
        return None
    entry = float(trade["entry"])
    qty = float(trade["qty"])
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
    """
    side = (side or "").upper()
    if side not in ("LONG", "SHORT"):
        raise ValueError("方向只能是 LONG 或 SHORT")
    entry = float(entry)
    if entry <= 0:
        raise ValueError("开仓价必须大于 0")
    margin = float(margin)
    if margin <= 0:
        raise ValueError("保证金必须大于 0")
    leverage = float(leverage or 5)
    if leverage <= 0:
        raise ValueError("杠杆必须大于 0")

    if qty is None:
        qty = margin * leverage / entry

    data = load()
    trade = {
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
    """平掉一笔：写入平仓价、平仓时间、结算盈亏。"""
    data = load()
    for t in data["trades"]:
        if int(t["id"]) != int(trade_id):
            continue
        if t["status"] != "open":
            raise ValueError(f"这笔已经平过了（id={trade_id}）")
        price = float(price)
        if price <= 0:
            raise ValueError("平仓价必须大于 0")
        pnl = _pnl(t, price)
        t.update({
            "status": "closed",
            "exit": price,
            "exit_reason": reason or "",
            "closed_at": closed_at or _now(),
            "pnl": pnl,
        })
        save(data)
        return t
    raise ValueError(f"找不到 id={trade_id}")


def delete_trade(trade_id: int) -> None:
    """删掉一笔（记错了用的，正常应该平仓而不是删除）。"""
    data = load()
    before = len(data["trades"])
    data["trades"] = [t for t in data["trades"] if int(t["id"]) != int(trade_id)]
    if len(data["trades"]) == before:
        raise ValueError(f"找不到 id={trade_id}")
    save(data)


# ----------------------------------------------------------------------
# 总览
# ----------------------------------------------------------------------
def snapshot() -> dict:
    """
    给面板用的完整视图：持仓（含浮动盈亏）、已平仓、汇总。
    """
    data = load()
    price_cache: dict[str, float | None] = {}

    open_list, closed_list = [], []
    for t in data["trades"]:
        coin = t["coin"]
        if coin not in price_cache:
            price_cache[coin] = latest_price(coin)
        cur = price_cache[coin]

        item = dict(t)
        item["price"] = cur
        if t["status"] == "open":
            item["float_pnl"] = _pnl(t, cur)
            item["float_pct"] = (item["float_pnl"] / t["margin"] * 100
                                 if item["float_pnl"] is not None and t["margin"] else None)
            open_list.append(item)
        else:
            item["pnl"] = _pnl(t, float(t["exit"])) if t.get("exit") else t.get("pnl")
            item["pnl_pct"] = (item["pnl"] / t["margin"] * 100
                               if item["pnl"] is not None and t["margin"] else None)
            closed_list.append(item)

    closed_pnl = sum((x["pnl"] or 0) for x in closed_list)
    float_pnl = sum((x["float_pnl"] or 0) for x in open_list)
    wins = [x for x in closed_list if (x["pnl"] or 0) > 0]
    losses = [x for x in closed_list if (x["pnl"] or 0) < 0]

    return {
        "open": sorted(open_list, key=lambda x: x["opened_at"], reverse=True),
        "closed": sorted(closed_list, key=lambda x: x["closed_at"] or "", reverse=True),
        "summary": {
            "open_count": len(open_list),
            "open_margin": sum(x["margin"] for x in open_list),
            "open_notional": sum(x["margin"] * x["leverage"] for x in open_list),
            "float_pnl": float_pnl,
            "closed_count": len(closed_list),
            "closed_pnl": closed_pnl,
            "win": len(wins),
            "loss": len(losses),
            "win_rate": (len(wins) / len(closed_list) * 100) if closed_list else None,
            "best": max((x["pnl"] for x in closed_list), default=None),
            "worst": min((x["pnl"] for x in closed_list), default=None),
            "total_pnl": closed_pnl + float_pnl,
        },
    }


def main(argv=None) -> int:
    """命令行看总览（python -m live.journal）。"""
    try:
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
            print(f"  #{t['id']:<3} {t['coin']:<11} {'空' if t['side']=='SHORT' else '多'} "
                  f"开 {t['entry']:.6g}  现 {t['price']:.6g}  "
                  f"浮盈 {p:+,.0f}" if p is not None else
                  f"  #{t['id']:<3} {t['coin']:<11} 现价缺失")
    if s["closed"]:
        print("\n【已平仓】")
        for t in s["closed"][:10]:
            print(f"  #{t['id']:<3} {t['coin']:<11} 开 {t['entry']:.6g} → 平 {t['exit']:.6g}  "
                  f"{t['pnl']:+,.0f}  {t.get('exit_reason') or ''}")
    print(f"\n  已平盈亏 {m['closed_pnl']:+,.2f} · 浮动 {m['float_pnl']:+,.2f}"
          f" · 合计 {m['total_pnl']:+,.2f}")
    if m["win_rate"] is not None:
        print(f"  胜率 {m['win_rate']:.1f}%（{m['win']} 胜 / {m['loss']} 负）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
