# -*- coding: utf-8 -*-
"""
币安 U 本位合约行情抓取（走本地代理）。

只做一件事：把日线维护成 {COIN}USDT_futures_1d.csv，增量、可断点续抓。

为什么只拉 1d 而不是 1m：
    币安所有 K 线都以 UTC 00:00 为界，而你项目的"日期"= (time - 8h).date，
    正好也是 UTC 日界。所以 1d K 线聚合出来的 3 日线，与 1m -> 日线 -> 3 日线
    的结果逐根一致（OHLC 相同、volume 是同一批分钟量求和）。
    38 币 × 3 个月：1m 要下 ~700MB，1d 只要 ~2MB，且请求数少两个数量级。
"""

# 延迟解析类型注解（PEP 563）：写 str | None 这种新语法时，老解释器也不会在导入期求值。
from __future__ import annotations

# 依赖分工：random 给退避加抖动，time 只负责 sleep；datetime 统一带 timezone.utc，
# 换算不依赖本机时区。HTTP 重试分两层——Retry/HTTPAdapter 管连接层，
# 业务层重试在 Binance._get 里（见下）。
import json
import os
import random
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# 项目配置：FAPI/TIMEOUT/MAX_RETRY/PROXY/paths_for 都从这里取。
# 不在本文件硬编码 URL 或数据目录，换网络、换数据盘只改 config 一处。
from . import config as C

# 落盘列名和列序的唯一来源：to_csv 按这个顺序写，read_csv 读回来也是同一顺序，
# _needs_write 才能按列名逐列比较。
COLUMNS = ["time", "open", "high", "low", "close", "volume"]

# K 线接口原始列（币安返回数组）
# 币安返回的是 12 元素数组而不是对象，必须显式给列名，否则列名是 0..11，
# 后面按 "open_time"/"close" 取值会直接 KeyError。实际只用到 open_time 加
# OHLCV 这 6 列，其余（close_time、taker_*、ignore）解析完就会被丢掉。
_RAW_COLS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "count",
    "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]


# 统一的异常类型：网络层（超时/连接重置）和业务层（限流、合约不存在）都归它。
# 上层只 catch 这一种就能决定"跳过这个币"还是"整批停下"，不用认 requests 的十几种异常。
class BinanceError(RuntimeError):
    pass


def to_ms(ts) -> int:
    """北京时间(naive) -> epoch 毫秒。不依赖本机时区设置。"""
    # 入参是 naive 的北京时间（项目里所有 time 列都是这个口径）。
    # 先 tz_localize 明确"这是 Asia/Shanghai"，再 .timestamp() 取 epoch；
    # 少了这一步，naive 时间会按本机时区解释，机器换到 UTC 就整体差 8 小时。
    # tz_localize 只接受 naive 值，传进来带时区会抛 TypeError——调用方都是本地 naive 列。
    # int() 截断小数毫秒；K 线时间都落在整分，截断不会丢精度。
    return int(pd.Timestamp(ts).tz_localize("Asia/Shanghai").timestamp() * 1000)


# ======================================================================
# 通道自动探测：代理开着就走代理，没开就直连
# ======================================================================
# 说明：Windows 的「系统代理」开关只管要不要改全局设置，跟代理软件的端口有没有在听
# 是两件事。Clash 很常见的情况是：系统代理关着，但 7890 端口一直在监听。
# 所以这里不看系统设置，直接探端口 + 发一个真请求。
# 候选端口按命中率排序：7890 是 Clash 默认 http 口，7897 是 Clash Verge，10809 是 v2rayN。
# 7891 / 1080 通常是 socks 口，这里也会按 http 试一次（不通就会被 _probe 判 fail，不会误选）。
# 用元组是因为它是只读常量，顺序就是探测顺序。
_COMMON_PORTS = (7890, 7891, 7897, 10809, 8080, 1080)
# 进程内缓存，probed=False 表示"还没探过"。用 dict 而不是三个全局变量：
# update() 一次写全，读的时候一处取齐，加字段也不容易漏。
_ROUTE: dict = {"probed": False, "proxy": None, "desc": ""}


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    """快速探测本机端口是否在监听（0.4 秒超时，不通就跳过，别傻等）。"""
    # 懒导入 socket：只有真正探路时才用得到，模块顶层 import 对 --help 这类纯本地调用是浪费。
    import socket
    # 默认 TCP。不用 with 是因为要在 finally 里兜底关闭；settimeout 让"半开端口"
    #（防火墙丢包、代理软件卡死）也能在 0.4 秒内返回，否则整轮探测会被一个死端口拖住。
    s = socket.socket()
    s.settimeout(timeout)
    try:
        # connect_ex 成功返回 0，失败返回 errno 而不是抛异常——探活最怕异常打断流程，
        # 这个"返回值即状态"的接口正合适。
        return s.connect_ex((host, port)) == 0
    except Exception:
        # 主机名非法、权限不足之类也当"不通"，探路阶段一律不让异常冒出去。
        return False
    finally:
        # 无论成功失败都释放 fd；不关的话 38 个币 × 6 个端口会把句柄耗光。
        s.close()


