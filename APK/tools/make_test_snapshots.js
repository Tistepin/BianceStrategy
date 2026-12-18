/*
 * make_test_snapshots.js —— 开发期用：从 reference.json 生成页面快照样例
 *
 * 不是 App 运行必需文件；只用来在电脑 Chrome 里截图/验证 UI。
 *   node APK\tools\make_test_snapshots.js APK\tools\_ref\reference.json
 * 会在同目录生成 snapshot_fresh.json（2026-12-15 换线日）
 * 和 snapshot_nonfresh.json（2026-12-17 非换线日，显示最近一次换线信号）。
 */
'use strict';
const fs = require('fs');
const path = require('path');
const core = require(path.join(__dirname, '..', 'web', 'core.js'));

const refPath = process.argv[2] || path.join(__dirname, '_ref', 'reference.json');
const ref = JSON.parse(fs.readFileSync(refPath, 'utf8'));
const outDir = path.dirname(refPath);

function nextCloseMs(results, nowMs) {
  let best = Infinity;
  const nowWall = nowMs + core.TZ;
  for (const r of results) {
    if (!r || !r.closedAt || r.status === 'empty' || r.status === 'error') continue;
    let t = r.closedAt;
    if (r.status === 'fresh' || r.status === 'stale') t += 3 * core.DAY;
    let guard = 0;
    while (t <= nowWall && guard++ < 1000) t += 3 * core.DAY;
    if (t < best) best = t;
  }
  return isFinite(best) ? best : null;
}

function make(nowMs, tag, scannedAt) {
  const results = core.COINS.map(c => {
    const d = ref.coins[c];
    const daily = d.daily.map(a => ({ t: a[0], open: a[1], high: a[2], low: a[3], close: a[4], volume: a[5] }));
    return core.analyzeCoin(c, daily, nowMs);
  });
  const snap = {
    v: 1, appVersion: '1.0.0', scannedAt, nowMs,
    nowWallMs: nowMs + core.TZ, elapsedMs: 14235,
    results, warnings: [],
    stats: { requests: 62, failed: 0, fetched: 41, total: 41 },
    nextCloseMs: nextCloseMs(results, nowMs)
  };
  const out = path.join(outDir, 'snapshot_' + tag + '.json');
  fs.writeFileSync(out, JSON.stringify(snap));
  const c = { LONG: 0, SHORT: 0, CONFLICT: 0, NONE: 0 };
  let fresh = 0, sig = null;
  for (const r of results) { if (r.status === 'fresh') fresh++; if (r.signal) { c[r.signal.decision]++; sig = r.signal; } }
  console.log(tag, '->', out, 'fresh', fresh, c, 'latestSignal', sig && new Date(sig.closed_at).toISOString().slice(0, 16),
    'nextClose', snap.nextCloseMs && new Date(snap.nextCloseMs).toISOString().slice(0, 16));
}

make(ref.nowMs, 'fresh', Date.parse('2026-12-15T20:47:00+08:00'));
make(Date.parse('2026-12-17T20:50:00+08:00'), 'nonfresh', Date.parse('2026-12-17T20:50:00+08:00'));
