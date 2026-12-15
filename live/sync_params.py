# -*- coding: utf-8 -*-
"""
从你的策略源文件里自动提取参数，生成 params_long.py / params_short.py。

为什么这么做：
    每天跑的信号判定必须和回测用同一套阈值。手抄一份参数，早晚会漂移；
    这里每次运行都从源文件重新生成，源文件永远是唯一真相。

用法：
    python -m live.sync_params          # 生成
    python -m live.sync_params --check  # 只检查有没有漂移，不写文件

实现约定：
    · 不 import 策略文件（那会连带跑一遍回测），只当文本解析；
    · 只认**行首无缩进 + 全大写名字**的顶层赋值，循环体里的临时变量不会被误抓；
    · 参数说明的来源优先级：同一行的行尾注释 > 紧邻上方的注释行 > EXTRA_DOCS；
    · 生成结果用 ast.literal_eval 过滤，表达式/函数调用这类非常量只留一行注释。
"""

from __future__ import annotations

import argparse
import ast                                      # 只用来判断“右边是不是纯字面量”
import re
import sys
from pathlib import Path

from . import config as C

# 两个策略源文件（真身）。路径来自 config.STRATEGY_DIR，可用 BS_STRATEGY 覆盖
LONG_SRC = C.STRATEGY_DIR / "backtest_contract7_mtf_v11.py"
SHORT_SRC = C.STRATEGY_DIR / "kong" / "kong_backtest_contract11.py"

# 顶层赋值：行首没有缩进，名字全大写
# 这个正则只用来说明规则；extract() 里另有一个不带注释部分的版本，
# 因为“值里的 # 是否算注释”必须先判断引号状态，见 _split_comment
ASSIGN_RE = re.compile(r"^([A-Z][A-Z0-9_]*)\s*=\s*(.+?)\s*(?:#.*)?$")

# ======================================================================
# 兜底说明：源文件里既没有行尾注释、也没有紧邻上方注释的参数
# 只在这些位置生效；源文件一旦补了注释，以源文件为准（这里会被忽略）
# ======================================================================
# 键是参数名，值是给报告/人看的中文说明。同名键以最后一次赋值为准
EXTRA_DOCS = {
    # ---- 多头 ----
    "INITIAL_CAPITAL": "初始资金（USDT）",
    "LEVERAGE": "杠杆倍数",
    "POSITION_SIZE_PCT": "每笔保证金占当前余额的比例",
    "FEE_RATE": "手续费率（单边）",
    "SLIPPAGE": "滑点（单边）",
    "DISTANCE_TO_MA": "回踩判定：开盘距 MA10/MA21 的阈值",
    "CHASE_DISTANCE_TO_MA": "追多判定：开盘距 MA10/MA21 的阈值",
    "GOLDEN_CROSS_DISTANCE": "即将金叉：MA10 与 MA21 的最大差距",
    "DEATH_CROSS_DISTANCE": "死叉距离阈值（本文件未直接使用）",
    "NO_BIG_BEAR_CANDLE": "大阴线阈值（实体跌幅）",
    "LOOKBACK_MA": "参与计算的均线周期",
    "MMR": "维持保证金率（爆仓判断用）",
    "UNI_MMR_LIMIT": "全仓维持保证金安全系数",
    "ENABLE_DEATH_CROSS_EXIT": "死叉时是否平多",
    "ENABLE_BREAKDOWN_EXIT": "跌破均线时是否平多",
    "ENABLE_GOLDEN_CROSS_CHASE": "是否允许「即将金叉」时提前买入",
    "STOP_MA_MUST_BELOW_TREND": "日线止损均线须同时低于 MA10/MA21 才算有效支撑",
    "DAILY_TREND_MA": "判断趋势用的日线均线周期",
    "DAILY_WIN": "运行时按窗口缓存的日线数据（内部变量）",
    # ---- 空头 ----
    "OUT_PATH": "交易明细导出路径（仅回测用）",
    "MA_TP_LIST": "可作为止盈位的均线周期",
    "MIN_DIST_TP_MA_PCT": "开仓价距止盈均线的最小距离（否则止盈空间不足）",
    "PREV_CLOSE_TO_LOW_TH": "前一根阴线「收盘距最低」的容差",
    "PREV_ENTITY_TO_LOWER_MIN_RATIO": "前一根阴线「实体/下影」的最小比例",
    "HOLD_MA99_NEAR_TH": "持仓期收盘距 MA99 的警戒距离",
    "HOLD_LONG_LOWER_SHADOW_TH": "持仓期长下影止损阈值",
    "DROP_1E_MIN": "1E 跌破形态的最小跌幅",
}


