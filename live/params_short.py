# -*- coding: utf-8 -*-
"""【自动生成，请勿手改】参数来自 kong_backtest_contract11.py

改参数 -> 改源文件 -> 跑 python -m live.sync_params
每条后面的注释、以及分组的标题，都是从源文件原样带过来的。
"""

# (跳过非常量) CSV_PATH = rf"F:\Python\BianceStrategy\re\BianceData\{CoinName}USDT\3d\{CoinName}USDT_futures_3d.csv"
# (跳过非常量) DAILY_MA_SOURCE = "prev" if DAILY_MA_MODE == "intraday" else "current"
# (跳过非常量) OUT_PATH = _HERE.parent / f"short_trades_3d_contract11_{DAILY_MA_MODE}.csv"
# (跳过非常量) DAILY_CSV_PATH = _d3_path.parent.parent / "1d" / _d3_path.name.replace("_3d.csv", "_1d.csv")

# ---------- 新增：日线 MA99/120/180/365 止盈止损层（在 v8 原规则之外）----------
DAILY_MA_ENABLED                 = True
DAILY_MA_MODE                    = "close"              # "intraday"=日线 high/low 触及均线；"close"=日线收盘越过，下一根日线开盘执行
DAILY_MA_PERIODS                 = [99, 120, 180, 365]
DAILY_MA_TP_ENABLED              = False
DAILY_MA_SL_ENABLED              = True
INIT_BALANCE                     = 10000.0              # 初始资金 USDT
LEVERAGE                         = 5                    # 杠杆倍数
MARGIN_PCT                       = 0.33                 # 每笔开仓使用当前余额的 33% 作为保证金
FEE_RATE                         = 0.0005               # taker 手续费，单边 0.05%
SLIP_RATE                        = 0.0002               # 单边滑点 0.02%，开平各算一次
MMR                              = 0.004                # 维持保证金率，全仓爆仓判断用
CLOSE_TO_LOW_TH                  = 0.04                 # 收盘距最低点 <4%，才算“收在最低附近”
ENTITY_TO_LOWER_MIN_RATIO        = 1                    # 阴线实体幅度 / 下影线幅度 >= 1，下影太长不做空
DIST_MA10_21                     = 0.15                 # 开盘距 MA10 或 MA21 的百分比阈值
BEAR_ENGULF_80                   = 0.80                 # 阴线跌幅 >= 前阳涨幅 × 80%
DOJI_TH                          = 0.002                # 十字星实体阈值：abs(close-open)/open <= 0.2%
MA180_NEAR_3A                    = 0.03                 # 3a：open 在 MA180 下方 3% 内
DROP_3A                          = 0.03                 # 3a：阴线跌幅 >= 3%
MA180_NEAR_3B                    = 0.05                 # 3b：open 在 MA180 附近 5% 内
DROP_3B                          = 0.08                 # 3b：阴线跌幅 >= 8%
MA180_NEAR_3C                    = 0.01                 # 3c：close 在 MA180 附近 1% 内
DROP_3C                          = 0.03                 # 3c：阴线跌幅 >= 3%

# MA99/120/180/365 都可以作为止盈位
MA_TP_LIST                       = [99, 120, 180, 365]  # 可作为止盈位的均线周期
MA_TP_DIST                       = 0.05                 # 收盘距止盈均线 <=5% -> 下一根开盘平
MA_TP_ENABLE_MIN_DIST            = 0.08                 # 开仓价距该均线 >8% 才启用这条均线止盈
MA_TP_LOW_DIST                   = 0.03                 # 盘中止盈：low 距均线 3% 以内也算触及
MIN_DIST_MA180                   = 0.03                 # 开仓价距 MA180 最小距离，太近不开
MAX_DIST_MA180                   = 0.16                 # 开仓价在 MA180 下方超过 16% 不开
MA180_SLOPE_LOOKBACK             = 10                   # MA180 斜率回看根数
MA180_SLOPE_MAX_UP               = None                 # MA180 涨幅超过该值不开；None 表示不启用
BULL_BREAK_MA21_PCT              = 0.03                 # 阳线收盘 > MA21 × (1+3%) 止损
MA_SHRINK_TH                     = 0.06                 # MA10/MA21 收缩到 6% 以内 + 阳线破 MA10 -> 止损
OPEN_ABOVE_MA21_TOL              = 0.01                 # 1C 允许 open 高于 MA21 最多 1%

# 开仓价距 MA99/120/180/365 任意一条 <9% 就不开，避免止盈空间太小
MIN_DIST_TP_MA_PCT               = 0.09                 # 开仓价距止盈均线的最小距离（否则止盈空间不足）

#   - prev_entity_ratio >= PREV_ENTITY_TO_LOWER_MIN_RATIO
PREV_CLOSE_TO_LOW_TH             = 0.05                 # 前一根阴线「收盘距最低」的容差
PREV_ENTITY_TO_LOWER_MIN_RATIO   = 2.0                  # 前一根阴线「实体/下影」的最小比例

# 且下影 >= HOLD_LONG_LOWER_SHADOW_TH，则下一根开盘平空
HOLD_MA99_NEAR_TH                = 0.10                 # 持仓期收盘距 MA99 的警戒距离
HOLD_LONG_LOWER_SHADOW_TH        = 0.04                 # 持仓期长下影止损阈值
LONG_UPPER_SHADOW_TH             = 0.03                 # 上影 >= 3%
DEATH_CROSS_WINDOW_1A            = 3                    # 死叉当前或前3根内都算 1A
DEATH_CROSS_1A_IGNORE_RESISTANCE = True                 # 1A 跳过阻力位距离过滤
DEATH_CROSS_NEAR_PCT             = 0.03                 # 开仓价距死叉K收盘价 3% 以内才开
DEATH_CROSS_1A_STRONG_BREAK_PCT  = 0.05                 # 收盘距 MA10/21 最近一条 >=5%，算强势破位

# 满足这个形态的信号，即使开仓价在 MA180 下方超过 MAX_DIST_MA180，也放行
DROP_1E_MIN                      = 0.05                 # 1E 跌破形态的最小跌幅
DAILY_WIN                        = []                   # 运行时按窗口缓存的日线数据（内部变量）