def _px(proxy: str | None) -> dict | None:
    """把代理地址包成 requests 需要的 proxies 字典。"""
    # requests 只按 URL 的 scheme 查这张表，所以 http/https 两个键都要给；
    # 只给 https 时，任何 http:// 请求都会静默走直连，探测结果就失真了。
    # 返回 None 表示"不传 proxies 参数"，让请求走直连；传空 dict 反而会覆盖会话默认值。
    return {"http": proxy, "https": proxy} if proxy else None


def _probe(proxy: str | None, timeout: float = 8.0) -> str:
    """发一个最轻的请求，确认这条路的状态：ok / ban（能连但被限流）/ fail。"""
    try:
        # 探活用一次性 Session，用完即弃：总共就几个请求，不值得维护连接池，
        # 也不会把探测的临时状态带进真正的抓取客户端。
        s = requests.Session()
        # 必须关掉环境变量代理，否则 requests 会读 HTTP(S)_PROXY，
        # 探到的就不是这里指定的线路，而是环境变量指的那条。
        s.trust_env = False
        # /fapi/v1/time 是权重最低、无需签名的接口，返回体只有几十字节，最省额度的探活方式。
        r = s.get(C.FAPI + "/fapi/v1/time", proxies=_px(proxy), timeout=timeout)
        if r.status_code == 200:
            return "ok"
        if r.status_code in (418, 429):
            # 线路通、被限流。单独归类，让调用方知道"换条路并不会更好"。
            return "ban"
        return "fail"
    except Exception:
        # 超时 / 连接拒绝 / TLS 失败一律算 fail：探路只关心通不通，不关心为什么不通。
        return "fail"


def resolve_route(force: bool = False, verbose: bool = True) -> tuple[str | None, str]:
    """
    决定本次走哪条路，返回 (代理地址 或 None=直连, 说明)。

    顺序：config.PROXY -> 常见端口(7890/7891/7897/10809/8080/1080) -> 直连
    结果缓存在进程内，不会每个币都重新探一次。
    """
    if _ROUTE["probed"] and not force:
        # 已探过就直接吃缓存：一次探测最坏 8 秒 × 6 条候选，38 个币重复探会把启动拖到几分钟。
        # force=True 留给"刚开/刚关代理，网络环境变了"的场景。
        return _ROUTE["proxy"], _ROUTE["desc"]

    candidates: list[str | None] = []
    # 顺序 = 用户显式配置 > 本机常见端口 > 直连。显式配置排第一，
    # 因为它代表"我知道自己在用什么"，不该被自动探测覆盖。
    if C.PROXY:
        candidates.append(C.PROXY.strip())
    for port in _COMMON_PORTS:
        u = f"http://127.0.0.1:{port}"
        # 去重：C.PROXY 默认就是 7890，不判一下会对同一个端口探两次。
        if u not in candidates:
            candidates.append(u)
    candidates.append(None)          # 直连兜底

    for proxy in candidates:
        if proxy:
            # 解析 host:port。只做"端口是否监听"这一项廉价预检：
            # 端口都没开，那 8 秒的 HTTP 超时纯属浪费；但端口开着 ≠ 能用
            #（可能连的是别的服务），所以下面还要 _probe 发真请求。
            host, _, port_s = proxy.replace("http://", "").partition(":")
            # port_s 必须是纯数字才敢预检；socks5:// 或带路径的地址解析不出来，
            # 就跳过预检直接探测——宁可多等 8 秒，也不误杀一条能用的线路。
            if port_s.isdigit() and not _port_open(host or "127.0.0.1", int(port_s)):
                continue                  # 端口没开，直接跳过，省 8 秒
        state = _probe(proxy)
        if state in ("ok", "ban"):
            # ban：线路是通的，只是被限流 —— 仍然选它，让真正的请求把错误说清楚
            # ok 和 ban 都算"选中"：换下一条多半更差，而且真正的 K 线请求会给出更具体的错误。
            # desc 给人看、proxy 给 requests 用，分开存：直连时 proxy=None 但说明写"直连"。
            desc = f"{proxy}" if proxy else "直连"
            if state == "ban":
                desc += "（IP 被币安限流）"
            _ROUTE.update(probed=True, proxy=proxy, desc=desc)
            if verbose:
                print(f"  [通道] {desc}")
            return proxy, desc

    # 所有候选（含直连）都失败：缓存结论再返回 None。
    # desc 用"无可用通道"而不是空串——preflight 会把它原样拼进报错。
    _ROUTE.update(probed=True, proxy=None, desc="无可用通道")
    if verbose:
        print("  [通道] 代理和直连都试过了，都出不去")
    return None, "无可用通道"


