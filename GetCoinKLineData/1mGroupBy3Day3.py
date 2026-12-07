# -*- coding: utf-8 -*-
"""
1m -> 3d K线合成（每个币种带自己的 3 日线起线日期）

用法：
    1. 在 SYMBOLS 里写 "币种": "YYYY-MM-DD"，一行一个币，起线日期就写在币种后面
    2. 直接运行本文件
"""

import glob
import os
import traceback

import pandas as pd

# ================= 配置 =================
# 币种 -> 该币种 3 日线的起线日期（早于这个日期的 K 线全部丢弃，只对该币生效）
#   · 日期比该币上市日还早也没关系：代码会自动吸附到该年数据首日，避免首组残缺
#   · value 写 None 表示不设起点，只用“按年锚点”（每年 1 月 1 日）
SYMBOLS = {
    "BTC": "2019-09-10",  # 857 根
    "AVAX": "2020-09-24",  # 756 根
    "1000PEPE": "2023-05-07",  # 437 根
    "1000SHIB": "2021-05-10",  # 680 根
    "AAVE": "2020-10-18",  # 749 根
    "ADA": "2020-01-31",  # 835 根
    "ARB": "2023-03-23",  # 452 根
    "BCH": "2019-12-21",  # 849 根
    "BNB": "2020-02-12",  # 832 根
    "CRV": "2020-09-03",  # 764 根
    "DOGE": "2020-07-11",  # 781 根
    "DOT": "2020-08-22",  # 767 根
    "DYDX": "2021-09-10",  # 639 根
    "ENA": "2024-04-03",  # 327 根
    "ETH": "2019-11-27",  # 857 根
    "EVAA": "2025-10-04",  # 143 根
    "FIL": "2020-10-18",  # 749 根
    "HYPE": "2025-05-31",  # 185 根
    "INJ": "2022-08-17",  # 525 根
    "LINK": "2020-01-19",  # 840 根
    "LTC": "2020-01-10",  # 842 根
    "NEAR": "2020-10-15",  # 749 根
    "PUMP": "2025-07-12",  # 171 根
    "QNT": "2022-10-22",  # 504 根
    "RUNE": "2020-09-06",  # 763 根
    "SAND": "2021-01-25",  # 715 根
    "SOL": "2020-09-15",  # 759 根
    "SUI": "2023-05-04",  # 438 根
    "TAO": "2024-04-12",  # 324 根
    "TIA": "2023-10-31",  # 378 根
    "TRX": "2020-01-16",  # 840 根
    "UNI": "2020-09-18",  # 758 根
    "XLM": "2020-01-22",  # 839 根
    "XMR": "2020-02-03",  # 834 根
    "XRP": "2020-01-07",  # 843 根
    "ZEC": "2020-02-06",  # 833 根
    "ZRO": "2024-06-20",  # 300 根
    "STRK": "2024-02-21",
    "TRUMP": "2025-01-19",
    "WLD":"2023-07-24",
    "HBAR":"2021-03-17",


}

BASE_DIR = r"D:\Python\BianceStrategy\re\BianceData"

# 按年覆盖锚点：只影响指定年份，一般用不到，留空即可
ANCHOR_OVERRIDE = {}


def get_anchor(year):
    """返回该年的分组锚点（默认每年 1 月 1 日）"""
    return pd.to_datetime(ANCHOR_OVERRIDE.get(year, f'{year}-01-01'))


