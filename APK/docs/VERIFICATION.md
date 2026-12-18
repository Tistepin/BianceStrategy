# 验证记录 · 币安 3 日线信号（手机手动版）

验证时间：2026-12-17 ～ 2026-12-18（北京时间）
验证对象：`F:\python\BianceStrategy\APK\release\Biance3DSignal-v1.4.0.apk`

---

## 1. 结论

| 检查 | 结果 |
|---|---|
| JS 引擎 vs Python 原策略：41 币全部 3 日线逐根对拍 | **通过**，0 失败（361,344 项比较） |
| 换线日整币结果 vs `run_daily.process_coin` | **通过**，41 币全部一致（含止损/止盈/exit_plan） |
| 手机视口 UI 自动化（390×844，DPR 2） | **通过**，76 条断言；包含账本盘中价优先/回退、账本全流程、底部导航、3 日线↔日线切换、今日未收盘日线、mock AndroidBridge 全流程扫描 |
| APK 结构 / 签名 / 对齐 | **通过**，aapt2 badging 正确；zipalign OK；v2 + v3 签名 |
| 真机安装 + 真实币安网络 | **未验证**（本机无 Android 真机；构建机无 Clash 网络） |

> 未通过项不是发现失败，而是本次环境没有条件做的真机/真实网络测试。首次在手机上使用时请点一次「开始扫描」，
> 如果失败，App 会给出具体错误横幅。

---

## 2. 策略对拍（JS vs Python）

### 测试数据

- 数据：`F:\python\BianceStrategy\re\BianceData\...\1d`（41 个币）及据此重建的 3 日线，**共 25,772 根 3 日线**；
- 参考时间截面：`2026-12-15 20:47`（一个换线日，41 个币都是 `fresh`）；
- 原策略：`live/build.py`、`live/rules_long.py`、`live/rules_short.py`、`live/exit_plan.py`、`live/run_daily.py`；
- 导出脚本：`tools/export_python_reference.py --now "2026-12-15 20:47" --out tools/_ref/reference.json`；
- 对拍脚本：`tools/parity_test.js tools/_ref/reference.json`；
- 完整日志：`docs/verification/parity_test.log`。

### 结果

```
第 1-3 步（build3d + 多空全部 K 线）检查 360808 项，失败 0
第 4 步（整币 analyzeCoin vs process_coin，2026-12-15 20:47）失败 0

✅ ALL PASS · 共 361344 项比较
```

检查的范围：

1. **全部 41 个币的 3 日线重建**：时间轴、open/high/low/close/volume、days；OHLC 逐根一致。
   与原始 3d 文件对比时，只有 3 个币的 volume 出现浮点求和级差异（ARB、XRP、STRK，最大约 7.6e-6），
   不影响任何规则（规则不使用 volume）。
2. **每一根 3 日线的做多规则**：`ok`、命中 `reasons` 完全一致；`blocked` 文本结构一致
   （文本中数字由 Python 的 `.6g/.2f` 格式化，末位显示可能在 ±1 个舍入单位，脚本按数值掩码比较，
   语义布尔/理由严格比较）。
3. **每一根 3 日线的做空规则**：`ok`、`reason`、`filters` 逐字一致；`blocked` 文本结构一致，同样规则。
4. **整币 `analyzeCoin()` vs Python `run_daily.process_coin()`**：41 币的 `status`、`decision`、
   `close`、`chg3d`、6 条 MA、`long`、`short`、止损、阻力、止盈、`exit_plan` 结构全部一致
   （exit_plan 数值按 1e-8 容差；浮点求和均值有约 1e-13 差异）。
5. 在参考截面：开多 0 个、开空 1 个（QNTUSDT，第一类-1B死叉后追空）、冲突 0 个、不开 40 个。

### 额外的“非换线日”验证

用同一份数据模拟 `2026-12-17 20:50` 点击扫描：

- 41 个币的最后一根 3 日线状态全部为 `upcoming`（当天不是换线日）；
- `analyzeCoin` 返回的「最近一次换线信号」与 2026-12-15 的 `process_coin` 结果一致：
  QNTUSDT 开空、其余 40 个 NONE；
- `signal.is_today=false`、`age_days=2`；
- 这证明非换线日回看时，止损/止盈/平仓方案使用的是信号发生当时已经存在的日线，
  **不会偷偷用之后的日线数据（未来函数）**。