def route_desc() -> str:
    """返回本次选中的通道说明，用于日志和报告。"""
    # 没探过时给"未探测"而不是空串：日志里出现空括号「（）」时，
    # 没法区分"没探"和"探测结果就是空"，排障时容易误判。
    return _ROUTE["desc"] or "未探测"


class Binance:
    """极简 REST 客户端：复用连接 + 重试 + 权重保护 + 代理。"""

    def __init__(self, base: str = C.FAPI, proxy: str | None = "auto", timeout: int = C.TIMEOUT):
        """建连。proxy='auto' 时自动探测代理或直连。"""
        # rstrip("/")：base 末尾带不带斜杠都能拼出 /fapi/...，避免出现 //fapi 这种 URL。
        self.base = base.rstrip("/")
        self.timeout = timeout
        # "auto" 是哨兵值：显式传 None 表示"强制直连"，不传才自动探路。
        if proxy == "auto":
            proxy, _ = resolve_route()
        self.proxy = proxy
        # 整个抓取过程复用同一个 Session：TCP/TLS 握手只做一次，
        # 下面的连接池也只挂在 Session 上，换新 Session 等于把池子扔了。
        self.session = requests.Session()
        # 显式指定通道：不依赖系统代理设置（系统代理关着也照样能用本地端口）
        self.session.trust_env = False
        self.proxies = _px(proxy)
        # 权重口径：X-MBX-USED-WEIGHT-1M 是"滚动 1 分钟已用权重"，不是本次请求的消耗。
        # 所以记一个基线，用 峰值 - 基线 估本次用量；calls 是确定性计数，
        # 不依赖响应头，用来交叉验证（响应头缺失时也有数）。
        self.used_weight = 0        # 币安回的 X-MBX-USED-WEIGHT-1M，用来核对真实消耗
        self.weight_base = None     # 本进程第一条响应时的基线，用来算"本次运行消耗了多少"
        self.calls = 0              # 本次运行发出的请求数（确定性指标，比权重差值可靠）

        # 连接层重试（urllib3）：只管 5xx 和连接失败，4xx 一律不重试。
        # backoff_factor=0.8 → 第 1/2/3 次重试前分别等约 0.8 / 1.6 / 3.2 秒。
        # allowed_methods 只放 GET：GET 幂等，重发安全；限定 allowlist 是为了将来
        # 万一加了 POST，也不会被 urllib3 悄悄重发。
        retry = Retry(
            total=3,
            backoff_factor=0.8,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=["GET"],
        )
        # 池子 8 条连接：够单进程用，也不会把本机 fd 占满。
        # mount 必须 https/http 各挂一次——只挂 https 的话，http 请求不走重试。
        adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    # ---------------- 底层 ----------------
    def _get(self, path: str, params: dict | None = None) -> object:
        """GET + 重试 + 限流处理。418 封禁超过 MAX_BAN_WAIT 直接放弃，绝不干等。"""
        # 重试和限流统一放在这一层，而不是每个接口各写一份：
        # 退避策略只维护一处，以后新增接口自动获得同样行为。
        url = self.base + path
        last_err = None
        # range(C.MAX_RETRY) 是 0..5，共 6 次。attempt 从 0 起，所以 2**attempt 是 1,2,4,8,16,32，
        # 再和 30 取 min 封顶——币安限流按分钟计，等更久没有意义。
        # 注意这是第二层重试：Session 上还有 urllib3 的连接层重试（首发 1 次 + 最多 3 次），
        # 所以单次调用最坏发出 6×4 个请求；两层各自有上限，不会无限重试。
        for attempt in range(C.MAX_RETRY):
            try:
                r = self.session.get(url, params=params, timeout=self.timeout,
                                     proxies=self.proxies)
            except Exception as e:                      # 网络层：超时 / TLS / 连接重置
                # 捕获 Exception 而不是 requests.RequestException：代理层（urllib3/ssl）抛的
                # OSError 不一定被 requests 包装过，漏掉就会把一次可重试的抖动变成整轮失败。
                last_err = e
                # 指数退避 + 0~1 秒随机抖动：38 个币同时重试时，抖动把它们错开，
                # 避免所有请求在同一毫秒又一起打过去。
                wait = min(30, 2 ** attempt + random.uniform(0, 1))
                print(f"    [网络异常] {type(e).__name__}: {e} -> {wait:.1f}s 后重试")
                time.sleep(wait)
                continue

            if r.status_code == 200:
                self.calls += 1
                # 权重头可能缺失（网关/接口差异），int() 也可能遇到脏值。
                # 整段包 try：拿不到就算了，这只是诊断信息，不能因为它影响取数。
                try:
                    w = int(r.headers.get("X-MBX-USED-WEIGHT-1M", 0))
                    # 基线只在第一条成功响应时记录；之后用 max 保留"本分钟内最高水位"。
                    # 中途若有别的脚本也在用同一个 IP，used_weight 只会偏高，不会偏低。
                    if self.weight_base is None:
                        self.weight_base = w
                    self.used_weight = max(self.used_weight, w)
                except Exception:
                    pass
                # 只有 200 才返回。解析失败会抛 ValueError，这里不吞——
                # 接口返回体变了必须让人看见，否则会被当成"没数据"继续跑，最后写出空文件。
                return r.json()

            if r.status_code == 418:                    # IP 被封：绝不干等
                # Retry-After 单位是秒，缺这个头时按 120 秒估。
                wait = int(r.headers.get("Retry-After", 120))
                # 超过 MAX_BAN_WAIT 就不等了：干等半小时会让整轮任务看起来"卡死"。
                if wait > C.MAX_BAN_WAIT:
                    # 用 UTC 算完再 astimezone() 转本机时区显示（本机是东八区时，跟日志时间一致）；
                    # wait // 60 是向下取整的分钟数。
                    until = datetime.now(timezone.utc) + timedelta(seconds=wait)
                    raise BinanceError(
                        f"IP 被币安限流，解除时间约 {until.astimezone().strftime('%H:%M')}"
                        f"（还有 {wait // 60} 分钟）。本次不再重试，免得越封越久。"
                    )
                print(f"    [418] IP 被限流，等待 {wait}s")
                time.sleep(wait)
                continue

            if r.status_code == 429:                    # 限频：短暂等，最多 3 次
                # 限频通常几秒就恢复，最多等 60 秒；再长说明请求打太密，该停手了。
                wait = min(int(r.headers.get("Retry-After", 10)), 60)
                # attempt 从 0 计：第 3 次（0/1/2）仍被限频，再重试大概率还是 429，
                # 直接抛出让 sync_daily 停下这个币，避免越试越久。
                if attempt >= 2:
                    raise BinanceError(f"限频重试 {attempt + 1} 次仍失败，先停一会儿")
                print(f"    [429] 限频，等待 {wait}s")
                time.sleep(wait)
                continue

            if r.status_code in (500, 502, 503, 504):
                # 服务端临时故障，和网络异常共用一套指数退避；列表外的 5xx（如 524）
                # 会落到下面按业务错误处理，不在这里盲目重试。
                wait = min(30, 2 ** attempt + random.uniform(0, 1))
                print(f"    [HTTP {r.status_code}] {wait:.1f}s 后重试")
                time.sleep(wait)
                continue

            # 400 / 404 之类：多半是合约不存在或已下架，直接抛
            raise BinanceError(f"{path} 返回 {r.status_code}: {r.text[:200]}")

        # 能到这里说明 6 次都没拿到 200（网络异常 / 5xx / 短暂限流都等满了），
        # 把最后一次的错误带上，方便判断到底是超时还是连接被拒。
        raise BinanceError(f"{path} 重试 {C.MAX_RETRY} 次仍失败: {last_err}")

    # ---------------- 业务 ----------------
    def server_time(self) -> datetime:
        """取币安服务器时间，用于判断网络是否真的通。"""
        # 接口给毫秒，/1000 得秒；显式 tz=timezone.utc，
        # 否则拿到的是 naive 时间，很容易被下游误当北京时间（差 8 小时）。
        ms = self._get("/fapi/v1/time")["serverTime"]
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)

    def exchange_info(self) -> dict:
        """合约元信息（含 onboardDate、status、contractType）。"""
        # 一次拿全量合约：比逐个 symbol 查省几十倍权重，valid_perpetuals 也只需要这一份。
        return self._get("/fapi/v1/exchangeInfo")

    def klines(self, symbol: str, interval: str, start_ms: int | None = None,
               end_ms: int | None = None, limit: int = 1500) -> list:
        """取原始 K 线；遇到 -1121 翻译成人类可读的合约不存在。"""
        # limit=1500 是币安单次上限，再大接口会拒绝。
        # startTime/endTime 是毫秒、闭区间（两端都包含）；不传就不带该参数，
        # 让接口默认返回"最近 limit 根"。
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_ms is not None:
            params["startTime"] = int(start_ms)
        if end_ms is not None:
            params["endTime"] = int(end_ms)
        try:
            return self._get("/fapi/v1/klines", params)
        except BinanceError as e:
            msg = str(e)
            # -1121 是币安的"Invalid symbol"。这里换成中文提示：
            # 用户看到的应该是"这个币没上合约"，而不是一串错误码。
            if "-1121" in msg or "Invalid symbol" in msg:
                # from None 抑制异常链，报错里就不会再挂一段原始 traceback。
                raise BinanceError(f"{symbol} 在币安 U 本位不存在或已下架（-1121）") from None
            raise

    def klines_df(self, symbol: str, interval: str, start_ms: int | None = None,
                  end_ms: int | None = None, limit: int = 1500) -> pd.DataFrame:
        """把币安原始 K 线转成项目口径：time = 北京时间（naive, UTC+8）。"""
        rows = self.klines(symbol, interval, start_ms, end_ms, limit)
        # 空页返回"带列名的空表"，不是 None：调用方 concat 时列结构仍能对上，
        # 不用到处判 None。
        if not rows:
            return pd.DataFrame(columns=COLUMNS)
        # 币安每行是 12 元素数组，必须显式给列名。
        df = pd.DataFrame(rows, columns=_RAW_COLS)
        # 翻页时 startTime 是闭区间，上一页最后一根会在下一页重复出现；
        # 先按 open_time 去重再排序，保证时间严格递增（后面 iloc[-1] 才是最新）。
        df = df.drop_duplicates(subset=["open_time"]).sort_values("open_time")
        # 接口偶尔把数字返回成字符串；统一转数值，转不了的变 NaN 交给下面 dropna。
        for c in ["open", "high", "low", "close", "volume"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        # 时间三步走：
        #   1) unit="ms" + utc=True：先把 epoch 毫秒按 UTC 解读；
        #   2) tz_convert("Asia/Shanghai")：换成北京时区（+8）；
        #   3) tz_localize(None)：去掉 tzinfo，得到 naive 北京时间。
        # 项目里所有 time 列（CSV、3 日线聚合）都是 naive 北京时间；
        # 留着时区的话，和别的表 merge 会报 "Cannot compare tz-naive and tz-aware"。
        df["time"] = (
            pd.to_datetime(df["open_time"], unit="ms", utc=True)
            .dt.tz_convert("Asia/Shanghai")
            .dt.tz_localize(None)
        )
        # 只丢价格缺失的行：这类 K 线无法参与任何指标。volume 缺失的保留，
        # 免得因为一个量字段把整根 K 线丢掉。
        df = df.dropna(subset=["open", "high", "low", "close"])
        # 按 COLUMNS 固定列序，丢掉 close_time 等辅助列；
        # reset_index 让索引连续，后面按位置取 iloc 才不会错位。
        return df[COLUMNS].reset_index(drop=True)


# ======================================================================
# 有效的永续合约清单（一次请求，判断币种是否还能交易）
# ======================================================================
def valid_perpetuals(client: Binance) -> set[str]:
    """拉一次 exchangeInfo，返回当前可交易的 U 本位永续合约集合。"""
    info = client.exchange_info()
    # 两个条件缺一不可：
    #   contractType == PERPETUAL  排除交割合约（它们不能当永续回测）
    #   status == TRADING          排除已下架 / 暂停交易的 symbol
    # 返回 set 而不是 list：下游只用 in 判断，O(1) 命中，语义上本来就是集合。
    return {
        s["symbol"] for s in info.get("symbols", [])
        if s.get("contractType") == "PERPETUAL" and s.get("status") == "TRADING"
    }


# ======================================================================
# 日线增量同步
# ======================================================================
def sync_daily(client: Binance, coin: str, force_full: bool = False,
               verbose: bool = True) -> pd.DataFrame:
    """
    维护 {COIN}USDT_futures_1d.csv，返回最新日线（含尚未走完的当天）。

    策略：
      · 文件不存在 / force_full  -> 从合约上市日全量拉（BTC 约 3 次请求）
      · 否则                      -> 从最后一根往前 2 天开始补，直到拿到当前
    """
    # 路径统一由 paths_for 给，别在这里手拼字符串：Windows 的 \ 和 POSIX 的 /
    # 混用，是这类脚本最常见的"在我机器上能跑"来源。
    p = C.paths_for(coin)
    path = p["d1"]
    # 首次运行时 1d 目录还不存在：parents=True 顺手建父目录，
    # exist_ok=True 让重复运行不抛 FileExistsError。
    path.parent.mkdir(parents=True, exist_ok=True)
    sym = p["sym"]

    old = None
    if path.exists() and not force_full:
        try:
            old = pd.read_csv(path)
            old["time"] = pd.to_datetime(old["time"])
            # 时间解析不出来的行（NaT）先丢掉：NaT 在 max()/排序里会被静默跳过或排到最后，
            # 留着只会让"哪根是最新"和增量起点算错，最后还把垃圾行写进文件。
            old = old.dropna(subset=["time"])
        except Exception as e:
            # 读旧文件失败不致命：转成全量重拉即可。常见原因——
            # 文件正被 Excel 占用、上次写到一半断电、列名被手工改过。
            if verbose:
                print(f"  [警告] 旧日线读取失败({e})，改为全量重拉")
            old = None

    if old is not None and len(old):
        # 从"最后一根当天 00:00 再往前 2 天"开始。为什么不是只补 1 天：
        #   · 往回多拿一天，让最后一根已经收盘的 K 线也能再校验一次
        #    （覆盖保护需要新旧重叠的区间才能比较）；
        #   · 上次如果恰好在跨日瞬间中断，也能把漏掉的那一根补回来。
        # 代价只是多 1~2 根，几乎不增加权重。
        # normalize() 把时间归到当天 00:00，避免起点落在盘中、
        # to_ms 之后又取到半根。
        start = old["time"].max().normalize() - pd.Timedelta(days=2)
        start_ms = to_ms(start)
        if verbose:
            # 格式化语法 {start:%Y-%m-%d} 直接作用于 Timestamp，等价于 strftime。
            print(f"  [1d] 增量：从 {start:%Y-%m-%d} 起")
    else:
        start_ms = 0          # 从合约上市第一根开始翻页，别只拿最近 1500 根
        if verbose:
            print("  [1d] 全量拉取上市至今")

    # 用 UTC epoch 判断"是否已经追平当前时间"，不要拿 naive 北京时间混着比。
    # now_ms 不用于请求参数，只用于翻页的终止条件。
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    # chunks 先把每页收着，最后一次性 concat：边翻页边 concat 会每页复制整张表，
    # 全量拉 BTC 时要多搬好几遍数据。
    chunks = []
    cursor = start_ms
    # 增量只要最近几天，没必要每次拉 200/1500 根；权重按 limit 分档，越小越省
    # 全量用 1500（单次上限）多拿一点，减少往返次数；增量 100 根就够覆盖那 2 天。
    page = 1500 if start_ms == 0 else 100
    while True:
        df = client.klines_df(sym, "1d", cursor, None, limit=page)
        if df.empty:
            break
        chunks.append(df)
        last_time = df["time"].max()
        last_ms = to_ms(last_time)
        if verbose:
            # :>4 右对齐占 4 格，翻多页时日志能对齐，一眼看出每页拿了多少。
            print(f"    已取 {len(df):>4} 根，最新 {last_time:%Y-%m-%d %H:%M}")
        # 两个终止条件缺一不可：
        #   last_ms >= now_ms  已经拿到当前这根（再翻也只有同一根，永不前进）
        #   len(df) < page     接口给不出更多了（到最新或到数据尽头）
        # 少了任何一个都会死循环。
        if last_ms >= now_ms or len(df) < page:
            break
        # 游标推到"上一页最后一根的开盘时间"，而不是 +1 天：startTime 是闭区间，
        # 下一页会重复返回这根。跨页重复由下面 merged 的 drop_duplicates 兜底，
        # 这样不用关心单根 K 线多长（1d/1h 可以复用同一段逻辑）。
        cursor = last_ms
        # 页间主动睡 0.25s，把请求摊开，避免 38 个币连续翻页时打出 429。
        time.sleep(0.25)

    # 判断的是 old is None 而不是 chunks：旧文件已存在时，接口这轮全挂也不会抛，
    # 会退化成"原样返回旧数据"——离线可用，且绝不写坏文件。
    if not chunks and old is None:
        raise BinanceError(f"{sym} 未取到任何日线")

    # 空页也要建带列名的空表，后面 concat / drop_duplicates 才不会因缺列报错。
    new = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=COLUMNS)

    # 覆盖保护：已收盘的 K 线不该变，变了就保留旧值
    anomalies = []
    if old is not None and len(old):
        new, anomalies, fixes = _guard_overwrites(old, new)
        # 只打前 5 条：一个币数据错乱时可能有几十条，全打会把整屏日志淹掉。
        for t, col, ov, nv in anomalies[:5]:
            # :g 用"最短可读"的浮点格式（0.5 不会写成 0.500000）。
            print(f"  [⚠️ 覆盖保护] {sym} {t:%Y-%m-%d} {col}: 本地 {ov:g} → 接口 {nv:g}，已保留本地值")
        # 最近几天的价格被修正（多数是上次抓早了、收盘价没定稿），记一笔方便对账
        for t, col, ov, nv in fixes[:5]:
            print(f"  [修正] {sym} {t:%Y-%m-%d} {col}: {ov:g} → {nv:g}（约 {(nv / ov - 1) * 100:+.3f}%）")

    if old is not None and len(old):
        # 旧在前、新在后，配合下面 keep="last"：同一时间戳以新数据为准，
        # 因为旧文件里的最后一根可能是在盘中写的半截。
        # 被覆盖保护剔除的异常行已经不在 new 里了，这些时间点 concat 后只剩旧值——
        # 这就是"保留本地值"的落地方式。
        merged = pd.concat([old, new], ignore_index=True)
    else:
        merged = new

    merged = (
        # keep="last" = 保留后出现的那条（新数据）；sort 保证 iloc[0]/iloc[-1]
        # 是最早/最新；reset_index 让索引连续，前面按位置取值的逻辑都依赖它。
        merged.drop_duplicates(subset="time", keep="last")
        .sort_values("time")
        .reset_index(drop=True)
    )

    # 只保留有成交的完整列
    # 这也会丢掉 open_time 解析失败留下的空行，保证写出去的每行都能参与指标计算。
    merged = merged.dropna(subset=["open", "high", "low", "close"])

    # 数据没变就不重写文件（每天 37 次无谓 IO，还会打扰同步盘/杀毒软件）
    # 幂等的关键一步：同样的内容重复跑，文件字节和 mtime 都不变，
    # 增量备份 / 云同步就不会把整个文件反复上传。
    if _needs_write(path, old, merged):
        # utf-8-sig 带 BOM，Excel 双击打开中文列名不乱码；index=False 不写行号列，
        # 否则下次 read_csv 会多出 Unnamed: 0 一列，_needs_write 的列名比较会永远判"有变化"。
        # 注意 to_csv 是直接覆盖目标文件（非原子写），中途崩溃会留下半截文件——
        # 所以上面读旧文件时才用 try 兜底转全量重拉。
        merged.to_csv(path, index=False, encoding="utf-8-sig")
        tag = "已更新"
    else:
        tag = "无变化"
    if verbose:
        # 已经按 time 排序，所以 iloc[0] 是最早、iloc[-1] 是最新。
        # 这里用 iloc 而不是 loc：要的是"第一行/最后一行"的位置语义，
        # 与索引标签无关（reset_index 后两者恰好相同，但表达的意思不同）。
        print(f"  [1d] {tag} {len(merged)} 根 -> {path.name} "
              f"({merged['time'].iloc[0]:%Y-%m-%d} ~ {merged['time'].iloc[-1]:%Y-%m-%d})")
    return merged


