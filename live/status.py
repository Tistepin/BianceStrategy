# -*- coding: utf-8 -*-
"""
一条命令看系统活没活。

    python -m live.status

回答三个问题：
    1. 上一次运行是什么时候、成没成
    2. 数据更新到哪天、落后没有
    3. 下一次什么时候自动跑

这个脚本会被面板每 30 秒轮询一次，所以它必须是「纯只读」的：
不写任何文件、不改任何状态，只是把磁盘上现成的信息捡起来拼成一段话。
唯一的子进程是查计划任务（schtasks），查不到也不报错。

退出码约定：1 = 没跑过 / 上次失败（该管了）；0 = 其余情况，
包括"今天还没跑"—— 那只是提醒，不该让面板/监控当成故障。
"""

from __future__ import annotations

# json：读心跳文件；subprocess：调 schtasks；sys：改输出编码 / 判断平台。
# Path 这里其实没直接用到（C.OUT_DIR 本身就是 Path 对象），是历史遗留导入，不删也不影响
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd

# config 别名 C（OUT_DIR / now_cn 都在里面），symbols 别名 SYM（取生效币种清单）
from . import config as C
from . import symbols as SYM

# ⚠️ 后面带一个空格：终端里 emoji 宽度和普通字符不一致，
# 补一格才能让三种状态的文字在竖直方向对齐
OK, WARN, BAD = "✅", "⚠️ ", "❌"


# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
# 0x08000000 = CREATE_NO_WINDOW（Windows 专用常量）。
# 非 Windows 平台必须给 0：POSIX 的 Popen 只接受 0，传别的值会直接 ValueError。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def _last_run() -> dict:
    """
    读心跳文件。

    文件由 run_daily._write_status 写，先落 running、结束再落 ok/partial/failed，
    所以这里读到的永远是"最近一次运行"的状态。读不到就返回 {}，
    调用方用 `if not lr` 判空 —— 空 dict 和"文件不存在"在这里是同一个语义。
    """
    # Path 的 / 运算符就是拼路径（等价于 os.path.join），Windows 下自动用反斜杠
    p = C.OUT_DIR / "last_run.json"
    if not p.exists():
        return {}
    try:
        # 指定 utf-8：写的时候就是 utf-8，不指定会按系统默认编码（GBK）读，中文会乱码
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        # 文件是空的 / 正写到一半被读到 / 内容坏了：都当"没有记录"，
        # 状态检查工具自己不能因为读文件失败而崩
        return {}


def _task_info() -> dict:
    """
    查计划任务的上次结果和下次时间。

    走命令行 schtasks 而不是 Windows API：少一个依赖，也不用装 pywin32。
    返回的键可能是英文也可能是中文（取决于系统语言），下面两种都收。
    """
    try:
        # 列表形式传参，不经过 shell，路径/参数里有空格也不用自己加引号。
        # /Query 查询、/TN 任务名、/FO LIST 逐行输出、/V 详细（带"上次结果"和"下次运行时间"）。
        # capture_output=True 把 stdout/stderr 收进返回值、别刷到面板里；text=True 解成 str；
        # timeout=15 防止卡死面板；中文 Windows 的 schtasks 输出是 GBK，所以 encoding="gbk"，
        # errors="ignore" 兜住个别坏字节，不能让它抛 UnicodeDecodeError；
        # creationflags 抑制控制台窗口闪现
        r = subprocess.run(["schtasks", "/Query", "/TN", "BianceDailySignal", "/FO", "LIST", "/V"],
                           capture_output=True, text=True, timeout=15, encoding="gbk", errors="ignore", creationflags=_NO_WINDOW)
        # 任务没装 / 被权限挡住时 schtasks 返回非 0，直接当作"查不到"
        if r.returncode != 0:
            return {}
        out = {}
        for line in r.stdout.splitlines():
            # 键值行才有 ": "，表头/空行直接跳过
            if ":" not in line:
                continue
            # partition 只按第一个冒号切：值里可能还有冒号（如 "08:00:00"），
            # 用 split(":") 会把它切碎
            k, _, v = line.partition(":")
            k, v = k.strip(), v.strip()
            # 同时匹配中英文键名：系统语言不同，schtasks 的输出会变
            # 中文 Windows 的 schtasks 把 Status 显示成「模式」，值是「就绪」/「正在运行」/「已禁用」，
            # 英文系统则是 Status: Ready / Running / Disabled —— 两套都要收
            for key in ("Next Run Time", "Last Run Time", "Last Result", "Status",
                        "Scheduled Task State", "TaskName", "Mode",
                        "下次运行时间", "上次运行时间", "上次结果", "状态", "模式"):
                if k == key:
                    out[key] = v
        return out
    except Exception:
        # 非 Windows、schtasks 不存在、超时、解码失败 —— 一律返回空，
        # 上层会显示"查不到（可能没装，或被权限挡住）"
        return {}


