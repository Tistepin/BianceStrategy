/*
 * parity_test.js —— 手机端 core.js 与电脑版 Python 规则的逐根对拍（Node 运行）
 *
 * 用法：
 *     python APK\tools\export_python_reference.py --now "2026-12-15 20:47" --out APK\tools\_ref\reference.json
 *     node APK\tools\parity_test.js APK\tools\_ref\reference.json
 *
 * 对拍内容：
 *   1. 全部 41 币：JS build3d 与 Python build.build_3d 的时间轴 / OHLCV / days
 *   2. 每一根 3 日线：做多规则 ok / reasons / blocked / suppressed_by
 *   3. 每一根 3 日线：做空规则 ok / reason / filters / blocked（open_price=收盘价，与 live 相同）
 *   4. 指定截面（默认 2026-12-15 20:47，fresh 日）：整币 analyzeCoin 的结果
 *      （decision、MA、止损/止盈、exit_plan 全字段）
 *
 * 任何不一致都会打印出来并以非 0 退出。这个文件只用于开发验证，不会打进 APK。
 */
'use strict';
const fs = require('fs');
const path = require('path');
const core = require(path.join(__dirname, '..', 'web', 'core.js'));

const refPath = process.argv[2] || path.join(__dirname, '_ref', 'reference.json');
const ref = JSON.parse(fs.readFileSync(refPath, 'utf8'));
let failures = 0;
let checks = 0;

function fail(msg) {
  failures++;
  if (failures <= 40) console.log('❌ ' + msg);
}
function eqNum(a, b, tol, msg) {
  checks++;
  if (a === null || a === undefined) { if (b !== null && b !== undefined) fail(msg + ` JS=${a} PY=${b}`); return; }
  if (typeof b !== 'number' || !isFinite(b) || Math.abs(a - b) > tol) fail(msg + ` JS=${a} PY=${b}`);
}
function eq(actual, expected, msg) {
  checks++;
  if (actual !== expected) fail(msg + ` JS=${JSON.stringify(actual)} PY=${JSON.stringify(expected)}`);
}
// 提示文字里的数字由 Python 的 .6g / .2f 格式化，JS 与 Python 在舍入末位可能有 1 个 ULp 的显示差；
// 这里把数字抹成 # 再比结构，语义比较仍由 ok / reasons / filters 单独严格比较。
function textMask(s) {
  return String(s == null ? '' : s).replace(/-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g, '#')
    .replace(/\bTrue\b/g, 'true').replace(/\bFalse\b/g, 'false');
}
function approx(a, b, tol) {
  if (a === b) return true;
  if (typeof a === 'number' && typeof b === 'number') {
    return Math.abs(a - b) <= tol * Math.max(1, Math.abs(a), Math.abs(b));
  }
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => approx(v, b[i], tol));
  }
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    const ka = Object.keys(a), kb = Object.keys(b);
    return ka.length === kb.length && ka.every(k => approx(a[k], b[k], tol));
  }
  return false;
}

const TOL = 1e-8;
const nowMs = ref.nowMs;

// 逐币
for (const c of core.COINS) {
  const d = ref.coins[c];
  if (!d) { fail('reference missing coin ' + c); continue; }
  const daily = d.daily.map(a => ({ t: a[0], open: a[1], high: a[2], low: a[3], close: a[4], volume: a[5] }));
  // 1) build3d
  const jbars = core.build3d(daily, core.anchorsForCoin(c));
  if (jbars.length !== d.bars.length) {
    fail(`${c} build3d bar count JS=${jbars.length} PY=${d.bars.length}`);
  } else {
    for (let i = 0; i < jbars.length; i++) {
      const a = jbars[i], b = d.bars[i];
      if (a.t !== b[0]) { fail(`${c}[${i}] time JS=${a.t} PY=${b[0]}`); break; }
      eqNum(a.open, b[1], TOL, `${c}[${i}] open`);
      eqNum(a.high, b[2], TOL, `${c}[${i}] high`);
      eqNum(a.low, b[3], TOL, `${c}[${i}] low`);
      eqNum(a.close, b[4], TOL, `${c}[${i}] close`);
      eqNum(a.volume, b[5], 1e-5, `${c}[${i}] volume`);
      eq(a.days, b[6], `${c}[${i}] days`);
    }
  }
  // 2) evaluateLong
  const dl = core.prepareLong(jbars);
  const ds = core.prepareShort(jbars);
  for (let i = 0; i < jbars.length; i++) {
    if (!d.long[i]) continue;
    const jr = core.evaluateLong(dl, i), pr = d.long[i];
    eq(jr.ok, pr.ok, `${c}[${i}] long ok`);
    eq(JSON.stringify(jr.reasons), JSON.stringify(pr.reasons || []), `${c}[${i}] long reasons`);
    eq(textMask(jr.blocked || ''), textMask(pr.blocked || ''), `${c}[${i}] long blocked (text shape)`);
    if (pr.suppressed_by) {
      checks++;
      const jsSup = jr.suppressed_by;
      if (!jsSup || jsSup[0] !== pr.suppressed_by[0] || Math.abs(jsSup[1] - pr.suppressed_by[1]) > 1e-7)
        fail(`${c}[${i}] long suppressed JS=${JSON.stringify(jsSup)} PY=${JSON.stringify(pr.suppressed_by)}`);
    } else eq(jr.suppressed_by, null, `${c}[${i}] long suppressed`);

    const sr = core.evaluateShort(ds, i, +ds[i].close), ps = d.short[i];
    eq(sr.ok, ps.ok, `${c}[${i}] short ok`);
    eq(sr.reason || '', ps.reason || '', `${c}[${i}] short reason`);
    eq(JSON.stringify(sr.filters || []), JSON.stringify(ps.filters || []), `${c}[${i}] short filters`);
    eq(textMask(sr.blocked || ''), textMask(ps.blocked || ''), `${c}[${i}] short blocked (text shape)`);
  }
}
console.log(`第 1-3 步（build3d + 多空全部 K 线）检查 ${checks} 项，失败 ${failures}`);