def _split_comment(text: str) -> tuple[str, str]:
    """
    把 `10000.0     # 初始资金 USDT` 拆成 (值, 注释)。

    不能简单 split("#")：字符串里可能含 #（比如 "commit#1"），
    所以这里按引号状态扫描。
    """
    # quote 记“当前是否在引号里、在哪种引号里”；None 表示不在引号内
    quote = None
    for i, ch in enumerate(text):
        if quote:
            # 引号内：只有遇到同种引号才结束。这里不处理反斜杠转义 ——
            # 策略文件里的参数没有这种写法，为它加状态机不值得
            if ch == quote:
                quote = None
        elif ch in "'\"":
            # 进入引号：记录是单引号还是双引号，必须配对同种才算结束
            quote = ch
        elif ch == "#":
            # 只在引号外遇到的第一个 # 才是注释起点：
            # 左边是值（去空格），右边去掉 # 后就是注释正文
            return text[:i].strip(), text[i + 1:].strip()
    # 没有 # 或引号没闭合（坏行）：整段都当值，注释为空
    return text.strip(), ""


def extract(path: Path) -> dict[str, tuple[str, str, str]]:
    """
    抽取所有顶层常量赋值，返回 {名字: (字面量, 行尾注释, 紧邻上方的注释行)}。

    - 行尾注释原样带到生成的 params_*.py
    - 没有行尾注释时，用它正上方紧挨着的那行注释当说明（源文件里常写成
      「# --- 形态与距离阈值 ---」这种分段标题）
    参数的说明永远以源文件为准，不手写、不漂移。
    """
    # 源文件不存在是硬错误：参数同步必须有真身，不能拿空表糊弄过去
    if not path.exists():
        raise FileNotFoundError(f"找不到策略源文件：{path}")

    out: dict[str, tuple[str, str, str]] = {}
    dup: dict[str, list[str]] = {}      # 同名多次赋值（值不同）的记录，最后统一告警
    pending_comment = ""        # 正上方紧邻的注释（遇到非注释行就清空）

    # splitlines() 只按行切、不留换行符；utf-8 读取（源文件是人类手写的 .py，
    # 一般不带 BOM；万一带 BOM，只有第一行的名字会匹配不上，影响有限）
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()

        # 只认行首无缩进的顶层赋值，避免把循环体里的临时变量当成参数
        # 这里的正则不带注释部分：值里可能有 #，必须交给 _split_comment 判断
        m = re.match(r"^([A-Z][A-Z0-9_]*)\s*=\s*(.+)$", line)
        if m:
            name = m.group(1)
            raw, comment = _split_comment(m.group(2))
            # 同一个名字出现第二次、但值不同 -> 记下来告警。
            # 值相同（重复定义）不告警，因为生成的模块里写一遍就够
            if name in out and out[name][0] != raw:
                dup.setdefault(name, [out[name][0]]).append(raw)
            # 后出现的覆盖先出现的（和 Python 执行语义一致：取最后一次）
            out[name] = (raw, comment, pending_comment)
            # 用掉就清空：一句注释只归它紧接着的那一条赋值
            pending_comment = ""
            continue

        if stripped.startswith("#"):
            # 连续多行注释时，只保留紧挨着的那一行（更上面的会被后者覆盖）
            pending_comment = stripped
        elif stripped:
            # 任何非注释的有效代码行都会打断“紧邻”关系。
            # 空行不清空：允许注释和赋值之间空一行，这在源文件里很常见
            pending_comment = ""

    for name, vals in dup.items():
        # 打到 stderr：不污染正常输出，但重定向日志时仍能看到
        print(f"  [警告] {path.name} 里 {name} 被多次赋值：{vals}，取最后一次", file=sys.stderr)

    return out


