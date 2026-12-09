# -*- coding: utf-8 -*-
"""
体检工具：出问题时先跑这个，一眼看出是网络、数据、还是权限的锅。

    python -m live.doctor

设计原则：每项检查都自己兜住异常，绝不因为某一项查不了就中断整个体检 ——
报告里出现“检查失败：xxx”也比只剩一段栈好。
返回码：0 = 全部正常或有提醒；1 = 存在 ❌ 级失败。
"""

from __future__ import annotations

import sys
from datetime import date, timedelta

import pandas as pd

from . import build, config as C, fetch as F
from . import symbols as SYM

# 三个等级用 emoji 前缀，打印出来一眼能扫。
# WARN 的值末尾带一个空格：补偿 emoji 在终端里的显示宽度，让三档的说明列对齐
# （只影响排版，不参与任何比较 —— 所以下面判断等级时用的是 == BAD / == WARN）。
OK, WARN, BAD = "✅", "⚠️ ", "❌"


# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def _item(level: str, name: str, detail: str) -> tuple[str, str, str]:
    """
    拼一行检查结果：(等级, 名称, 说明)。

    返回元组而不是 dataclass：只有三个字段、只用于打印，
    元组足够，调用处还能直接 for level, name, detail in items 解包。
    """
    return (level, name, detail)


