# -*- coding: utf-8 -*-
"""
把电脑版 Python 的 3 日线 / 多空规则结果导出成 JSON，供 Node 里的手机端 core.js 对拍。

用法（在 F:\\python\\BianceStrategy 下）：
    python APK\\tools\\export_python_reference.py --out APK\\tools\\_ref\\reference.json
    python APK\\tools\\export_python_reference.py --now "2026-12-15 20:47" --out ...

这个脚本只读取原项目的数据与策略源，绝不写 live/ 或 re/。
导出的 reference.json 只用于开发期对拍，可以删除；手机 App 运行时不需要它。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--now", default="2026-12-15 20:47", help="北京时间 naive 时间，作为分析截面")
    args = ap.parse_args()

    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    from live import build, config as C, rules_long as RL, rules_short as RS, run_daily as RD, symbols as SYM

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    TZ_MS = 8 * 3600 * 1000
    DAY = 86400000

    def wall_ms(ts):
        """北京 naive 时间戳 → 当作“墙上时间”的毫秒数（与 JS 的 wall ms 同口径）。"""
        return int(pd.Timestamp(ts).value // 10**6)

    def raw_open_ms(ts):
        """日线 CSV 的北京 08:00 → 币安原始 openTime（UTC 毫秒）。"""
        return wall_ms(ts) - TZ_MS

    now = pd.Timestamp(args.now)
    now_ms = wall_ms(now) - TZ_MS

    symbols = SYM.current_symbols()  # dict，币名 -> 起线日期字符串
    anchors_by_coin = {}
    for c in C.COINS:
        s = symbols.get(c)
        if s:
            d = pd.Timestamp(s).date()
            anchors_by_coin[c] = {d.year: date(d.year, 1, 1) if False else max(date(d.year, 1, 1), d)}

    docs = {}
    process_results = {}
    for c in C.COINS:
        p = C.paths_for(c)
        d1 = pd.read_csv(p["d1"])
        d1["time"] = pd.to_datetime(d1["time"])
        d1 = d1.sort_values("time").reset_index(drop=True)
        # 原始日线：给 JS 的 build3d / analyzeCoin 用
        daily_raw = [
            [raw_open_ms(t), float(o), float(h), float(l), float(cl), float(v)]
            for t, o, h, l, cl, v in zip(d1["time"], d1["open"], d1["high"], d1["low"], d1["close"], d1["volume"])
        ]
        # 用与手机端相同的 anchor（来自 SYMBOLS 首年 + 其余年 1/1）重建 3 日线
        df3 = build.build_3d(d1, anchors_by_coin[c])
        bars = [
            [wall_ms(t), float(o), float(h), float(l), float(cl), float(v), int(days or 0)]
            for t, o, h, l, cl, v, days in zip(df3["time"], df3["open"], df3["high"], df3["low"],
                                              df3["close"], df3["volume"], df3.get("days", pd.Series([0] * len(df3))))
        ]
        dl = RL.prepare(df3)
        ds = RS.prepare(df3)
        n = len(df3)
        lres = []
        sres = []
        for i in range(n):
            lr = RL.evaluate(dl, i)
            sr = RS.evaluate(ds, i, float(ds["close"].iloc[i]))
            sup = lr.get("suppressed_by")
            lres.append({
                "ok": bool(lr["ok"]),
                "reasons": lr["reasons"],
                "blocked": lr["blocked"],
                "suppressed_by": list(sup) if sup else None,
                "price": lr["price"],
            })
            sres.append({
                "ok": bool(sr["ok"]),
                "reason": sr["reason"],
                "filters": sr["filters"],
                "blocked": sr["blocked"],
                "price": sr["price"],
            })
        docs[c] = {
            "sym": C.coin_symbol(c),
            "start": symbols.get(c),
            "daily": daily_raw,
            "bars": bars,
            "long": lres,
            "short": sres,
        }
        print("exported rules", c, n, flush=True)

        # 整个 process_coin 的参考结果（在 --now 截面）。它只读文件、不写数据。
        try:
            r = RD.process_coin(None, c, now, do_fetch=False, force_full=False,
                                log=lambda *a, **k: None, write_data=False)
            # 只留下可 JSON 序列化的字段
            process_results[c] = json.loads(json.dumps(r, ensure_ascii=False, default=str))
        except Exception as e:
            process_results[c] = {"error": f"{type(e).__name__}: {e}"}
        print("exported process", c, flush=True)

    out = {
        "now": args.now, "nowMs": now_ms, "nowWallMs": wall_ms(now),
        "symbols": symbols, "coins": docs, "process": process_results,
    }
    out_path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("wrote", out_path, out_path.stat().st_size)


if __name__ == "__main__":
    main()
