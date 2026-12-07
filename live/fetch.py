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

from __future__ import annotations

import json
import os
import random
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import config as C

COLUMNS = ["time", "open", "high", "low", "close", "volume"]

# K 线接口原始列（币安返回数组）
_RAW_COLS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "count",
    "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]


class BinanceError(RuntimeError):
    pass


def to_ms(ts) -> int:
    """北京时间(naive) -> epoch 毫秒。不依赖本机时区设置。"""
    return int(pd.Timestamp(ts).tz_localize("Asia/Shanghai").timestamp() * 1000)


# ======================================================================
# 通道自动探测：代理开着就走代理，没开就直连
# ======================================================================
# 说明：Windows 的「系统代理」开关只管要不要改全局设置，跟代理软件的端口有没有在听
# 是两件事。Clash 很常见的情况是：系统代理关着，但 7890 端口一直在监听。
# 所以这里不看系统设置，直接探端口 + 发一个真请求。
_COMMON_PORTS = (7890, 7891, 7897, 10809, 8080, 1080)
_ROUTE: dict = {"probed": False, "proxy": None, "desc": ""}


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    """快速探测本机端口是否在监听（0.4 秒超时，不通就跳过，别傻等）。"""
    import socket
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    except Exception:
        return False
    finally:
        s.close()


def _px(proxy: str | None) -> dict | None:
    """把代理地址包成 requests 需要的 proxies 字典。"""
    return {"http": proxy, "https": proxy} if proxy else None


def _probe(proxy: str | None, timeout: float = 8.0) -> str:
    """发一个最轻的请求，确认这条路的状态：ok / ban（能连但被限流）/ fail。"""
    try:
        s = requests.Session()
        s.trust_env = False
        r = s.get(C.FAPI + "/fapi/v1/time", proxies=_px(proxy), timeout=timeout)
        if r.status_code == 200:
            return "ok"
        if r.status_code in (418, 429):
            return "ban"
        return "fail"
    except Exception:
        return "fail"


def resolve_route(force: bool = False, verbose: bool = True) -> tuple[str | None, str]:
    """
    决定本次走哪条路，返回 (代理地址 或 None=直连, 说明)。

    顺序：config.PROXY -> 常见端口(7890/7891/7897/10809/8080/1080) -> 直连
    结果缓存在进程内，不会每个币都重新探一次。
    """
    if _ROUTE["probed"] and not force:
        return _ROUTE["proxy"], _ROUTE["desc"]

    candidates: list[str | None] = []
    if C.PROXY:
        candidates.append(C.PROXY.strip())
    for port in _COMMON_PORTS:
        u = f"http://127.0.0.1:{port}"
        if u not in candidates:
            candidates.append(u)
    candidates.append(None)          # 直连兜底

    for proxy in candidates:
        if proxy:
            host, _, port_s = proxy.replace("http://", "").partition(":")
            if port_s.isdigit() and not _port_open(host or "127.0.0.1", int(port_s)):
                continue                  # 端口没开，直接跳过，省 8 秒
        state = _probe(proxy)
        if state in ("ok", "ban"):
            # ban：线路是通的，只是被限流 —— 仍然选它，让真正的请求把错误说清楚
            desc = f"{proxy}" if proxy else "直连"
            if state == "ban":
                desc += "（IP 被币安限流）"
            _ROUTE.update(probed=True, proxy=proxy, desc=desc)
            if verbose:
                print(f"  [通道] {desc}")
            return proxy, desc

    _ROUTE.update(probed=True, proxy=None, desc="无可用通道")
    if verbose:
        print("  [通道] 代理和直连都试过了，都出不去")
    return None, "无可用通道"


def route_desc() -> str:
    """返回本次选中的通道说明，用于日志和报告。"""
    return _ROUTE["desc"] or "未探测"


