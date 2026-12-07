# -*- coding: utf-8 -*-
"""
体检工具：出问题时先跑这个，一眼看出是网络、数据、还是权限的锅。

    python -m live.doctor
"""

from __future__ import annotations

import sys
from datetime import date, timedelta

import pandas as pd

from . import build, config as C, fetch as F
from . import symbols as SYM

OK, WARN, BAD = "✅", "⚠️ ", "❌"


# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def _item(level: str, name: str, detail: str) -> tuple[str, str, str]:
    """拼一行检查结果：(等级, 名称, 说明)。"""
    return (level, name, detail)


def check_env() -> list:
    """Python 版本与 numpy/pandas/requests 依赖。"""
    out = [_item(OK, "Python", sys.version.split()[0])]
    missing = []
    for mod in ("pandas", "numpy", "requests"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    out.append(_item(BAD if missing else OK, "依赖", "缺 " + ",".join(missing) if missing else "pandas / numpy / requests 就位"))
    return out


def check_paths() -> list:
    """数据、输出、日志目录是否存在且可写。"""
    out = []
    for name, p in (("数据目录", C.DATA_DIR), ("输出目录", C.OUT_DIR), ("日志目录", C.LOG_DIR)):
        if not p.exists():
            out.append(_item(WARN, name, f"不存在：{p}"))
            continue
        try:
            probe = p / ".dsh_write_test"
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            out.append(_item(OK, name, str(p)))
        except Exception as e:
            out.append(_item(WARN, name, f"不可写：{e}"))
    return out


def check_network() -> list:
    """代理和币安接口是否可达。"""
    ok, msg, _ = F.preflight()
    return [_item(OK if ok else BAD, "币安", msg)]


def check_symbols() -> list:
    """读 SYMBOLS，看清单和起线日期。"""
    coins, start_map, src = SYM.active()
    detail = f"{len(coins)} 个 → " + "、".join(coins[:10]) + ("……" if len(coins) > 10 else "")
    level = OK if len(coins) >= 3 else WARN
    out = [_item(level, "清单", f"{src}：{detail}")]
    if start_map:
        out.append(_item(OK, "起线日", "、".join(f"{k}={v}" for k, v in list(start_map.items())[:8])))
    return out


def check_data(coins: list[str]) -> list:
    """逐币看日线是否落后、3d 文件是否存在。"""
    out = []
    today = pd.Timestamp(C.now_cn()).date()
    bogus = 0
    for coin in coins:
        p = C.paths_for(coin)
        if not p["d1"].exists() or not p["d3"].exists():
            out.append(_item(WARN, C.coin_symbol(coin), "缺数据文件（跑一次 run_daily 会补）"))
            bogus += 1
            continue
        d1 = pd.read_csv(p["d1"])
        d3 = pd.read_csv(p["d3"])
        last1 = pd.to_datetime(d1["time"]).max().date()
        last3 = pd.to_datetime(d3["time"]).max().date()
        gap = (today - last1).days
        level = OK if gap <= 2 else (WARN if gap <= 5 else BAD)
        out.append(_item(level, C.coin_symbol(coin),
                         f"1d 到 {last1}（差 {gap} 天）· 3d 到 {last3} · {len(d3)} 根"))
    if bogus == len(coins):
        out.append(_item(BAD, "数据", "一个都没读到，检查 DATA_DIR 是否指对"))
    return out


def check_params() -> list:
    """策略参数有没有和源文件漂移。"""
    import contextlib
    import io
    try:
        from . import sync_params as SP
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            drift = SP.main(["--check"]) != 0
        return [_item(WARN if drift else OK, "策略参数",
                      "与源文件有差异，请跑 python -m live.sync_params" if drift else "与源文件一致")]
    except Exception as e:
        return [_item(WARN, "策略参数", f"检查失败：{e}")]


def check_task() -> list:
    """计划任务是否注册、下次何时跑。"""
    import subprocess
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", "BianceDailySignal", "/FO", "LIST"],
                           capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
        if r.returncode != 0:
            return [_item(WARN, "计划任务", "未注册（跑 live\\install_task.ps1）")]
        info = [ln.strip() for ln in r.stdout.splitlines()
                if "Next Run" in ln or "Status" in ln or "下次运行" in ln or "状态" in ln]
        return [_item(OK, "计划任务", " | ".join(info) or "已注册")]
    except Exception as e:
        return [_item(WARN, "计划任务", f"查不到（{type(e).__name__}），可能被权限挡住")]


def main() -> int:
    """依次跑各项检查并输出报告。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    print("=" * 74)
    print(f"  体检 · {pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M}（北京时间）")
    print(f"  项目根：{C.ROOT}")
    print("=" * 74)

    coins, _, _ = SYM.active()
    groups = [
        ("环境", check_env()),
        ("路径", check_paths()),
        ("网络", check_network()),
        ("清单", check_symbols()),
        ("数据", check_data(coins)),
        ("参数", check_params()),
        ("定时", check_task()),
    ]

    n_bad = n_warn = 0
    for title, items in groups:
        print(f"\n【{title}】")
        for level, name, detail in items:
            n_bad += level == BAD
            n_warn += level == WARN
            print(f"  {level} {name:<10} {detail}")

    print("\n" + "=" * 74)
    if n_bad:
        print(f"  有 {n_bad} 项失败、{n_warn} 项提醒 —— 先处理 ❌")
        return 1
    if n_warn:
        print(f"  没有致命问题，{n_warn} 项提醒可以忽略或稍后处理")
        return 0
    print("  全部正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