def _data_age() -> tuple[int, str]:
    """
    日线截止日期和滞后天数。

    返回 (滞后天数, 截止日期字符串)；滞后天数 -1 表示一份日线都没有。
    口径取"所有币里最新的那天"—— 只要有一个币是新的，就说明拉数据这条链路通。
    """
    # active() 返回 (币列表, 起线日期表, 来源说明)，这里只要币列表，后两个用 _ 丢掉
    coins, _, _ = SYM.active()
    # 函数内 import：只有查数据年龄时才需要 fetch，减少模块加载依赖
    from .fetch import load_daily
    last = None
    for c in coins:
        d = load_daily(c)
        # 这个币的 CSV 不存在或没数据：跳过，继续看下一个，
        # 不能因为一个币没数据就断定全部滞后
        if d.empty:
            continue
        # .max() 取时间列最大值再转成 date；有的文件时间列是字符串，
        # 所以用 pd.Timestamp 包一层统一
        t = pd.Timestamp(d["time"].max()).date()
        # 第一次赋值；之后取较大的那个 = 全部币里最新的日期
        last = t if last is None else max(last, t)
    if last is None:
        # 用 -1 当"无数据"哨兵：0 会跟"今天的数据"混淆
        return -1, "无数据"
    # date - date 得到 timedelta，.days 是整数天差（今天的数据 -> 0 天）
    return (pd.Timestamp(C.now_cn()).date() - last).days, str(last)



# ======================================================================
# 面板 / 持仓 / 日志 / 环境（状态页补充信息）
# ======================================================================
def _web_info() -> dict:
    """
    本地面板是否在跑。

    两步判断：端口有没有进程在监听 + 真发一个请求看它答不答。
    只看端口不够——进程卡死时端口照样占着，请求却超时。
    """
    from . import panel_ctl
    info = {"port": panel_ctl.DEFAULT_PORT, "pids": [], "http_ok": False, "url": ""}
    try:
        info["pids"] = panel_ctl.listeners(info["port"])
    except Exception:
        info["pids"] = []
    info["url"] = f"http://127.0.0.1:{info['port']}/"
    if info["pids"]:
        try:
            import urllib.request
            with urllib.request.urlopen(info["url"] + "api/status", timeout=3) as r:
                info["http_ok"] = (r.status == 200)
        except Exception:
            info["http_ok"] = False
    return info


def _journal_info() -> dict:
    """「我的单子」概况。"""
    try:
        from . import journal as J
        m = (J.snapshot().get("summary") or {})
        return {"open": m.get("open_count", 0), "closed": m.get("closed_count", 0),
                "float": m.get("float_pnl", 0.0), "realized": m.get("closed_pnl", 0.0)}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def _logs_info() -> dict:
    """日志份数、最新日志名、以及有没有遗留错误标记。"""
    out = {"latest": None, "count": 0, "error_file": None}
    try:
        logs = sorted(C.LOG_DIR.glob("run_*.log"), key=lambda q: q.stat().st_mtime, reverse=True)
        out["count"] = len(logs)
        if logs:
            out["latest"] = logs[0].name
    except Exception:
        pass
    err = C.LOG_DIR / "last_error.txt"
    if err.exists():
        try:
            tail = err.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
            out["error_file"] = tail[-1] if tail else "(空)"
        except Exception:
            out["error_file"] = "(读取失败)"
    return out


