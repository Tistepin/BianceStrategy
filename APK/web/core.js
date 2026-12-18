/*
 * core.js —— 手机版「币安 3 日线信号」的全部计算规则（纯 JavaScript，无第三方依赖）
 * ============================================================================
 *
 * 这是从 live/ 目录的 Python 规则逐条移植过来的手机端引擎：
 *
 *   config.py        → SYMBOLS（41 个币 + 起线日期）、时间口径
 *   build.py         → build3d(): 1 日线聚合 3 日线、逐年锚点、barState()
 *   rules_long.py    → prepareLong() / evaluateLong() / stopReference() / resistanceReference()
 *   rules_short.py   → prepareShort() / evaluateShort() / tpReference()
 *   exit_plan.py     → shortPlan() / longPlan() / renderPlan()
 *   params_long.py   → PL      params_short.py → PS
 *
 * 设计约束：
 *   1. 不依赖网络、不依赖 Python。Node 里可以做对拍测试，浏览器/WebView 里直接跑。
 *   2. 数值口径、入场条件、过滤顺序都照 Python 原逻辑写；每个函数上标了来源。
 *   3. 只用 ES2018 语法，Android 老 WebView 也能跑。
 *   4. 所有时间统一按「北京时间」处理，不受手机所在地时区影响：
 *        - 日线原始 openTime 是 UTC 毫秒（币安日线 00:00 UTC 开盘 = 北京 08:00）
 *        - 3 日线的 t 是「北京时间墙上时间」的毫秒（首日 08:00）
 *        - nowMs 是真实 UTC 毫秒；nowWall = nowMs + 8h 即为北京墙上时间。
 *
 * ⚠️ 和电脑版的已知有意差异（手机手动按钮场景）：
 *   · 只使用「已经收盘」的日线：按 kline 的 closeTime 判定（openTime+1天-1ms <= now）。
 *     电脑版在每天 08:00 后运行，用「日期早于今天」过滤，两者在正常运行时间等价；
 *     手机可能随时点按钮（例如早上 07:00），本版不会拿尚未收盘的日线凑数。
 *   · 不做定时、不发邮件、不写 F 盘；数据只缓存在手机 App 私有目录。
 */

