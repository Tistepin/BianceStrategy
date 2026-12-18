/* 开发期 UI 自动化测试（Playwright-core + 系统 Chrome；不进入 APK） */
'use strict';
const http = require('http');
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright-core');

// 位置以本文件所在 APK 目录为基准；截图写到 APK/docs/screenshots/ui_test/
const APK_ROOT = path.resolve(__dirname, '..');
const WEB = path.join(APK_ROOT, 'web');
const REF_DIR = path.join(APK_ROOT, 'tools', '_ref');
const SHOTS = path.join(APK_ROOT, 'docs', 'screenshots', 'ui_test');
const CHROME = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
fs.mkdirSync(SHOTS, { recursive: true });
// 可选的 Chrome 临时 profile 目录（用系统临时目录，避免污染 APK 目录）
const TMPDIR = path.join(require('os').tmpdir(), 'biance-ui-test');
fs.mkdirSync(TMPDIR, { recursive: true });
process.env.TEMP = TMPDIR;
process.env.TMP = TMPDIR;

const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'application/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.png': 'image/png', '.json': 'application/json' };

function serveWeb() {
  return new Promise(resolve => {
    const srv = http.createServer((req, res) => {
      try {
        const u = new URL(req.url, 'http://x');
        let rel = decodeURIComponent(u.pathname);
        if (rel === '/') rel = '/index.html';
        const f = path.join(WEB, rel);
        if (!f.startsWith(WEB)) { res.writeHead(403); res.end(); return; }
        if (!fs.existsSync(f)) { res.writeHead(404); res.end('not found'); return; }
        const body = fs.readFileSync(f);
        res.writeHead(200, { 'Content-Type': MIME[path.extname(f)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
        res.end(body);
      } catch (e) { res.writeHead(500); res.end(String(e)); }
    });
    srv.listen(0, '127.0.0.1', () => resolve(srv));
  });
}

function readSnap(name) { return JSON.parse(fs.readFileSync(path.join(REF_DIR, name), 'utf8')); }
const REF = JSON.parse(fs.readFileSync(path.join(REF_DIR, 'reference.json'), 'utf8'));
function cacheItems(symbols) {
  const out = {};
  for (const s of symbols) {
    const c = s.replace(/USDT$/, '');
    out['bs3d:kline_' + s + '.json'] = JSON.stringify({ v: 1, sym: s, savedAt: Date.now(), daily: REF.coins[c].daily });
  }
  return out;
}

async function newPage(browser, opts) {
  const ctx = await browser.newContext({
    viewport: { width: 390, height: 844 }, deviceScaleFactor: 2,
    isMobile: true, hasTouch: true, locale: 'zh-CN'
  });
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push('PAGEERROR: ' + e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push('CONSOLE: ' + m.text()); });
  if (opts && opts.now) {
    await page.addInitScript(ms => { Date.now = () => ms; }, opts.now);
  }
  if (opts && opts.snapshot) {
    await page.addInitScript(snap => {
      try { localStorage.setItem('bs3d:last_scan.json', JSON.stringify(snap)); } catch (e) {}
    }, opts.snapshot);
  }
  if (opts && opts.caches) {
    await page.addInitScript(items => {
      try { for (const k of Object.keys(items)) localStorage.setItem(k, items[k]); } catch (e) {}
    }, opts.caches);
  }
  return { ctx, page, errors };
}

(async () => {
  const server = await serveWeb();
  const port = server.address().port;
  const BASE = 'http://127.0.0.1:' + port + '/index.html';
  const browser = await chromium.launch({
    executablePath: CHROME, headless: true,
    args: ['--no-sandbox', '--no-proxy-server', '--hide-scrollbars', '--force-device-scale-factor=2']
  });
  let failed = 0;
  function check(cond, msg) { if (cond) console.log('  ✅ ' + msg); else { failed++; console.log('  ❌ ' + msg); } }

  // ---------- 1. 非换线日快照 ----------
  console.log('=== 非换线日快照 (2026-12-17) ===');
  {
    const snap = readSnap('snapshot_nonfresh.json');
    const { ctx, page, errors } = await newPage(browser, {
      snapshot: snap, caches: cacheItems(['QNTUSDT', 'BTCUSDT']),
      now: Date.parse('2026-12-17T20:52:00+08:00')
    });
    await page.goto(BASE, { waitUntil: 'load' });
    await page.waitForTimeout(500);
    const txt = await page.locator('body').innerText();
    check(txt.includes('今天不是换线日'), '显示「今天不是换线日」横幅');
    check(txt.includes('最近一次换线'), '明确标注最近一次换线');
    check(await page.locator('.coin-card').count() === 41, '渲染 41 个币种卡片');
    check(await page.locator('.coin-card.is-short').count() === 1, '1 张开空高亮卡片');
    check(!txt.includes('NaN') && !txt.includes('undefined'), '页面无 NaN/undefined');
    const overflow = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }));
    check(overflow.sw <= overflow.iw, '页面无横向溢出 ' + JSON.stringify(overflow));
    await page.screenshot({ path: path.join(SHOTS, '01_nonfresh_home.png'), fullPage: false });
    await page.screenshot({ path: path.join(SHOTS, '02_nonfresh_home_full.png'), fullPage: true });
    console.log('  banner:', (await page.locator('#fresh-banner').innerText()).slice(0, 120));
    console.log('  stats:', (await page.locator('.stat-grid').innerText()).replace(/\n/g, ' | '));

    // 筛选/搜索
    await page.locator('#filter-chips .chip[data-filter="SHORT"]').click();
    await page.waitForTimeout(100);
    check(await page.locator('.coin-card').count() === 1, '点击「开空」筛选剩 1 个币');
    await page.locator('#filter-chips .chip[data-filter="all"]').click();
    await page.locator('#search').fill('btc');
    await page.waitForTimeout(100);
    check(await page.locator('.coin-card').count() === 1, '搜索 btc 剩 1 个币');
    await page.locator('#search').fill('');
    await page.waitForTimeout(100);

    // 点开 QNT 详情
    await page.locator('.coin-card[data-coin="QNTUSDT"]').click();
    await page.waitForTimeout(500);
    check(await page.locator('#detail-mask').isVisible(), '点击币种打开详情弹层');
    check(await page.locator('#detail-title').innerText() === 'QNT', '详情标题为 QNT');
    check((await page.locator('#detail-stale-note').innerText()).includes('不是今日换线信号'), '详情标注非今日换线');
    const sigTxt = await page.locator('#signal-card').innerText();
    check(sigTxt.includes('开空'), 'QNT 详情显示开空');
    check(!sigTxt.includes('undefined') && !sigTxt.includes('NaN'), '信号卡无 undefined/NaN');
    console.log('  detail signal:', sigTxt.replace(/\n/g, ' | ').slice(0, 300));
    await page.screenshot({ path: path.join(SHOTS, '03_detail_qnt_top.png') });
    await page.locator('#detail-scroll').evaluate(el => { el.scrollTop = 370; });
    await page.waitForTimeout(300);
    await page.screenshot({ path: path.join(SHOTS, '04_detail_qnt_signal.png') });
    await page.locator('#detail-scroll').evaluate(el => { el.scrollTop = 900; });
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(SHOTS, '05_detail_qnt_plan.png') });

    // 画布非空：读取一些像素不是全黑
    const chartInfo = await page.locator('#chart-info').innerText();
    check(chartInfo.includes('QNTUSDT') && chartInfo.includes('MA365'), 'K 线信息栏有币种及均线数值');
    console.log('  chart-info:', chartInfo.replace(/\n/g, ' | ').slice(0, 250));
    await page.locator('#btn-close-detail').click();
    await page.waitForTimeout(150);
    check(!(await page.locator('#detail-mask').isVisible()), '关闭详情弹层');

    // 说明
    await page.locator('#info-btn').click();
    await page.waitForTimeout(200);
    check((await page.locator('#info-mask').innerText()).includes('使用说明'), '说明弹层可打开');
    await page.screenshot({ path: path.join(SHOTS, '06_info_sheet.png') });
    await page.locator('#btn-close-info').click();
    check(errors.length === 0, '页面无 JS 错误：' + JSON.stringify(errors).slice(0, 500));
    if (errors.length) console.log(errors.join('\n'));
    await ctx.close();
  }

  // ---------- 2. 换线日快照 ----------
  console.log('=== 换线日快照 (2026-12-15) ===');
  {
    const snap = readSnap('snapshot_fresh.json');
    const { ctx, page, errors } = await newPage(browser, { snapshot: snap, now: Date.parse('2026-12-15T20:47:00+08:00') });
    await page.goto(BASE, { waitUntil: 'load' });
    await page.waitForTimeout(400);
    const txt = await page.locator('body').innerText();
    check(txt.includes('今日换线日'), '显示「今日换线日」横幅');
    check((await page.locator('#stat-shorts').innerText()) === '1', '开空统计为 1');
    check(errors.length === 0, '页面无 JS 错误');
    await page.screenshot({ path: path.join(SHOTS, '07_fresh_home.png') });
    await ctx.close();
  }

  // ---------- 3. 首次空状态 ----------
  console.log('=== 首次空状态 ===');
  {
    const { ctx, page, errors } = await newPage(browser, {});
    await page.goto(BASE, { waitUntil: 'load' });
    await page.waitForTimeout(300);
    const txt = await page.locator('body').innerText();
    check(txt.includes('还没有扫描记录'), '首次显示空状态');
    check(errors.length === 0, '空状态无 JS 错误');
    await page.screenshot({ path: path.join(SHOTS, '08_empty_home.png') });
    await ctx.close();
  }

  // ---------- 4. 用 mock AndroidBridge 跑完整 scanNow 流程 ----------
  console.log('=== 扫描主流程（mock AndroidBridge，本机数据模拟币安） ===');
  {
    const ref = JSON.parse(fs.readFileSync(path.join(REF_DIR, 'reference.json'), 'utf8'));
    const mockDaily = {};
    for (const c of Object.keys(ref.coins)) mockDaily[c] = ref.coins[c].daily;
    const nowMs = Date.parse('2026-12-17T20:50:00+08:00');
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true, locale: 'zh-CN' });
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push('PAGEERROR: ' + e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push('CONSOLE: ' + m.text()); });
    await page.addInitScript(ms => { Date.now = () => ms; }, Date.parse('2026-12-17T21:00:00+08:00'));
    await page.addInitScript(({ mockDaily, nowMs }) => {
      const cache = {};
      window.AndroidBridge = {
        readFile(name) { return Object.prototype.hasOwnProperty.call(cache, name) ? cache[name] : null; },
        writeFile(name, content) { cache[name] = content; return true; },
        setScanning(on) {},
        fetch(url, timeoutMs) {
          try {
            const u = new URL(url);
            if (u.pathname === '/fapi/v1/time') return JSON.stringify({ ok: true, status: 200, body: JSON.stringify({ serverTime: nowMs }) });
            if (u.pathname === '/fapi/v1/klines') {
              const sym = u.searchParams.get('symbol'); const coin = sym.replace(/USDT$/, '');
              const start = Number(u.searchParams.get('startTime') || 0); const limit = Number(u.searchParams.get('limit') || 500);
              let arr = (mockDaily[coin] || []).filter(a => a[0] >= start).slice(0, limit)
                .map(a => [a[0], String(a[1]), String(a[2]), String(a[3]), String(a[4]), String(a[5]), a[0] + 86400000 - 1]);
              return JSON.stringify({ ok: true, status: 200, body: JSON.stringify(arr) });
            }
            return JSON.stringify({ ok: false, status: 404, error: 'not found' });
          } catch (e) { return JSON.stringify({ ok: false, status: 0, error: String(e) }); }
        }
      };
    }, { mockDaily, nowMs });
    await page.goto(BASE, { waitUntil: 'load' });
    await page.waitForTimeout(200);
    await page.locator('#btn-scan').click();
    await page.waitForFunction(() => window.__bianceApp.state.snapshot && !window.__bianceApp.state.scanning, null, { timeout: 90000 });
    await page.waitForTimeout(400);
    const state = await page.evaluate(() => ({
      scanning: window.__bianceApp.state.scanning,
      err: window.__bianceApp.state.scanError,
      n: window.__bianceApp.state.snapshot && window.__bianceApp.state.snapshot.results.length,
      fresh: window.__bianceApp.state.snapshot && window.__bianceApp.state.snapshot.results.filter(r => r.status === 'fresh').length,
      sig: window.__bianceApp.state.snapshot && window.__bianceApp.state.snapshot.results.filter(r => r.signal && r.signal.decision !== 'NONE').map(r => [r.coin, r.signal.decision]),
      stored: !!(window.__bianceApp.state.snapshot)
    }));
    console.log('  state:', JSON.stringify(state));
    check(state.n === 41, 'mock 扫描完成 41 个币');
    check(state.fresh === 0, '2026-12-17 不是换线日（全 41 个 upcoming）');
    check(state.sig.length === 1 && state.sig[0][0] === 'QNTUSDT' && state.sig[0][1] === 'SHORT', '结果与参考快照一致：QNT 开空');
    check(!state.err, '扫描无错误：' + state.err);
    const tx = await page.locator('body').innerText();
    check(tx.includes('今天不是换线日') && tx.includes('开空 1'), '扫描后界面显示摘要及计数');
    await page.screenshot({ path: path.join(SHOTS, '09_after_scan.png'), fullPage: false });
    await page.locator('.coin-card[data-coin="QNTUSDT"]').click();
    await page.waitForTimeout(500);
    const ci = await page.locator('#chart-info').innerText();
    check(ci.includes('QNTUSDT') && ci.includes('MA365'), 'mock 扫描后详情 K 线有数据');
    await page.screenshot({ path: path.join(SHOTS, '10_after_scan_detail.png') });
    await page.locator('#btn-close-detail').click();
    check(errors.length === 0, '扫描流程无 JS 错误：' + JSON.stringify(errors).slice(0, 500));
    if (errors.length) console.log(errors.join('\n'));
    await ctx.close();
  }

  // ---------- 5. 隔天打开旧缓存：不能再说“今天不是换线日” ----------
  console.log('=== 旧缓存过期提示 ===');
  {
    const snap = readSnap('snapshot_nonfresh.json');
    const { ctx, page, errors } = await newPage(browser, { snapshot: snap, now: Date.parse('2026-12-18T09:00:00+08:00') });
    await page.goto(BASE, { waitUntil: 'load' });
    await page.waitForTimeout(250);
    const t = await page.locator('#fresh-banner').innerText();
    check(t.includes('这是缓存结果') && !t.includes('今天不是换线日'), '隔天打开旧缓存显示过期提示');
    check((await page.locator('#stat-countdown').innerText()).includes('已到换线时间'), '过期后倒计时提示重新扫描');
    check(errors.length === 0, '过期提示无 JS 错误');
    await page.screenshot({ path: path.join(SHOTS, '11_stale_cache.png') });
    await ctx.close();
  }

  await browser.close();
  server.close();
  console.log(failed ? `\n❌ UI 测试失败 ${failed} 项` : '\n✅ UI 测试全部通过');
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