def process_symbol(coin, start_date=None):
    """处理单个币种，返回 (coin, 条数, 信息)"""
    source_dir = os.path.join(BASE_DIR, f"{coin}USDT", "csvYear_All")
    target_file = os.path.join(BASE_DIR, f"{coin}USDT", "3d", f"{coin}USDT_futures_3d.csv")
    os.makedirs(os.path.dirname(target_file), exist_ok=True)

    # 该币自己的起线日期
    coin_start = pd.to_datetime(start_date) if start_date else None

    all_files = glob.glob(os.path.join(source_dir, f"{coin}USDT_*.csv"))
    all_files.sort()
    if not all_files:
        return coin, 0, f"未找到源文件: {source_dir}"

    all_3d_dfs = []
    for file in all_files:
        df = pd.read_csv(file, usecols=["time", "open", "high", "low", "close", "volume"])
        df['time'] = pd.to_datetime(df['time'])
        df = df.sort_values('time')  # 保证 first/last 取到的是真正的最早/最晚一根

        # 减 8 小时提日期
        df['date_only'] = (df['time'] - pd.Timedelta(hours=8)).dt.date

        # 1m -> 日线
        daily_df = df.groupby('date_only').agg({
            'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'
        }).reset_index()
        daily_df['date_only'] = pd.to_datetime(daily_df['date_only'])
        if len(daily_df) == 0:
            continue

        year = daily_df['date_only'].dt.year.iloc[0]

        # ================= 锚点 =================
        # 先取该年的按年锚点，再和“该币的起线日期”取更晚的那个
        anchor_date = get_anchor(year)
        if coin_start is not None:
            anchor_date = max(anchor_date, coin_start)

        # 晚上线币种：数据首日明显晚于锚点（>3天），用数据首日做锚点，避免首组残缺
        year_first_day = daily_df['date_only'].min()
        if (year_first_day - anchor_date).days > 3:
            anchor_date = year_first_day

        daily_df = daily_df[daily_df['date_only'] >= anchor_date].copy()
        if len(daily_df) == 0:
            continue

        # ================= 分组 =================
        daily_df['days_diff'] = (daily_df['date_only'] - anchor_date).dt.days
        daily_df['group_id'] = daily_df['days_diff'] // 3

        df_3d_year = daily_df.groupby('group_id').agg({
            'date_only': 'first',
            'open': 'first',
            'high': 'max',
            'low': 'min',
            'close': 'last',
            'volume': 'sum'
        }).reset_index(drop=True)

        df_3d_year['time'] = df_3d_year['date_only'] + pd.Timedelta(hours=8)
        df_3d_year = df_3d_year.drop(columns=['date_only'])
        all_3d_dfs.append(df_3d_year)

    if not all_3d_dfs:
        return coin, 0, "无有效数据"

    final_df = pd.concat(all_3d_dfs, ignore_index=True)
    final_df = final_df[['time', 'open', 'high', 'low', 'close', 'volume']]
    # 源文件若有重叠年份，避免写出重复时间戳
    final_df = final_df.drop_duplicates(subset='time', keep='last')
    final_df = final_df.sort_values('time').reset_index(drop=True)
    final_df.to_csv(target_file, index=False, encoding='utf-8-sig')

    first_t = final_df['time'].iloc[0].strftime('%Y-%m-%d')
    last_t = final_df['time'].iloc[-1].strftime('%Y-%m-%d')
    return coin, len(final_df), f"{first_t} ~ {last_t}"


def main():
    results = []
    for coin, start_date in sorted(SYMBOLS.items()):
        start_show = str(start_date) if start_date else "按年锚点"
        print(f"\n{'=' * 60}\n▶ 处理 {coin}   起线: {start_show}")
        try:
            c, n, msg = process_symbol(coin, start_date)
            results.append((c, start_show, n, msg))
            print(f"  ✅ {c}: {n} 条 | {msg}")
        except Exception as e:
            results.append((coin, start_show, 0, f"ERROR: {e}"))
            print(f"  ❌ {coin} 失败: {e}")
            traceback.print_exc()

    # ================= 汇总 =================
    print(f"\n{'=' * 60}\n📊 汇总")
    ok = fail = 0
    for c, start_show, n, msg in results:
        if n > 0:
            ok += 1
            print(f"  ✅ {c:<12} 起线 {start_show:<10} {n:>7} 条  {msg}")
        else:
            fail += 1
            print(f"  ❌ {c:<12} 起线 {start_show:<10} {n:>7} 条  {msg}")

    print(f"\n成功 {ok} 个，失败/空 {fail} 个，共 {len(results)} 个")


if __name__ == '__main__':
    main()