def _guard_overwrites(old: pd.DataFrame, new: pd.DataFrame,
                      tol_close: float = 0.05, tol_vol: float = 10.0,
                      recent_days: int = 3, tol_recent: float = 0.20):
    """
    覆盖保护：重新拿到的「已经收盘」的 K 线，和本地差太多就别覆盖。

    分两档，因为两类"变化"性质完全不同：

      · 最近 recent_days 天（默认 3）：允许修正，阈值放宽到 tol_recent(20%)。
        这区间最容易出这种事——上次抓的瞬间收盘价还没定稿、接口短暂返回缓存值，
        几秒/几分钟后再抓就变了。不修正的话，错误的价会一直留在文件里。

      · 更早的历史：阈值 5%。这里的价格理论上永远不该变，变了就是接口抽风、
        数据错位或本地文件被改坏，宁可保留旧值并告警，也不能写坏历史。

    返回 (过滤后的 new, 异常清单, 修正清单)
        异常清单 [(time, col, 旧值, 新值)]  —— 保留旧值、需要告警的
        修正清单 [(time, col, 旧值, 新值)]  —— 已采纳新值、值得记一笔的
    """
    if old is None or old.empty or new is None or new.empty:
        return new, [], []

    # 内连接：只比"新旧都有"的时间点；suffixes 把同名列拆成 close_old / close_new
    m = old.merge(new, on="time", suffixes=("_old", "_new"))
    if len(m) <= 1:
        # 只有一根重叠 = 就是还在走的那根，本来就会变，不用判
        return new, [], []

    # 最后一根是最新（可能还在走），不参与"数据错位"判断
    m = m.iloc[:-1]

    # 最近 N 天的分界线：晚于这个时间点的行走宽松档
    try:
        cutoff = pd.Timestamp(m["time"].max()) - pd.Timedelta(days=recent_days)
    except Exception:
        cutoff = None

    bad, fixed = [], []
    for _, r in m.iterrows():
        is_recent = cutoff is not None and pd.Timestamp(r["time"]) >= cutoff
        limit = tol_recent if is_recent else tol_close

        co, cn = float(r["close_old"]), float(r["close_new"])
        if co > 0 and abs(cn / co - 1) > limit:
            bad.append((r["time"], "close", co, cn))
            continue
        # 收盘价有变化但没超限：记一笔"修正"，方便事后核对
        if co > 0 and abs(cn / co - 1) > 1e-9:
            fixed.append((r["time"], "close", co, cn))

        vo, vn = float(r["volume_old"]), float(r["volume_new"])
        # 成交量只拦"放大"方向：新值超过旧值 10 倍才可疑（比如把累计量当单根量）
        if vo > 0 and vn / vo > tol_vol:
            bad.append((r["time"], "volume", vo, vn))

    if not bad:
        return new, [], fixed

    drop = {t for t, *_ in bad}
    return new[~new["time"].isin(drop)].reset_index(drop=True), bad, fixed