class Binance:
    """极简 REST 客户端：复用连接 + 重试 + 权重保护 + 代理。"""

    def __init__(self, base: str = C.FAPI, proxy: str | None = "auto", timeout: int = C.TIMEOUT):
        """建连。proxy='auto' 时自动探测代理或直连。"""
        self.base = base.rstrip("/")
        self.timeout = timeout
        if proxy == "auto":
            proxy, _ = resolve_route()
        self.proxy = proxy
        self.session = requests.Session()
        # 显式指定通道：不依赖系统代理设置（系统代理关着也照样能用本地端口）
        self.session.trust_env = False
        self.proxies = _px(proxy)
        self.used_weight = 0        # 币安回的 X-MBX-USED-WEIGHT-1M，用来核对真实消耗
        self.weight_base = None     # 本进程第一条响应时的基线，用来算"本次运行消耗了多少"
        self.calls = 0              # 本次运行发出的请求数（确定性指标，比权重差值可靠）

        retry = Retry(
            total=3,
            backoff_factor=0.8,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=["GET"],
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    # ---------------- 底层 ----------------
    def _get(self, path: str, params: dict | None = None) -> object:
        """GET + 重试 + 限流处理。418 封禁超过 MAX_BAN_WAIT 直接放弃，绝不干等。"""
        url = self.base + path
        last_err = None
        for attempt in range(C.MAX_RETRY):
            try:
                r = self.session.get(url, params=params, timeout=self.timeout,
                                     proxies=self.proxies)
            except Exception as e:                      # 网络层：超时 / TLS / 连接重置
                last_err = e
                wait = min(30, 2 ** attempt + random.uniform(0, 1))
                print(f"    [网络异常] {type(e).__name__}: {e} -> {wait:.1f}s 后重试")
                time.sleep(wait)
                continue

            if r.status_code == 200:
                self.calls += 1
                try:
                    w = int(r.headers.get("X-MBX-USED-WEIGHT-1M", 0))
                    if self.weight_base is None:
                        self.weight_base = w
                    self.used_weight = max(self.used_weight, w)
                except Exception:
                    pass
                return r.json()

            if r.status_code == 418:                    # IP 被封：绝不干等
                wait = int(r.headers.get("Retry-After", 120))
                if wait > C.MAX_BAN_WAIT:
                    until = datetime.now(timezone.utc) + timedelta(seconds=wait)
                    raise BinanceError(
                        f"IP 被币安限流，解除时间约 {until.astimezone().strftime('%H:%M')}"
                        f"（还有 {wait // 60} 分钟）。本次不再重试，免得越封越久。"
                    )
                print(f"    [418] IP 被限流，等待 {wait}s")
                time.sleep(wait)
                continue

            if r.status_code == 429:                    # 限频：短暂等，最多 3 次
                wait = min(int(r.headers.get("Retry-After", 10)), 60)
                if attempt >= 2:
                    raise BinanceError(f"限频重试 {attempt + 1} 次仍失败，先停一会儿")
                print(f"    [429] 限频，等待 {wait}s")
                time.sleep(wait)
                continue

            if r.status_code in (500, 502, 503, 504):
                wait = min(30, 2 ** attempt + random.uniform(0, 1))
                print(f"    [HTTP {r.status_code}] {wait:.1f}s 后重试")
                time.sleep(wait)
                continue

            # 400 / 404 之类：多半是合约不存在或已下架，直接抛
            raise BinanceError(f"{path} 返回 {r.status_code}: {r.text[:200]}")

        raise BinanceError(f"{path} 重试 {C.MAX_RETRY} 次仍失败: {last_err}")

    # ---------------- 业务 ----------------
    def server_time(self) -> datetime:
        """取币安服务器时间，用于判断网络是否真的通。"""
        ms = self._get("/fapi/v1/time")["serverTime"]
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)

    def exchange_info(self) -> dict:
        """合约元信息（含 onboardDate、status、contractType）。"""
        return self._get("/fapi/v1/exchangeInfo")

    def klines(self, symbol: str, interval: str, start_ms: int | None = None,
               end_ms: int | None = None, limit: int = 1500) -> list:
        """取原始 K 线；遇到 -1121 翻译成人类可读的合约不存在。"""
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_ms is not None:
            params["startTime"] = int(start_ms)
        if end_ms is not None:
            params["endTime"] = int(end_ms)
        try:
            return self._get("/fapi/v1/klines", params)
        except BinanceError as e:
            msg = str(e)
            if "-1121" in msg or "Invalid symbol" in msg:
                raise BinanceError(f"{symbol} 在币安 U 本位不存在或已下架（-1121）") from None
            raise

    def klines_df(self, symbol: str, interval: str, start_ms: int | None = None,
                  end_ms: int | None = None, limit: int = 1500) -> pd.DataFrame:
        """把币安原始 K 线转成项目口径：time = 北京时间（naive, UTC+8）。"""
        rows = self.klines(symbol, interval, start_ms, end_ms, limit)
        if not rows:
            return pd.DataFrame(columns=COLUMNS)
        df = pd.DataFrame(rows, columns=_RAW_COLS)
        df = df.drop_duplicates(subset=["open_time"]).sort_values("open_time")
        for c in ["open", "high", "low", "close", "volume"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df["time"] = (
            pd.to_datetime(df["open_time"], unit="ms", utc=True)
            .dt.tz_convert("Asia/Shanghai")
            .dt.tz_localize(None)
        )
        df = df.dropna(subset=["open", "high", "low", "close"])
        return df[COLUMNS].reset_index(drop=True)


# ======================================================================
# 有效的永续合约清单（一次请求，判断币种是否还能交易）
# ======================================================================
def valid_perpetuals(client: Binance) -> set[str]:
    """拉一次 exchangeInfo，返回当前可交易的 U 本位永续合约集合。"""
    info = client.exchange_info()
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
    p = C.paths_for(coin)
    path = p["d1"]
    path.parent.mkdir(parents=True, exist_ok=True)
    sym = p["sym"]

    old = None
    if path.exists() and not force_full:
        try:
            old = pd.read_csv(path)
            old["time"] = pd.to_datetime(old["time"])
            old = old.dropna(subset=["time"])
        except Exception as e:
            if verbose:
                print(f"  [警告] 旧日线读取失败({e})，改为全量重拉")
            old = None

    if old is not None and len(old):
        start = old["time"].max().normalize() - pd.Timedelta(days=2)
        start_ms = to_ms(start)
        if verbose:
            print(f"  [1d] 增量：从 {start:%Y-%m-%d} 起")
    else:
        start_ms = 0          # 从合约上市第一根开始翻页，别只拿最近 1500 根
        if verbose:
            print("  [1d] 全量拉取上市至今")

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    chunks = []
    cursor = start_ms
    # 增量只要最近几天，没必要每次拉 200/1500 根；权重按 limit 分档，越小越省
    page = 1500 if start_ms == 0 else 100
    while True:
        df = client.klines_df(sym, "1d", cursor, None, limit=page)
        if df.empty:
            break
        chunks.append(df)
        last_time = df["time"].max()
        last_ms = to_ms(last_time)
        if verbose:
            print(f"    已取 {len(df):>4} 根，最新 {last_time:%Y-%m-%d %H:%M}")
        if last_ms >= now_ms or len(df) < page:
            break
        cursor = last_ms
        time.sleep(0.25)

    if not chunks and old is None:
        raise BinanceError(f"{sym} 未取到任何日线")

    new = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=COLUMNS)

    # 覆盖保护：已收盘的 K 线不该变，变了就保留旧值
    anomalies = []
    if old is not None and len(old):
        new, anomalies = _guard_overwrites(old, new)
        for t, col, ov, nv in anomalies[:5]:
            print(f"  [⚠️ 覆盖保护] {sym} {t:%Y-%m-%d} {col}: 本地 {ov:g} → 接口 {nv:g}，已保留本地值")

    if old is not None and len(old):
        merged = pd.concat([old, new], ignore_index=True)
    else:
        merged = new

    merged = (
        merged.drop_duplicates(subset="time", keep="last")
        .sort_values("time")
        .reset_index(drop=True)
    )

    # 只保留有成交的完整列
    merged = merged.dropna(subset=["open", "high", "low", "close"])

    # 数据没变就不重写文件（每天 37 次无谓 IO，还会打扰同步盘/杀毒软件）
    if _needs_write(path, old, merged):
        merged.to_csv(path, index=False, encoding="utf-8-sig")
        tag = "已更新"
    else:
        tag = "无变化"
    if verbose:
        print(f"  [1d] {tag} {len(merged)} 根 -> {path.name} "
              f"({merged['time'].iloc[0]:%Y-%m-%d} ~ {merged['time'].iloc[-1]:%Y-%m-%d})")
    return merged