// 3) snapshot process_coin 对比 analyzeCoin
let sFailStart = failures;
for (const c of core.COINS) {
  const d = ref.coins[c];
  const pr = ref.process[c];
  if (!pr || pr.error) { fail(`${c} process ref error ${pr && pr.error}`); continue; }
  const daily = d.daily.map(a => ({ t: a[0], open: a[1], high: a[2], low: a[3], close: a[4], volume: a[5] }));
  const jr = core.analyzeCoin(c, daily, nowMs);
  eq(jr.coin, pr.coin, c + ' coin');
  eq(jr.status, pr.status, c + ' status');
  eq(jr.decision, pr.decision, c + ' decision');
  if (pr.status === 'empty' || pr.status === 'error') continue;
  eqNum(jr.close, pr.close, 1e-7, c + ' close');
  eqNum(jr.chg3d, pr.chg_3d, 1e-9, c + ' chg3d');
  for (const k of Object.keys(pr.ma || {})) eqNum(jr.ma[k], pr.ma[k], 1e-6, c + ' ma ' + k);
  eq(JSON.stringify(jr.long), JSON.stringify(pr.long), c + ' long');
  eq(JSON.stringify(jr.short), JSON.stringify(pr.short), c + ' short');
  if (pr.stop) {
    if (!jr.signal || !jr.signal.stop) fail(c + ' missing stop');
    else {
      eq(jr.signal.stop.label, pr.stop.label, c + ' stop label');
      eqNum(jr.signal.stop.value, pr.stop.value, 1e-6, c + ' stop value');
      eqNum(jr.signal.stop.dist, pr.stop.dist, 1e-9, c + ' stop dist');
    }
  }
  if (pr.resistance) {
    if (!jr.signal || !jr.signal.resistance) fail(c + ' missing resistance');
    else {
      eq(jr.signal.resistance.period, pr.resistance.period, c + ' resistance period');
      eqNum(jr.signal.resistance.value, pr.resistance.value, 1e-6, c + ' resistance value');
    }
  }
  if (pr.tp) {
    if (!jr.signal || !jr.signal.tp) fail(c + ' missing tp');
    else {
      eq(jr.signal.tp.period, pr.tp.period, c + ' tp period');
      eqNum(jr.signal.tp.value, pr.tp.value, 1e-6, c + ' tp value');
    }
  }
  // exit_plan：结构逐层比较，数值允许 1e-8 的浮点舍入差
  if (pr.exit_plan && jr.signal && jr.signal.exit_plan) {
    checks++;
    if (!approx(jr.signal.exit_plan, pr.exit_plan, 1e-8)) {
      fail(c + ' exit_plan differs beyond float tolerance');
      console.log('  JS', JSON.stringify(jr.signal.exit_plan).slice(0, 1500));
      console.log('  PY', JSON.stringify(pr.exit_plan).slice(0, 1500));
    }
  } else if (pr.exit_plan && !(jr.signal && jr.signal.exit_plan)) {
    fail(c + ' missing exit_plan');
  } else if (pr.exit_plan_error) {
    // 两边都可能报错；只打印不判 fail
    console.log('note', c, 'python exit_plan_error', pr.exit_plan_error, 'js', jr.signal && jr.signal.exit_plan_error);
  }
}
console.log(`第 4 步（整币 analyzeCoin vs process_coin，${ref.now}）失败 ${failures - sFailStart}`);

if (failures) {
  console.log('\n❌ TOTAL FAILURES: ' + failures + ' / checks ' + checks);
  process.exit(1);
} else {
  console.log('\n✅ ALL PASS · 共 ' + checks + ' 项比较');
}
