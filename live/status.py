# -*- coding: utf-8 -*-
"""
一条命令看系统活没活。

    python -m live.status

回答三个问题：
    1. 上一次运行是什么时候、成没成
    2. 数据更新到哪天、落后没有
    3. 下一次什么时候自动跑
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pandas as pd

from . import config as C
from . import symbols as SYM

OK, WARN, BAD = "✅", "⚠️ ", "❌"


# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def _last_run() -> dict:
    """读心跳文件。"""
    p = C.OUT_DIR / "last_run.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _task_info() -> dict:
    """查计划任务的上次结果和下次时间。"""
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", "BianceDailySignal", "/FO", "LIST", "/V"],
                           capture_output=True, text=True, timeout=15, encoding="gbk", errors="ignore", creationflags=_NO_WINDOW)
        if r.returncode != 0:
            return {}
        out = {}
        for line in r.stdout.splitlines():
            if ":" not in line:
                continue
            k, _, v = line.partition(":")
            k, v = k.strip(), v.strip()
            for key in ("Next Run Time", "Last Run Time", "Last Result", "Status", "下次运行时间", "上次运行时间", "上次结果", "状态"):
                if k == key:
                    out[key] = v
        return out
    except Exception:
        return {}


def _data_age() -> tuple[int, str]:
    """日线截止日期和滞后天数。"""
    coins, _, _ = SYM.active()
    from .fetch import load_daily
    last = None
    for c in coins:
        d = load_daily(c)
        if d.empty:
            continue
        t = pd.Timestamp(d["time"].max()).date()
        last = t if last is None else max(last, t)
    if last is None:
        return -1, "无数据"
    return (pd.Timestamp(C.now_cn()).date() - last).days, str(last)


def main() -> int:
    """打印系统状态并给出结论（正常 / 今天没跑 / 上次失败）。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    now = pd.Timestamp(C.now_cn())
    print("=" * 66)
    print(f"  系统状态 · {now:%Y-%m-%d %H:%M}（北京时间）")
    print("=" * 66)

    # 1. 上次运行
    lr = _last_run()
    print("\n【上次运行】")
    if not lr:
        print(f"  {BAD} 没有任何运行记录（还没跑过）")
        fresh = False
    else:
        st = lr.get("status", "?")
        icon = {"ok": OK, "partial": WARN, "failed": BAD, "running": WARN}.get(st, WARN)
        print(f"  {icon} 状态：{st}")
        print(f"     开始：{lr.get('started', '-')}")
        print(f"     结束：{lr.get('finished', '-')}   耗时 {lr.get('elapsed', '-')}s")
        if lr.get("error"):
            print(f"     错误：{lr['error']}")
        # 今天跑过没有
        started = str(lr.get("started", ""))[:10]
        fresh = started == f"{now:%Y-%m-%d}"
        if not fresh:
            print(f"  {WARN} 今天（{now:%Y-%m-%d}）还没有运行记录")

    # 2. 数据
    days, last_d = _data_age()
    print("\n【数据】")
    if days < 0:
        print(f"  {BAD} 没有任何日线数据")
    elif days <= 1:
        print(f"  {OK} 日线截止 {last_d}（{days} 天前）")
    else:
        print(f"  {WARN} 日线截止 {last_d}，落后 {days} 天")

    # 3. 定时任务
    ti = _task_info()
    print("\n【定时任务】")
    if not ti:
        print(f"  {WARN} 查不到（可能没装，或被权限挡住）")
        print("     安装：powershell -ExecutionPolicy Bypass -File live\\install_task.ps1")
    else:
        for k, v in ti.items():
            print(f"     {k}: {v}")
        if ti.get("Last Result", "0") not in ("0", "267011"):
            print(f"  {BAD} 上次执行返回 {ti.get('Last Result')}（非 0 表示失败）")

    # 4. 产出
    print("\n【最近产出】")
    latest = sorted(C.OUT_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
    if latest:
        for p in latest:
            ts = pd.Timestamp(p.stat().st_mtime, unit="s", tz="UTC").tz_convert("Asia/Shanghai")
            print(f"     {p.name:<28} {ts:%m-%d %H:%M}")
    else:
        print("     还没有产出文件")

    print("\n" + "=" * 66)
    if not lr:
        print("  结论：还没跑过，先执行 python -m live")
        return 1
    if lr.get("status") == "failed":
        print("  结论：上次运行失败，看 live\\logs\\ 里最新的日志")
        return 1
    if not fresh:
        print("  结论：今天还没跑，可以手动 schtasks /Run /TN BianceDailySignal")
        return 0
    print("  结论：正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
