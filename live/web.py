# -*- coding: utf-8 -*-
"""
本地网页面板。启动后浏览器打开 http://127.0.0.1:8765 就能看。

    python -m live.web                 # 启动并自动开浏览器
    python -m live.web --port 9000     # 换端口
    python -m live.web --no-browser    # 不自动开

只读：面板不发任何交易指令，也不改动数据文件。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import pandas as pd

from . import config as C
from . import symbols as SYM

HERE = Path(__file__).parent
DASH = HERE / "dashboard.html"

STATUS_CN = {"fresh": "换线", "upcoming": "待换", "stale": "落后", "empty": "无数据", "error": "失败"}


# ======================================================================
# 数据读取
# ======================================================================
def _last_run() -> dict:
    p = C.OUT_DIR / "last_run.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _task_info() -> dict:
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", "BianceDailySignal", "/FO", "LIST"],
                           capture_output=True, text=True, timeout=10, encoding="gbk", errors="ignore")
        if r.returncode != 0:
            return {}
        out = {}
        for line in r.stdout.splitlines():
            if ":" not in line:
                continue
            k, _, v = line.partition(":")
            k, v = k.strip(), v.strip()
            if k in ("Next Run Time", "Last Run Time", "Last Result", "Status",
                     "下次运行时间", "上次运行时间", "上次结果", "状态"):
                out[k] = v
        return out
    except Exception:
        return {}


def _latest_scan() -> tuple[list[dict], str]:
    files = sorted(C.OUT_DIR.glob("scan_*.csv"))
    if not files:
        return [], ""
    f = files[-1]
    try:
        df = pd.read_csv(f)
    except Exception:
        return [], ""
    asof = f.stem.replace("scan_", "")

    def txt(v) -> str:
        if v is None:
            return ""
        try:
            if pd.isna(v):
                return ""
        except Exception:
            pass
        return str(v)

    rows = []
    for _, r in df.iterrows():
        dec = txt(r.get("结论")) or "不开"
        long_why, short_why = txt(r.get("开多理由")), txt(r.get("开空理由"))
        rows.append({
            "coin": txt(r.get("币种")),
            "status": STATUS_CN.get(txt(r.get("状态")), txt(r.get("状态"))),
            "close": None if pd.isna(r.get("收盘")) else float(r["收盘"]),
            "chg": None if pd.isna(r.get("3日涨跌%")) else float(r["3日涨跌%"]),
            "ma10": None if pd.isna(r.get("MA10")) else float(r["MA10"]),
            "ma21": None if pd.isna(r.get("MA21")) else float(r["MA21"]),
            "decision": dec,
            "reason": long_why if dec == "开多" else short_why if dec == "开空" else long_why[:34],
        })
    return rows, asof


def _data_age() -> tuple[int, str]:
    coins, _, _ = SYM.active()
    last = None
    for c in coins:
        f = C.paths_for(c)["d1"]
        if not f.exists():
            continue
        try:
            t = pd.to_datetime(pd.read_csv(f, usecols=["time"])["time"]).max().date()
        except Exception:
            continue
        last = t if last is None else max(last, t)
    if last is None:
        return -1, "无"
    return (pd.Timestamp(C.now_cn()).date() - last).days, str(last)


def _next_close() -> tuple[str, str]:
    """返回 (显示用的 'MM-DD HH:MM', ISO 时间戳供前端倒计时)。"""
    coins, _, _ = SYM.active()
    best = None
    for c in coins:
        f = C.paths_for(c)["d3"]
        if not f.exists():
            continue
        try:
            t = pd.to_datetime(pd.read_csv(f, usecols=["time"])["time"])
        except Exception:
            continue
        if t.empty:
            continue
        closed = pd.Timestamp(t.max()) + pd.Timedelta(days=3)
        if closed > pd.Timestamp(C.now_cn()):
            best = closed if best is None or closed < best else best
    if best is None:
        return "—", ""
    # 带上 +08:00，避免浏览器按本地时区误解
    return f"{best:%m-%d %H:%M}", f"{best:%Y-%m-%dT%H:%M:%S}+08:00"


def _kline(coin: str, n: int = 150) -> dict:
    """返回 3 日线 + 策略里用到的全部 6 条均线 + 下一根开盘时间。"""
    f = C.paths_for(coin)["d3"]
    if not f.exists():
        return {"bars": []}
    df = pd.read_csv(f)
    df["time"] = pd.to_datetime(df["time"])

    periods = [10, 21, 99, 120, 180, 365]          # 与 params_long.LOOKBACK_MA 一致
    for p in periods:
        df[f"ma{p}"] = df["close"].rolling(p).mean()

    total = len(df)
    first = f"{df['time'].iloc[0].date()}"
    last_t = pd.Timestamp(df["time"].iloc[-1])
    next_open = last_t + pd.Timedelta(days=3)       # 3 日线首尾相接
    df = df.tail(n)

    bars = []
    for _, r in df.iterrows():
        bars.append({
            "t": f"{r['time']:%Y-%m-%d}",
            "o": float(r["open"]), "h": float(r["high"]),
            "l": float(r["low"]), "c": float(r["close"]),
            "m": {str(p): (None if pd.isna(r[f"ma{p}"]) else float(r[f"ma{p}"]))
                  for p in periods},
        })

    last = bars[-1] if bars else {}
    return {
        "bars": bars,
        "total": total,
        "first": first,
        "last_start": f"{last_t:%Y-%m-%d %H:%M}",
        "last_close": f"{next_open:%Y-%m-%d %H:%M}",
        "next_open": f"{next_open:%Y-%m-%d %H:%M}",
        "periods": periods,
    }


def _logs(n: int = 5, tail: int = 14) -> str:
    files = sorted(C.LOG_DIR.glob("run_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    if not files:
        return "（还没有运行日志）"
    out = []
    for f in files:
        stamp = pd.Timestamp(f.stat().st_mtime, unit="s", tz="UTC").tz_convert("Asia/Shanghai")
        lines = f.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
        out.append(f"── {stamp:%m-%d %H:%M}  {f.name}")
        out.extend("   " + ln for ln in lines[-tail:])
        out.append("")
    return "\n".join(out)


# ======================================================================
# HTTP
# ======================================================================
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        try:
            if path in ("/", "/index.html"):
                self._send(200, DASH.read_bytes(), "text/html; charset=utf-8")

            elif path == "/api/status":
                days, through = _data_age()
                nc, nc_ts = _next_close()
                self._json({
                    "now": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
                    "last_run": _last_run(),
                    "data_days": days,
                    "data_through": through,
                    "next_close": nc,
                    "next_close_ts": nc_ts,
                    "task": _task_info(),
                })

            elif path == "/api/scan":
                rows, asof = _latest_scan()
                self._json({"asof": asof, "rows": rows})

            elif path == "/api/kline":
                coin = (qs.get("coin") or ["BTC"])[0].upper().replace("USDT", "")
                n = int((qs.get("n") or ["150"])[0])
                self._json(_kline(coin, n))

            elif path == "/api/logs":
                self._json({"text": _logs()})

            else:
                self._send(404, b"not found", "text/plain")
        except Exception as e:
            self._send(500, f"{type(e).__name__}: {e}".encode("utf-8"), "text/plain; charset=utf-8")


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="本地面板")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    if not DASH.exists():
        print(f"找不到页面文件：{DASH}")
        return 1

    url = f"http://{args.host}:{args.port}/"
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("=" * 56)
    print(f"  币安 3 日线面板已启动：{url}")
    print(f"  数据目录：{C.DATA_DIR}")
    print("  关闭窗口或按 Ctrl+C 停止")
    print("=" * 56)

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