def _env_info() -> dict:
    """Python 版本 / 代理 / 数据盘剩余。"""
    import shutil
    import sys as _sys
    out = {"python": _sys.version.split()[0],
           "proxy": getattr(C, "PROXY", "") or "（直连）",
           "disk_free_gb": None}
    try:
        out["disk_free_gb"] = shutil.disk_usage(str(C.DATA_DIR)).free / (1024 ** 3)
    except Exception:
        pass
    return out


def main() -> int:
    """打印系统状态并给出结论（正常 / 今天没跑 / 上次失败）。"""
    try:
        # Windows 控制台默认 GBK，下面的 ✅/⚠️/❌ 直接 print 会 UnicodeEncodeError；
        # 被重定向到不支持 reconfigure 的流时忽略即可
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    # 统一用北京时间，避免本机时区不同导致"今天"判断错位
    now = pd.Timestamp(C.now_cn())
    print("=" * 66)
    print(f"  系统状态 · {now:%Y-%m-%d %H:%M}（北京时间）")
    print("=" * 66)

    # 1. 上次运行
    lr = _last_run()
    print("\n【上次运行】")
    if not lr:
        # 没有心跳文件 = 从没跑过（第一次部署）或 out 目录被清过
        print(f"  {BAD} 没有任何运行记录（还没跑过）")
        fresh = False
    else:
        st = lr.get("status", "?")
        # 四种状态映射成三种图标；status 缺失/未知时按 WARN 显示，不会 KeyError
        icon = {"ok": OK, "partial": WARN, "failed": BAD, "running": WARN}.get(st, WARN)
        print(f"  {icon} 状态：{st}")
        print(f"     开始：{lr.get('started', '-')}")
        # elapsed 是秒数；没有这个字段（比如崩溃前只写了 running）就显示 -
        print(f"     结束：{lr.get('finished', '-')}   耗时 {lr.get('elapsed', '-')}s")
        if lr.get("error"):
            # 只打印真正的失败原因，空串/None 不占一行
            print(f"     错误：{lr['error']}")
        # 今天跑过没有
        # "YYYY-MM-DD HH:MM:SS" 的前 10 位正好是日期，切成字符串比再解析时间省事，
        # 也避免了时区/纳秒精度这些坑
        started = str(lr.get("started", ""))[:10]
        fresh = started == f"{now:%Y-%m-%d}"
        if not fresh:
            print(f"  {WARN} 今天（{now:%Y-%m-%d}）还没有运行记录")

    # 2. 数据
    days, last_d = _data_age()
    print("\n【数据】")
    if days < 0:
        # -1 是 _data_age 的"一份都没有"哨兵
        print(f"  {BAD} 没有任何日线数据")
    elif days <= 1:
        # 0 天=今天已有；1 天=最后一根停在昨天。后者在 08:00 前完全正常，
        # 因为"今天"那根要等 08:00 收盘才开始算，所以阈值放到 1 而不是 0
        print(f"  {OK} 日线截止 {last_d}（{days} 天前）")
    else:
        print(f"  {WARN} 日线截止 {last_d}，落后 {days} 天")

    # 3. 定时任务（含 Ready / Running / Disabled）
    ti = _task_info()
    print("\n【定时任务】")
    if not ti:
        print(f"  {WARN} 查不到（可能没装，或被权限挡住）")
        print("     安装：powershell -ExecutionPolicy Bypass -File live\\install_task.ps1")
    else:
        # 中英文都归一成英文再判断，后面显示中文
        st_raw = (ti.get("Status") or ti.get("Mode") or ti.get("模式") or "").strip()
        st = {"就绪": "Ready", "待命": "Ready", "正在运行": "Running", "已禁用": "Disabled"}.get(st_raw, st_raw)
        st_cn = {"Ready": "待命（已就绪）", "Running": "正在运行", "Disabled": "已禁用"}.get(st, st or "?")
        icon = OK if st == "Ready" else (WARN if st == "Running" else BAD)
        print(f"  {icon} 状态：{st_cn}")
        for k, v in ti.items():
            if k in ("Status", "Mode", "模式", "Scheduled Task State", "TaskName"):
                continue
            print(f"     {k}: {v}")
        if ti.get("Last Result", "0") not in ("0", "267011"):
            print(f"  {BAD} 上次执行返回 {ti.get('Last Result')}（非 0 表示失败）")

    # 3.1 面板
    wi = _web_info()
    print("\n【面板】")
    if wi["pids"]:
        pid = ", ".join(map(str, wi["pids"]))
        if wi["http_ok"]:
            print(f"  {OK} 运行中  PID {pid}  端口 {wi['port']}")
        else:
            print(f"  {WARN} 端口被占（PID {pid}）但请求无响应，可能卡死")
        print(f"     {wi['url']}")
    else:
        print(f"  {WARN} 没在运行（端口 {wi['port']} 无监听）")
        print("     启动：live\\面板后台.vbs   或   python -m live.web")

    # 3.2 持仓
    ji = _journal_info()
    print("\n【我的单子】")
    if ji.get("error"):
        print(f"  {WARN} 读取失败：{ji['error']}")
    elif not ji.get("open") and not ji.get("closed"):
        print("     还没有记录（可在面板里录入）")
    else:
        print(f"     持仓 {ji['open']} 笔 · 已平 {ji['closed']} 笔")
        print(f"     浮动 {ji['float']:+,.2f} · 已实现 {ji['realized']:+,.2f}")

    # 3.3 日志
    li = _logs_info()
    print("\n【日志】")
    print(f"     共 {li['count']} 份运行日志")
    if li["latest"]:
        print(f"     最新：{li['latest']}")
    if li["error_file"]:
        print(f"  {WARN} last_error.txt：{li['error_file'][:60]}")

    # 3.4 环境
    ei = _env_info()
    print("\n【环境】")
    print(f"     Python {ei['python']} · 代理 {ei['proxy']}")
    if ei["disk_free_gb"] is not None:
        print(f"     数据盘剩余 {ei['disk_free_gb']:.1f} GB")

    # 4. 产出
    print("\n【最近产出】")
    # glob("*") 只取直接子项（不递归）；按 mtime 倒序取最新 3 个，
    # 用 st_mtime 而不是文件名排序，因为文件名里的日期不一定等于写入时间
    latest = sorted(C.OUT_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
    if latest:
        for p in latest:
            # st_mtime 是"UTC 秒"，先按 UTC 解释再转成北京时间显示，
            # 否则在不带时区的机器上会显示成 UTC 时间（差 8 小时）
            ts = pd.Timestamp(p.stat().st_mtime, unit="s", tz="UTC").tz_convert("Asia/Shanghai")
            # {:<28} 左对齐补到 28 格，让右侧时间列对齐
            print(f"     {p.name:<28} {ts:%m-%d %H:%M}")
    else:
        print("     还没有产出文件")

    print("\n" + "=" * 66)
    # 结论区：先判"从没跑过"，再判"上次失败"，最后才是"今天没跑"。
    # 顺序不能反 —— lr 可能是空 dict，后面所有判断都建立在"至少有过一次记录"之上；
    # 读字段一律用 .get()，这样字段缺失只会走到默认分支，不会抛 KeyError
    if not lr:
        print("  结论：还没跑过，先执行 python -m live")
        return 1
    if lr.get("status") == "failed":
        print("  结论：上次运行失败，看 live\\logs\\ 里最新的日志")
        return 1
    if not fresh:
        print("  结论：今天还没跑，可以手动 schtasks /Run /TN BianceDailySignal")
        # 注意这里返回 0 而不是 1：今天没跑只是提醒（可能还没到 08:00），
        # 不该让面板/监控把它当故障
        return 0
    if not wi["pids"]:
        print("  结论：定时任务正常；面板没在运行（不影响 08:00 自动跑）")
        return 0
    print("  结论：正常")
    return 0


if __name__ == "__main__":
    # 只有 `python -m live.status` 才会走到这里：文件里全是 `from . import`，
    # 直接 `python live/status.py` 会因为缺少包上下文报 ImportError
    raise SystemExit(main())