---

## 3. 手机视口 UI 自动化

工具：Playwright-core 1.66.0 + 系统 Chrome（headless），视口 **390×844 CSS px**、DPR 2（截图 780×1688）、
touch + mobile 模式。脚本：`tools/ui_test.js`；日志：`docs/verification/ui_test.log`（76 条 ✅、0 条 ❌）。

覆盖的场景：

- 非换线日快照（2026-12-17）：显示「今天不是换线日」、最近换线日、41 张币种卡、1 张开空高亮卡；
  页面无 `NaN`/`undefined`；`documentElement.scrollWidth == 390` 无横向溢出；
- 筛选「开空」→ 1 个币；搜索 `btc` → 1 个币；清空搜索恢复；
- 点开 QNTUSDT 详情：标题 QNT、显示「不是今日换线信号」/开空/过滤链/止盈参考；
  `#chart-info` 包含 QNTUSDT 与 MA365；打开/关闭说明弹层；无 JS 错误；
- 换线日快照（2026-12-15）：显示「今日换线日」，开空统计 1；
- 首次打开（无缓存）：显示「还没有扫描记录」空状态；
- **mock AndroidBridge 全流程扫描**：用参考数据模拟币安 `/fapi/v1/time` 和 69 次 `/fapi/v1/klines` 调用，
  点击「开始扫描」→ `state.scanning=false` → 41 个结果、0 个 fresh、QNTUSDT 开空；
  mock 缓存（readFile/writeFile）真实走了 `scanNow()`、`analyzeCoin()` 和缓存保存流程；
  扫描后打开 QNT 详情，K 线信息栏正常有数据，无 JS 错误；
- 隔天打开旧缓存（把 `Date.now()` 冻结到 2026-12-18 09:00）：顶部改为「这是缓存结果」，
  倒计时显示已到换线时间、要求重扫，不再错误显示「今天不是换线日」；无 JS 错误。
- **日线 K 线切换**（v1.1.0 新增）：QNT 详情的 3 日线共 507 根、日线共 1518 根；
  点击「日线」后标题为「日线 · 共 1518 根」、提示「日线 · 均线按日线重算」，
  图表信息栏显示「最新已收盘日线 2026-12-15 08:00 开 → 2026-12-16 08:00 收」与日线 MA10/21/99/…；
  「全部」范围显示 1518 根；切回 3 日线与 mock 扫描后切换日线均通过，页面无 JS 错误。
  新截图：`docs/screenshots/08_detail_daily_chart.png`、`09_detail_daily_all.png`。
- **今日未收盘日线**（v1.2.0 新增）：mock 扫描数据在 2026-12-17 20:50 追加一根当日未收盘日线；
  日线图多出 1 根 `unclosed=true`（共 1517 根）且为最后一根，提示「日线含今日未收盘 · 均线按日线重算」，
  信息栏显示「最新日线（今日未收盘，盘中快照）2026-12-17 08:00 开 → 2026-12-18 08:00 收」和
  「⚠️ 今日日线还没收盘…不参与信号判定」；3 日线根数仍为 507，QNT 状态仍为 `upcoming`、
  `is_today=false`，信号结果与参考一致（没有把未收盘价算进信号）。截图：`docs/screenshots/10_detail_daily_unclosed.png`。
- **持仓账本 + 底部导航**（v1.3.0 新增）：底部 2 个 tab 可切换「信号 / 持仓账本」；空账本显示空状态；
  记一笔 QNT 空单（开仓 125、保证金 1000、杠杆 5、数量不填）→ 自动数量 40、按最新已收盘日线收盘价 117.78
  算浮盈 +288.80 / +28.88%，并写入本地 `journal.json`；平仓价默认 117.78，改成 110 后
  已平仓显示（125−110）×40 = +600.00 与原因「测试平仓」；点「删」必弹确认框，
  取消后记录仍在，确认后记录移除并回空状态；全程无 JS 错误。
  新截图：`docs/screenshots/11_ledger_open.png`、`12_ledger_closed_position.png`、`13_ledger_delete_confirm.png`。
