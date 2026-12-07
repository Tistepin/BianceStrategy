# -*- coding: utf-8 -*-
"""【自动生成，请勿手改】参数来自 backtest_contract7_mtf_v11.py

改参数 -> 改源文件 -> 跑 python -m live.sync_params
每条后面的注释、以及分组的标题，都是从源文件原样带过来的。
"""

# (跳过非常量) DATA_PATH = rf"re\{fileName}"
INITIAL_CAPITAL           = 10000.0                      # 初始资金（USDT）
LEVERAGE                  = 5                            # 杠杆倍数
POSITION_SIZE_PCT         = 0.33                         # 每笔保证金占当前余额的比例
FEE_RATE                  = 0.0004                       # 手续费率（单边）
SLIPPAGE                  = 0.0005                       # 滑点（单边）

# --- 形态与距离阈值 ---
DISTANCE_TO_MA            = 0.03                         # 回踩判定：开盘距 MA10/MA21 的阈值
CHASE_DISTANCE_TO_MA      = 0.15                         # 追多判定：开盘距 MA10/MA21 的阈值

# 🚨 核心拆分：分别控制金叉和死叉的阈值
GOLDEN_CROSS_DISTANCE     = 0.03                         # 即将金叉：MA10 与 MA21 的最大差距
DEATH_CROSS_DISTANCE      = 0.005                        # 死叉距离阈值（本文件未直接使用）
CLOSE_NEAR_HIGH_PCT       = 0.025                        # 上影线必须 < 2.5%
BODY_SHADOW_MULTIPLIER    = 2.0                          # 🚀 核心：实体涨幅必须是上影线幅度的 2 倍以上
BIG_BULL_CANDLE           = 0.05                         # 普通大阳线阈值（实体 >= 5%）
POWERFUL_BULL_CANDLE      = 0.08                         # 超级大阳线阈值（实体 >= 8%，用于死叉豁免）
NO_BIG_BEAR_CANDLE        = 0.10                         # 大阴线阈值（实体跌幅）
LOOKBACK_MA               = [10, 21, 99, 120, 180, 365]  # 参与计算的均线周期

# --- 币安风控参数 ---
MMR                       = 0.005                        # 维持保证金率（爆仓判断用）
UNI_MMR_LIMIT             = 1.05                         # 全仓维持保证金安全系数
ENABLE_DEATH_CROSS_EXIT   = True                         # 死叉时是否平多
ENABLE_BREAKDOWN_EXIT     = True                         # 跌破均线时是否平多

# 🚨 开关：是否允许“即将金叉”时买入
ENABLE_GOLDEN_CROSS_CHASE = True                         # 是否允许「即将金叉」时提前买入
DAILY_STOP_ENABLED        = True                         # 日线长均线止损总开关
DAILY_STOP_PERIODS        = [99, 120, 180, 365]          # 用哪几条日线均线
DAILY_STOP_MODE           = "close"                      # "intraday"=日线 low 触及 MA99/120/180/365 即止损【按要求默认】; "close"=日线收盘跌破、下一根日线开盘止损

#      MA21 上方，说明结构已坏，那条线不能当支撑止损用）
STOP_MA_MUST_BELOW_TREND  = True                         # 日线止损均线须同时低于 MA10/MA21 才算有效支撑
DAILY_TREND_MA            = [10, 21]                     # 判断趋势用的日线均线周期
TP_USE_DAILY_MA           = False                        # 止盈不看日线（按需求：止盈只用 3 日线 MA，保持 contract7 原逻辑）
TP_USE_3D_MA_INTRADAY     = False                        # 3 日线止盈保持「3 日线收盘触发」；True=提前到日线粒度（实测更差）
SAME_BAR_PESSIMISTIC      = True                         # 同一根日线内止损与止盈都成立时，止损优先（保守）
DAILY_WIN                 = {}                           # 运行时按窗口缓存的日线数据（内部变量）