def _needs_write(path, old: pd.DataFrame | None, new: pd.DataFrame) -> bool:
    """日线内容与本地完全一致就不重写文件，省掉每天 37 次无谓 IO。"""
    # 长度不同直接要写（新增/删掉了 K 线）。这是最便宜的一步判断，
    # 先做它能省掉后面整表逐列比较。
    if old is None or old.empty or len(old) != len(new):
        return True
    # reset_index 后再比：两边索引来源不同（一个来自 CSV，一个来自 concat），
    # 索引不是内容的一部分，不该参与比较。
    a = old.reset_index(drop=True)
    b = new.reset_index(drop=True)
    # 列名/列序不一致就必须重写：否则 to_csv 会按新列序落盘，下次读回来列序又变，
    # 每次运行都判"有变化"，幂等就废了。
    if list(a.columns) != list(b.columns):
        return True
    # 时间列用 .equals：严格相等且能正确处理 NaT。换成 (a==b).all() 的话，
    # NaT != NaT 会永远返回 False，等于每天都要重写。
    if not a["time"].equals(b["time"]):
        return True
    for c in ("open", "high", "low", "close", "volume"):
        # 浮点用容差 1e-9：CSV 往返会丢精度（0.1 存成 0.09999999999999999），
        # 要求逐位相等会让"内容没变"永远判不出来。
        d = (a[c].astype(float) - b[c].astype(float)).abs().max()
        # max() 会跳过 NaN，但整列全 NaN 时结果还是 NaN，所以先 pd.notna。
        # NaN 当作"没差异"：这种行下游 dropna 会处理，不值得为它重写文件。
        if pd.notna(d) and d > 1e-9:
            return True
    return False