def _guard_overwrites(old: pd.DataFrame, new: pd.DataFrame,
                      tol_close: float = 0.05, tol_vol: float = 10.0):
    """
    覆盖保护：重新拿到的「已经收盘」的 K 线，如果和本地值差太多，就别覆盖。

    为什么需要：增量会覆盖最后一两根。最后一根还在走，怎么变都正常；
    但倒数第二根已经定了，理论上应该一模一样。如果它突然变了 5% 以上，
    多半是接口抽风或数据错位 —— 宁可保留旧值并告警，也不要写坏历史。

    返回 (过滤后的 new, 异常清单)
    """
    if old is None or old.empty or new is None or new.empty:
        return new, []

    m = old.merge(new, on="time", suffixes=("_old", "_new"))
    if len(m) <= 1:
        return new, []

    m = m.iloc[:-1]          # 最后一根允许变（它在走）
    bad = []
    for _, r in m.iterrows():
        co, cn = float(r["close_old"]), float(r["close_new"])
        if co > 0 and abs(cn / co - 1) > tol_close:
            bad.append((r["time"], "close", co, cn))
            continue
        vo, vn = float(r["volume_old"]), float(r["volume_new"])
        if vo > 0 and vn / vo > tol_vol:
            bad.append((r["time"], "volume", vo, vn))

    if not bad:
        return new, []

    drop = {t for t, *_ in bad}
    return new[~new["time"].isin(drop)].reset_index(drop=True), bad