def render(module: str, source: Path, params: dict[str, tuple[str, str, str]]) -> str:
    """把参数字典渲染成可执行的 Python 模块文本（保留源文件的注释）。"""
    # 文件头用双引号包多行 docstring：里面提到的命令可以照抄执行。
    # 注意这里用 f-string 只为了插入源文件名 source.name
    lines = [
        "# -*- coding: utf-8 -*-",
        f'"""【自动生成，请勿手改】参数来自 {source.name}',
        "",
        "改参数 -> 改源文件 -> 跑 python -m live.sync_params",
        "每条后面的注释、以及分组的标题，都是从源文件原样带过来的。",
        '"""',
        "",
    ]

    ok_items = []
    for name, (raw, comment, lead) in params.items():
        try:
            # 只放行能被安全求值的字面量：数字/字符串/列表/字典/None 等。
            # 形如 `X = SOME_FUNC()` 的表达式会失败，避免把运行时依赖搬进来
            ast.literal_eval(raw)
        except Exception:
            # 跳过的项写成注释而不是删掉：留个痕迹，人也知道源文件里有什么
            lines.append(f"# (跳过非常量) {name} = {raw}")
            continue
        ok_items.append((name, raw, comment, lead))

    if not ok_items:
        # 一个参数都没抽到：只返回文件头，不留半张空表
        lines.append("")
        return "\n".join(lines)

    # 对齐宽度：名字列取最长名字，值列取最长字面量，保证注释都从同一列开始
    name_w = max(len(n) for n, _, _, _ in ok_items)
    val_w = max(len(r) for _, r, _, _ in ok_items)
    last_lead = None        # 上一次打出的分组标题，用于去重
    for name, raw, comment, lead in ok_items:
        # 没有行尾注释时，把紧邻的上方注释当作分组标题打出来（同样内容只打一次）
        if not comment and lead and lead != last_lead:
            lines.append("")
            lines.append(lead)
            last_lead = lead
        if not comment:
            # 源文件没写说明 -> 用 EXTRA_DOCS 兜底；还没有就留空（注释省略）
            comment = EXTRA_DOCS.get(name, "")
        # 先按最长宽度补空格排好版，最后统一 rstrip 掉行尾空白
        line = f"{name:<{name_w}} = {raw:<{val_w}}"
        if comment:
            line += f"  # {comment}"
        # rstrip()：没有注释的行末尾会残留对齐用的空格，清掉免得 git 里全是空白改动
        lines.append(line.rstrip())

    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    """扫描两个源文件，生成或校验 params_*.py。"""
    ap = argparse.ArgumentParser(description="同步策略参数")
    # store_true：不加 --check 时默认 False = 真写文件；加了就只报告
    ap.add_argument("--check", action="store_true", help="只检查差异，不写文件")
    args = ap.parse_args(argv)

    report = []
    for module, src in (("params_long", LONG_SRC), ("params_short", SHORT_SRC)):
        params = extract(src)
        text = render(module, src, params)
        # 生成到本文件同目录（live/），不依赖当前工作目录 ——
        # 所以在哪个 cwd 下跑，产物都落在正确位置
        dst = Path(__file__).with_name(f"{module}.py")
        old = dst.read_text(encoding="utf-8") if dst.exists() else ""
        # 用 strip() 比较：忽略结尾换行/多余空行的差异，
        # 否则每次都会误判“有变化”而无谓地重写文件
        changed = old.strip() != text.strip()
        report.append((module, src.name, len(params), changed))
        if changed and not args.check:
            dst.write_text(text, encoding="utf-8")

    for module, srcname, n, changed in report:
        flag = "已更新" if changed else "无变化"
        # < 是左对齐补空格：让两行的文件名、参数个数排成整齐的一列
        print(f"  {module:<14} <- {srcname:<34} {n:>2} 个参数  [{flag}]")

    # 有漂移且是 --check 模式 -> 返回 1，方便直接放进 CI / 计划任务里当门禁。
    # `*_, c` 取出四元组的最后一个（changed），前面的字段用不上
    if args.check and any(c for *_, c in report):
        print("\n参数已漂移，跑一次 python -m live.sync_params 同步。")
        return 1
    return 0


if __name__ == "__main__":
    # raise SystemExit(main())：把 main 的返回码当进程退出码，
    # 且不会像 sys.exit() 那样在 IDE 里被当成异常吞掉
    raise SystemExit(main())
