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
from . import journal as J
from . import symbols as SYM

HERE = Path(__file__).parent
DASH = HERE / "dashboard.html"

STATUS_CN = {"fresh": "换线", "upcoming": "待换", "stale": "落后", "empty": "无数据", "error": "失败"}


# ======================================================================
# 数据读取
# ======================================================================
# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def _last_run() -> dict:
    """读心跳文件 last_run.json。"""
    p = C.OUT_DIR / "last_run.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _task_info() -> dict:
    """查计划任务状态；权限不足时返回空字典。"""
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", "BianceDailySignal", "/FO", "LIST"],
                           capture_output=True, text=True, timeout=10, encoding="gbk", errors="ignore", creationflags=_NO_WINDOW)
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
    """读最新一份 scan_*.csv，转成前端要的行结构。"""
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
        """CSV 里没填的格子读出来是 NaN，直接 str() 会变成 nan 字样，统一转成空串。"""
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
            # 多头/空头分开给，前端两列显示；以前只给一条，空头的原因会被多头盖住
            "long_reason": long_why,
            "short_reason": short_why,
            "reason": long_why if dec == "开多" else short_why if dec == "开空" else long_why[:34],
        })
    return rows, asof


def _data_age() -> tuple[int, str]:
    """看日线最新到哪天、落后几天。"""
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
        # 3d 只用走完的日线，所以新一根要等它第一天走完才画得出来
        "visible_at": f"{next_open + pd.Timedelta(days=1):%Y-%m-%d %H:%M}",
        "periods": periods,
    }


def _logs(n: int = 5, tail: int = 14) -> str:
    """取最近几份运行日志的尾部。"""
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
        """关掉 http.server 的默认访问日志，避免刷屏。"""
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        """统一的响应输出（带 no-store，防止浏览器缓存旧数据）。"""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj):
        """输出 JSON。"""
        self._send(200, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        """路由：/ 出页面，/api/* 出数据。"""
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

            elif path == "/api/journal":
                self._json(J.snapshot())

            else:
                self._send(404, b"not found", "text/plain")
        except Exception as e:
            self._send(500, f"{type(e).__name__}: {e}".encode("utf-8"), "text/plain; charset=utf-8")

    def do_POST(self):
        """
        只开放三个写接口：开仓 / 平仓 / 删除。

        body 是 JSON；出错统一回 400 + 人类可读的原因，
        前端直接弹出来给用户看，不会静默失败。
        """
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            self._send(400, b"bad json", "text/plain; charset=utf-8")
            return

        try:
            if u.path == "/api/journal/open":
                t = J.open_trade(
                    coin=payload.get("coin", ""),
                    side=payload.get("side", ""),
                    entry=payload.get("entry"),
                    margin=payload.get("margin"),
                    leverage=payload.get("leverage", 5),
                    note=payload.get("note", ""),
                    opened_at=payload.get("opened_at"),
                    qty=payload.get("qty"),
                )
                self._json({"ok": True, "trade": t, "snapshot": J.snapshot()})

            elif u.path == "/api/journal/close":
                t = J.close_trade(
                    trade_id=payload.get("id"),
                    price=payload.get("price"),
                    reason=payload.get("reason", ""),
                    closed_at=payload.get("closed_at"),
                )
                self._json({"ok": True, "trade": t, "snapshot": J.snapshot()})

            elif u.path == "/api/journal/delete":
                J.delete_trade(payload.get("id"))
                self._json({"ok": True, "snapshot": J.snapshot()})


            else:
                self._send(404, b"not found", "text/plain")
        except Exception as e:
            self._send(400, f"{e}".encode("utf-8"), "text/plain; charset=utf-8")


def _ensure_std_streams() -> None:
    """
    pythonw.exe 启动时没有控制台，sys.stdout/stderr 是 None，print 会直接抛异常。
    这里把输出重定向到 logs/panel.log，保证后台启动（无窗口）也能跑。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        C.LOG_DIR.mkdir(parents=True, exist_ok=True)
        f = open(C.LOG_DIR / "panel.log", "a", encoding="utf-8", buffering=1)
    except Exception:
        import io
        f = io.StringIO()
    if sys.stdout is None:
        sys.stdout = f
    if sys.stderr is None:
        sys.stderr = f


def _port_in_use(host: str, port: int) -> bool:
    """
    端口上是否已经有服务在监听。

    Windows 的 SO_REUSEADDR 允许两个进程绑同一端口（第二个也能"启动成功"），
    结果就是双击两次起了两个服务、只有一个真正接客。所以启动前先探一下。
    """
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex((host, port)) == 0


def main(argv=None) -> int:
    """启动本地 HTTP 服务并自动打开浏览器；已在运行则只打开浏览器。"""
    _ensure_std_streams()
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

    # 已经在跑：不重复起服务，直接把浏览器叫起来
    if _port_in_use(args.host, args.port):
        print("=" * 56)
        print(f"  面板已经在运行：{url}")
        print("  （本次不再启动新服务，只是帮你把浏览器打开）")
        print("=" * 56)
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    try:
        srv = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        # 竞态兜底：探测之后、绑定之前被别人抢走了
        print(f"端口 {args.port} 已被占用（{e}）")
        print(f"如果那是本面板，直接打开：{url}")
        return 1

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
