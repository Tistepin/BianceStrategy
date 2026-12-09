# -*- coding: utf-8 -*-
"""
本地网页面板。启动后浏览器打开 http://127.0.0.1:8765 就能看。

    python -m live.web                 # 启动并自动开浏览器
    python -m live.web --port 9000     # 换端口
    python -m live.web --no-browser    # 不自动开

只读：面板不发任何交易指令，也不改动数据文件。

补充说明（读代码前先分清两类接口）：
    GET  /api/*        —— 纯读：只读 CSV / JSON / 日志，不写盘。
    POST /api/journal/* —— 唯一的写入口：只写“交易记录”这一份账本，
                        不碰行情数据、不改策略参数。所谓“只读”指的就是行情侧。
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

# 页面文件按“本文件所在目录”定位，而不是用 C.ROOT 或当前工作目录：
# 面板可能是双击 .bat 起来的，那时 cwd 不一定是项目根，用 __file__ 才稳。
HERE = Path(__file__).parent
# pathlib 的 / 运算符是路径拼接（不是除法），Windows 上自动用反斜杠，跨平台不用管分隔符。
DASH = HERE / "dashboard.html"

# 后端存的是英文状态码，这里翻译成中文再给前端。
# .get(x, x) 的第二个参数是“查不到就原样返回”——以后后端多一种状态，
# 前端最多显示英文，不会变成空白。
STATUS_CN = {"fresh": "换线", "upcoming": "待换", "stale": "落后", "empty": "无数据", "error": "失败"}


# ======================================================================
# 数据读取
# ======================================================================
# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def _last_run() -> dict:
    """读心跳文件 last_run.json。"""
    # run_daily 每跑完一轮就覆写这个文件（含时间、耗时、结果），
    # 面板读它就知道“数据是什么时候更新的”，不用去翻日志。
    p = C.OUT_DIR / "last_run.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        # 三种情况都落在这里：文件还没生成（第一次装）、JSON 写坏
        # （进程被强杀时可能只写了一半）、路径不可读。
        # 统一返回空字典，让页面显示“未知”，不能让一个坏文件把整个接口打成 500。
        return {}


def _task_info() -> dict:
    """查计划任务状态；权限不足时返回空字典。"""
    try:
        # 任务名要和 install_task.ps1 里注册的完全一致，改名得两处同步。
        # encoding 显式指定 gbk：schtasks 的输出跟系统代码页走，中文 Windows 下是 GBK，
        # 用默认编码解会把中文值解成乱码；errors="ignore" 保证个别坏字节不抛异常。
        # timeout=10 防止命令卡住时把 HTTP 请求一起拖死。
        r = subprocess.run(["schtasks", "/Query", "/TN", "BianceDailySignal", "/FO", "LIST"],
                           capture_output=True, text=True, timeout=10, encoding="gbk", errors="ignore", creationflags=_NO_WINDOW)
        if r.returncode != 0:
            # 非 0 一般是“找不到任务”，也可能是权限不足查不到，都按“没有”处理。
            return {}
        out = {}
        for line in r.stdout.splitlines():
            # LIST 格式是每行一个“字段: 值”，先过滤掉分隔线、空行这类没有冒号的行。
            if ":" not in line:
                continue
            # 用 partition 而不是 split(":")：值里本来就可能带冒号
            # （时间 10:30:00、日期 2026/12/7 10:30:00），partition 只切第一个冒号，
            # 剩下的原样留在 v 里；split 会把值切碎。
            k, _, v = line.partition(":")
            k, v = k.strip(), v.strip()
            # 只留关心的四个字段。中英文都匹配 —— 输出语言跟系统语言走，
            # 只写英文的话在中文系统上一条都挑不出来。
            if k in ("Next Run Time", "Last Run Time", "Last Result", "Status",
                     "下次运行时间", "上次运行时间", "上次结果", "状态"):
                out[k] = v
        return out
    except Exception:
        # 超时、命令不存在、权限被拒都走这里。任务状态是“锦上添花”的信息，
        # 查不到就不显示，不能因此让首页打不开。
        return {}


def _latest_scan() -> tuple[list[dict], str]:
    """读最新一份 scan_*.csv，转成前端要的行结构。"""
    # 文件名是 scan_YYYY-MM-DD.csv（ISO 日期，补零），所以按字典序排完，最后一个就是最新的，
    # 不必逐个读文件比时间。sorted 对 Path 是按路径字符串比较的。
    files = sorted(C.OUT_DIR.glob("scan_*.csv"))
    if not files:
        # 还没跑过扫描。返回空列表而不是抛异常，前端显示“暂无数据”。
        return [], ""
    # files 非空，取 -1（倒数第一个）不会越界。
    f = files[-1]
    try:
        df = pd.read_csv(f)
    except Exception:
        # 文件正被写入、只有表头、或者编码坏了都会在这里抛。
        # 读不出来就当没有，不能让首页整个 500。
        return [], ""
    # stem 去掉目录和后缀（scan_2026-12-07.csv → scan_2026-12-07），再去掉前缀当日期用。
    asof = f.stem.replace("scan_", "")

    def txt(v) -> str:
        """CSV 里没填的格子读出来是 NaN，直接 str() 会变成 nan 字样，统一转成空串。"""
        # 只在本函数内用到的工具，放在函数里，不污染模块命名空间。
        if v is None:
            return ""
        try:
            # pd.isna 对 list/Series 会返回数组，而数组的 bool 判断会抛
            # “truth value is ambiguous”，所以包 try：真抛了就退回按原值转字符串。
            if pd.isna(v):
                return ""
        except Exception:
            pass
        return str(v)

    rows = []
    # iterrows 逐行遍历，第一个值是索引（RangeIndex，用不到，接成 _）。
    # 注意 r 是 Series，用 r.get("列名") 而不是 r["列名"]：老版本 CSV 可能没这一列，
    # 下标取值会抛 KeyError，get 返回 None，再由 txt() 统一转成空串。
    for _, r in df.iterrows():
        # 结论列为空时按“不开”显示（or 同时兜住 None 和空串两种情况），避免前端出现空标签。
        dec = txt(r.get("结论")) or "不开"
        # 多头/空头理由分开取，后面按结论各用各的。
        long_why, short_why = txt(r.get("开多理由")), txt(r.get("开空理由"))
        rows.append({
            "coin": txt(r.get("币种")),
            # 先查翻译表；查不到就把原值原样显示，绝不丢信息。
            "status": STATUS_CN.get(txt(r.get("状态")), txt(r.get("状态"))),
            # 数值列要判断 NaN：pd.isna 为真就传 None（JSON 里是 null），
            # 前端据此显示“—”；否则转成 float。不能用 v == float("nan") 判断，
            # 因为 NaN 不等于任何值（包括它自己），那样永远为 False。
            "close": None if pd.isna(r.get("收盘")) else float(r["收盘"]),
            "chg": None if pd.isna(r.get("3日涨跌%")) else float(r["3日涨跌%"]),
            "ma10": None if pd.isna(r.get("MA10")) else float(r["MA10"]),
            "ma21": None if pd.isna(r.get("MA21")) else float(r["MA21"]),
            "decision": dec,
            # 多头/空头分开给，前端两列显示；以前只给一条，空头的原因会被多头盖住
            "long_reason": long_why,
            "short_reason": short_why,
            # 三元表达式链按结论挑一条：开多→多头理由，开空→空头理由，
            # 其余（不开）截前 34 个字符 —— 整段理由塞进卡片会把布局撑开。
            "reason": long_why if dec == "开多" else short_why if dec == "开空" else long_why[:34],
        })
    return rows, asof


def _data_age() -> tuple[int, str]:
    """看日线最新到哪天、落后几天。"""
    coins, _, _ = SYM.active()
    # None 表示“还没有任何币读到数据”，区别于“读到 0 天”。
    last = None
    for c in coins:
        # paths_for 统一给出各周期文件的路径，不在各处手拼目录和文件名。
        f = C.paths_for(c)["d1"]
        if not f.exists():
            continue
        try:
            # usecols 只读 time 一列：日线文件有几千行、多列，只取一列能少解析一大半。
            # 读进来的 time 是字符串，先 pd.to_datetime 再 max()，否则按字符串比大小会错。
            t = pd.to_datetime(pd.read_csv(f, usecols=["time"])["time"]).max().date()
        except Exception:
            # 单个文件坏了就跳过这个币，不影响其它币的结论。
            continue
        # 不能直接 max(last, t)：last 是 None 时比较会抛 TypeError，所以先判 None。
        # 取所有币里最新的那天 —— 各币抓取进度可能不一致，报最乐观的才有意义。
        last = t if last is None else max(last, t)
    if last is None:
        # 一根数据都没有时用 -1 表示“未知”，前端据此显示“无”，而不是算出一个荒唐的天数。
        return -1, "无"
    # 两个 date 相减得到 timedelta，.days 才是整数天数。
    # 用 C.now_cn()（北京时间）而不是系统本地时间，跟数据源的日切保持一致。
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
        # 空文件时 max() 会得到 NaN，先挡掉，避免后面拿 NaT 去加 3 天。
        if t.empty:
            continue
        # 3 日线的 time 记的是这根 K 线的“起始日”，
        # 所以最后一根的起始日 + 3 天 = 这根收盘 / 下一根开盘的时刻。
        closed = pd.Timestamp(t.max()) + pd.Timedelta(days=3)
        if closed > pd.Timestamp(C.now_cn()):
            # 只保留“还没到”的时间点：已经过去的时间没法用来倒计时。
            # 多个币各有一条 3 日线，取最早的那个 —— 面板显示“最近一次换线”。
            # 用条件表达式而不是 min()，是因为 best 可能是 None，min(None, x) 会抛异常。
            best = closed if best is None or closed < best else best
    if best is None:
        # 所有币都还没有“未来的换线时间”，返回占位符；空串而不是 None，
        # 免得前端还要额外判 null。
        return "—", ""
    # 带上 +08:00，避免浏览器按本地时区误解
    # （不带偏移的 ISO 串会被 new Date() 当成本地时间，倒计时会整整差 8 小时）。
    return f"{best:%m-%d %H:%M}", f"{best:%Y-%m-%dT%H:%M:%S}+08:00"


def _kline(coin: str, n: int = 150) -> dict:
    """返回 3 日线 + 策略里用到的全部 6 条均线 + 下一根开盘时间。"""
    f = C.paths_for(coin)["d3"]
    if not f.exists():
        # 只回空 bars，前端画个“无数据”就行，不用区分是哪个币缺。
        return {"bars": []}
    df = pd.read_csv(f)
    # 转成 datetime 之后才能做 Timedelta 加减、也才能用 :%Y-%m-%d 这种格式化。
    df["time"] = pd.to_datetime(df["time"])

    # rolling(p).mean()：含当前这根在内、往前数 p 根的收盘均价。
    # 注意它是“回头看的窗口”，所以最前面 p-1 行必然是 NaN —— 下面转 JSON 时要处理。
    periods = [10, 21, 99, 120, 180, 365]          # 与 params_long.LOOKBACK_MA 一致
    for p in periods:
        df[f"ma{p}"] = df["close"].rolling(p).mean()

    # 总根数和首根日期要在 tail 之前取：tail 之后这两项就丢了
    # （total 会永远等于 n，first 也变成“最近 n 根里的第一根”）。
    total = len(df)
    # iloc 是“按位置”取，loc 是“按索引标签”取。这里要的是第一根/最后一根，
    # 与索引值无关，必须用 iloc；万一以后 reset_index 过，loc[0] 也会失效。
    # 边界：文件为空（只有表头）时 iloc[0] 会抛 IndexError，由外层 do_GET 兜成 500；
    # 正常 run_daily 不会产出空文件，所以这里不做额外判断。
    first = f"{df['time'].iloc[0].date()}"
    last_t = pd.Timestamp(df["time"].iloc[-1])
    next_open = last_t + pd.Timedelta(days=3)       # 3 日线首尾相接
    # 只把最近 n 根发给前端：全量几千根会让 JSON 变大、浏览器画图变卡。
    # tail 不会重置索引，所以下面仍按列名/位置取值，不能用 df.loc[0]。
    df = df.tail(n)

    bars = []
    for _, r in df.iterrows():
        bars.append({
            # pandas 的 Timestamp 支持 strftime 风格的格式串，直接写在 f-string 冒号后即可。
            "t": f"{r['time']:%Y-%m-%d}",
            # 必须显式 float()：numpy 的 float64 不是 JSON 能直接序列化的类型，
            # 不转的话 json.dumps 会报错（就算靠 default=str 兜住，也会变成字符串）。
            "o": float(r["open"]), "h": float(r["high"]),
            "l": float(r["low"]), "c": float(r["close"]),
            # 均线前几根是 NaN，转成 None（JSON 里的 null），前端据此断线；
            # 若直接 float(nan) 会输出 NaN，那是非法 JSON，浏览器 JSON.parse 会失败。
            # 键统一用字符串：JSON 的键只能是字符串，显式 str(p) 更清楚。
            "m": {str(p): (None if pd.isna(r[f"ma{p}"]) else float(r[f"ma{p}"]))
                  for p in periods},
        })

    # 取最后一根备用（当前返回的字典里没用到这个变量，保留原样，不做改动）。
    last = bars[-1] if bars else {}
    return {
        "bars": bars,
        "total": total,
        "first": first,
        "last_start": f"{last_t:%Y-%m-%d %H:%M}",
        # last_close 和 next_open 是同一个时间点：3 日线一根接一根，
        # 这根收在哪，下一根就开在哪。两个键都留着是给前端不同位置用。
        "last_close": f"{next_open:%Y-%m-%d %H:%M}",
        "next_open": f"{next_open:%Y-%m-%d %H:%M}",
        # 3d 只用走完的日线，所以新一根要等它第一天走完才画得出来
        "visible_at": f"{next_open + pd.Timedelta(days=1):%Y-%m-%d %H:%M}",
        "periods": periods,
    }


def _logs(n: int = 5, tail: int = 14) -> str:
    """取最近几份运行日志的尾部。"""
    # 按文件修改时间倒序，取最新 n 份。用 st_mtime 而不是文件名排序：
    # 文件名带时间戳也行，但 mtime 才是“什么时候真的写的”，更可靠。
    files = sorted(C.LOG_DIR.glob("run_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    if not files:
        # 直接返回一句人话，调用方不用判断空列表，前端也不会显示一块空白。
        return "（还没有运行日志）"
    out = []
    for f in files:
        # st_mtime 是 Unix 秒数（float）。这里必须两个参数都写：
        # 先 tz="UTC" 声明它是 UTC，再用 tz_convert 转北京时间。
        # 顺序不能反 —— 不指定 tz 会被当成机器本地时间，再转换就整整差 8 小时。
        stamp = pd.Timestamp(f.stat().st_mtime, unit="s", tz="UTC").tz_convert("Asia/Shanghai")
        # errors="ignore"：日志可能被强杀截断成半个字符，忽略坏字节比抛异常好，
        # 日志本来就是给人看的，丢一个字节无所谓。
        lines = f.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
        out.append(f"── {stamp:%m-%d %H:%M}  {f.name}")
        # lines[-tail:] 是负数切片：从倒数第 14 行取到结尾。
        # 文件不足 14 行也不会报错（切片越界不抛异常），正好把整个文件都带出来。
        # 用 extend + 生成器，省掉一个中间列表。
        out.extend("   " + ln for ln in lines[-tail:])
        # 每个文件末尾补一个空串，join 之后就变成空行，几份日志之间才有分隔。
        out.append("")
    return "\n".join(out)


# ======================================================================
# HTTP
# ======================================================================
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        """关掉 http.server 的默认访问日志，避免刷屏。"""
        # 父类的默认实现每次请求都往 stderr 打一行 "GET /api/status 200 -"。
        # 面板每 30 秒轮询 5 个接口，一天就是上万行，必须关掉。
        # *a 是父类按不同情况传进来的可变参数，签名要兼容，这里一个都不用。
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        """统一的响应输出（带 no-store，防止浏览器缓存旧数据）。"""
        # 顺序不能乱：状态行 → 响应头 → 空行(end_headers) → 正文。
        # end_headers() 之后才开始写 body。
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        # Content-Length 必须给：否则浏览器不知道响应到哪结束，可能一直等连接关闭。
        # 注意类型是 str(len(body))，header 只能是字符串。
        self.send_header("Content-Length", str(len(body)))
        # 面板数据每 30 秒就变，no-store 让浏览器别缓存，
        # 否则刷新后看到的还是上一轮的旧数字。
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # body 是 bytes；文本内容在调用处就编码成 UTF-8 了。
        self.wfile.write(body)

    def _json(self, obj):
        """输出 JSON。"""
        # ensure_ascii=False：中文原样输出（不写成 \u4e2d 这种转义），人眼好看也省体积。
        # default=str：兜住 datetime / Timestamp 这类 json 不认识的对象，
        # 不写的话遇到一个时间对象就会 500。
        # 最后还是 .encode("utf-8") —— wfile.write 只收 bytes。
        self._send(200, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        """路由：/ 出页面，/api/* 出数据。"""
        # self.path 是原始请求行里的 "/api/kline?coin=BTC&n=150"。
        # urlparse 拆出路径和查询串；parse_qs 把查询串拆成字典，
        # 注意值永远是列表（?n=1&n=2 会变成 {"n": ["1","2"]}），所以后面要 [0]。
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        try:
            if path in ("/", "/index.html"):
                # 页面文件每次请求现读，改完 dashboard.html 刷新就生效，不用重启服务。
                self._send(200, DASH.read_bytes(), "text/html; charset=utf-8")

            elif path == "/api/status":
                # 页面顶部的状态条：服务器时间、上次跑批、数据新旧、下次换线、计划任务。
                # 这几项各自都有兜底（读不到就返回空/占位），所以不会因为某项失败而整体失败。
                days, through = _data_age()
                nc, nc_ts = _next_close()
                self._json({
                    # 服务器直接给格式化好的北京时间，前端原样显示，
                    # 免得浏览器按自己的时区去解释，显示出 8 小时前的“现在”。
                    "now": f"{pd.Timestamp(C.now_cn()):%Y-%m-%d %H:%M:%S}",
                    "last_run": _last_run(),
                    "data_days": days,
                    "data_through": through,
                    "next_close": nc,
                    "next_close_ts": nc_ts,
                    "task": _task_info(),
                })

            elif path == "/api/scan":
                # asof 跟着 rows 一起回，前端能显示“以下结论截至哪天”，避免旧数据被当成实时。
                rows, asof = _latest_scan()
                self._json({"asof": asof, "rows": rows})

            elif path == "/api/kline":
                # qs.get("coin") 可能返回 None（没传）或空列表，用 or 一次性给默认值。
                # .upper() 统一大写；.replace("USDT","") 去掉后缀，
                # 于是 BTC / btc / BTCUSDT 三种写法都会归一到 BTC。
                coin = (qs.get("coin") or ["BTC"])[0].upper().replace("USDT", "")
                # 同样过一遍默认值；n 不是数字时 int() 会抛 ValueError，
                # 由下面统一的 except 转成 500 —— 只有本面板前端会调它，不做额外校验。
                n = int((qs.get("n") or ["150"])[0])
                self._json(_kline(coin, n))

            elif path == "/api/logs":
                # 包一层 {"text": ...}：顶层直接是字符串的话，前端 fetch().json()
                # 拿到的就是个字符串，还得再判断一次类型；统一回对象更省事。
                self._json({"text": _logs()})

            elif path == "/api/journal":
                # 交易账本的快照由 journal 模块自己算，面板只负责转发，不掺业务逻辑。
                self._json(J.snapshot())

            else:
                self._send(404, b"not found", "text/plain")
        except Exception as e:
            # 兜住所有没预料到的异常：把异常类型和消息回给浏览器，
            # 比直接断开连接好排查（前端会把它显示在页面上）。
            # 正文必须 encode("utf-8") 成 bytes 才能写；用 UTF-8 才能正确表示中文消息。
            self._send(500, f"{type(e).__name__}: {e}".encode("utf-8"), "text/plain; charset=utf-8")

    def do_POST(self):
        """
        只开放三个写接口：开仓 / 平仓 / 删除。

        body 是 JSON；出错统一回 400 + 人类可读的原因，
        前端直接弹出来给用户看，不会静默失败。

        关于“重复提交”：开仓不做去重，点两次就真的记两笔
        （同一币可能分批开仓，所以这里没有幂等键，前端要自己加确认框）；
        平仓/删除靠 journal 层校验状态（已平过的、找不到的 id 都会 raise），
        重复点不会把账目改坏，而是得到一条明确报错。
        """
        # 只看路径，不看查询串：这三个接口的参数全在 body 里。
        u = urlparse(self.path)
        try:
            # 必须按 Content-Length 精确读 n 个字节：不读够 / 读过头都会让
            # 这条 keep-alive 连接上的后续请求错位。
            # 头部缺失时 or 0 → read(0) → 空 body，交给下面 or "{}" 兜成空对象。
            n = int(self.headers.get("Content-Length") or 0)
            # json.loads("") 会抛异常，所以空 body 先替换成 "{}"，
            # 让“没带参数”走到后面的业务校验，而不是在这一步就 400。
            payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            # 长度不是数字、body 不是合法 JSON、编码不是 UTF-8 —— 都是请求本身坏了，
            # 回 400 并直接 return；继续往下走的话 payload 是未绑定的，会抛 NameError。
            self._send(400, b"bad json", "text/plain; charset=utf-8")
            return

        try:
            if u.path == "/api/journal/open":
                # payload.get("键", 默认值)：前端少传字段也不会 KeyError。
                # 必填项（coin/side/entry/margin）不给默认值 → None，
                # 由 journal 层的校验统一 raise ValueError，错误提示只有一份。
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
                # 成功后把“这一笔”和“最新总览”一起回给前端：
                # 前端拿 snapshot 直接重绘，省一次 GET，也就少一次竞态机会。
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
                # 删除没有“返回那一笔”的概念，所以只回快照。
                J.delete_trade(payload.get("id"))
                self._json({"ok": True, "snapshot": J.snapshot()})


            else:
                # 404 也走 _send，本身不抛异常，所以不会被下面的 except 改写成 400。
                self._send(404, b"not found", "text/plain")
        except Exception as e:
            # 走到这里的异常基本都是参数不合法（journal 层 raise ValueError，
            # 消息是中文人话），所以用 400 而不是 500：
            # 语义是“请求有问题”，前端把这句话原样弹给用户即可。
            # f"{e}" 只要消息，不带异常类型 —— 那是给人看的提示，不是日志。
            self._send(400, f"{e}".encode("utf-8"), "text/plain; charset=utf-8")


def _ensure_std_streams() -> None:
    """
    pythonw.exe 启动时没有控制台，sys.stdout/stderr 是 None，print 会直接抛异常。
    这里把输出重定向到 logs/panel.log，保证后台启动（无窗口）也能跑。

    只补“确实为 None”的那一个流：管道重定向时可能只有一个流缺失，
    另一个是好的（比如 stdout 接管道、stderr 仍是 None）。
    """
    if sys.stdout is not None and sys.stderr is not None:
        # 正常情况下（从命令行启动）两个都在，什么都不做，直接返回。
        return
    try:
        # parents=True 连父目录一起建；exist_ok=True 表示已存在也不报错（幂等）。
        C.LOG_DIR.mkdir(parents=True, exist_ok=True)
        # 追加模式：多次启动不会覆盖历史日志。
        # buffering=1 是行缓冲 —— 每写一行就落盘，进程被强杀时最多丢最后一行。
        f = open(C.LOG_DIR / "panel.log", "a", encoding="utf-8", buffering=1)
    except Exception:
        # 连日志都开不了（目录只读、磁盘满）：退化成内存里的 StringIO。
        # 输出等于丢了，但进程还能跑 —— 面板起不来比丢日志严重得多。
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
    # 用 with 保证探测完立刻关掉 socket，不留悬着的句柄 ——
    # 探测完紧接着就要 bind 同一端口，句柄缠着容易出问题。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        # 本机端口探测正常是毫秒级，0.6 秒足够；超时留短一点，
        # 免得防火墙丢包时把启动卡在这里。
        s.settimeout(0.6)
        # 用 connect_ex 不用 connect：前者返回错误码（0 = 连上了 = 有人监听），
        # 后者连不上会抛异常，调用处还得包 try。
        return s.connect_ex((host, port)) == 0


def main(argv=None) -> int:
    """启动本地 HTTP 服务并自动打开浏览器；已在运行则只打开浏览器。"""
    # 必须在任何 print 之前调用：pythonw 下 stdout 是 None，先 print 就崩了。
    _ensure_std_streams()
    # 控制台默认 GBK，打印面板里的中文/符号可能 UnicodeEncodeError。
    # 补救失败也无所谓（比如流是不可 reconfigure 的包装对象），吞掉即可。
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="本地面板")
    # 默认端口要和 panel_ctl.DEFAULT_PORT 保持一致，否则 status/stop 会找错进程。
    ap.add_argument("--port", type=int, default=8765)
    # 默认只绑回环地址：面板没有任何认证，绑 0.0.0.0 等于把持仓和账本暴露给局域网。
    ap.add_argument("--host", default="127.0.0.1")
    # store_true：不传是 False（默认开浏览器），传了变 True 不自动开。
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    if not DASH.exists():
        # 页面文件丢了（没打包、放错目录）先给一句明确提示，
        # 比服务起来了每个请求都 404 好排查。
        print(f"找不到页面文件：{DASH}")
        return 1

    # 末尾带 / 表示访问根路径（对应下面路由里的 "/"），
    # 而不是让浏览器去猜某个文件；打印和打开浏览器时都用这一份字符串。
    url = f"http://{args.host}:{args.port}/"

    # 已经在跑：不重复起服务，直接把浏览器叫起来
    # （Windows 下重复绑同一端口也能“成功”，两个进程抢同一端口时
    #  请求落到哪个是不可控的，行为会变得莫名其妙，所以先探测再决定）。
    if _port_in_use(args.host, args.port):
        print("=" * 56)
        print(f"  面板已经在运行：{url}")
        print("  （本次不再启动新服务，只是帮你把浏览器打开）")
        print("=" * 56)
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    try:
        # ThreadingHTTPServer：每个请求一个线程，某个请求慢（比如读大 CSV）
        # 不会把整个面板卡住。
        srv = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        # 竞态兜底：探测之后、绑定之前被别人抢走了
        # 这个窗口很小但确实存在，所以绑定失败也要给出人能看懂的提示，而不是抛栈。
        print(f"端口 {args.port} 已被占用（{e}）")
        print(f"如果那是本面板，直接打开：{url}")
        return 1

    print("=" * 56)
    print(f"  币安 3 日线面板已启动：{url}")
    print(f"  数据目录：{C.DATA_DIR}")
    print("  关闭窗口或按 Ctrl+C 停止")
    print("=" * 56)

    if not args.no_browser:
        # 延迟 1 秒再开，等 serve_forever() 真正把监听挂起来。
        # 立刻开的话浏览器可能抢在前面，先收到“连接被拒绝”。
        # Timer 是独立线程，start() 之后不阻塞主流程（下面还要 serve_forever）。
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        # 阻塞在请求循环里，直到 Ctrl+C 或进程被杀。
        srv.serve_forever()
    except KeyboardInterrupt:
        # Ctrl+C 是正常停止方式，不算错误，打一行提示就好。
        print("\n已停止")
    finally:
        # 无论怎么退出都关掉监听 socket，否则端口要等进程彻底消失才释放，
        # 下次启动会误判成“已经被占用”。
        srv.server_close()
    return 0


if __name__ == "__main__":
    # 把 main 的返回码交给系统（0 正常 / 1 启动失败），批处理可以据此判断。
    raise SystemExit(main())
