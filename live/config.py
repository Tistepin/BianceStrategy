# -*- coding: utf-8 -*-
"""
全局配置 —— 只改这一个文件就能调整每天 08:00 的扫描行为。

路径约定（与原项目完全一致）：
    {ROOT}/re/BianceData/{COIN}USDT/1d/{COIN}USDT_futures_1d.csv   ← 日线（本系统增量维护）
    {ROOT}/re/BianceData/{COIN}USDT/3d/{COIN}USDT_futures_3d.csv   ← 3 日线（本系统按锚点重建）

想改币种、代理、推送通道，都改这里。
"""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ============================================================
# 1. 路径
# ============================================================
# 允许用环境变量 BS_ROOT 覆盖（方便在别的机器/沙盒里试跑）
ROOT = Path(os.environ.get("BS_ROOT", r"D:\Python\BianceStrategy"))
# 策略源文件所在目录（参数同步、规则出处）。默认与 ROOT 相同，沙盒试跑时可单独指向真身
STRATEGY_DIR = Path(os.environ.get("BS_STRATEGY", r"D:\Python\BianceStrategy"))
# 数据目录可单独指向（只读挂载真实数据、输出写别处时用）
DATA_DIR = Path(os.environ.get("BS_DATA", str(ROOT / "re" / "BianceData")))
LIVE_DIR = ROOT / "live"
OUT_DIR = LIVE_DIR / "out"        # 每日报告：md / json / html
LOG_DIR = LIVE_DIR / "logs"       # 运行日志
CACHE_DIR = LIVE_DIR / "cache"    # 原始接口响应缓存（断点续抓用）