(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.BianceCore = factory();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // ==========================================================================
  // 0. 常量 / 配置（来自 live/config.py 与 params_*.py）
  // ==========================================================================
  const DAY = 86400000;          // 一天的毫秒数
  const TZ = 8 * 3600000;        // 北京时间偏移
  const MIN_BARS_3D = 30;        // 少于 30 根 3 日线不判定（config.MIN_BARS_3D）
  const FAPI = 'https://fapi.binance.com';

  // config.SYMBOLS：41 个币种与起线日期（唯一来源）
  // 键是币名（不带 USDT）；值是起线日期或 null（null = 每年 1 月 1 日锚点）。
  const SYMBOLS = {
    'BTC': '2019-09-10', 'AVAX': '2020-09-24', '1000PEPE': '2023-05-07',
    '1000SHIB': '2021-05-10', 'AAVE': '2020-10-18', 'ADA': '2020-01-31',
    'ARB': '2023-03-23', 'BCH': '2019-12-21', 'BNB': '2020-02-12',
    'CRV': '2020-09-03', 'DOGE': '2020-07-11', 'DOT': '2020-08-22',
    'DYDX': '2021-09-10', 'ENA': '2024-04-03', 'ETH': '2019-11-27',
    'EVAA': '2025-10-04', 'FIL': '2020-10-18', 'HYPE': '2025-05-31',
    'INJ': '2022-08-17', 'LINK': '2020-01-19', 'LTC': '2020-01-10',
    'NEAR': '2020-10-15', 'PUMP': '2025-07-12', 'QNT': '2022-10-22',
    'RUNE': '2020-09-06', 'SAND': '2021-01-25', 'SOL': '2020-09-15',
    'SUI': '2023-05-04', 'TAO': '2024-04-12', 'TIA': '2023-10-31',
    'TRX': '2020-01-16', 'UNI': '2020-09-18', 'XLM': '2020-01-22',
    'XMR': '2020-02-03', 'XRP': '2020-01-07', 'ZEC': '2020-02-06',
    'ZRO': '2024-06-20', 'STRK': '2024-02-21', 'TRUMP': '2025-01-19',
    'WLD': '2023-07-24', 'HBAR': '2021-03-17'
  };
  const COINS = Object.keys(SYMBOLS);

  // 来自 live/params_long.py（自动生成文件，不要在这里手改；改参数请改源策略后重新生成）
  const PL = {
    DISTANCE_TO_MA: 0.03,
    CHASE_DISTANCE_TO_MA: 0.15,
    GOLDEN_CROSS_DISTANCE: 0.03,
    DEATH_CROSS_DISTANCE: 0.005,
    CLOSE_NEAR_HIGH_PCT: 0.025,
    BODY_SHADOW_MULTIPLIER: 2.0,
    BIG_BULL_CANDLE: 0.05,
    POWERFUL_BULL_CANDLE: 0.08,
    NO_BIG_BEAR_CANDLE: 0.10,
    LOOKBACK_MA: [10, 21, 99, 120, 180, 365],
    ENABLE_GOLDEN_CROSS_CHASE: true,
    DAILY_STOP_ENABLED: true,
    DAILY_STOP_PERIODS: [99, 120, 180, 365],
    DAILY_STOP_MODE: 'close',
    STOP_MA_MUST_BELOW_TREND: true,
    DAILY_TREND_MA: [10, 21]
  };

  // 来自 live/params_short.py
  const PS = {
    DAILY_MA_ENABLED: true,
    DAILY_MA_MODE: 'close',
    DAILY_MA_PERIODS: [99, 120, 180, 365],
    DAILY_MA_TP_ENABLED: false,
    DAILY_MA_SL_ENABLED: true,
    CLOSE_TO_LOW_TH: 0.04,
    ENTITY_TO_LOWER_MIN_RATIO: 1,
    DIST_MA10_21: 0.15,
    BEAR_ENGULF_80: 0.80,
    DOJI_TH: 0.002,
    MA180_NEAR_3A: 0.03,
    DROP_3A: 0.03,
    MA180_NEAR_3B: 0.05,
    DROP_3B: 0.08,
    MA180_NEAR_3C: 0.01,
    DROP_3C: 0.03,
    MA_TP_LIST: [99, 120, 180, 365],
    MA_TP_DIST: 0.05,
    MA_TP_ENABLE_MIN_DIST: 0.08,
    MA_TP_LOW_DIST: 0.03,
    MIN_DIST_MA180: 0.03,
    MAX_DIST_MA180: 0.16,
    MA180_SLOPE_LOOKBACK: 10,
    MA180_SLOPE_MAX_UP: null,
    BULL_BREAK_MA21_PCT: 0.03,
    MA_SHRINK_TH: 0.06,
    OPEN_ABOVE_MA21_TOL: 0.01,
    MIN_DIST_TP_MA_PCT: 0.09,
    PREV_CLOSE_TO_LOW_TH: 0.05,
    PREV_ENTITY_TO_LOWER_MIN_RATIO: 2.0,
    HOLD_MA99_NEAR_TH: 0.10,
    HOLD_LONG_LOWER_SHADOW_TH: 0.04,
    LONG_UPPER_SHADOW_TH: 0.03,
    DEATH_CROSS_WINDOW_1A: 3,
    DEATH_CROSS_1A_IGNORE_RESISTANCE: true,
    DEATH_CROSS_NEAR_PCT: 0.03,
    DEATH_CROSS_1A_STRONG_BREAK_PCT: 0.05,
    DROP_1E_MIN: 0.05
  };

  // ==========================================================================
  // 1. 通用工具：日期 / 空值 / 格式化
  // ==========================================================================
  function na(v) {
    // 对应 Python 的 pd.isna()（标量版）。JS 里缺失均线用 null 表示。
    return v === null || v === undefined || (typeof v === 'number' && Number.isNaN(v));
  }

  function isFiniteNum(v) {
    return typeof v === 'number' && Number.isFinite(v);
  }

  // Python 的 f-string 会把 bool 打印成 True/False；这里只用于对齐提示文字。
  function pyBool(v) { return v ? 'True' : 'False'; }

  // 日期字符串 "YYYY-MM-DD" → 自 1970-01-01 起的天数（UTC 日号）
  function dayFromDateString(s) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s));
    if (!m) throw new Error('日期格式不对：' + s);
    return Math.floor(Date.UTC(+m[1], +m[2] - 1, +m[3]) / DAY);
  }

  // 原始 1d 的 openTime（UTC 毫秒）→ 它所属的北京日期日号
  // 例：2026-12-15 00:00 UTC = 北京 12-15 08:00 → 日号 = 2026-12-15
  function bjDayFromRaw(openTime) {
    return Math.floor((openTime + TZ) / DAY);
  }

  function dayToDateString(dayNum) {
    return new Date(dayNum * DAY).toISOString().slice(0, 10);
  }

  // 3 日线 t 是「首日 08:00 的北京墙上时间」，直接在 UTC 下看它的日期就是首日。
  function dayFromBarTime(t) {
    return Math.floor(t / DAY);
  }

  function barTimeFromDay(dayNum) {
    return dayNum * DAY + TZ;      // 首日 08:00（北京墙上时间）
  }

  // 对应 Python 的 f"{x:.6g}" 的近似版本；只用于说明文字，不参与比较。
  function g6(x) {
    if (!isFiniteNum(x)) return String(x);
    if (x === 0) return '0';
    const a = Math.abs(x);
    if (a >= 1e6 || a < 1e-4) return x.toExponential(5).replace(/\.?0+e/, 'e').replace(/e([+-])(\d)$/, 'e$10$2');
    return String(Number(x.toPrecision(6)));
  }
  function fix(x, n) { return Number(x).toFixed(n); }

  // ==========================================================================
  // 2. 3 日线合成（移植 build.py: build_3d）
  // ==========================================================================
  /**
   * 把日线聚合成 3 日线。
   * @param {Array} daily  已收盘的日线 [{t, open, high, low, close, volume}]
   *                        t = 原始 openTime（UTC ms）
   * @param {Object} anchors  可选 {年份: 日号}；不传则由 SYMBOLS 推出
   * @returns {Array} [{t, open, high, low, close, volume, days, startDay}]
   *
   * 口径（与电脑版完全一致）：
   *   1. 北京日期 = (openTime + 8h) 的 UTC 日期
   *   2. 每年一个锚点：默认该年 1 月 1 日；上市首年用 SYMBOLS 的起线日期
   *      （晚上市的币，若数据首日比锚点晚 >3 天，则锚点吸附到数据首日）
   *   3. group = floor((date - anchor) / 3)；组内 first(open)/max(high)/min(low)/last(close)/sum(volume)
   *   4. 3 日线 t = 该组首日 08:00（北京墙上时间）
   *   5. 跨年若出现相同 t，保留后一年（keep last）
   */
  function build3d(daily, anchors) {
    if (!daily || !daily.length) return [];
    // 排序、按时间复制；不修改入参
    const sorted = daily.slice().sort((a, b) => a.t - b.t)
      .map(d => ({
        t: d.t, open: +d.open, high: +d.high, low: +d.low,
        close: +d.close, volume: +d.volume,
        day: bjDayFromRaw(d.t)
      }));
    // 用 SYMBOLS 生成「首年锚点」：起线日期所在的那一年用给定日期，其他年默认 1/1 由 build 兜底
    const yearAnchor = {};
    if (anchors) {
      Object.keys(anchors).forEach(y => { yearAnchor[+y] = anchors[y]; });
    } else {
      COINS.forEach(c => {
        const ds = SYMBOLS[c];
        if (ds) {
          const y = +String(ds).slice(0, 4);
          // 一个年份可能有多个币不同的起线日期；build3d 是按币传入的，所以这里在 analyze 里直接传
          if (yearAnchor[y] === undefined) yearAnchor[y] = dayFromDateString(ds);
        }
      });
    }
    return build3dWithAnchors(sorted, yearAnchor);
  }

  // 给某个币生成它自己的 anchors：只含起线日期那一年；之后各年默认 1/1
  function anchorsForCoin(coin) {
    const ds = SYMBOLS[coin] || SYMBOLS[String(coin).replace(/USDT$/, '')];
    if (!ds) return {};
    const y = +String(ds).slice(0, 4);
    return { [y]: dayFromDateString(ds) };
  }

  function build3dWithAnchors(sorted, yearAnchor) {
    const byYear = new Map();
    for (const d of sorted) {
      // 北京日期年份：d.day 是日号，new Date(day*DAY).getUTCFullYear() 即北京日期的年份
      const y = new Date(d.day * DAY).getUTCFullYear();
      if (!byYear.has(y)) byYear.set(y, []);
      byYear.get(y).push(d);
    }
    const outByTime = new Map();   // 用 t 去重，后面的年份覆盖前面的（Python drop_duplicates keep=last）
    const years = Array.from(byYear.keys()).sort((a, b) => a - b);
    for (const y of years) {
      const g0 = byYear.get(y);
      let anchor = (yearAnchor && yearAnchor[y] !== undefined)
        ? yearAnchor[y] : Math.floor(Date.UTC(y, 0, 1) / DAY);
      const firstDay = g0[0].day;  // sorted，所以第一个即该年最早
      // Python: if (year_first - anchor).days > 3: anchor = year_first
      if (firstDay - anchor > 3) anchor = firstDay;
      let curGroup = null;
      let cur = null;
      for (const d of g0) {
        if (d.day < anchor) continue;
        const gid = Math.floor((d.day - anchor) / 3);
        if (cur === null || gid !== curGroup) {
          if (cur) outByTime.set(cur.t, cur);
          cur = {
            t: barTimeFromDay(d.day),   // 组内首行的日期
            open: d.open, high: d.high, low: d.low, close: d.close,
            volume: d.volume, days: 1, startDay: d.day
          };
          curGroup = gid;
        } else {
          cur.high = Math.max(cur.high, d.high);
          cur.low = Math.min(cur.low, d.low);
          cur.close = d.close;          // last
          cur.volume += d.volume;       // sum
          cur.days += 1;
          // 注意 t 保持第一根实际日期（原 pandas agg date=first）
        }
      }
      if (cur) outByTime.set(cur.t, cur);
    }
    return Array.from(outByTime.values()).sort((a, b) => a.t - b.t);
  }

  // ==========================================================================
  // 3. 状态判定（移植 build.py: bar_state）
  // ==========================================================================
  /**
   * 判断最后一根 3 日线的状态。
   * @param bars       build3d 的输出
   * @param lastDailyDay  最后一根已收盘日线的北京日号
   * @param nowMs     当前真实 UTC 毫秒
   * 返回 {idx,start,closedAt,status,daysToClose}
   *   status: fresh(今天刚收盘) / upcoming(还没收) / stale(数据落后) / empty
   */
  function barState(bars, lastDailyDay, nowMs) {
    const empty = { idx: -1, start: null, closedAt: null, status: 'empty', daysToClose: null };
    if (!bars || !bars.length) return empty;
    const idx = bars.length - 1;
    const start = bars[idx].t;              // 北京墙上时间
    const closedAt = start + 3 * DAY;
    const nowWall = nowMs + TZ;
    const todayDay = Math.floor(nowWall / DAY);
    const closedDay = Math.floor(closedAt / DAY);
    // covered: 首日 + 2 天 <= 最后一根日线的日期（注：用日号比较，与 Python date 运算相同）
    const startDay = Math.floor(start / DAY);
    const covered = (lastDailyDay === null || lastDailyDay === undefined)
      ? true : (startDay + 2 <= lastDailyDay);
    let status;
    if (!covered) status = 'upcoming';
    else if (closedAt <= nowWall) status = (closedDay === todayDay) ? 'fresh' : 'stale';
    else status = 'upcoming';
    return {
      idx, start, closedAt, status,
      startDay,
      daysToClose: closedDay - todayDay,
      closedDay
    };
  }

  // ==========================================================================
  // 4. 均线工具 + 多头指标（移植 rules_long.py: prepare）
  // ==========================================================================
  function rollingMean(values, p) {
    const n = values.length;
    const out = new Array(n).fill(null);
    if (p <= 0) return out;
    let sum = 0, bad = 0;
    for (let i = 0; i < n; i++) {
      const v = values[i];
      if (!isFiniteNum(v)) { bad++; } else sum += v;
      if (i >= p) {
        const old = values[i - p];
        if (!isFiniteNum(old)) bad--; else sum -= old;
      }
      if (i >= p - 1 && bad === 0) out[i] = sum / p;
    }
    return out;
  }

  /**
   * 多头 prepare：给 3 日线表补 6 条 MA 和 K 线形态列（规则见 rules_long.py L30-L76）。
   * 返回新对象数组，字段名沿用 Python 的 MA10 大写。
   */
  function prepareLong(bars) {
    const rows = bars.map(b => Object.assign({}, b));
    const closes = rows.map(r => r.close);
    for (const p of PL.LOOKBACK_MA) {
      const ma = rollingMean(closes, p);
      rows.forEach((r, i) => { r['MA' + p] = ma[i]; });
    }
    for (let i = 0; i < rows.length; i++) {
      const r = rows[i];
      r.is_bull = r.close > r.open;
      r.upper_shadow_pct = (r.high - r.close) / r.close;
      r.body_pct = (r.close - r.open) / r.open;
      r.is_body_strong = r.body_pct >= (r.upper_shadow_pct * PL.BODY_SHADOW_MULTIPLIER);
      r.bullish_pattern = !!(r.is_bull && (r.upper_shadow_pct < PL.CLOSE_NEAR_HIGH_PCT) && r.is_body_strong);
      r.is_big_bull = !!(r.bullish_pattern && (r.body_pct >= PL.BIG_BULL_CANDLE));
      r.is_big_bear = ((r.open - r.close) / r.open) >= PL.NO_BIG_BEAR_CANDLE;
    }
    return rows;
  }

  function shapeReason(row) {
    // 移植 rules_long.py: _shape_reason
    if (!row.is_bull) {
      return `不是阳线（收 ${g6(row.close)} ≤ 开 ${g6(row.open)}）`;
    }
    if (row.upper_shadow_pct >= PL.CLOSE_NEAR_HIGH_PCT) {
      return `上影 ${fix(row.upper_shadow_pct * 100, 2)}% ≥ ${fix(PL.CLOSE_NEAR_HIGH_PCT * 100, 1)}%，收得不够高`;
    }
    const need = row.upper_shadow_pct * PL.BODY_SHADOW_MULTIPLIER;
    return `实体 ${fix(row.body_pct * 100, 2)}% < 上影×${PL.BODY_SHADOW_MULTIPLIER}（${fix(need * 100, 2)}%），力度不够`;
  }

  // ==========================================================================
  // 5. 开多判定（移植 rules_long.py: evaluate，逐条保留四道闸/四类逻辑）
  // ==========================================================================
  function evaluateLong(df, i) {
    const res = { ok: false, reasons: [], blocked: null, suppressed_by: null, price: null, ma: {} };
    if (i < 1 || i >= df.length) {
      res.blocked = '历史不足（至少需要前一根）';
      return res;
    }
    const need = [10, 21, 99, 120, 180, 365];
    const miss = need.filter(p => !('MA' + p in df[i]));
    if (miss.length) {
      res.blocked = `参数 LOOKBACK_MA 里缺少 ${miss}，无法判定`;
      return res;
    }
    const row = df[i], prev = df[i - 1];
    res.price = +row.close;
    for (const p of PL.LOOKBACK_MA) {
      const v = row['MA' + p];
      res.ma['MA' + p] = na(v) ? null : +v;
    }
    // 闸 1：MA21 必须成形
    if (na(row.MA21)) {
      res.blocked = `MA21 未成形（只有 ${i + 1} 根 3 日线）`;
      return res;
    }
    // 闸 2：强势阳线形态
    if (!row.bullish_pattern) {
      res.blocked = shapeReason(row);
      return res;
    }
    const closePrice = +row.close, openPrice = +row.open;
    const ma10 = row.MA10, ma21 = row.MA21, ma180 = row.MA180;
    // 闸 3：收盘必须站上 MA10 和 MA21
    if (closePrice < ma10 || closePrice < ma21) {
      const bad = [];
      if (closePrice < ma10) bad.push(`收盘 ${g6(closePrice)} < MA10 ${g6(ma10)}`);
      if (closePrice < ma21) bad.push(`收盘 ${g6(closePrice)} < MA21 ${g6(ma21)}`);
      res.blocked = bad.join('；') + '，没站上均线';
      return res;
    }

    let cond1 = false, cond2 = false, cond3 = false, cond4 = false;
    const maTrendUp = ma10 > ma21;

    if (maTrendUp) {
      const isFullBreakout = (openPrice > ma10) && (openPrice > ma21) &&
        (closePrice > ma10) && (closePrice > ma21) && !!row.is_bull;
      // 防线 1：MA21 必须走平或向上（全悬空可豁免）
      // 注意 Python 里 NaN 比较为 False；上一根 MA21 缺失时这里也不拦截。
      if (!isFullBreakout && prev.MA21 !== null && prev.MA21 !== undefined && ma21 < prev.MA21) {
        res.blocked = `MA21 仍在向下（${g6(ma21)} < 前值 ${g6(prev.MA21)}）`;
        return res;
      }
      // 防线 2：MA10/MA21 贴脸（≤1%），超级大阳线豁免
      const maDiffUp = (ma10 - ma21) / ma21;
      if (!isFullBreakout && maDiffUp <= 0.01) {
        const isSuperPowerful = !!row.bullish_pattern && (row.body_pct >= PL.POWERFUL_BULL_CANDLE);
        if (!isSuperPowerful) {
          res.blocked = `MA10 与 MA21 贴脸（差 ${fix(maDiffUp * 100, 2)}% ≤ 1%），且实体不足 ${fix(PL.POWERFUL_BULL_CANDLE * 100, 0)}%`;
          return res;
        }
      }
      // cond1：开盘贴近 MA10 / MA21（追多，距离 ≤ 15%）
      cond1 = (Math.abs(openPrice - ma10) / ma10 <= PL.CHASE_DISTANCE_TO_MA) ||
              (Math.abs(openPrice - ma21) / ma21 <= PL.CHASE_DISTANCE_TO_MA);
      // cond2：大阳线或全悬空，开盘贴脸 MA10/MA21（≤3%）
      const isStrongClose = !!row.is_big_bull || isFullBreakout;
      cond2 = isStrongClose && ((Math.abs(openPrice - ma10) / ma10 <= PL.DISTANCE_TO_MA) ||
                                (Math.abs(openPrice - ma21) / ma21 <= PL.DISTANCE_TO_MA));
      // cond3：MA180 在 MA10 下方，近 4 根无大阴线，且开盘贴近 MA180 或当根大阳
      if (!na(ma180) && ma180 < ma10) {
        const hasBigBear = df.slice(Math.max(0, i - 3), i + 1).some(x => x.is_big_bear);
        if (!hasBigBear) {
          const near180 = Math.abs(openPrice - ma180) / ma180 <= PL.DISTANCE_TO_MA;
          const break180 = !!row.is_big_bull;
          cond3 = near180 || break180;
        }
      }
    } else {
      // 空头排列：即将金叉 + 强力破位（默认开关打开时才生效）
      if (PL.ENABLE_GOLDEN_CROSS_CHASE) {
        const maDiff = (ma21 - ma10) / ma21;
        const isMaClose = maDiff <= PL.GOLDEN_CROSS_DISTANCE;
        const isPowerfulBull = !!row.is_big_bull;
        const isValidBreakout = (closePrice > ma10 * 1.015) && (closePrice > ma21 * 1.015);
        if (isMaClose && isPowerfulBull && isValidBreakout) cond4 = true;
      }
    }

    const hit = cond1 || cond2 || cond3 || cond4;
    if (!hit) {
      if (maTrendUp) {
        res.blocked = `均线多头但开仓价不贴近均线（开 ${g6(openPrice)}，MA10 ${g6(ma10)}，MA21 ${g6(ma21)}）`;
      } else {
        const maDiff = (ma21 - ma10) / ma21;
        res.blocked = `空头排列且未满足即将金叉三条件（差 ${fix(maDiff * 100, 2)}%，大阳 ${pyBool(!!row.is_big_bull)}，强破 ${pyBool(closePrice > ma21 * 1.015)}）`;
      }
      return res;
    }

    // 终极拦截：上方 5% 内有长线均线 → 压制太近
    for (const p of [99, 120, 180, 365]) {
      const v = row['MA' + p];
      if (na(v)) continue;
      if (v > closePrice && (v - closePrice) / closePrice <= 0.05) {
        res.suppressed_by = [p, +v];
        res.blocked = `上方 MA${p} ${g6(v)} 距离仅 ${fix((v - closePrice) / closePrice * 100, 2)}%（<5%），压制太近`;
        return res;
      }
    }

    if (cond1) res.reasons.push(`追多：开盘距 MA10/MA21 ≤ ${fix(PL.CHASE_DISTANCE_TO_MA * 100, 0)}%`);
    if (cond2) res.reasons.push(`强势回踩：大阳线贴脸 MA10/MA21（≤${fix(PL.DISTANCE_TO_MA * 100, 0)}%）`);
    if (cond3) res.reasons.push('MA180 支撑起爆');
    if (cond4) res.reasons.push(`即将金叉 + 强力破位（实体 ≥ ${fix(PL.BIG_BULL_CANDLE * 100, 0)}%）`);
    res.ok = true;
    return res;
  }

  // ==========================================================================
  // 6. 多头出场参考（移植 rules_long.py: daily_ma / stop_reference / resistance_reference）
  // ==========================================================================
  function dailyMa(dailyCompleted, periods) {
    // 只取最后一根日线的收盘均线；长度不够返回 null（对应 NaN）
    if (!periods) {
      periods = Array.from(new Set(PL.DAILY_STOP_PERIODS.concat(PL.DAILY_TREND_MA))).sort((a, b) => a - b);
    }
    const closes = dailyCompleted.map(d => +d.close);
    const out = {};
    for (const p of periods) {
      if (closes.length < p) { out[p] = null; continue; }
      let sum = 0;
      for (let j = closes.length - p; j < closes.length; j++) sum += closes[j];
      out[p] = sum / p;
    }
    return out;
  }

  function stopReference(dailyCompleted, entry) {
    // 返回 [label|null, value|null]；对应 rules_long.stop_reference
    if (!PL.DAILY_STOP_ENABLED || !dailyCompleted || !dailyCompleted.length) return [null, null];
    const m = dailyMa(dailyCompleted);
    const d10 = m[PL.DAILY_TREND_MA[0]], d21 = m[PL.DAILY_TREND_MA[1]];
    let bestP = null, bestV = null;
    for (const p of PL.DAILY_STOP_PERIODS) {
      const v = m[p];
      if (na(v) || v >= entry) continue;
      if (PL.STOP_MA_MUST_BELOW_TREND) {
        if (na(d10) || na(d21)) continue;
        if (!(v < d21 && v < d10)) continue;
      }
      if (bestV === null || v > bestV) { bestP = p; bestV = v; }
    }
    return [bestP ? ('日线MA' + bestP) : null, bestV];
  }

  function resistanceReference(df3Row) {
    // 上方最近的 3 日线 MA99/120/180/365（多头止盈阻力）；基准是开盘价
    let bestP = null, bestV = null;
    const o = +df3Row.open;
    for (const p of [99, 120, 180, 365]) {
      const v = df3Row['MA' + p];
      if (na(v) || v <= o) continue;
      if (bestV === null || v < bestV) { bestP = p; bestV = +v; }
    }
    return [bestP, bestV];
  }

  // ==========================================================================
  // 7. 空头指标（移植 rules_short.py: prepare）
  // ==========================================================================
  function prepareShort(bars) {
    const rows = bars.map(b => Object.assign({}, b));
    for (const p of [10, 21, 99, 120, 180, 365]) {
      const ma = rollingMean(rows.map(r => r.close), p);
      rows.forEach((r, i) => { r['ma' + p] = ma[i]; });
    }
    rows.forEach((r, i) => {
      const p = i > 0 ? rows[i - 1] : null;
      const p2 = i > 1 ? rows[i - 2] : null;
      r.is_bear = r.close < r.open;
      r.is_bull = r.close > r.open;
      r.close_to_low = (r.close - r.low) / r.low;
      r.entity_pct = (r.open - r.close) / r.open;
      r.lower_shadow_pct = (r.close - r.low) / r.low;
      // np.where(lower_shadow_pct > 0, entity/lower, np.inf)
      r.entity_ratio = (r.lower_shadow_pct > 0) ? (r.entity_pct / r.lower_shadow_pct) : Infinity;
      const ub = Math.max(r.open, r.close);
      r.upper_shadow_pct = (r.high - ub) / ub;
      r.prev_open = p ? p.open : null;
      r.prev_close = p ? p.close : null;
      r.prev_is_bull = p ? (p.close > p.open) : false;
      r.prev_is_doji = p ? (Math.abs(p.close - p.open) / p.open <= PS.DOJI_TH) : false;
      r.prev2_open = p2 ? p2.open : null;
      r.prev2_close = p2 ? p2.close : null;
      r.prev2_is_bull = p2 ? (p2.close > p2.open) : false;
      const prevMa10 = p ? p.ma10 : null, prevMa21 = p ? p.ma21 : null;
      r.death_cross = !na(r.ma10) && !na(r.ma21) && !na(prevMa10) && !na(prevMa21) &&
        (r.ma10 < r.ma21) && (prevMa10 >= prevMa21);
      r.golden_cross = !na(r.ma10) && !na(r.ma21) && !na(prevMa10) && !na(prevMa21) &&
        (r.ma10 > r.ma21) && (prevMa10 <= prevMa21);
      const prevN = i >= PS.MA180_SLOPE_LOOKBACK ? rows[i - PS.MA180_SLOPE_LOOKBACK].ma180 : null;
      r.ma180_prev_n = prevN;
      r.ma180_slope = (na(r.ma180) || na(prevN)) ? null : (r.ma180 - prevN) / prevN;
      r.ma10_21_shrink = na(r.ma21) ? null : (r.ma21 - r.ma10) / r.ma21;
    });
    return rows;
  }

  // ---- 小工具（rules_short.py L115-L167） ----
  function isDeathCrossRecent(df, i, window) {
    for (let k = Math.max(1, i - window); k <= i; k++) if (df[k].death_cross) return true;
    return false;
  }
  function recentDeathCrossIdx(df, i, window) {
    for (let k = i; k >= Math.max(1, i - window); k--) if (df[k].death_cross) return k;
    return null;
  }
  function isBreakBelowMa180(df, i) {
    const r = df[i];
    if (na(r.ma99) || na(r.ma120) || na(r.ma180)) return false;
    return !!(r.is_bear && r.open > r.ma180 && r.close < r.ma180 && r.close < r.ma99 &&
      r.close < r.ma120 && (r.open - r.close) / r.open >= PS.DROP_1E_MIN &&
      r.close_to_low < PS.CLOSE_TO_LOW_TH);
  }

  // ---- 四类信号（rules_short.py L173-L300；返回 [bool, reason]） ----
  function signalFirst(df, i) {
    const r = df[i];
    if (na(r.ma10) || na(r.ma21)) return [false, ''];
    if (!(r.is_bear && r.close_to_low < PS.CLOSE_TO_LOW_TH)) return [false, ''];
    if (isDeathCrossRecent(df, i, PS.DEATH_CROSS_WINDOW_1A)) return [true, '第一类-1A刚死叉追空'];
    if (r.ma10 < r.ma21 && r.close < r.ma10) return [true, '第一类-1B死叉后追空'];
    if (r.ma10 > r.ma21 && r.open < r.ma10 && r.close < r.ma10 && r.close < r.ma21 &&
        r.open < r.ma21 * (1 + PS.OPEN_ABOVE_MA21_TOL)) {
      return [true, '第一类-1C未死叉跌破双均线'];
    }
    if (isBreakBelowMa180(df, i)) return [true, '第一类-1E跌破MA180多均线'];
    return [false, ''];
  }

  function signalTouchMaUpperShadow(df, i) {
    const r = df[i];
    if (na(r.ma10) || na(r.ma21)) return [false, ''];
    if (!(r.ma10 < r.ma21)) return [false, ''];
    if (!r.is_bear) return [false, ''];
    if (!(r.high >= r.ma10 || r.high >= r.ma21)) return [false, ''];
    if (!(r.close < r.ma10)) return [false, ''];
    if (r.upper_shadow_pct < PS.LONG_UPPER_SHADOW_TH) return [false, ''];
    return [true, '第二类-追空:反弹触碰MA10/21长上影'];
  }

  function signalSecond(df, i) {
    const r = df[i];
    if (na(r.ma10) || na(r.ma21)) return [false, ''];
    if (!(r.ma10 < r.ma21)) return [false, ''];
    const nearMa10 = Math.abs(r.open - r.ma10) / r.ma10 <= PS.DIST_MA10_21;
    const nearMa21 = Math.abs(r.open - r.ma21) / r.ma21 <= PS.DIST_MA10_21;
    if (!(nearMa10 || nearMa21)) return [false, ''];
    if (!(r.is_bear && r.close_to_low < PS.CLOSE_TO_LOW_TH)) return [false, ''];
    const prevBull = !!r.prev_is_bull;
    const condA = prevBull && (r.close < r.prev_open);
    let condB = false;
    if (prevBull && r.prev_open > 0) {
      const prevGain = (r.prev_close - r.prev_open) / r.prev_open;
      const curDrop = (r.open - r.close) / r.open;
      condB = curDrop >= prevGain * PS.BEAR_ENGULF_80;
    }
    const condC = !!r.prev_is_doji && !!r.prev2_is_bull && (r.close < r.prev2_open);
    if (!(condA || condB || condC)) return [false, ''];
    if (nearMa21 && !(r.close < r.ma10)) return [false, ''];
    return [true, '第二类-下跌周期小反弹做空'];
  }

  function signalThird(df, i) {
    const r = df[i];
    if (na(r.ma10) || na(r.ma21) || na(r.ma180)) return [false, ''];
    if (!(r.ma180 > r.ma10 && r.ma180 > r.ma21)) return [false, ''];
    if (!(r.is_bear && r.close_to_low < PS.CLOSE_TO_LOW_TH)) return [false, ''];
    const drop = (r.open - r.close) / r.open;
    if (r.open < r.ma180 && (r.ma180 - r.open) / r.ma180 <= PS.MA180_NEAR_3A) {
      if (drop >= PS.DROP_3A) return [true, '第三类-3a MA180下方开大阴线'];
    }
    if (Math.abs(r.open - r.ma180) / r.ma180 <= PS.MA180_NEAR_3B) {
      if (drop >= PS.DROP_3B && r.close < r.ma180) return [true, '第三类-3b 反弹到MA180附近大阴线'];
    }
    if (Math.abs(r.close - r.ma180) / r.ma180 <= PS.MA180_NEAR_3C) {
      if (r.close < r.ma180 && drop >= PS.DROP_3C) {
        if (r.ma10 < r.ma21 || !!r.death_cross) return [true, '第三类-3c 大阴线跌破MA180'];
      }
    }
    return [false, ''];
  }

  function basisShort(df, i) {
    const r = df[i];
    if (r.is_bear && r.entity_ratio < PS.ENTITY_TO_LOWER_MIN_RATIO) return [false, ''];
    const fns = [signalFirst, signalTouchMaUpperShadow, signalSecond, signalThird];
    for (const fn of fns) {
      const [ok, reason] = fn(df, i);
      if (ok) return [true, reason];
    }
    return [false, ''];
  }

  // ---- 过滤链（rules_short.py L322-L411） ----
  function passPrevKline(df, i) {
    if (i < 1) return [false, '没有前一根 K 线'];
    const r = df[i], prev = df[i - 1];
    if (prev.is_bull) {
      if (r.close < prev.open) return [true, ''];
      return [false, `前一根阳线未吞没（收盘 ${g6(r.close)} ≥ 前阳开 ${g6(prev.open)}）`];
    }
    const condLow = prev.close_to_low <= PS.PREV_CLOSE_TO_LOW_TH;
    const condRatio = prev.entity_ratio >= PS.PREV_ENTITY_TO_LOWER_MIN_RATIO;
    if (condLow || condRatio) return [true, ''];
    return [false, `前一根阴线下影过长（收距低 ${fix(prev.close_to_low * 100, 2)}% > ${fix(PS.PREV_CLOSE_TO_LOW_TH * 100, 0)}% 且实体/下影 < ${PS.PREV_ENTITY_TO_LOWER_MIN_RATIO}）`];
  }

  function passMa180(df, i, openPrice) {
    const ma180 = df[i].ma180;
    if (!na(ma180) && ma180 > 0) {
      const dist = Math.abs(openPrice - ma180) / openPrice;
      if (PS.MIN_DIST_MA180 > 0 && dist < PS.MIN_DIST_MA180) {
        return [false, `开仓价距 MA180 仅 ${fix(dist * 100, 2)}% < ${fix(PS.MIN_DIST_MA180 * 100, 0)}%，太近`];
      }
      if (PS.MAX_DIST_MA180 > 0 && openPrice < ma180) {
        const below = (ma180 - openPrice) / openPrice;
        if (below > PS.MAX_DIST_MA180 && !isBreakBelowMa180(df, i)) {
          return [false, `开仓价在 MA180 下方 ${fix(below * 100, 2)}% > ${fix(PS.MAX_DIST_MA180 * 100, 0)}%，追得太深`];
        }
      }
    }
    if (PS.MA180_SLOPE_MAX_UP !== null) {
      const slope = df[i].ma180_slope;
      if (!na(slope) && slope > PS.MA180_SLOPE_MAX_UP) {
        return [false, `MA180 斜率 ${fix(slope * 100, 2)}% 仍在上行`];
      }
    }
    return [true, ''];
  }

  function passTpDistance(df, i, openPrice) {
    if (PS.MIN_DIST_TP_MA_PCT <= 0) return [true, ''];
    for (const p of PS.MA_TP_LIST) {
      const v = df[i]['ma' + p];
      if (na(v)) continue;
      const dist = Math.abs(openPrice - v) / openPrice;
      if (dist < PS.MIN_DIST_TP_MA_PCT) {
        return [false, `距止盈均线 MA${p} 仅 ${fix(dist * 100, 2)}% < ${fix(PS.MIN_DIST_TP_MA_PCT * 100, 0)}%，止盈空间不足`];
      }
    }
    return [true, ''];
  }

  function passDeathCrossNear(df, i, openPrice) {
    if (PS.DEATH_CROSS_NEAR_PCT <= 0) return [true, ''];
    const idx = recentDeathCrossIdx(df, i, PS.DEATH_CROSS_WINDOW_1A);
    if (idx === null) return [false, '附近没有死叉'];
    const ref = df[idx].close;
    if (na(ref) || ref <= 0) return [false, '死叉参考价无效'];
    const dist = Math.abs(openPrice - ref) / ref;
    if (dist <= PS.DEATH_CROSS_NEAR_PCT) return [true, ''];
    return [false, `开仓价距死叉收盘价 ${fix(dist * 100, 2)}% > ${fix(PS.DEATH_CROSS_NEAR_PCT * 100, 0)}%，已走远`];
  }

  function isDeathCrossStrongBreak(df, i) {
    if (PS.DEATH_CROSS_1A_STRONG_BREAK_PCT <= 0) return false;
    const r = df[i];
    if (na(r.ma10) || na(r.ma21)) return false;
    const d10 = Math.abs(r.close - r.ma10) / r.ma10;
    const d21 = Math.abs(r.close - r.ma21) / r.ma21;
    return Math.min(d10, d21) >= PS.DEATH_CROSS_1A_STRONG_BREAK_PCT;
  }

  function whyNoBasis(df, i) {
    const r = df[i];
    if (r.is_bear && r.entity_ratio < PS.ENTITY_TO_LOWER_MIN_RATIO) {
      return `阴线实体/下影 ${fix(r.entity_ratio, 2)} < ${PS.ENTITY_TO_LOWER_MIN_RATIO}，下影太长不做空`;
    }
    if (!r.is_bear) return '不是阴线';
    if (r.close_to_low >= PS.CLOSE_TO_LOW_TH) {
      return `收盘距最低 ${fix(r.close_to_low * 100, 2)}% ≥ ${fix(PS.CLOSE_TO_LOW_TH * 100, 0)}%，没收到最低附近`;
    }
    return '阴线收在低位，但不满足 1A/1B/1C/1E、长上影、小反弹、MA180 任一形态';
  }

  /**
   * 空头完整判定（移植 rules_short.evaluate）
   * open_price 在回测里是下一根 3 日线开盘价；手机版和电脑 live 一样，用信号 K 收盘价做代理（price_proxy=true）。
   */
  function evaluateShort(df, i, openPrice) {
    const res = { ok: false, reason: '', filters: [], blocked: null, price: null, ma: {} };
    if (i < 1 || i >= df.length) { res.blocked = '历史不足'; return res; }
    const row = df[i];
    res.price = +row.close;
    for (const p of [10, 21, 99, 120, 180, 365]) {
      const v = row['ma' + p];
      res.ma['MA' + p] = na(v) ? null : +v;
    }
    const [ok, reason] = basisShort(df, i);
    if (!ok) { res.blocked = whyNoBasis(df, i); return res; }
    res.reason = reason;

    // 过滤链顺序与原文件 646~676 行一致
    if (reason.indexOf('第三类-3b') === 0) {
      const ma180 = df[i].ma180;
      if (!(openPrice < ma180)) {
        res.blocked = `3b 要求开仓价 < MA180（${g6(openPrice)} ≥ ${g6(ma180)}）`;
        return res;
      }
      res.filters.push('3b 开仓价在 MA180 下方 ✓');
      res.ok = true;
      return res;
    }
    if (reason.indexOf('第一类-1A') === 0) {
      const strong = isDeathCrossStrongBreak(df, i);
      if (strong) {
        res.filters.push(`1A 强势破位（距均线 ≥ ${fix(PS.DEATH_CROSS_1A_STRONG_BREAK_PCT * 100, 0)}%）✓ 跳过死叉距离`);
      } else {
        const [ok2, why] = passDeathCrossNear(df, i, openPrice);
        if (!ok2) { res.blocked = why; return res; }
        res.filters.push('1A 死叉附近 ✓');
      }
      const [ok3, why3] = passMa180(df, i, openPrice);
      if (!ok3) { res.blocked = why3; return res; }
      res.filters.push('MA180 距离/斜率 ✓');
      if (!PS.DEATH_CROSS_1A_IGNORE_RESISTANCE) {
        const [ok4, why4] = passTpDistance(df, i, openPrice);
        if (!ok4) { res.blocked = why4; return res; }
        res.filters.push('止盈均线距离 ✓');
      } else {
        res.filters.push('1A 跳过止盈均线距离（优先级豁免）');
      }
      res.ok = true;
      return res;
    }
    const [ok2, why2] = passPrevKline(df, i);
    if (!ok2) { res.blocked = why2; return res; }
    res.filters.push('前一根 K 线质量 ✓');
    const [ok3, why3] = passMa180(df, i, openPrice);
    if (!ok3) { res.blocked = why3; return res; }
    res.filters.push('MA180 距离/斜率 ✓');
    const [ok4, why4] = passTpDistance(df, i, openPrice);
    if (!ok4) { res.blocked = why4; return res; }
    res.filters.push('止盈均线距离 ✓');
    res.ok = true;
    return res;
  }

  function tpReference(row, entry) {
    // 空单止盈参考：下方最近、且距离 > 8% 的 MA99/120/180/365
    const cands = [];
    for (const p of PS.MA_TP_LIST) {
      const v = row['ma' + p];
      if (na(v) || entry <= v) continue;
      if ((entry - v) / entry <= PS.MA_TP_ENABLE_MIN_DIST) continue;
      cands.push([+v, p]);
    }
    if (!cands.length) return [null, null];
    cands.sort((a, b) => b[0] - a[0]);
    return [cands[0][1], cands[0][0]];
  }

  // ==========================================================================
  // 8. 出场方案（移植 exit_plan.py 的 short_plan / long_plan / render 核心）
  //   电脑版的 review_position（已有持仓复查）手机 MVP 未做，只做新信号出场方案。
  // ==========================================================================
  function shortDailyFrame(dailyCompleted) {
    // 日线补 dma{p}；原函数 _short_daily_frame
    const d = dailyCompleted.slice().sort((a, b) => a.t - b.t);
    // 去掉重复 t（保留最后一个与原 pandas drop_duplicates 类似）
    const dd = [];
    for (const x of d) {
      if (dd.length && dd[dd.length - 1].t === x.t) dd[dd.length - 1] = x;
      else dd.push(x);
    }
    const closes = dd.map(x => +x.close);
    for (const p of PS.DAILY_MA_PERIODS) {
      const ma = rollingMean(closes, p);
      dd.forEach((r, i) => { r['dma' + p] = ma[i]; });
    }
    return dd;
  }

  function shortDailyLines(d, g) {
    // v11 日线均线止损线：以该日开盘价分两侧，各取最近一条（close 模式用当根均线）
    if (!d || g < 0 || g >= d.length) return null;
    const src = PS.DAILY_MA_MODE === 'intraday' ? (g > 0 ? d[g - 1] : null) : d[g];
    if (!src) return null;
    const vals = {};
    for (const p of PS.DAILY_MA_PERIODS) {
      const v = src['dma' + p];
      if (!na(v)) vals[p] = +v;
    }
    if (!Object.keys(vals).length) return null;
    const o = +d[g].open;
    const above = [], below = [];
    for (const k of Object.keys(vals)) {
      const v = vals[k];
      if (v > o) above.push([v, +k]);
      else if (v < o) below.push([v, +k]);
    }
    above.sort((a, b) => a[0] - b[0]);
    below.sort((a, b) => b[0] - a[0]);
    return {
      open: o,
      stop: above.length ? { price: above[0][0], period: above[0][1] } : null,
      tp: below.length ? { price: below[0][0], period: below[0][1] } : null
    };
  }

  function shortPlan(row, entry, dailyCompleted) {
    // 移植 exit_plan.short_plan（新开空信号的平仓方案）
    const tps = [];
    const getMa = p => {
      let v = row['ma' + p];
      if (v === undefined || v === null) v = row['MA' + p];
      return v;
    };
    const ma = {};
    for (const p of [10, 21, 99, 120, 180, 365]) ma[p] = getMa(p);
    for (const p of PS.MA_TP_LIST) {
      const v = ma[p];
      if (na(v) || entry <= v) continue;
      const dist = (entry - v) / entry;
      if (dist <= PS.MA_TP_ENABLE_MIN_DIST) continue;
      tps.push({ period: p, price: +v, dist: -dist });
    }
    tps.sort((a, b) => b.price - a.price);

    const stops = [];
    const m21 = ma[21], m10 = ma[10];
    if (!na(m21)) {
      stops.push({
        rule: `阳线收盘 > MA21 × (1+${Math.round(PS.BULL_BREAK_MA21_PCT * 100)}%)`,
        price: +m21 * (1 + PS.BULL_BREAK_MA21_PCT),
        when: '收盘确认，下一根 3 日线开盘平'
      });
    }
    if (!na(m10) && !na(m21)) {
      stops.push({
        rule: `阳线站上 MA10 且 MA10/MA21 收缩 ≤ ${Math.round(PS.MA_SHRINK_TH * 100)}%`,
        price: +m10,
        when: '收盘确认，下一根开盘平'
      });
      stops.push({
        rule: '收盘同时站上 MA10 和 MA21（即将金叉）',
        price: Math.max(+m10, +m21),
        when: '收盘确认，下一根开盘平'
      });
    }
    if (!na(ma[99])) {
      stops.push({
        rule: `持仓 K 线长下影 ≥${Math.round(PS.HOLD_LONG_LOWER_SHADOW_TH * 100)}% 且收盘贴近 MA99`,
        price: +ma[99],
        when: '收盘确认，下一根开盘平'
      });
    }
    stops.push({ rule: 'MA10 真上穿 MA21（金叉）', price: null, when: '收盘确认，下一根开盘平' });

    // v11 日线 MA99/120/180/365 止损层（优先级最高，插到最前）
    if (PS.DAILY_MA_ENABLED && PS.DAILY_MA_SL_ENABLED && dailyCompleted && dailyCompleted.length) {
      try {
        const dd = shortDailyFrame(dailyCompleted);
        const ln = shortDailyLines(dd, dd.length - 1);
        if (ln && ln.stop) {
          const s = ln.stop;
          const closeMode = PS.DAILY_MA_MODE === 'close';
          stops.unshift({
            rule: closeMode ? `日线收盘站上 MA${s.period}` : `日线 high 触及 MA${s.period}`,
            price: +s.price,
            when: closeMode ? '日线收盘确认，下一根日线开盘平' : '日线 high 触及即平'
          });
        }
      } catch (e) { /* 日线层失败不影响主方案 */ }
    }
    return {
      side: 'SHORT', entry: +entry, tp: tps, stops,
      tp_rule: `均线盘中止盈：开仓价距均线 > ${Math.round(PS.MA_TP_ENABLE_MIN_DIST * 100)}% 才启用；盘中 low 触及即按均线价平，low 在 ${Math.round(PS.MA_TP_LOW_DIST * 100)}% 内按 low 平；收盘距均线 ≤ ${Math.round(PS.MA_TP_DIST * 100)}% 则下一根开盘平`,
      source: 'kong_backtest_contract11.py'
    };
  }

  function longPlan(row, entry, dailyCompleted) {
    // 移植 exit_plan.long_plan
    const tps = [];
    for (const p of [99, 120, 180, 365]) {
      const v = row['MA' + p];
      if (na(v) || +v <= entry) continue;
      tps.push({ period: p, price: +v, dist: +v / entry - 1 });
    }
    tps.sort((a, b) => a.price - b.price);
    const [label, sl] = dailyCompleted ? stopReference(dailyCompleted, entry) : [null, null];
    const stops = [{
      rule: label ? `${label} 跌破止损` : '日线 MA99/120/180/365 都在开仓价上方 → 回测里没有均线止损，只能靠死叉/破位退出',
      price: sl ? +sl : null,
      when: (label && PL.DAILY_STOP_MODE === 'close') ? '日线收盘跌破，下一根日线开盘平' : (label ? '日线 low 触及即平' : '—')
    }];
    stops.push({ rule: '3 日线死叉（MA10 下穿 MA21）', price: null, when: '收盘确认，下一根开盘平' });
    stops.push({ rule: '3 日线下破前低（破位止损）', price: null, when: '收盘确认，下一根开盘平' });
    return {
      side: 'LONG', entry: +entry, tp: tps, stops,
      tp_rule: '3 日线阻力止盈：价格触及上方最近一条 MA99/120/180/365 即平',
      source: 'backtest_contract7_mtf_v11.py'
    };
  }

  function renderPlan(plan) {
    // 移植 exit_plan.render（手机详情里显示用）
    if (!plan) return [];
    const lines = [];
    const px = x => {
      if (x === null || x === undefined) return '—';
      const a = Math.abs(x);
      const p = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
      return Number(x).toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: p });
    };
    const pct = x => (x === null || x === undefined) ? '—' : ((x * 100 >= 0 ? '+' : '') + (x * 100).toFixed(2) + '%');
    if (!plan.tp || !plan.tp.length) {
      lines.push(plan.side === 'LONG'
        ? '止盈警告：上方没有可用的目标均线（MA99/120/180/365 都在开仓价下方），这类多单没有均线止盈位，只能靠止损退出'
        : '止盈警告：开仓价已在目标均线下方，这类空单没有均线止盈位，只能靠止损退出');
    }
    (plan.tp || []).slice(0, 4).forEach((t, k) => {
      lines.push(`止盈${k + 1}  MA${t.period}  ${px(t.price)}  距开仓 ${pct(t.dist)}${k === 0 ? '  ← 首选（最先触及）' : ''}`);
    });
    (plan.stops || []).forEach((s, k) => {
      lines.push(`止损${k + 1}  ${s.rule}  参考 ${s.price ? px(s.price) : '触发即平'}（${s.when}）`);
    });
    if (plan.tp_rule) lines.push('口径  ' + plan.tp_rule);
    if (plan.source) lines.push('来源  ' + plan.source);
    return lines;
  }

  // ==========================================================================
  // 9. 单币分析（对应 run_daily.py: process_coin 的参考计算部分）
  // ==========================================================================
  function coinSymbol(c) {
    return String(c).toUpperCase().trim().endsWith('USDT') ? String(c).toUpperCase().trim() : String(c).toUpperCase().trim() + 'USDT';
  }
  function shortCoin(sym) {
    return String(sym).toUpperCase().replace(/USDT$/, '');
  }

  /**
   * 对某个币做完整分析。
   * @param coinName 币名（BTC / BTCUSDT 均可）
   * @param dailyRaw 缓存的日线数组：每项 {t, open, high, low, close, volume}（t=原始 UTC openTime 毫秒）
   * @param nowMs 当前时间（毫秒，UTC 真实时间）。通常用币安 serverTime。
   * @returns 结果对象（给 UI 和缓存用，全部可 JSON 序列化）
   *
   * 重要说明（手动按钮版的产品口径）：
   *   · status 沿用电脑版 bar_state：fresh=最新一根刚在今日 08:00 收完；upcoming=还没收；stale=落后。
   *   · signal 是「最近一根已收盘 3 日线」的判定结果。电脑版只在 fresh 当天发布信号；
   *     手机随时点按钮时，若当天不是换线日，页面会明确标注 signal.is_today=false，
   *     显示的是上一次换线的信号（仅供复盘，不当作今日新信号）。这样每天打开都有内容看，
   *     又不会误导操作。
   *   · 只有「今天 fresh」的信号才在首页用绿色「今日新信号」高亮。
   */
  function analyzeCoin(coinName, dailyRaw, nowMs) {
    const cname = SYMBOLS[coinName] !== undefined ? coinName : shortCoin(coinName);
    const sym = coinSymbol(coinName);
    const empty = () => ({
      coin: sym, status: 'empty', error: '没有已收盘的日线数据', decision: 'NONE',
      ma: {}, long: {}, short: {}, signal: null
    });
    try {
      if (!dailyRaw || !dailyRaw.length) return empty();
      // 只保留已收盘的日线：kline closeTime = openTime + 1天 - 1ms（日线）
      // 有些缓存可能没有 closeTime 字段；用 openTime + DAY - 1 计算即可（币安 1d 固定）。
      const completed = [];
      for (const d of dailyRaw) {
        if (!(d.t > 0) || !isFiniteNum(+d.close)) continue;
        if (d.t + DAY - 1 > nowMs) continue;       // 还在走或未来 → 不用
        completed.push({ t: +d.t, open: +d.open, high: +d.high, low: +d.low, close: +d.close, volume: +d.volume });
      }
      if (!completed.length) return empty();
      completed.sort((a, b) => a.t - b.t);
      // 去重（同一 openTime 只留最后一条）
      const daily = [];
      for (const d of completed) {
        if (daily.length && daily[daily.length - 1].t === d.t) daily[daily.length - 1] = d;
        else daily.push(d);
      }
      const bars = build3dWithAnchors(
        daily.map(d => ({ t: d.t, open: d.open, high: d.high, low: d.low, close: d.close, volume: d.volume, day: bjDayFromRaw(d.t) })),
        anchorsForCoin(cname)
      );
      if (!bars.length) return empty();
      if (bars.length < MIN_BARS_3D) {
        return {
          coin: sym, status: 'empty', error: `3日线只有 ${bars.length} 根，历史不足`, decision: 'NONE',
          ma: {}, long: {}, short: {}, signal: null
        };
      }
      const lastDailyDay = bjDayFromRaw(daily[daily.length - 1].t);
      const st = barState(bars, lastDailyDay, nowMs);
      const dl = prepareLong(bars);
      const ds = prepareShort(bars);
      const todayDay = Math.floor((nowMs + TZ) / DAY);

      // 最近一根「已收盘的完整 3 日线」：从最后一根往前找
      // （最后一根可能还没走完；它前面那根是最近一次换线的完整 K 线）
      let sigIdx = -1;
      for (let i = bars.length - 1; i >= 0; i--) {
        const closed = bars[i].t + 3 * DAY <= nowMs + TZ;
        const covered = Math.floor(bars[i].t / DAY) + 2 <= lastDailyDay;
        if (closed && covered) { sigIdx = i; break; }
      }

      const base = {
        coin: sym, status: st.status,
        barStart: st.start, closedAt: st.closedAt,
        daysToClose: st.daysToClose,
        close: +bars[bars.length - 1].close,
        chg3d: bars[bars.length - 1].open ? (bars[bars.length - 1].close / bars[bars.length - 1].open - 1) : null,
        ma: {},
        decision: 'NONE',
        long: {}, short: {},
        signal: null,
        sourceDataThrough: dayToDateString(lastDailyDay),
        nowDay: todayDay
      };
      for (const p of PL.LOOKBACK_MA) {
        const v = dl[st.idx]['MA' + p];
        base.ma['MA' + p] = na(v) ? null : +v;
      }

      // ---- 最近已收盘 K 线的信号（显示主体） ----
      if (sigIdx >= 0) {
        const i = sigIdx;
        const longRes = evaluateLong(dl, i);
        const shortRes = evaluateShort(ds, i, +ds[i].close);
        const decision = decide({ long: longRes, short: shortRes });
        const sig = {
          index: i,
          is_today: (i === bars.length - 1 && st.status === 'fresh'),
          bar_start: bars[i].t,
          closed_at: bars[i].t + 3 * DAY,
          age_days: todayDay - Math.floor((bars[i].t + 3 * DAY) / DAY),
          close: +bars[i].close,
          chg3d: bars[i].open ? (bars[i].close / bars[i].open - 1) : null,
          ma: {},
          long: { ok: longRes.ok, reasons: longRes.reasons.slice(), blocked: longRes.blocked },
          short: { ok: shortRes.ok, reason: shortRes.reason, filters: shortRes.filters.slice(), blocked: shortRes.blocked, price_proxy: true },
          decision: decision,
          stop: null, resistance: null, tp: null, exit_plan: null
        };
        for (const p of PL.LOOKBACK_MA) {
          const vv = dl[i]['MA' + p];
          sig.ma['MA' + p] = na(vv) ? null : +vv;
        }
        if (decision === 'LONG') {
          // ⚠️ 只允许用「信号 K 线收盘当时已经存在」的日线算止损/日线均线，
          // 否则在非换线日回看上一根信号时会把之后的日线数据用进来（未来函数）。
          const sigStartDay = Math.floor(bars[i].t / DAY);
          const dailyForSignal = daily.filter(x => bjDayFromRaw(x.t) <= sigStartDay + 2);
          const [label, val] = stopReference(dailyForSignal, sig.close);
          if (val) sig.stop = { label: label, value: val, dist: val / sig.close - 1 };
          const [p, v] = resistanceReference(dl[i]);
          if (v) sig.resistance = { period: p, value: v, dist: v / sig.close - 1 };
          try { sig.exit_plan = longPlan(dl[i], sig.close, dailyForSignal); } catch (e) { sig.exit_plan_error = String(e); }
        } else if (decision === 'SHORT') {
          const [p, v] = tpReference(ds[i], sig.close);
          if (v) sig.tp = { period: p, value: v, dist: v / sig.close - 1 };
          const sigStartDay = Math.floor(bars[i].t / DAY);
          const dailyForSignal = daily.filter(x => bjDayFromRaw(x.t) <= sigStartDay + 2);
          try { sig.exit_plan = shortPlan(ds[i], sig.close, dailyForSignal); } catch (e) { sig.exit_plan_error = String(e); }
        }
        base.signal = sig;
        base.decision = decision;
        base.long = sig.long;
        base.short = sig.short;
        // 兼容电脑版的 summary 字段（最新那根的）：
        base.close = sig.close;
        base.chg3d = sig.chg3d;
        base.ma = sig.ma;
      }
      return base;
    } catch (e) {
      return { coin: sym, status: 'error', error: String(e && e.message ? e.message : e), decision: 'NONE', ma: {}, long: {}, short: {}, signal: null };
    }
  }

  function decide(r) {
    const lg = !!(r.long && r.long.ok);
    const sh = !!(r.short && r.short.ok);
    if (lg && sh) return 'CONFLICT';
    if (lg) return 'LONG';
    if (sh) return 'SHORT';
    return 'NONE';
  }

  // 中文标签：和电脑版报告、手机界面共用
  const DECISION_CN = { LONG: '开多', SHORT: '开空', CONFLICT: '冲突·不做', NONE: '不开' };
  const STATUS_CN = { fresh: '换线', upcoming: '待换', stale: '落后', empty: '无数据', error: '失败' };

  return {
    DAY, TZ, FAPI, SYMBOLS, COINS, PL, PS, MIN_BARS_3D,
    DECISION_CN, STATUS_CN,
    na, dayFromDateString, bjDayFromRaw, dayToDateString, dayFromBarTime, barTimeFromDay,
    g6, rollingMean,
    build3d, anchorsForCoin, barState,
    prepareLong, evaluateLong, dailyMa, stopReference, resistanceReference,
    prepareShort, evaluateShort, tpReference,
    shortPlan, longPlan, renderPlan,
    analyzeCoin, decide, coinSymbol
  };
});
