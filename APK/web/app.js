/*
 * app.js —— 手机手动版的界面、网络、缓存和交互
 * ============================================================================
 * 数据流：
 *   点「开始扫描」
 *     → AndroidBridge.fetch 调币安 fapi（走手机系统网络 / Clash VPN，不配代理端口）
 *     → 按币缓存 1 日线到 App 私有目录（增量拉取）
 *     → core.js 在本机合成 3 日线、算均线、跑多空规则、生成出场方案
 *     → 结果快照存 last_scan.json，下次打开秒显示
 *
 * 注意：
 *   · AndroidBridge 是 Android WebView 注入的 Java 对象；普通浏览器里没有它，会自动
 *     退回 window.fetch / localStorage（只用于电脑浏览器预览，不影响 APK 内行为）。
 *   · 扫描严格只在用户点按钮时发生，没有任何定时器会发起网络请求。
 *   · 不做交易，不读取 API Key；行情接口只用币安公开的 fapi.binance.com。
 * ========================================================================== */
(function () {
  'use strict';

  const C = window.BianceCore;
  const APP_VERSION = '1.0.0';
  const SNAP_FILE = 'last_scan.json';
  const MA_COLORS = { '10': '#3b82f6', '21': '#eab308', '99': '#a855f7',
                      '120': '#ec4899', '180': '#14b8a6', '365': '#f97316' };
  const MA_LIST = [10, 21, 99, 120, 180, 365];
  const DEC_SHORT = { LONG: '开多', SHORT: '开空', CONFLICT: '冲突', NONE: '不开' };
  const DEC_FULL = { LONG: '开多', SHORT: '开空', CONFLICT: '多空冲突 · 不做', NONE: '不开' };

  const bridge = window.AndroidBridge || null;
  const $ = id => document.getElementById(id);

  const state = {
    snapshot: null,        // 最近一次成功的扫描结果（也写入本地 last_scan.json）
    scanning: false,
    scanError: null,       // 本次扫描过程中发生的致命错误
    filter: 'all',
    query: '',
    detailCoin: null,
    chart: null,           // { bars: 带 MA 的 3 日线, sym }
    chartRange: 150,
    chartMas: { '10': true, '21': true, '99': true, '120': false, '180': false, '365': false },
    progressHideTimer: null
  };

  // ==========================================================================
  // 基础工具
  // ==========================================================================
  function esc(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function clamp01(x) { return Math.max(0, Math.min(1, x)); }
  function sleep(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }
  // 让 WebView 有机会把进度文字画出来，再进入会阻塞 JS 线程的同步 Java bridge 调用
  function nextFrame() {
    return new Promise(resolve => {
      if (window.requestAnimationFrame) requestAnimationFrame(() => setTimeout(resolve, 0));
      else setTimeout(resolve, 16);
    });
  }

  // 以下格式化照电脑版 report.fmt_price / fmt_pct 的口径（只是显示，不参与信号计算）
  function fmtPrice(v) {
    if (v === null || v === undefined || v === '' || !isFinite(Number(v))) return '—';
    const a = Math.abs(Number(v));
    const p = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
    return Number(v).toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: p });
  }
  function fmtPct(v) {
    if (v === null || v === undefined || !isFinite(Number(v))) return '—';
    const x = Number(v) * 100;
    return (x > 0 ? '+' : '') + x.toFixed(2) + '%';
  }
  // wall ms = 北京墙上时间的毫秒（3 日线时间/closedAt 用这种）；直接按 UTC 字段显示即可
  function fmtWall(ms) {
    if (!ms) return '—';
    return new Date(ms).toISOString().slice(0, 16).replace('T', ' ');
  }
  // real ms = 真实 UTC 时间（Date.now()/serverTime 用这种）；+8h 后按 UTC 字段显示北京墙上时间
  function fmtReal(ms) {
    if (!ms) return '—';
    return new Date(ms + C.TZ).toISOString().slice(0, 16).replace('T', ' ');
  }
  function fmtRealClock(ms) {
    return new Date(ms + C.TZ).toISOString().slice(11, 16);
  }

  // ==========================================================================
  // 平台桥：网络 + 文件存储
  // ==========================================================================
  /**
   * AndroidBridge.fetch(url, timeoutMs) 是同步 Java 方法（运行在 WebView 的 JavaBridge 线程），
   * 返回一个 JSON 字符串：
   *   {"ok":true,"status":200,"body":"<响应原文>"}
   *   {"ok":false,"status":429,"body":"...","error":"..."}
   * 不走 fetch() 的原因：WebView file:// 页面直接 fetch 币安会被 CORS 拦；
   * 走原生 HttpURLConnection 还能可靠拿到手机系统网络（Clash VPN）的出口。
   */
  async function rawFetch(url, timeoutMs) {
    if (bridge && typeof bridge.fetch === 'function') {
      const text = bridge.fetch(url, timeoutMs || 25000);
      try { return JSON.parse(text); }
      catch (e) { return { ok: false, status: 0, error: '原生网络桥返回格式异常' }; }
    }
    // 普通浏览器预览兜底（APK 中不会走到这里）
    try {
      const r = await fetch(url, { cache: 'no-store' });
      return { ok: r.ok, status: r.status, body: await r.text() };
    } catch (e) {
      return { ok: false, status: 0, error: String(e && e.message ? e.message : e) };
    }
  }

  class ApiError extends Error {
    constructor(message, status) { super(message); this.name = 'ApiError'; this.status = status || 0; }
  }

  function parseBinanceError(res) {
    let extra = '';
    try {
      const j = JSON.parse(res.body || '{}');
      if (j && j.msg) extra = '：' + j.msg;
    } catch (e) { /* ignore */ }
    if (res.status === 429 || res.status === 418) return new ApiError('币安接口限流' + (extra || '（请稍后再点扫描）'), res.status);
    if (res.status === 451 || res.status === 403) return new ApiError('币安接口拒绝访问（HTTP ' + res.status + '）' + (extra || '，请检查 Clash 节点地区'), res.status);
    if (res.status === 0) return new ApiError((res.error || '无法连接币安') , 0);
    return new ApiError('币安接口错误 HTTP ' + res.status + extra, res.status);
  }

  /**
   * 调币安公开接口，带重试。
   * @param {string} path   /fapi/v1/...
   * @param {number} timeoutMs 单次超时
   * @param {number} retries   网络错误/限流/5xx 重试次数
   */
  async function apiGet(path, timeoutMs, retries) {
    let lastErr = null;
    for (let attempt = 0; attempt <= retries; attempt++) {
      await nextFrame();
      let res;
      try { res = await rawFetch(C.FAPI + path, timeoutMs); }
      catch (e) { res = { ok: false, status: 0, error: String(e && e.message ? e.message : e) }; }
      if (res && res.ok) {
        try {
          return JSON.parse(res.body);
        } catch (e) {
          lastErr = new ApiError('币安返回的不是合法 JSON', res.status || 0);
        }
      } else {
        lastErr = parseBinanceError(res || { status: 0 });
        // 4xx 中只有限流类值得重试；其余立即失败
        const retriable = !res || res.status === 0 || res.status === 429 || res.status === 418 || res.status >= 500;
        if (!retriable) throw lastErr;
      }
      if (attempt < retries) {
        // 退避：网络错 0.8s；限流 1.5s→4s→7s（最多重试 2 次时只到 4s）
        const wait = (res && (res.status === 429 || res.status === 418))
          ? 1500 * Math.pow(2, attempt) : 800;
        await sleep(wait);
      }
    }
    throw lastErr || new ApiError('网络请求失败', 0);
  }

  // ---- App 私有文件存储（Android Java 实现；浏览器里退回 localStorage） ----
  let browserMem = {};    // localStorage 装不下时只放内存（仅影响浏览器预览）
  function storageRead(name) {
    try {
      if (bridge && typeof bridge.readFile === 'function') {
        const s = bridge.readFile(name);
        return (s === undefined || s === null || s === '') ? null : s;
      }
      const v = window.localStorage.getItem('bs3d:' + name);
      return v === null ? (browserMem[name] || null) : v;
    } catch (e) { return browserMem[name] || null; }
  }
  function storageWrite(name, content) {
    try {
      if (bridge && typeof bridge.writeFile === 'function') {
        bridge.writeFile(name, content);
        return true;
      }
      window.localStorage.setItem('bs3d:' + name, content);
      return true;
    } catch (e) {
      browserMem[name] = content;   // 仅浏览器预览时的降级
      return false;
    }
  }

  // ---- 1 日线缓存：存成紧凑数组 [t,o,h,l,c,v]，减少体积 ----
  function normKline(k) {
    // 币安 kline 数组：[openTime, open, high, low, close, volume, closeTime, ...]
    return { t: Number(k[0]), open: Number(k[1]), high: Number(k[2]),
             low: Number(k[3]), close: Number(k[4]), volume: Number(k[5]) };
  }
  function dailyToCompact(daily) {
    return daily.map(d => [d.t, d.open, d.high, d.low, d.close, d.volume]);
  }
  function compactToDaily(arr) {
    const out = [];
    if (!Array.isArray(arr)) return out;
    for (const a of arr) {
      if (!Array.isArray(a) || a.length < 6) continue;
      const d = { t: Number(a[0]), open: Number(a[1]), high: Number(a[2]),
                  low: Number(a[3]), close: Number(a[4]), volume: Number(a[5]) };
      if (isFinite(d.t) && d.t > 0 && isFinite(d.close)) out.push(d);
    }
    out.sort((a, b) => a.t - b.t);
    return out;
  }
  function loadDailyCache(sym) {
    const raw = storageRead('kline_' + sym + '.json');
    if (!raw) return [];
    try {
      const o = JSON.parse(raw);
      return compactToDaily(o && o.daily);
    } catch (e) { return []; }
  }
  function saveDailyCache(sym, daily) {
    storageWrite('kline_' + sym + '.json',
      JSON.stringify({ v: 1, sym: sym, savedAt: Date.now(), daily: dailyToCompact(daily) }));
  }
  function mergeDaily(oldArr, newArr) {
    const m = new Map();
    for (const d of oldArr) m.set(d.t, d);
    for (const d of newArr) {
      const old = m.get(d.t);
      if (!old) m.set(d.t, d);
      else m.set(d.t, d);   // 新拉到的同 openTime 值覆盖旧的（收盘前的临时值可能变化）
    }
    return Array.from(m.values()).sort((a, b) => a.t - b.t);
  }

  // ==========================================================================
  // UI：进度、按钮状态
  // ==========================================================================
  function setProgress(fraction, text) {
    const p = clamp01(fraction);
    $('progress-bar').style.width = (p * 100).toFixed(1) + '%';
    $('progress-pct').textContent = Math.round(p * 100) + '%';
    if (text !== undefined) $('progress-text').textContent = text;
    $('progress-wrap').classList.remove('hidden');
    if (state.progressHideTimer) { clearTimeout(state.progressHideTimer); state.progressHideTimer = null; }
  }
  function hideProgressSoon() {
    if (state.progressHideTimer) clearTimeout(state.progressHideTimer);
    state.progressHideTimer = setTimeout(() => {
      state.progressHideTimer = null;
      if (!state.scanning) $('progress-wrap').classList.add('hidden');
    }, 850);
  }
  function setScanningUi(on) {
    const btn = $('btn-scan');
    btn.disabled = on;
    btn.textContent = on ? '扫描中…' : (state.snapshot ? '重新扫描' : '开始扫描');
    $('app').setAttribute('aria-busy', on ? 'true' : 'false');
    if (on) {
      $('scan-title').textContent = '正在扫描…';
      $('scan-desc').textContent = '请保持 App 在前台；首次下载完整历史会稍慢一些。';
      $('progress-wrap').classList.remove('hidden');
    } else {
      $('scan-title').textContent = '一键扫描';
      $('scan-desc').textContent = '用手机系统网络从币安拉取日线，本机合成 3 日线并跑多空规则。';
    }
  }
  function updateMetaLine() {
    const el = $('meta-line');
    const s = state.snapshot;
    if (!s) { el.textContent = ''; return; }
    const st = s.stats || {};
    const bits = [];
    bits.push('上次扫描：' + fmtReal(s.scannedAt) + '（北京时间）');
    if (s.elapsedMs) bits.push('耗时 ' + (s.elapsedMs / 1000).toFixed(1) + 's');
    if (st.requests !== undefined) bits.push(st.requests + ' 次网络请求');
    if (st.failed) bits.push(st.failed + ' 个币拉取失败');
    bits.push('结果已保存在手机');
    el.textContent = bits.join(' · ');
  }

  // ==========================================================================
  // 扫描主流程
  // ==========================================================================
  function friendlyError(err) {
    if (!err) return '未知错误';
    const msg = String(err.message || err);
    if (err.status === 0 || /Failed to connect|timeout|Unable to resolve host|Network is unreachable|Connection reset/i.test(msg)) {
      return '无法连接币安（' + msg + '）。请确认手机可以访问外网、Clash 已开启并正确路由 fapi.binance.com。';
    }
    return msg;
  }

  /**
   * 拉一个币的日线。
   * @returns {Promise<{klines:Array, requests:number}>}
   */
  async function fetchCoinDaily(coin, cached, nowMs, onPage) {
    const sym = coin + 'USDT';
    let start;
    let requestCount = 0;
    if (cached && cached.length) {
      const lastT = cached[cached.length - 1].t;
      // 与电脑版 fetch.sync_daily 一样，从最后一根往前 2 天重叠拉取，防边界漏数
      start = lastT - 2 * C.DAY;
    } else {
      const ds = C.SYMBOLS[coin];
      start = ds ? C.dayFromDateString(ds) * C.DAY : nowMs - 1500 * C.DAY;
      // 起点不能晚于现在
      if (start > nowMs) start = nowMs - 1500 * C.DAY;
    }
    const got = [];
    for (let page = 0; page < 20; page++) {
      const path = '/fapi/v1/klines?symbol=' + sym + '&interval=1d&limit=1500&startTime=' + start;
      if (onPage) onPage(sym, page, requestCount);
      const data = await apiGet(path, 25000, 1);
      requestCount++;
      if (!Array.isArray(data)) throw new ApiError('币安返回格式不对（不是 kline 数组）', 0);
      if (!data.length) break;
      for (const k of data) {
        const d = normKline(k);
        if (isFinite(d.t) && d.t > 0 && isFinite(d.close)) got.push(d);
      }
      if (data.length < 1500) break;
      const lastOpen = Number(data[data.length - 1][0]);
      const next = lastOpen + C.DAY;
      if (!(next > start)) break;     // 防接口异常导致死循环
      if (next > nowMs) break;
      start = next;
    }
    return { klines: got, requests: requestCount };
  }

  function computeNextCloseMs(results, nowMs) {
    let best = Infinity;
    const nowWall = nowMs + C.TZ;
    for (const r of results) {
      if (!r || !r.closedAt) continue;
      if (r.status === 'empty' || r.status === 'error') continue;
      let t = r.closedAt;
      if (r.status === 'fresh' || r.status === 'stale') t += 3 * C.DAY;
      // 如果还是过去时间（例如数据落后），按 3 天周期往后找下一个未来的换线点
      let guard = 0;
      while (t <= nowWall && guard++ < 1000) t += 3 * C.DAY;
      if (t < best) best = t;
    }
    return isFinite(best) ? best : null;
  }

  function makeSnapshot(results, nowMs, startedAt, warnings, stats) {
    const nowWall = nowMs + C.TZ;
    return {
      v: 1, appVersion: APP_VERSION,
      scannedAt: Date.now(), nowMs: nowMs, nowWallMs: nowWall,
      elapsedMs: Date.now() - startedAt,
      results: results,
      warnings: warnings || [],
      stats: stats || {},
      nextCloseMs: computeNextCloseMs(results, nowMs)
    };
  }

  async function scanNow() {
    if (state.scanning) return;
    state.scanning = true;
    state.scanError = null;
    setScanningUi(true);
    // 扫描期间让原生壳保持屏幕常亮（结束后恢复）；普通浏览器没有这个方法则跳过
    if (bridge && typeof bridge.setScanning === 'function') {
      try { bridge.setScanning(true); } catch (e) { /* 忽略 */ }
    }
    setProgress(0.01, '连接币安，获取服务器时间…');
    const startedAt = Date.now();
    try {
      // 1) 用币安服务器时间，避免手机系统时钟不准影响「今天是否换线」的判断
      const timeData = await apiGet('/fapi/v1/time', 10000, 2);
      const nowMs = Number(timeData && timeData.serverTime);
      if (!isFinite(nowMs) || nowMs <= 0) throw new ApiError('币安服务器时间格式不对', 0);

      const total = C.COINS.length;
      const allDaily = {};
      const warnings = [];
      let requests = 0, failed = 0, fetchedCoins = 0;
      const t0 = Date.now();

      // 2) 逐币拉行情（增量）。首次约 41 个币、60 多次请求；成功一次后只补最近 2 天
      for (let idx = 0; idx < total; idx++) {
        const coin = C.COINS[idx];
        const sym = coin + 'USDT';
        const cached = loadDailyCache(sym);
        const baseFrac = 0.04 + (idx / total) * 0.78;
        setProgress(baseFrac, `拉取行情 ${idx + 1}/${total} · ${sym}${cached.length ? '' : '（首次下载完整历史）'}…`);
        await nextFrame();
        try {
          const { klines, requests: rc } = await fetchCoinDaily(coin, cached, nowMs, () => {
            $('progress-text').textContent = `拉取行情 ${idx + 1}/${total} · ${sym} …`;
          });
          requests += rc;
          const merged = mergeDaily(cached, klines);
          allDaily[coin] = merged;
          saveDailyCache(sym, merged);
          fetchedCoins++;
        } catch (err) {
          failed++;
          warnings.push(sym + ' 拉取失败：' + friendlyError(err));
          allDaily[coin] = cached;  // 有旧缓存就继续用它（页面会提示）；没有则为空
        }
        setProgress(0.04 + ((idx + 1) / total) * 0.78, `已完成 ${idx + 1}/${total} 个币的行情`);
      }

      // 3) 本机计算：每个币 analyzeCoin 都是纯 JS，无网络请求
      const results = [];
      for (let idx = 0; idx < total; idx++) {
        const coin = C.COINS[idx];
        setProgress(0.82 + (idx / total) * 0.16, `本机计算 ${idx + 1}/${total} · ${coin}USDT…`);
        if (idx % 4 === 0) await nextFrame();
        const r = C.analyzeCoin(coin, allDaily[coin] || [], nowMs);
        results.push(r);
        if (r.error && r.status === 'error') warnings.push(r.coin + ' 计算失败：' + r.error);
      }
      setProgress(0.99, '整理并保存扫描结果…');

      const snapshot = makeSnapshot(results, nowMs, startedAt, warnings,
        { requests: requests, failed: failed, fetched: fetchedCoins, total: total });
      state.snapshot = snapshot;
      state.scanError = null;
      state._expiredNotified = false;
      storageWrite(SNAP_FILE, JSON.stringify(snapshot));
      setProgress(1, '扫描完成');
      hideProgressSoon();
      renderAll();
      const c = countDecisions(results);
      toast(`扫描完成：开多 ${c.LONG} · 开空 ${c.SHORT}`, 2200);
    } catch (err) {
      // 致命错误（例如连服务器时间都拿不到）：保留旧快照不动，显示错误横幅
      state.scanError = friendlyError(err);
      $('progress-wrap').classList.add('hidden');
    } finally {
      state.scanning = false;
      if (bridge && typeof bridge.setScanning === 'function') {
        try { bridge.setScanning(false); } catch (e) { /* 忽略 */ }
      }
      setScanningUi(false);
      if (state.scanError) renderBanners();
    }
  }

  // ==========================================================================
  // 渲染：摘要 / 横幅 / 清单
  // ==========================================================================
  function countDecisions(results) {
    const c = { LONG: 0, SHORT: 0, CONFLICT: 0, NONE: 0 };
    for (const r of results || []) {
      const dec = (r && r.signal && r.signal.decision) || (r && r.decision) || 'NONE';
      c[dec] = (c[dec] || 0) + 1;
    }
    return c;
  }
  function latestSignalOf(results) {
    let best = null;
    for (const r of results || []) {
      if (r && r.signal && (!best || r.signal.closed_at > best.closed_at || r.signal.is_today)) best = r.signal;
    }
    return best;
  }

  // 页面上的“今天”要按实际时间判断：用户隔了几天再打开旧缓存时，
  // 不能还写「今天不是换线日」，应显示“这是缓存结果，请重新扫描”。
  function isSnapshotStale(snap) {
    if (!snap || !snap.nowMs) return false;
    const nowWall = Date.now() + C.TZ;
    const snapDay = Math.floor((snap.nowMs + C.TZ) / C.DAY);
    const todayDay = Math.floor(nowWall / C.DAY);
    if (todayDay !== snapDay) return true;
    if (snap.nextCloseMs && nowWall >= snap.nextCloseMs) return true;
    return false;
  }

  function renderBanners() {
    const errEl = $('error-banner');
    if (state.scanError) {
      errEl.className = 'banner banner-error';
      errEl.innerHTML = '<b>扫描失败：</b>' + esc(state.scanError) +
        (state.snapshot ? '<br>下面仍是上次成功扫描的缓存结果，不是最新数据。' : '');
      errEl.classList.remove('hidden');
    } else errEl.classList.add('hidden');

    const warnEl = $('warning-banner');
    const ws = state.snapshot && state.snapshot.warnings;
    if (ws && ws.length) {
      const shown = ws.slice(0, 3).map(esc).join('；');
      const more = ws.length > 3 ? `；另有 ${ws.length - 3} 个` : '';
      warnEl.innerHTML = '<b>部分币种没有最新数据：</b>' + shown + more +
        '<br>有本地缓存的币已用旧数据继续计算；没有缓存的显示为无数据。';
      warnEl.className = 'banner banner-warn';
      warnEl.classList.remove('hidden');
    } else warnEl.classList.add('hidden');
  }

  function renderSummary() {
    const snap = state.snapshot;
    if (!snap) return;
    const results = snap.results || [];
    const valid = results.filter(r => r && r.status !== 'empty' && r.status !== 'error');
    const fresh = results.filter(r => r && r.status === 'fresh');
    const counts = countDecisions(results);
    const sig = latestSignalOf(results);
    const banner = $('fresh-banner');
    const hasSignal = !!sig;

    if (isSnapshotStale(snap)) {
      banner.className = 'banner banner-warn';
      banner.innerHTML = '<b>这是缓存结果</b> · 上次扫描于 ' + esc(fmtReal(snap.scannedAt)) +
        '。新的换线时间可能已经过去，请点「重新扫描」更新行情与信号。';
    } else if (fresh.length > 0) {
      banner.className = 'banner banner-fresh';
      banner.innerHTML = '<b>今日换线日</b> · ' + fresh.length + ' 个币已在今天 08:00 收完 3 日线。' +
        '当前显示的是今日新信号；另有冲突 ' + counts.CONFLICT + ' 个（不做）。';
    } else if (hasSignal) {
      banner.className = 'banner banner-review';
      const extra = (sig.age_days > 0 ? '已过去 ' + sig.age_days + ' 天，' : '') + '仅供复盘，不是今日新信号';
      banner.innerHTML = '<b>今天不是换线日</b> · 下面是最近一次换线（' + esc(fmtWall(sig.closed_at)) +
        ' 收盘）的判定，' + extra + '。';
    } else if (valid.length) {
      banner.className = 'banner banner-review';
      banner.innerHTML = '<b>还没有已收盘的 3 日线信号</b> · 可能数据还在形成第一根完整的 3 日线，或多个币拉取失败。';
    } else {
      banner.className = 'banner banner-error';
      banner.innerHTML = '<b>没有可用数据</b> · 请确认网络后重新扫描。';
    }

    if (hasSignal) {
      $('stat-signal-date').textContent = fmtWall(sig.closed_at);
      $('stat-signal-age').textContent = sig.is_today ? '今日 08:00 收盘' : ('已过 ' + sig.age_days + ' 天 · 仅复盘');
    } else {
      $('stat-signal-date').textContent = '—';
      $('stat-signal-age').textContent = '';
    }
    const nextMs = snap.nextCloseMs || computeNextCloseMs(results, snap.nowMs);
    snap.nextCloseMs = nextMs;
    $('stat-next-close').textContent = nextMs ? fmtWall(nextMs) : '—';
    $('stat-longs').textContent = String(counts.LONG);
    $('stat-shorts').textContent = String(counts.SHORT);
    const validN = valid.length || results.length;
    $('stat-longs-sub').textContent = counts.LONG ? '最近信号中开多' : (validN ? '最近信号无开多' : '');
    $('stat-shorts-sub').textContent = counts.SHORT ? '最近信号中开空' : (validN ? '最近信号无开空' : '');
    updateCountdown();
    $('list-count').textContent = results.length + ' 个币 · 开多 ' + counts.LONG + ' · 开空 ' +
      counts.SHORT + ' · 冲突 ' + counts.CONFLICT;
    $('cnt-signals').textContent = String(counts.LONG + counts.SHORT + counts.CONFLICT);
    $('cnt-long').textContent = String(counts.LONG);
    $('cnt-short').textContent = String(counts.SHORT);
  }

  function countdownText(ms) {
    if (ms <= 0) return '已到换线时间，点重新扫描';
    const d = Math.floor(ms / C.DAY);
    const h = Math.floor((ms % C.DAY) / 3600000);
    const m = Math.floor((ms % 3600000) / 60000);
    const s = Math.floor((ms % 60000) / 1000);
    if (d > 0) return '还有 ' + d + ' 天 ' + h + ' 小时';
    if (h > 0) return '还有 ' + h + ' 小时 ' + m + ' 分';
    return '还有 ' + m + ' 分 ' + String(s).padStart(2, '0') + ' 秒';
  }
  function updateCountdown() {
    const snap = state.snapshot;
    const el = $('stat-countdown');
    if (!snap || !snap.nextCloseMs) { if (el) el.textContent = '—'; return; }
    const ms = snap.nextCloseMs - (Date.now() + C.TZ);
    el.textContent = countdownText(ms);
    el.style.color = ms <= 0 ? 'var(--yellow-soft)' : (ms < 2 * 3600000 ? 'var(--yellow)' : '');
    // 页面一直开着、刚跨过换线点时，把摘要横幅也切换成“缓存结果，请重新扫描”
    if (ms <= 0 && !state._expiredNotified) {
      state._expiredNotified = true;
      renderSummary();
    }
  }

  function decisionOf(r) {
    return (r && r.signal && r.signal.decision) || (r && r.decision) || 'NONE';
  }
  function rowReason(r) {
    const s = r.signal;
    if (!s) return r.error || '没有已收盘的 3 日线数据';
    if (s.decision === 'LONG') return (s.long.reasons && s.long.reasons[0]) || '开多';
    if (s.decision === 'SHORT') return s.short.reason || '开空';
    if (s.decision === 'CONFLICT') return '多空同时成立 → 按规则不做';
    return s.long.blocked || s.short.blocked || '未触发入场信号';
  }

  function renderList() {
    if (!state.snapshot) return;
    const q = state.query.trim().toUpperCase();
    const f = state.filter;
    let rows = state.snapshot.results.slice();
    if (f === 'signals') rows = rows.filter(r => ['LONG', 'SHORT', 'CONFLICT'].includes(decisionOf(r)));
    else if (f === 'LONG' || f === 'SHORT') rows = rows.filter(r => decisionOf(r) === f);
    if (q) rows = rows.filter(r => (r.coin || '').toUpperCase().includes(q) || (r.coin || '').replace(/USDT$/, '').toUpperCase().includes(q));

    const rank = { LONG: 0, SHORT: 1, CONFLICT: 2, NONE: 3 };
    rows.sort((a, b) => {
      const ra = rank[decisionOf(a)] === undefined ? 9 : rank[decisionOf(a)];
      const rb = rank[decisionOf(b)] === undefined ? 9 : rank[decisionOf(b)];
      if (ra !== rb) return ra - rb;
      if (ra < 3) {
        const ca = a.signal ? Math.abs(a.signal.chg3d || 0) : 0;
        const cb = b.signal ? Math.abs(b.signal.chg3d || 0) : 0;
        if (cb !== ca) return cb - ca;
      }
      return (a.coin || '').localeCompare(b.coin || '');
    });

    const box = $('coin-list');
    box.innerHTML = rows.map(r => {
      const s = r.signal;
      const dec = decisionOf(r);
      const price = s ? s.close : r.close;
      const chg = s ? s.chg3d : r.chg3d;
      const sym = (r.coin || '').replace(/USDT$/, '');
      const status = C.STATUS_CN[r.status] || r.status || '—';
      const cardCls = dec === 'LONG' ? 'is-long' : dec === 'SHORT' ? 'is-short' : dec === 'CONFLICT' ? 'is-conflict' : '';
      const chgCls = chg > 0 ? 'pos' : chg < 0 ? 'neg' : 'muted';
      const dim = s && s.is_today === false ? ' dim' : '';
      const reason = rowReason(r);
      return `<button type="button" class="coin-card ${cardCls}" data-coin="${esc(r.coin)}">` +
        `<span class="coin-main"><span class="coin-left">` +
        `<span class="coin-symbol">${esc(sym)}</span>` +
        `<span class="pill ${esc(r.status || '')}">${esc(status)}</span>` +
        `</span><span class="coin-right">` +
        `<span class="coin-price">${esc(fmtPrice(price))}</span>` +
        `<span class="coin-chg ${chgCls}">${esc(fmtPct(chg))}</span>` +
        `</span></span>` +
        `<span class="coin-sub"><span class="coin-reason">${esc(reason)}</span>` +
        `<span class="tag ${dec.toLowerCase()}${dim}">${esc(DEC_SHORT[dec] || dec)}</span></span>` +
        `</button>`;
    }).join('');
    $('no-match').classList.toggle('hidden', rows.length > 0);
    box.classList.toggle('hidden', rows.length === 0);

    // 行点击 → 详情
    box.querySelectorAll('.coin-card').forEach(btn => {
      btn.addEventListener('click', () => openDetail(btn.getAttribute('data-coin')));
    });
    // 筛选 chip 高亮
    document.querySelectorAll('#filter-chips .chip').forEach(ch => {
      ch.classList.toggle('on', ch.getAttribute('data-filter') === state.filter);
    });
  }

  function renderAll() {
    const has = !!state.snapshot;
    $('empty-state').classList.toggle('hidden', has);
    $('summary-section').classList.toggle('hidden', !has);
    $('list-section').classList.toggle('hidden', !has);
    renderBanners();
    if (has) { renderSummary(); renderList(); }
    updateMetaLine();
    setScanningUi(state.scanning);
    if (has) updateCountdown();
  }

  // ==========================================================================
  // 详情弹层
  // ==========================================================================
  function findResult(coin) {
    return state.snapshot ? state.snapshot.results.find(r => r.coin === coin) : null;
  }

  function loadChartBars(sym, nowMs) {
    const daily = loadDailyCache(sym);
    const completed = daily.filter(d => d.t + C.DAY - 1 <= nowMs);
    if (!completed.length) return [];
    const bars = C.build3d(completed, C.anchorsForCoin(sym));
    return C.prepareLong(bars);   // 加 MA10/21/99/120/180/365；chart 直接读这些列
  }

  function buildMaToggles() {
    const box = $('ma-toggles');
    box.innerHTML = MA_LIST.map(p =>
      '<label class="ma-toggle"><input type="checkbox" data-ma="' + p + '"' +
      (state.chartMas[String(p)] ? ' checked' : '') + '>' +
      '<span class="swatch" style="background:' + MA_COLORS[String(p)] + '"></span>MA' + p + '</label>'
    ).join('');
    box.querySelectorAll('input').forEach(inp => {
      inp.addEventListener('change', () => {
        state.chartMas[inp.getAttribute('data-ma')] = inp.checked;
        drawChart();
      });
    });
  }

  function syncMaToggles() {
    document.querySelectorAll('#ma-toggles input').forEach(inp => {
      inp.checked = !!state.chartMas[inp.getAttribute('data-ma')];
    });
  }

  function openDetail(coin) {
    const r = findResult(coin);
    if (!r) return;
    state.detailCoin = coin;
    const sym = r.coin;
    const short = sym.replace(/USDT$/, '');
    const s = r.signal;
    const dec = decisionOf(r);
    $('detail-title').textContent = short;
    $('detail-sub').textContent = sym + ' · 3 日线 · 日线截至 ' + (r.sourceDataThrough || '—') +
      (s ? ' · 信号K收盘 ' + fmtWall(s.closed_at) : '');
    const statusEl = $('detail-status');
    statusEl.className = 'pill ' + (r.status || '');
    statusEl.textContent = C.STATUS_CN[r.status] || r.status || '';
    const decEl = $('detail-decision');
    decEl.className = 'tag ' + dec.toLowerCase();
    decEl.textContent = DEC_FULL[dec] || dec;

    const stale = $('detail-stale-note');
    if (!s) {
      stale.textContent = r.error || '没有已收盘的 3 日线数据，无法判定。';
      stale.classList.remove('hidden');
    } else if (!s.is_today) {
      stale.innerHTML = '<b>不是今日换线信号</b> · 这是最近一次换线（' + esc(fmtWall(s.closed_at)) +
        ' 收盘，' + (s.age_days > 0 ? '已过 ' + s.age_days + ' 天' : '今天') +
        '）的判定，仅供复盘。' + (r.status === 'upcoming' ? '最新一根 3 日线尚未收盘。' : '');
      stale.classList.remove('hidden');
    } else if (r.status === 'stale') {
      stale.textContent = '数据落后：这一根信号已经收盘多天了，不能当今日新信号。';
      stale.classList.remove('hidden');
    } else {
      stale.classList.add('hidden');
    }

    // 用本机缓存的日线重画 K 线（和结果用同一份数据）
    const bars = loadChartBars(sym, state.snapshot.nowMs);
    state.chart = { bars: bars, sym: sym };
    $('chart-title').textContent = '3 日线 · 共 ' + bars.length + ' 根';

    $('detail-mask').classList.remove('hidden');
    $('detail-mask').setAttribute('aria-hidden', 'false');
    document.documentElement.style.overflow = 'hidden';
    $('detail-scroll').scrollTop = 0;
    syncMaToggles();
    renderDetail(r);
    // 等布局完成再量 canvas 尺寸
    requestAnimationFrame(() => { drawChart(); });
  }

  function closeDetail() {
    if ($('detail-mask').classList.contains('hidden')) return;
    $('detail-mask').classList.add('hidden');
    $('detail-mask').setAttribute('aria-hidden', 'true');
    document.documentElement.style.overflow = '';
    state.detailCoin = null;
    state.chart = null;
  }

  function tagFor(kind, dec) {
    return '<span class="tag ' + dec.toLowerCase() + '">' + esc(DEC_SHORT[dec] || dec) + '</span>';
  }

  function renderDetail(r) {
    const s = r.signal;
    const signalCard = $('signal-card');
    const reasonCard = $('reason-card');
    const planCard = $('plan-card');

    if (!s) {
      signalCard.className = 'detail-card';
      signalCard.innerHTML = '<div class="dc-h"><span>信号判定</span></div>' +
        '<div class="empty-card">' + esc(r.error || '没有可用的已收盘 3 日线数据。') + '</div>';
      reasonCard.className = 'detail-card hidden';
      planCard.className = 'detail-card hidden';
      return;
    }
    const dec = s.decision;
    const decCls = dec.toLowerCase();
    const great = dec === 'LONG' || dec === 'SHORT' || dec === 'CONFLICT' ? ' signal-great ' + decCls : '';
    let h = '<div class="dc-h"><span>最新信号判定</span><span class="dc-sub">' +
      esc(fmtWall(s.closed_at)) + ' 收盘' + (s.is_today ? ' · 今日换线' : ' · 最近换线') + '</span></div>';
    h += '<div class="signal-headline ' + decCls + '">' + esc(DEC_FULL[dec] || dec) + '</div>';

    if (dec === 'LONG') {
      h += '<ul class="bullets green">' + (s.long.reasons || []).map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>';
      h += '<div class="kv">' +
        '<span class="k">信号收盘</span><span class="v">' + esc(fmtPrice(s.close)) + '（3日 ' + esc(fmtPct(s.chg3d)) + '）</span>';
      if (s.stop) h += '<span class="k">止损参考</span><span class="v">' + esc(s.stop.label) + ' ' + esc(fmtPrice(s.stop.value)) + '（距 ' + esc(fmtPct(s.stop.dist)) + '）</span>';
      if (s.resistance) h += '<span class="k">上方阻力</span><span class="v">3日线 MA' + s.resistance.period + ' ' + esc(fmtPrice(s.resistance.value)) + '（距 ' + esc(fmtPct(s.resistance.dist)) + '）</span>';
      h += '</div>';
    } else if (dec === 'SHORT') {
      h += '<ul class="bullets red"><li>' + esc(s.short.reason || '开空形态成立') + '</li></ul>';
      if (s.short.filters && s.short.filters.length) {
        h += '<div class="dc-line dc-muted">通过过滤：' + esc(s.short.filters.join(' / ')) + '</div>';
      }
      h += '<div class="kv">' +
        '<span class="k">信号收盘</span><span class="v">' + esc(fmtPrice(s.close)) + '（3日 ' + esc(fmtPct(s.chg3d)) + '）</span>';
      if (s.tp) h += '<span class="k">止盈参考</span><span class="v">3日线 MA' + s.tp.period + ' ' + esc(fmtPrice(s.tp.value)) + '（距 ' + esc(fmtPct(s.tp.dist)) + '）</span>';
      h += '</div>';
      h += '<div class="dc-line dc-muted">⚠️ 空单口径：这里和电脑版 live 一样，用信号 K 的收盘价作为「下一根开盘价」的代理来预演过滤链。原回测是下一根 3 日线开盘才进场，届时请按同一条过滤链再看。</div>';
    } else if (dec === 'CONFLICT') {
      h += '<div class="dc-line">开多和开空同时成立。按原规则「宁可不做，不赌方向」，结论为冲突、不做。</div>';
      h += '<ul class="bullets green"><li>开多命中：' + esc((s.long.reasons || []).join('；') || '是') + '</li></ul>';
      h += '<ul class="bullets red"><li>开空命中：' + esc(s.short.reason || '是') + '</li></ul>';
    } else {
      h += '<div class="dc-line dc-muted">最近换线这根没有触发开多或开空。下方「判定明细」列出了多空各自卡在哪一道条件。</div>';
    }
    signalCard.className = 'detail-card' + great;
    signalCard.innerHTML = h;

    // ---- 判定明细：同时展示多空两条线的命中或拦截原因 ----
    let rh = '<div class="dc-h"><span>判定明细</span><span class="dc-sub">来自 live 规则</span></div>';
    if (s.long.ok) {
      rh += '<div class="reason-block long"><div class="rt">开多 · 命中</div><ul class="bullets green">' +
        (s.long.reasons || []).map(x => '<li>' + esc(x) + '</li>').join('') + '</ul></div>';
    } else {
      rh += '<div class="reason-block long"><div class="rt">开多 · 未触发</div><div class="rr">' +
        esc(s.long.blocked || '历史不足') + '</div></div>';
    }
    if (s.short.ok) {
      rh += '<div class="reason-block short"><div class="rt">开空 · 命中：' + esc(s.short.reason || '') + '</div>' +
        ((s.short.filters && s.short.filters.length) ?
          '<ul class="bullets red">' + s.short.filters.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' : '') +
        '<div class="rr">price_proxy = true（收盘价代理开盘价）</div></div>';
    } else {
      rh += '<div class="reason-block short"><div class="rt">开空 · 未触发</div><div class="rr">' +
        esc(s.short.blocked || '历史不足') + '</div></div>';
    }
    reasonCard.className = 'detail-card';
    reasonCard.innerHTML = rh;

    // ---- 平仓方案 ----
    if (s.exit_plan) {
      const lines = C.renderPlan(s.exit_plan);
      planCard.className = 'detail-card';
      planCard.innerHTML = '<div class="dc-h"><span>平仓方案（回测口径）</span><span class="dc-sub">' +
        esc(s.exit_plan.side === 'LONG' ? '多单' : '空单') + ' · 入场参考 ' + esc(fmtPrice(s.exit_plan.entry)) +
        '</span></div>' + lines.map(x => '<div class="plan-line">' + esc(x) + '</div>').join('') +
        (s.exit_plan_error ? '<div class="dc-line dc-muted">方案计算出错：' + esc(s.exit_plan_error) + '</div>' : '');
    } else {
      planCard.className = 'detail-card hidden';
      planCard.innerHTML = '';
    }
  }

  // ==========================================================================
  // K 线绘制（纯 canvas；参考电脑版 dashboard.html 的画法并做了移动端适配）
  // ==========================================================================
  function drawChart() {
    const st = state.chart;
    const cv = $('chart');
    if (!st || !st.bars || !st.bars.length) {
      const g = cv.getContext('2d');
      const W = cv.clientWidth || 340, H = cv.clientHeight || 286;
      g.clearRect(0, 0, W, H);
      g.fillStyle = '#8390a5'; g.font = '12px sans-serif';
      g.fillText('没有可绘制的 3 日线数据', 16, 40);
      $('chart-info').textContent = '';
      return;
    }
    const range = state.chartRange;
    const bars = range > 0 ? st.bars.slice(-range) : st.bars.slice();
    const W = Math.max(240, cv.clientWidth || 340);
    const H = cv.clientHeight || 286;
    const dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(W * dpr);
    cv.height = Math.round(H * dpr);
    const g = cv.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);

    const padL = 3, padR = 58, padT = 10, padB = 18;
    const iw = W - padL - padR, ih = H - padT - padB;
    const on = MA_LIST.filter(p => state.chartMas[String(p)]);
    let hi = -Infinity, lo = Infinity;
    for (const b of bars) { hi = Math.max(hi, b.high); lo = Math.min(lo, b.low); }
    for (const p of on) for (const b of bars) {
      const v = b['MA' + p];
      if (v !== null && v !== undefined && isFinite(v)) { hi = Math.max(hi, v); lo = Math.min(lo, v); }
    }
    if (!isFinite(hi) || !isFinite(lo)) { hi = 1; lo = 0; }
    const span = (hi - lo) || Math.abs(hi) * 0.02 || 1;
    hi += span * 0.05; lo -= span * 0.05;
    const y = v => padT + ih * (hi - v) / (hi - lo);
    const step = iw / bars.length;
    const bw = Math.max(1, Math.min(9, step * 0.62));

    // 横向网格 + 右侧价格刻度
    g.font = '10px Consolas, Menlo, monospace';
    g.textBaseline = 'middle';
    g.textAlign = 'left';
    for (let i = 0; i <= 4; i++) {
      const v = lo + (hi - lo) * i / 4;
      const yy = y(v);
      g.strokeStyle = '#1c2532'; g.lineWidth = 1;
      g.beginPath(); g.moveTo(padL, yy); g.lineTo(W - padR, yy); g.stroke();
      g.fillStyle = '#8290a4';
      g.fillText(fmtPrice(v), W - padR + 5, yy);
    }
    // 日期刻度（首、中、尾）
    g.fillStyle = '#6f7e93'; g.textAlign = 'left'; g.textBaseline = 'alphabetic';
    const idxs = [0, Math.floor((bars.length - 1) / 2), bars.length - 1];
    g.fillText(new Date(bars[0].t).toISOString().slice(5, 10), padL, H - 4);
    if (bars.length > 2) {
      g.textAlign = 'center';
      g.fillText(new Date(bars[idxs[1]].t).toISOString().slice(5, 10), padL + step * (idxs[1] + 0.5), H - 4);
    }
    g.textAlign = 'right';
    g.fillText(new Date(bars[bars.length - 1].t).toISOString().slice(5, 10), W - padR, H - 4);

    // 蜡烛
    for (let i = 0; i < bars.length; i++) {
      const b = bars[i];
      const x = padL + step * (i + 0.5);
      const up = b.close >= b.open;
      g.strokeStyle = up ? '#22c55e' : '#ef4444';
      g.fillStyle = up ? '#22c55e' : '#ef4444';
      g.lineWidth = 1;
      g.beginPath(); g.moveTo(x, y(b.high)); g.lineTo(x, y(b.low)); g.stroke();
      const y1 = y(Math.max(b.open, b.close));
      const y2 = y(Math.min(b.open, b.close));
      g.fillRect(x - bw / 2, y1, bw, Math.max(1, y2 - y1));
    }

    // 均线
    for (const p of on) {
      g.strokeStyle = MA_COLORS[String(p)];
      g.lineWidth = 1.25;
      g.beginPath();
      let started = false;
      for (let i = 0; i < bars.length; i++) {
        const v = bars[i]['MA' + p];
        if (v === null || v === undefined || !isFinite(v)) { started = false; continue; }
        const x = padL + step * (i + 0.5), yy = y(v);
        if (!started) { g.moveTo(x, yy); started = true; } else g.lineTo(x, yy);
      }
      g.stroke();
    }

    // 图表下方文字：最新一根 OHLC + 六条均线数值
    const last = bars[bars.length - 1];
    const chg = last.open ? (last.close / last.open - 1) : null;
    const lines = [];
    lines.push(st.sym + ' · 共 ' + st.bars.length + ' 根 · 显示最近 ' + bars.length + ' 根');
    lines.push('最新一根 ' + fmtWall(last.t) + ' 开 → ' + fmtWall(last.t + 3 * C.DAY) + ' 收' +
      (last.days < 3 ? '（进行中 ' + last.days + '/3 天）' : ''));
    lines.push('开 ' + fmtPrice(last.open) + '   高 ' + fmtPrice(last.high) +
      '   低 ' + fmtPrice(last.low) + '   收 ' + fmtPrice(last.close) + '   ' + fmtPct(chg));
    lines.push('MA10 ' + fmtPrice(last.MA10) + '  MA21 ' + fmtPrice(last.MA21) +
      '  MA99 ' + fmtPrice(last.MA99));
    lines.push('MA120 ' + fmtPrice(last.MA120) + '  MA180 ' + fmtPrice(last.MA180) +
      '  MA365 ' + fmtPrice(last.MA365));
    $('chart-info').textContent = lines.join('\n');
  }

  // ==========================================================================
  // 说明弹层 / Toast / 后退键 / 事件绑定
  // ==========================================================================
  function openInfo() {
    $('info-mask').classList.remove('hidden');
    $('info-mask').setAttribute('aria-hidden', 'false');
    document.documentElement.style.overflow = 'hidden';
  }
  function closeInfo() {
    if ($('info-mask').classList.contains('hidden')) return;
    $('info-mask').classList.add('hidden');
    $('info-mask').setAttribute('aria-hidden', 'true');
    document.documentElement.style.overflow = '';
  }
  let toastTimer = null;
  function toast(msg, ms) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.remove('hidden');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), ms || 2200);
  }

  // Android 系统返回键：由 MainActivity 调用 window.__androidBack()
  window.__androidBack = function () {
    if (!$('info-mask').classList.contains('hidden')) { closeInfo(); return true; }
    if (!$('detail-mask').classList.contains('hidden')) { closeDetail(); return true; }
    return false;
  };

  function bindEvents() {
    $('btn-scan').addEventListener('click', scanNow);
    $('info-btn').addEventListener('click', openInfo);
    $('btn-close-info').addEventListener('click', closeInfo);
    $('btn-close-detail').addEventListener('click', closeDetail);
    $('detail-mask').addEventListener('click', e => { if (e.target === $('detail-mask')) closeDetail(); });
    $('info-mask').addEventListener('click', e => { if (e.target === $('info-mask')) closeInfo(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') { closeInfo(); closeDetail(); } });

    $('search').addEventListener('input', e => {
      state.query = e.target.value || '';
      renderList();
    });
    document.querySelectorAll('#filter-chips .chip').forEach(ch => {
      ch.addEventListener('click', () => {
        state.filter = ch.getAttribute('data-filter') || 'all';
        renderList();
      });
    });
    document.querySelectorAll('#range-buttons button').forEach(btn => {
      btn.addEventListener('click', () => {
        state.chartRange = Number(btn.getAttribute('data-range')) || 0;
        document.querySelectorAll('#range-buttons button').forEach(b => b.classList.toggle('on', b === btn));
        drawChart();
      });
    });
    window.addEventListener('resize', () => { if (state.chart) drawChart(); });
  }

  function loadSnapshotFromDisk() {
    const raw = storageRead(SNAP_FILE);
    if (!raw) return;
    try {
      const s = JSON.parse(raw);
      if (s && Array.isArray(s.results) && s.results.length && s.nowMs) state.snapshot = s;
    } catch (e) { /* 坏快照忽略，下次扫描再覆盖 */ }
  }

  function init() {
    bindEvents();
    buildMaToggles();
    loadSnapshotFromDisk();
    if (state.snapshot && !state.snapshot.nextCloseMs) {
      state.snapshot.nextCloseMs = computeNextCloseMs(state.snapshot.results, state.snapshot.nowMs);
    }
    renderAll();
    setInterval(updateCountdown, 1000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();

  // 暴露少量调试接口，方便用 Chrome/WebView 调试；
  // 不包含任何密钥，也不会被外部网页访问（只在本地 WebView 文件页面里）。
  window.__bianceApp = {
    state: state, scanNow: scanNow, fmtPrice: fmtPrice, fmtPct: fmtPct,
    drawChart: drawChart, version: APP_VERSION
  };
})();