def check_env() -> list:
    """Python 版本与 numpy/pandas/requests 依赖。"""
    # sys.version 形如 "3.11.4 (main, ...) [MSC ...]"，split() 后取第一段就是版本号。
    out = [_item(OK, "Python", sys.version.split()[0])]
    missing = []
    # 模块名是变量，只能用 __import__；这里只验证“能不能导入”，不校验版本。
    for mod in ("pandas", "numpy", "requests"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    # 条件表达式（三元）优先级最低，所以实际是：
    #   ("缺 " + ",".join(missing)) if missing else "pandas / numpy / requests 就位"
    # 只要有缺的，整项就标 ❌；缺的是哪个由 detail 说明。
    out.append(_item(BAD if missing else OK, "依赖", "缺 " + ",".join(missing) if missing else "pandas / numpy / requests 就位"))
    return out


def check_paths() -> list:
    """数据、输出、日志目录是否存在且可写。"""
    out = []
    # 成对遍历 (显示名, 路径)：加一个要检查的目录，只改这一行即可。
    for name, p in (("数据目录", C.DATA_DIR), ("输出目录", C.OUT_DIR), ("日志目录", C.LOG_DIR)):
        if not p.exists():
            # 目录不存在只算 ⚠️ 不算错：首次安装时常还没建，run_daily 会自己补。
            # 这里必须 continue —— 下面要往目录里写探针文件，目录不存在会直接抛异常。
            out.append(_item(WARN, name, f"不存在：{p}"))
            continue
        try:
            # 真写一个文件再删掉，而不是只看 exists()：
            # 只读目录、ACL 挡住、磁盘满这几种情况只有“写”才能暴露出来。
            probe = p / ".dsh_write_test"
            probe.write_text("x", encoding="utf-8")
            # 立刻删掉探针，否则每次体检都在目录里留垃圾（重复跑不留痕）。
            probe.unlink()
            out.append(_item(OK, name, str(p)))
        except Exception as e:
            # 写入失败的原因很杂（PermissionError / OSError / 磁盘满），
            # 统一接 Exception，把原始消息放进 detail 让人自己判断，不在这里分类。
            out.append(_item(WARN, name, f"不可写：{e}"))
    return out


def check_network() -> list:
    """代理和币安接口是否可达。"""
    # preflight() 返回 (是否可达, 说明, 可复用的客户端)，第三个值这里用不上，接成 _。
    ok, msg, _ = F.preflight()
    # 网络不通是 ❌ 而不是 ⚠️：拉不到数据，整个策略就等于没跑。
    return [_item(OK if ok else BAD, "币安", msg)]


def check_symbols() -> list:
    """读 SYMBOLS，看清单和起线日期。"""
    # active() 一次返回三样：币种列表、起线日期映射（只含确实写了日期的币）、来源说明。
    coins, start_map, src = SYM.active()
    # 只列前 10 个，多了补省略号：终端一行放不下，全列会把报告刷屏。
    detail = f"{len(coins)} 个 → " + "、".join(coins[:10]) + ("……" if len(coins) > 10 else "")
    # 少于 3 个币只给提醒 —— 也可能是用户特意只留了两个，不判失败。
    level = OK if len(coins) >= 3 else WARN
    out = [_item(level, "清单", f"{src}：{detail}")]
    if start_map:
        # 起线日是可选配置，没有就整段不输出，不留空标题。
        # dict.items() 是视图对象不支持切片，先 list() 转成列表再取前 8 个。
        out.append(_item(OK, "起线日", "、".join(f"{k}={v}" for k, v in list(start_map.items())[:8])))
    return out


def check_data(coins: list[str]) -> list:
    """逐币看日线是否落后、3d 文件是否存在。"""
    out = []
    # C.now_cn() 是北京时间；只取 .date() 部分。
    # 后面 (today - last1).days：两个 date 相减得 timedelta，.days 才是整数天数。
    # 用北京时间的“今天”而不是机器本地时间，跟交易所 UTC+8 的日线切分保持一致。
    today = pd.Timestamp(C.now_cn()).date()
    # 只数“两个文件都缺”的币，最后用它判断是不是整批都没数据（多半 DATA_DIR 指错了）。
    bogus = 0
    for coin in coins:
        # paths_for 返回 {"d1": Path, "d3": Path}；路径不在各处手拼，只认这一个来源。
        p = C.paths_for(coin)
        # 任一缺失都算缺：3 日线是由日线合成的，缺日线也算不完整（必须两个文件都在才继续读）。
        if not p["d1"].exists() or not p["d3"].exists():
            # continue 跳过下面的 read_csv，否则会抛 FileNotFoundError 让整项检查崩掉。
            out.append(_item(WARN, C.coin_symbol(coin), "缺数据文件（跑一次 run_daily 会补）"))
            bogus += 1
            continue
        d1 = pd.read_csv(p["d1"])
        d3 = pd.read_csv(p["d3"])
        # CSV 里的 time 列读进来是字符串，先 pd.to_datetime 再 max()，
        # 否则按字符串比较会得出错误的最大值（"2026-9-1" > "2026-12-1"）。
        last1 = pd.to_datetime(d1["time"]).max().date()
        last3 = pd.to_datetime(d3["time"]).max().date()
        gap = (today - last1).days
        # 阈值从宽到严依次判断：<=2 天算正常（周末+节假日必然有间隔），
        # 3~5 天提醒，>5 天基本可以断定抓取断了。
        level = OK if gap <= 2 else (WARN if gap <= 5 else BAD)
        # len(d3) 是 3 日线的根数：根数特别少说明文件只写了一半（下载中断）。
        out.append(_item(level, C.coin_symbol(coin),
                         f"1d 到 {last1}（差 {gap} 天）· 3d 到 {last3} · {len(d3)} 根"))
    # 一个都没读到 → 几乎可以断定 DATA_DIR 配错了，单独补一条 ❌。
    # 注意 coins 为空时 0 == 0 也成立，空清单同样会提示。
    if bogus == len(coins):
        out.append(_item(BAD, "数据", "一个都没读到，检查 DATA_DIR 是否指对"))
    return out


def check_params() -> list:
    """策略参数有没有和源文件漂移。"""
    # 延迟导入：sync_params 会连带导入策略模块，开销不小，
    # 整个 doctor 里只有这一项用得到，放函数内避免一启动就付这份成本。
    import contextlib
    import io
    try:
        from . import sync_params as SP
        buf = io.StringIO()
        # sync_params.main 内部会 print，用 redirect_stdout 把它的话吞进 buf，
        # 否则会插进体检报告中把格式冲乱。我们只要它的返回码。
        with contextlib.redirect_stdout(buf):
            # 复用 CLI 入口 --check：返回码非 0 表示参数与源文件有差异。
            # 注意这里只算布尔值，stdout 内容不要了。
            drift = SP.main(["--check"]) != 0
        # 参数漂移是 ⚠️ 不是 ❌：策略还能跑，只是可能不是你以为的那套参数。
        return [_item(WARN if drift else OK, "策略参数",
                      "与源文件有差异，请跑 python -m live.sync_params" if drift else "与源文件一致")]
    except Exception as e:
        # sync_params 自己出问题（文件缺失、导入失败）也只报提醒，
        # 不能因为这一项查不了就让整个体检中断。
        return [_item(WARN, "策略参数", f"检查失败：{e}")]


def check_task() -> list:
    """计划任务是否注册、下次何时跑。"""
    import subprocess
    try:
        # 任务名要和 install_task.ps1 里注册的名字完全一致，改名要两处同步。
        # /FO LIST 让输出变成“字段: 值”一行一条，比表格好解析。
        r = subprocess.run(["schtasks", "/Query", "/TN", "BianceDailySignal", "/FO", "LIST"],
                           capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
        if r.returncode != 0:
            # 非 0 一般是“找不到任务”，也可能是权限不够查不到；
            # 两种情况都按未注册提示，并直接给出修复脚本的路径。
            return [_item(WARN, "计划任务", "未注册（跑 live\\install_task.ps1）")]
        # 中英文关键词都匹配：任务计划程序输出随 Windows 语言版本变化，
        # 只认英文会在中文系统上一条都挑不出来（结果退化成“已注册”）。
        info = [ln.strip() for ln in r.stdout.splitlines()
                if "Next Run" in ln or "Status" in ln or "下次运行" in ln or "状态" in ln]
        # join 后为空就说明一条也没匹配到，用“已注册”兜底，至少证明命令成功了。
        return [_item(OK, "计划任务", " | ".join(info) or "已注册")]
    except Exception as e:
        # 受限账户下 schtasks 可能直接抛异常。只打印异常类型不打印堆栈 ——
        # 体检报告要短，堆栈留给单独运行命令时看。
        return [_item(WARN, "计划任务", f"查不到（{type(e).__name__}），可能被权限挡住")]


def main() -> int:
    """依次跑各项检查并输出报告。"""
    # Windows 控制台默认 GBK，打印 ✅/⚠️/❌ 会 UnicodeEncodeError；
    # pythonw 下 sys.stdout 可能是 None，reconfigure 会抛异常，直接忽略即可。
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    # 74 个等号：常见控制台宽 80 列，留一点边，避免折行。
    print("=" * 74)
    # 格式串写在 f-string 的冒号后面即可按 strftime 规则格式化；
    # 时间来自 C.now_cn()，固定北京时间，不跟机器时区走。
    print(f"  体检 · {pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M}（北京时间）")
    print(f"  项目根：{C.ROOT}")
    print("=" * 74)

    # 先拿一次币种清单，check_data 要用。这是唯一一项有入参的检查。
    coins, _, _ = SYM.active()
    # 注意：这个列表字面量在构造时就把所有检查都跑完了（每个元素都是函数调用，
    # 按顺序求值）。所以顺序就是报告的打印顺序：环境 → 路径 → 网络 → 清单 → 数据 → 参数 → 定时。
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
            # level == BAD 本身是 bool，累加时 True 当 1，省一个 if。
            n_bad += level == BAD
            n_warn += level == WARN
            # {name:<10} 左对齐补到 10 字符宽，让中英文名字后面的说明列大致对齐。
            print(f"  {level} {name:<10} {detail}")

    print("\n" + "=" * 74)
    if n_bad:
        # 有 ❌ 就返回 1：.bat / 计划任务可以靠 errorlevel 决定要不要告警。
        print(f"  有 {n_bad} 项失败、{n_warn} 项提醒 —— 先处理 ❌")
        return 1
    if n_warn:
        # 只剩提醒时仍返回 0：提醒只说明“有点不对劲”，不该让脚本判成失败。
        print(f"  没有致命问题，{n_warn} 项提醒可以忽略或稍后处理")
        return 0
    print("  全部正常")
    return 0


if __name__ == "__main__":
    # 把 main 的返回码交给系统（0/1）。
    raise SystemExit(main())
