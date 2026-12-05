# -*- coding: utf-8 -*-
"""
让 `python -m live` 等价于 `python -m live.run_daily`。

    python -m live                # 正常跑
    python -m live --no-fetch     # 用本地数据重算
"""

from .run_daily import main

if __name__ == "__main__":
    raise SystemExit(main())