for _d in (OUT_DIR, LOG_DIR, CACHE_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except OSError as _e:          # 只读环境/沙盒：不阻断，用到时再报错
        print(f"[config] 目录不可写，跳过创建：{_d} ({_e})")

# ============================================================
# 2. 网络通道
# ============================================================
# 不看 Windows 系统代理开关，运行时主动探测：
#     PROXY -> 常见端口(7890/7891/7897/10809/8080/1080) -> 直连
# 所以 Clash 换了端口也能自己找到。想强制某一条，就把 PROXY 写死。
PROXY = os.environ.get("BS_PROXY", "http://127.0.0.1:7890")
USE_PROXY = bool(PROXY)              # PROXY 留空时自动变 False（等于强制直连）
FAPI = "https://fapi.binance.com"      # U 本位合约
TIMEOUT = 20                         # 单次 HTTP 请求超时（秒）
MAX_RETRY = 6                        # 网络层/5xx 的最大重试次数
# 被封 IP 时，如果解除时间超过这么多秒，就直接放弃本次运行（绝不干等）
MAX_BAN_WAIT = 120

# ============================================================
# 3. 币种清单
# ============================================================
# 唯一真相：你脚本顶部的 SYMBOLS 字典（取消注释哪行就算哪个币）。
# 想增删币种、改起线日期 —— 直接改那个文件，本系统每次运行都会重新读。
SYMBOLS_FILE = os.environ.get(
    "BS_SYMBOLS_FILE",
    str(ROOT / "GetCoinKLineData" / "1mGroupBy3Day3.py"),
)

# 只有在 SYMBOLS 读不到 / 为空时，才用下面这份兜底清单
COINS = [
    "BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "AVAX", "SUI",
    "TRX", "ZEC", "HYPE", "XLM", "UNI", "NEAR", "BCH", "DOT", "TAO", "ENA",
    "1000SHIB", "PUMP", "QNT", "AAVE", "1000PEPE", "EVAA", "CRV", "DYDX",
    "XMR", "FIL", "ARB", "LTC", "INJ", "TIA", "ZRO", "RUNE", "SAND",
]
# 注：SHIB / IDO 在币安 U 本位没有对应永续合约（返回 -1121 Invalid symbol），已剔除。
#     SHIB 用 1000SHIB 代替。

# 首日无 3 日线上下文时，至少要有这么多根 3 日线才评估（MA365 需要 365 根才非空）
MIN_BARS_3D = 30

# ---- 起线日期（锚点）人工补钉 ----
# 一般不用填：SYMBOLS 里的日期已经是最优先的来源，其余从旧 3d 文件反推，
# 并缓存到 live/cache/anchors.json。只有想临时压过 SYMBOLS 时才写这里。
START_OVERRIDE: dict[str, str] = {}

# ============================================================
# 4. 时区 / 时间点
# ============================================================
# 你的数据口径：3 日线的 time = UTC 日期 + 8 小时（北京 08:00）。
# 因此每根 3 日线在「起始日 + 3 天」的 08:00 收盘 —— 每天 08:00 跑一次刚好接上换线。
TZ_OFFSET_HOURS = 8
SCHEDULE_TIME = "08:00"              # 计划任务的时点（仅作说明，实际时间在系统任务里配）
FRESH_GRACE_MINUTES = 90             # 预留：08:00 后多久内补跑仍算今天（当前未使用）

# ============================================================
# 5. 推送通道
# ============================================================
# channel 可选：console / file / onebot / smtp，用 + 或 , 分隔
NOTIFY_CHANNEL = os.environ.get("BS_NOTIFY", "console+file+smtp")

# ------------------------------------------------------------
# 密钥读取顺序：环境变量（非空）> live/secrets_local.py > 空
# secrets_local.py 已被 live/.gitignore 排除，部署代码时也不会覆盖它
# ------------------------------------------------------------
try:
    from . import secrets_local as _SL
    _SECRETS = {k: v for k, v in vars(_SL).items() if k.isupper()}
except Exception:
    _SECRETS = {}


def _secret(env_name: str, default: str = "") -> str:
    """先读环境变量（非空才算），再读 secrets_local.py，最后用默认值。"""
    v = os.environ.get(env_name)
    if v:
        return v
    key = env_name[3:] if env_name.startswith("BS_") else env_name
    return _SECRETS.get(key, default)


# --- OneBot v11（NapCat / LLOneBot 等），以后想真推 QQ 就填这几个 ---
ONEBOT_BASE = _secret("BS_ONEBOT_BASE", "http://127.0.0.1:3000")
ONEBOT_TOKEN = _secret("BS_ONEBOT_TOKEN")
ONEBOT_TARGET = _secret("BS_ONEBOT_TARGET")        # 私聊填 QQ 号；群聊填群号
ONEBOT_IS_GROUP = _secret("BS_ONEBOT_IS_GROUP", "0") == "1"

# --- QQ 邮箱 SMTP（另一种零依赖通道）---
SMTP_HOST = "smtp.qq.com"
SMTP_PORT = 465
SMTP_USER = _secret("BS_SMTP_USER")                # 你的 QQ 邮箱
SMTP_AUTH = _secret("BS_SMTP_AUTH")                # 16 位授权码（不是登录密码）
SMTP_TO = _secret("BS_SMTP_TO")                    # 收件人，可留空=发给自己

# ============================================================
# 6. 报告展示用参数（真实仓位参数在各策略文件里，见 rules_*.py）
# ============================================================
# 这两个只用于报告里算"建议仓位/风险敞口"，与回测参数保持同步即可
LEVERAGE = 5                         # 只用于报告里写「仓位建议」，不参与计算
POSITION_PCT = 0.33                  # 同上：每笔保证金占比，仅展示

# 每行报告最多展示的币种数量（超出折叠，避免 QQ 消息过长）
MAX_ROWS_IN_MESSAGE = 12             # 消息里最多列几个信号，超出折叠成「另有 N 个」

# ============================================================
# 7. 运行时杂项
# ============================================================
# 日志保留份数，超出的自动删掉最旧的
LOG_KEEP_RUNS = 60

# 单条消息字符上限（OneBot 私聊约 4500，留足余量），超出会被截断
QQ_MAX_CHARS = 1800


def now_cn() -> datetime:
    """返回北京时间（naive），不依赖本机时区设置。"""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=TZ_OFFSET_HOURS)


def coin_symbol(coin: str) -> str:
    """AVAX -> AVAXUSDT"""
    c = coin.upper().strip()
    return c if c.endswith("USDT") else c + "USDT"


def paths_for(coin: str) -> dict:
    """一个币种的各层数据路径"""
    sym = coin_symbol(coin)
    base = DATA_DIR / sym
    return {
        "sym": sym,
        "base": base,
        "d1": base / "1d" / f"{sym}_futures_1d.csv",
        "d3": base / "3d" / f"{sym}_futures_3d.csv",
    }