- **账本浮动盈亏盘中价优先**（v1.4.0 新增）：
  - 没有今日未收盘日线时：卡片标签是「最新日收」，按最新已收盘日线 117.78 算浮盈 +288.80 / +28.88%；
  - mock 扫描数据有 2026-12-17 未收盘日线（合成 close=118.48668）时：卡片标签是「盘中价」118.49，
    浮盈 +260.53 / +26.05%；平仓表单默认参考价也是 118.48668（盘中价优先）；脚注写明“有盘中价时按盘中价、否则最新已收盘日线收盘价”；
  - 新截图：`docs/screenshots/14_ledger_intraday.png`。

> 说明：UI 测试里的“币安接口”是 mock 数据（用 F 盘当前本地 1d 数据拼成 kline 数组），不是真实联网。
> 所有截图存在 `docs/screenshots/`，主目录截图命名与 `ui_test.js` 输出名略有不同。

---

## 4. APK 校验

| 项目 | 结果 |
|---|---|
| 文件 | `release/Biance3DSignal-v1.4.0.apk` |
| 大小 | 111,394 字节 |
| SHA-256 | `b53fc852fcf80d1215bb7fb39dda449ed3aa943b4b098432fa3b149b8e71abf5` |
| 包名 / 版本 | `com.biance.signals` / 1.4.0 (versionCode 5) |
| minSdk / targetSdk / compileSdk | 26 / 34 / 34 |
| 应用名 | 币安3日线信号 |
| 权限 | 仅 `android.permission.INTERNET` |
| Launchable activity | `com.biance.signals.MainActivity` |
| 签名 | APK Signature Scheme v2 ✅、v3 ✅；v1/v3.1/v4 false（minSdk 26 下 v2/v3 足够） |
| 签名者 DN | `CN=Biance3D Signal, O=Personal, C=CN` |
| 证书 SHA-256 | `826c320ef288219c880703fc43b0037f1e1cca75a7e595146a35bb903a432f95` |
| zipalign | `zipalign -c -v 4`：Verification succesful |
| APK 内资源 | `assets/web/{index.html,styles.css,app.js,core.js,favicon.png}`、`classes.dex`、`res/drawable/ic_launcher.png` |

APK 内 `assets/web` 的 5 个文件已逐个与 `APK/web` 源文件比对，**字节一致**（最终构建之后没有再改 `web/`）。

构建环境：

- JDK：Microsoft OpenJDK 17.0.21.1 LTS
- Android SDK：`platforms;android-34`（platform-34-ext7_r03）、`build-tools;34.0.0`（Windows）
- 构建命令：`build_apk.ps1 -Sdk <sdk> -Jdk <jdk17> -WorkDir <temp>`；
  不使用 Gradle / Android Studio。

可复现的校验命令：

```powershell
$bt = "$env:ANDROID_SDK_ROOT\build-tools\34.0.0"
& "$bt\aapt2.exe" dump badging APK\release\Biance3DSignal-v1.4.0.apk
& "$bt\apksigner.bat" verify --verbose --print-certs APK\release\Biance3DSignal-v1.4.0.apk
& "$bt\zipalign.exe" -c -v 4 APK\release\Biance3DSignal-v1.4.0.apk
Get-FileHash -Algorithm SHA256 APK\release\Biance3DSignal-v1.4.0.apk
```

---

## 5. 未做 / 不能在本机验证的

- **真机安装/启动/WebView 渲染**：没有连接 Android 真机或模拟器；只做了 APK 静态校验与桌面 Chrome 手机视口测试。
- **真实币安 API 连通性**：构建机没有 Clash，`requests` 访问 `fapi.binance.com` 超时/SSL EOF（网络受限，不是代码问题）；
  没有做真实网络扫描。App 的界面在连不上时会给红色错误横幅，不会伪造结果。
- **长时间后台**：本版无任何后台任务，所以无需测试；关闭 App 即不联网。
- **其他 Android ROM 的 WebView 兼容性**：本机没有设备条件；最低 API 26、JS 使用 ES2018 语法，
  未见需要更新 WebView 的特殊 API（使用 `Array.from`, `Map`, `async/await`, `padStart` 等，均 Android 8 自带 WebView 支持）；
  若极老 WebView 版本页面无法打开，请更新 Android System WebView。
- **参数漂移**：本次对拍用的是 2026-12-17 的 `params_long.py` / `params_short.py` / `config.py` 快照；
  未来电脑版策略改动需手动同步到 `web/core.js` 并重跑对拍。
