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
const CHROME = process.env.CHROME_PATH || 'C:\Program Files\Google\Chrome\Application\chrome.exe';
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

    // 3 日线 → 日线切换（需求：也能按日线画）
    const chartSizes = await page.evaluate(() => ({
      tf: window.__bianceApp.state.chartTf,
      n3: window.__bianceApp.state.chart.d3.length,
      n1: window.__bianceApp.state.chart.d1.length
    }));
    check(chartSizes.tf === '3d' && chartSizes.n1 > chartSizes.n3, '日线根数多于 3 日线：' + JSON.stringify(chartSizes));
    await page.locator('#tf-buttons button[data-tf="1d"]').click();
    await page.waitForTimeout(350);
    const title1 = await page.locator('#chart-title').innerText();
    const info1 = await page.locator('#chart-info').innerText();
    check(title1.indexOf('日线 · 共 ') === 0, '切换日线后标题更新：' + title1);
    check(info1.includes('日线 · 共') && info1.includes('最新已收盘日线') && info1.includes('日线 MA10'), '日线 K 线信息栏正确');
    check((await page.locator('#tf-hint').innerText()).includes('日线'), '日线口径提示显示');
    check((await page.locator('#tf-buttons button[data-tf="1d"]').getAttribute('class')).includes('on'), '日线周期按钮高亮');
    await page.screenshot({ path: path.join(SHOTS, '12_detail_daily_top.png') });
    await page.locator('#range-buttons button[data-range="0"]').click();
    await page.waitForTimeout(250);
    check((await page.locator('#chart-info').innerText()).includes('显示最近 ' + chartSizes.n1 + ' 根'), '日线“全部”范围显示全部日线');
    await page.screenshot({ path: path.join(SHOTS, '13_detail_daily_all.png') });
    await page.locator('#tf-buttons button[data-tf="3d"]').click();
    await page.locator('#range-buttons button[data-range="150"]').click();
    await page.waitForTimeout(200);
    check((await page.locator('#tf-hint').innerText()).includes('3 日线'), '切回 3 日线');

    await page.locator('#btn-close-detail').click();
    await page.waitForTimeout(150);
    check(!(await page.locator('#detail-mask').isVisible()), '关闭详情弹层');

    // 说明
    await page.locator('#info-btn').click();
    await page.waitForTimeout(200);
    check((await page.locator('#info-mask').innerText()).includes('使用说明'), '说明弹层可打开');
    await page.screenshot({ path: path.join(SHOTS, '06_info_sheet.png') });
    await page.locator('#btn-close-info').click();

    // ---------- 持仓账本 / 底部导航 / 记一笔 / 平仓 / 删除确认 ----------
    console.log('  -- 持仓账本页面 --');
    check(await page.locator('#bottom-nav .nav-item').count() === 2, '底部导航有 2 个 tab');
    check((await page.locator('#bottom-nav .nav-item.active').innerText()).includes('信号'), '首页默认高亮「信号」');
    await page.locator('#bottom-nav .nav-item[data-nav="ledger"]').click();
    await page.waitForTimeout(200);
    check(await page.locator('#ledger-view').isVisible() && !(await page.locator('#home-view').isVisible()), '底部导航切换到持仓账本页');
    check((await page.locator('#bottom-nav .nav-item.active').innerText()).includes('持仓账本'), '持仓账本 tab 高亮');
    check((await page.locator('#ledger-list .ledger-empty').innerText()).includes('还没有持仓记录'), '空账本显示空状态');
    const lo = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: innerWidth }));
    check(lo.sw <= lo.iw, '账本页无横向溢出 ' + JSON.stringify(lo));

    // 记一笔
    await page.locator('#ledger-add-btn').click();
    await page.waitForTimeout(200);
    check(await page.locator('#ledger-add-mask').isVisible(), '点「记一笔」打开表单');
    await page.locator('#j-coin').fill('QNT');
    await page.locator('#j-entry').fill('125');
    await page.locator('#j-margin').fill('1000');
    await page.locator('#j-lev').fill('5');
    await page.locator('#j-note').fill('第一类-1B死叉后追空');
    await page.locator('#ledger-add-form button[type="submit"]').click();
    await page.waitForTimeout(350);
    check(await page.locator('#ledger-add-mask').isHidden(), '保存开仓后表单关闭');
    check(await page.locator('#ledger-list .trade-card').count() === 1, '持仓中新增 1 笔记录');
    const jrec = await page.evaluate(() => window.__bianceApp.state.journal.trades[0]);
    check(jrec.coin === 'QNTUSDT' && jrec.side === 'SHORT' && Math.abs(jrec.qty - 40) < 1e-9, '数量自动按 1000×5÷125 = 40 推算');
    check((await page.locator('#ledger-open-count').innerText()) === '1', '持仓中计数 = 1');
    const ltxt = await page.locator('#ledger-list').innerText();
    check(ltxt.includes('QNT') && ltxt.includes('117.78') && ltxt.includes('+288.80') && ltxt.includes('+28.88%'),
      '按最新已收盘日线 117.78 算浮盈 +288.80 / +28.88%');
    check(ltxt.includes('最新日收') && !ltxt.includes('盘中价'), '没有盘中价时卡片标签是「最新日收」');
    check((await page.locator('#ledger-summary').innerText()).includes('+288.80'), '总盈亏包含浮动盈亏 +288.80');
    check((await page.locator('#ledger-footnote').innerText()).includes('最新已收盘日线收盘价'), '账本脚注写明最新已收盘日线口径');
    check((await page.evaluate(() => localStorage.getItem('bs3d:journal.json') || '')).includes('QNTUSDT'), 'journal.json 已写入本地存储');
    await page.screenshot({ path: path.join(SHOTS, '15_ledger_open.png') });

    // 平仓
    await page.locator('#ledger-list button[data-action="close"]').click();
    await page.waitForTimeout(200);
    check(await page.locator('#ledger-close-mask').isVisible(), '点「平仓」打开平仓表单');
    const defPrice = Number(await page.locator('#c-price').inputValue());
    check(Math.abs(defPrice - 117.78) < 1e-9, '平仓价默认填最新已收盘日线收盘价 117.78');
    await page.locator('#c-price').fill('110');
    await page.locator('#c-reason').fill('测试平仓');
    await page.locator('#ledger-close-form button[type="submit"]').click();
    await page.waitForTimeout(300);
    check((await page.locator('#ledger-open-count').innerText()) === '0', '平仓后持仓中计数 = 0');
    check((await page.locator('#ledger-closed-count').innerText()) === '1', '已平仓计数 = 1');
    await page.locator('#ledger-tab-closed').click();
    await page.waitForTimeout(200);
    const ctxt = await page.locator('#ledger-list').innerText();
    check(ctxt.includes('已平') && ctxt.includes('+600.00') && ctxt.includes('测试平仓') && ctxt.includes('110'),
      '已平仓显示（125−110）×40 = +600.00 和原因');
    check((await page.locator('#ledger-summary').innerText()).includes('+600.00'), '已实现盈亏 +600.00 进入总盈亏');
    await page.screenshot({ path: path.join(SHOTS, '16_ledger_closed.png') });

    // 删除一定要弹确认；取消不删，确认才删
    await page.locator('#ledger-list button[data-action="delete"]').click();
    await page.waitForTimeout(150);
    check(await page.locator('#confirm-mask').isVisible(), '点「删」弹出二次确认框');
    check((await page.locator('#confirm-desc').innerText()).includes('删除后无法恢复'), '确认框提示删除后无法恢复');
    await page.screenshot({ path: path.join(SHOTS, '17_ledger_delete_confirm.png') });
    await page.locator('#confirm-cancel').click();
    await page.waitForTimeout(150);
    check((await page.locator('#ledger-closed-count').innerText()) === '1', '取消删除后记录仍在');
    await page.locator('#ledger-list button[data-action="delete"]').click();
    await page.waitForTimeout(150);
    await page.locator('#confirm-ok').click();
    await page.waitForTimeout(250);
    check((await page.locator('#ledger-closed-count').innerText()) === '0' && (await page.locator('#ledger-list .ledger-empty').count()) === 1,
      '确认删除后记录移除、空状态显示');
    check((await page.evaluate(() => window.__bianceApp.state.journal.trades.length)) === 0, '删除后 journal 账本清空');

    await page.locator('#bottom-nav .nav-item[data-nav="home"]').click();
    await page.waitForTimeout(150);
    check(await page.locator('#home-view').isVisible(), '底部导航可以切回「信号」首页');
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
    // 模拟今天（2026-12-17）正在走、还没收盘的一根日线（只有日线图要画，信号不能用它）。
    // 参考数据截至 12-15，所以后面会缺 12-16，但不影响“今天未收盘日线”的 UI 验证。
    const todayOpenMs = Date.UTC(2026, 11, 17, 0, 0, 0);
    for (const c of Object.keys(mockDaily)) {
      const arr = mockDaily[c].slice();
      const base = Number(arr[arr.length - 1][4]);
      arr.push([todayOpenMs, base, base * 1.012, base * 0.988, base * 1.006, 12345]);
      mockDaily[c] = arr;
    }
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
    await page.locator('#tf-buttons button[data-tf="1d"]').click();
    await page.waitForTimeout(250);
    const di = await page.locator('#chart-info').innerText();
    check(di.includes('今日未收盘') && di.includes('⚠️ 今日日线还没收盘'), 'mock 扫描后日线画出今日未收盘 K 线');
    check((await page.locator('#tf-hint').innerText()).includes('未收盘'), '日线含今日未收盘的提示显示');
    const dstate = await page.evaluate(() => ({
      n1: window.__bianceApp.state.chart.d1.length,
      n3: window.__bianceApp.state.chart.d3.length,
      unclosed: window.__bianceApp.state.chart.d1.filter(b => b.unclosed).length,
      lastUnclosed: !!window.__bianceApp.state.chart.d1[window.__bianceApp.state.chart.d1.length - 1].unclosed,
      qntStatus: window.__bianceApp.state.snapshot.results.find(r => r.coin === 'QNTUSDT').status,
      qntSignalToday: window.__bianceApp.state.snapshot.results.find(r => r.coin === 'QNTUSDT').signal.is_today
    }));
    check(dstate.unclosed === 1 && dstate.lastUnclosed && dstate.n3 === 507, '日线多出 1 根未收盘；3日线仍只用已收盘：' + JSON.stringify(dstate));
    check(dstate.qntStatus === 'upcoming' && dstate.qntSignalToday === false, '今日未收盘日线没有进入信号判定');
    await page.screenshot({ path: path.join(SHOTS, '14_daily_unclosed.png') });
    await page.locator('#btn-close-detail').click();

    // 账本：有今日未收盘日线时，浮动盈亏优先用盘中价（本次扫描时的收盘快照）
    await page.locator('#bottom-nav .nav-item[data-nav="ledger"]').click();
    await page.waitForTimeout(200);
    await page.locator('#ledger-add-btn').click();
    await page.waitForTimeout(150);
    await page.locator('#j-coin').fill('QNT');
    await page.locator('#j-entry').fill('125');
    await page.locator('#j-margin').fill('1000');
    await page.locator('#j-lev').fill('5');
    await page.locator('#ledger-add-form button[type="submit"]').click();
    await page.waitForTimeout(300);
    const itxt = await page.locator('#ledger-list').innerText();
    check(itxt.includes('盘中价') && itxt.includes('118.49'), '有今日未收盘日线时卡片标签为「盘中价」118.49');
    check(itxt.includes('+260.53') && itxt.includes('+26.05%'),
      '盘中价算浮盈 (125−118.48668)×40 = +260.53 / +26.05%');
    const ifoot = await page.locator('#ledger-footnote').innerText();
    check(ifoot.includes('盘中价') && ifoot.includes('否则'), '账本脚注写明盘中价优先、否则最新日线收盘价');
    await page.screenshot({ path: path.join(SHOTS, '18_ledger_intraday.png') });
    await page.locator('#ledger-list button[data-action="close"]').click();
    await page.waitForTimeout(150);
    const intraClose = Number(await page.locator('#c-price').inputValue());
    check(Math.abs(intraClose - 118.48668) < 1e-5, '有盘中价时平仓表单默认参考价也用盘中价');
    await page.locator('#ledger-close-cancel').click();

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
