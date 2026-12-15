# -*- coding: utf-8 -*-
"""币安 3 日线信号 —— 每日 08:00 自动扫描。

模块：
    config      路径、币种、代理、推送
    fetch       币安 1d 行情增量同步
    build       1d -> 3d（复刻 1mGroupBy3Day3.py 的锚点口径）
    sync_params 从策略源文件抽取参数
    rules_long  开多判定（来自 backtest_contract7_mtf_v11.py）
    rules_short 开空判定（来自 kong/kong_backtest_contract11.py）
    report      报告渲染
    notify      推送（控制台/文件/OneBot/SMTP）
    run_daily   主流程
"""

__version__ = "1.1.0"