def load_daily(coin: str) -> pd.DataFrame:
    """读本地日线；文件不存在返回空表（不抛异常）。"""
    path = C.paths_for(coin)["d1"]
    # 返回空表而不是抛 FileNotFoundError：调用方（本地兜底、报告）经常在
    # "这个币还没抓过"的状态下跑，空表能让 concat/merge 自然退化成"没有这部分数据"，
    # 少写一堆 if。
    if not path.exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"])
    # 排序后再返回：文件可能被手工改乱（旧版本也可能按别的顺序写过），
    # 而下游依赖 iloc[-1] 是最新一根。
    # 这里不做读取容错：文件坏了就让异常冒出去——sync_daily 会捕获并转全量重拉，
    # 这里吞掉反而会让人以为"这个币没有历史数据"。
    return df.sort_values("time").reset_index(drop=True)


# ======================================================================
# 自检：代理通不通、币安可不可达
# ======================================================================
def preflight() -> tuple[bool, str, "Binance | None"]:
    """返回 (是否可达, 说明, 可复用的客户端)。"""
    try:
        client = Binance()
        # 成功取到服务器时间 = 网络 + 代理 + 币安接口三方都通，
        # 比 ping 域名更能说明"现在真的能抓数据"。
        st = client.server_time()
        route = route_desc()
        # st 带 UTC 时区，格式化出来就是 UTC 时间（不是北京时间），所以文案里标明 UTC。
        # 顺带把 client 还回去：Session 和代理都建好、也验证过了，
        # 调用方直接拿去用，不必再探一次路。
        return True, f"币安可达，服务器时间 {st:%Y-%m-%d %H:%M} UTC（{route}）", client
    except Exception as e:
        # 失败时把异常类型名带上：requests.Timeout / ProxyError / SSLError
        # 本身就指出了该查哪一层，比一句"连不上"有用得多。
        # 返回三元组而不是抛异常：CLI 想先打印一句人话、再决定退出码。
        return (False,
                f"币安不可达：{type(e).__name__}: {e}"
                f"（代理和直连都不通；确认 Clash 在跑，或改 config.PROXY）",
                None)