def _needs_write(path, old: pd.DataFrame | None, new: pd.DataFrame) -> bool:
    """日线内容与本地完全一致就不重写文件，省掉每天 37 次无谓 IO。"""
    if old is None or old.empty or len(old) != len(new):
        return True
    a = old.reset_index(drop=True)
    b = new.reset_index(drop=True)
    if list(a.columns) != list(b.columns):
        return True
    if not a["time"].equals(b["time"]):
        return True
    for c in ("open", "high", "low", "close", "volume"):
        d = (a[c].astype(float) - b[c].astype(float)).abs().max()
        if pd.notna(d) and d > 1e-9:
            return True
    return False


def load_daily(coin: str) -> pd.DataFrame:
    """读本地日线；文件不存在返回空表（不抛异常）。"""
    path = C.paths_for(coin)["d1"]
    if not path.exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"])
    return df.sort_values("time").reset_index(drop=True)


# ======================================================================
# 自检：代理通不通、币安可不可达
# ======================================================================
def preflight() -> tuple[bool, str, "Binance | None"]:
    """返回 (是否可达, 说明, 可复用的客户端)。"""
    try:
        client = Binance()
        st = client.server_time()
        route = route_desc()
        return True, f"币安可达，服务器时间 {st:%Y-%m-%d %H:%M} UTC（{route}）", client
    except Exception as e:
        return (False,
                f"币安不可达：{type(e).__name__}: {e}"
                f"（代理和直连都不通；确认 Clash 在跑，或改 config.PROXY）",
                None)
