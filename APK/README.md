# 币安 3 日线信号 · Android 手机手动版

> **全部行情抓取、3 日线合成、指标与多空规则都在 Android 手机本地完成。**
> 不依赖电脑、不需要服务器、不用公网隧道；点一次「开始扫描」才联网一次。
> 没有定时任务、没有后台 Service、没有推送通知、不下单。

---

## 1. 先安装这个

**APK（直接传到 Android 手机安装）**

`release/Biance3DSignal-v1.0.0.apk`

| 项目 | 值 |
|---|---|
| 应用名 | 币安3日线信号 |
| 包名 | `com.biance.signals` |
| 版本 | `1.0.0`（versionCode 1） |
| 最低系统 | Android 8.0（API 26） |
| 目标 SDK | 34 |
| 文件大小 | 99,106 字节 |
| SHA-256 | `763c037461f9bf27a207e45b5031ca51682a081625ae3ad814ad1f8d6b9e0d84` |

校验文件：`release/Biance3DSignal-v1.0.0.apk.sha256`。

### 安装步骤

1. 用数据线 / QQ / 文件传输把 APK 传到手机。
2. 在手机文件管理器里点开 APK；系统提示「未知来源」时，允许当前文件管理器安装未知应用。
3. 安装完成后，桌面会出现「币安3日线信号」图标（深色底 + 三根红绿蓝蜡烛）。
4. 打开手机上的 Clash（确保它能正常访问外网），然后打开本 App。
5. 点顶部蓝色的 **开始扫描**，等进度条走完。首次要从币安拉 41 个币的完整日线历史，通常约 10–40 秒（取决于你的网络和 Clash 节点），**之后每次只补最近几天，很快**。
6. 扫描完成后看列表；点任意币种可以看 3 日线 K 线、开多/开空判定、止损止盈参考和完整平仓方案。

> **Clash 怎么配合？**
> 本 App 用 Android 系统网络直接访问 `https://fapi.binance.com`，**不需要也不提供代理端口设置**。
> 只要你的 Clash 是以 VPN/TUN（虚拟网卡）或系统级方式接管网络，请求会自动走它。
> 如果你的 Clash 只在 Wi‑Fi 设置里填了一个 HTTP 代理（非常见模式），Android 的 `HttpURLConnection`
> 可能不会自动继承那个代理——这时请在 Clash 里切换到 VPN/TUN 模式即可（普通用户默认就是 VPN 模式）。
> 另外不要在手机上同时再开另一个 VPN（例如 Tailscale），Android 同一时间通常只允许一个 VPN 服务。

---

## 2. 它会显示什么

### 首页

- **开始扫描 / 重新扫描**：唯一的联网入口。扫描期间保持亮屏，扫描完成恢复。
- **状态横幅**：
  - `今日换线日`：最新一根 3 日线刚好在今天 08:00 收盘，这是电脑版正式的当日信号口径；
  - `今天不是换线日`：页面展示最近一次换线信号，明确标注“已过去 N 天 · 仅供复盘”；
  - `这是缓存结果`：如果你隔天再打开但没有重新扫描，不会拿旧结果冒充今天；
  - 网络失败 / 部分失败会单独用红色或黄色横幅提示。
- **摘要卡片**：最新信号日、下次换线倒计时（北京时间）、最近信号里的开多数量 / 开空数量。
- **全量清单（41 个币）**：可搜索币种；可按「全部 / 有信号 / 开多 / 开空」筛选；
  每行有：币种、当前 3 日线状态（换线 / 待换 / 落后 / 无数据）、最新价、3 日涨跌、判定结果与一句理由。

### 点任意币种 → 详情

- **3 日线 K 线**：纯 canvas 手绘，无第三方图表库；可切换显示 80 / 150 / 300 / 全部根；
  6 条均线 MA10 / MA21 / MA99 / MA120 / MA180 / MA365 可勾选；图上显示最新一根的 OHLC、均线值和日期。
- **最新信号判定**：开多 / 开空 / 冲突 / 不开，以及信号 K 线收盘时间。非今日换线的信号会标黄提示“仅供复盘”。
- **开多理由**：追多、强势回踩、MA180 支撑起爆、即将金叉 + 强力破位；
  **开空理由**：第一类 1A/1B/1C/1E、长上影、小反弹、MA180 3a/3b/3c。
- **判定明细**：同时列出开多和开空各自为什么没触发（或命中了哪些条件、过了哪几道过滤）。
- **止损 / 止盈参考**：多头的日线止损参考与上方阻力；空头的下方止盈均线与过滤链。
- **平仓方案（回测口径）**：止盈候选、止损规则、执行口径和规则来源，全部沿用电脑版 `exit_plan.py` 的移植版本。

### 界面截图

手机视口 390×844（截图为 2x 像素密度）的界面截图在 `docs/screenshots/`：

| 截图 | 内容 |
|---|---|
| `01_home_nonfresh_day.png` | 非换线日首页 + 最近信号提示 |
| `02_detail_chart.png` | 币种详情：K 线 + 均线 + 数据说明 |
| `03_detail_signal.png` | 币种详情：开空信号 + 判定明细 |
| `04_home_fresh_day.png` | 换线日首页 |
| `05_first_launch.png` | 第一次打开的空状态 |
| `06_help_sheet.png` | App 内置「使用说明」 |
| `07_stale_cache_warning.png` | 隔天打开旧缓存的过期提示 |

> 截图里的日期、QNT 开空信号等是用电脑版 F 盘的本地数据（截至 2026-12-15 20:47）做的**测试样例**，
> 不代表当前市场，也不构成投资建议。你手机上实际扫描会从币安拉最新数据重新计算。

---

## 3. 它和电脑版 live 是什么关系

规则和口径都是从 `F:\python\BianceStrategy\live` 的 Python 代码逐条移植的：

| 电脑版（Python） | 手机版（JavaScript） |
|---|---|
| `config.py`：41 个币种 + 起线日期、时区、最小根数 | `web/core.js` 顶部 `SYMBOLS`、`MIN_BARS_3D` |
| `build.py`：1d→3d 聚合、逐年锚点、`bar_state` | `core.js`：`build3d()`、`anchorsForCoin()`、`barState()` |
| `rules_long.py` + `params_long.py`：开多四道闸、四类入场逻辑、止损/阻力参考 | `core.js`：`PL`、`prepareLong()`、`evaluateLong()`、`stopReference()`、`resistanceReference()` |
| `rules_short.py` + `params_short.py`：开空四类形态、四道过滤、止盈参考 | `core.js`：`PS`、`prepareShort()`、`evaluateShort()`、`tpReference()` |
| `exit_plan.py`：多空平仓方案、`render` | `core.js`：`longPlan()`、`shortPlan()`、`renderPlan()` |
| `run_daily.py`：单币流程 / 汇总决策 | `core.js`：`analyzeCoin()`、`decide()` |
| `dashboard.html`：本地面板 | `web/index.html` + `styles.css` + `app.js`（重做成手机优先） |

### 和电脑版有意不同的地方（手机手动场景）

1. **只使用真正已收盘的日线**：按币安 1 日 K 线的 `openTime + 1 天 - 1ms <= 当前时间` 过滤。
   电脑版按“日期早于今天”过滤——它每天 08:00 之后运行，两者等价；手机上如果 08:00 前点按钮，
   本版不会拿尚未收盘的日线凑数。
2. **始终展示最近一根已收盘 3 日线的信号**：电脑版只有 `fresh`（今天 08:00 刚换线）才评信号。
   手机随时可点，如果今天不是换线日，页面会明确标注「不是今日换线信号 / 仅供复盘 / 已过 N 天」，
   并展示上一次换线的判定，避免空白页，也不冒充今日新信号。只有今天刚换线的信号才标「今日换线」。
3. **不做**：定时后台扫描、推送通知、邮件/QQ 发送、电脑版 `out/` 报告文件、
   「我的单子」持仓账本、持仓复查、日志页、`--asof` 复盘。手机版是手动按钮 MVP。
4. **不做定时任务**：没有 `AlarmManager`、`WorkManager`、Service、BOOT_COMPLETED。
   离开 App 后不会再发任何网络请求。要更新数据，重新打开点「扫描」。
5. **参数是构建时快照**：`core.js` 里的 `PL`、`PS`、`SYMBOLS` 是移植当时（2026-12-17）的 `params_long.py`、
   `params_short.py`、`config.py`。以后如果你改了 `live` 的回测源/参数，需要同步修改 `core.js` 并重新对拍、重打 APK。
   没有在手机运行时读取 `live/` 的 Python 文件。

### 继承自电脑版的规则口径（别误会）

- **只提示，不下单**：不连接币安账户、不需要 API Key、不会发送任何交易请求。
- **开空是“下一根 3 日线开盘进场”**：回测里如此；手机版和 live 一样，用信号 K 收盘价做代理预演过滤链，
  UI 上写着 `price_proxy=true` 和口径提示。它不是实时成交价，也不保证下一根开盘还能满足过滤链。
- **3 日线时间均为北京时间 08:00 换线**：手机在哪个时区都按北京时间算，不受手机时区设置影响。
- **开多止损、空头止盈/止损、平仓方案**都是回测规则参考，不是实盘自动委托。
- **历史越久的数据越多**：首次拉全量约 6–8 MB（原始 JSON 可能更多），后续只补增量。

---

## 4. 数据和隐私

- 只用币安 U 本位合约的公开行情接口：`https://fapi.binance.com/fapi/v1/klines`、`/fapi/v1/time`。
- App 只申请 `INTERNET` 权限，不申请存储、通讯录、相机、定位等权限。
- 日线缓存和最近扫描结果保存在 App 私有目录 `files/cache/`（`kline_*.json`、`last_scan.json`）；
  Android 系统里选择「清除应用数据」或卸载 App 就会删除，不上传任何服务器。
- 扫描时网络桥只允许访问 `https://fapi.binance.com/fapi/v1/` 前缀的地址，其他 URL 会被拒绝。
- 没有任何账号、登录、追踪、广告 SDK、外链、远程配置。
- 本 App 完全在手机上离线计算，除了向币安拉公开行情外不联网。

---

## 5. 目录结构

```
APK/
├─ README.md                        本文件
├─ release/
│  ├─ Biance3DSignal-v1.0.0.apk    最终安装包（直接安装）
│  └─ Biance3DSignal-v1.0.0.apk.sha256
├─ docs/
│  ├─ VERIFICATION.md              对拍、UI 自动化、APK 校验记录
│  ├─ screenshots/                手机视口截图
│  └─ verification/               测试日志
├─ web/                            手机端全部界面与计算代码（会被打进 APK）
│  ├─ index.html                   HTML 骨架 / 弹层 / 说明
│  ├─ styles.css                   手机优先暗色样式
│  ├─ app.js                       扫描流程、缓存、界面渲染、canvas K 线
│  ├─ core.js                      策略/指标/3日线移植（纯 JS，可 Node 测试）
│  └─ favicon.png                  网页 favicon（由 App 图标生成）
├─ android/
│  ├─ AndroidManifest.xml          包名、INTERNET 权限、Activity 声明
│  ├─ src/com/biance/signals/MainActivity.java
│  │                               WebView 容器 + 网络/私有文件 Java 桥
│  ├─ res/values/strings.xml / styles.xml
│  ├─ res/drawable/ic_launcher.png 应用图标
│  └─ biance-release.p12           自用签名 keystore（升级 APK 必须保留）
└─ tools/
   ├─ build_apk.ps1               一键构建脚本（aapt2 + javac + d8 + zipalign + apksigner）
   ├─ make_icon.py                重新生成图标（Pillow）
   ├─ export_python_reference.py  导出电脑版 Python 的对拍参考数据
   ├─ parity_test.js              361,344 项逐根对拍测试
   ├─ make_test_snapshots.js      生成 UI 测试用的快照
   ├─ ui_test.js                  Playwright 手机视口 UI 自动化（可选）
   └─ _ref/                       对拍/UI 测试用参考数据（约 12MB，可删，重跑脚本可再生成）
```

### 需要改手机版时看哪里

- **扫描流程 / 缓存 / 进度 / 列表 / K 线绘制** → `web/app.js`（顶部有完整注释）
- **信号规则 / 3 日线 / 均线 / 出场方案** → `web/core.js`（每个函数标了对应的 Python 源函数）
- **原生桥 / 权限 / 安装壳** → `android/src/com/biance/signals/MainActivity.java`
- **界面样式** → `web/styles.css`
- **构建和签名** → `tools/build_apk.ps1`

---

## 6. 重新构建 APK（可选）

构建不需要 Android Studio，不需要 Gradle；只需要：

1. **JDK 17**（`javac` / `keytool` / `jar` / `apksigner` 需要）。本机原装 JDK 14 太旧。
2. **Android SDK**：
   - `platforms\android-34\android.jar`
   - `build-tools\34.0.0\`（含 `aapt2.exe`、`d8.bat`、`zipalign.exe`、`apksigner.bat`）

```powershell
# 示例：把路径换成你的 JDK17 和 Android SDK 路径
powershell -ExecutionPolicy Bypass -File F:\python\BianceStrategy\APK\tools\build_apk.ps1 `
    -Sdk   "C:\Android\Sdk" `
    -Jdk   "C:\Program Files\Java\jdk-17" `
    -WorkDir "C:\Temp\biance-apk-build"
```

- 脚本会：复制 `web/` → `aapt2` 编译资源/链接 → `javac` → `d8` → 加入 `classes.dex`
  → `zipalign` → `apksigner` → 输出并校验。
- 中间文件默认放系统临时目录；用 `-WorkDir` 指一个**不是 F 盘**的可写目录
  （本机 aapt2 直接往 F 盘写会报 WinError 13；所以脚本已经从 F 盘解耦了）。
- 首次构建如果 `android\biance-release.p12` 不存在会自动生成；密码默认 `biance3dsignal`，别名 `biance`。
  **请保留这个 keystore**：以后新版 APK 必须用同一密钥签名才能覆盖安装；
  它只用于本地自用 APK 签名，不要提交到公开仓库。
- 版本号通过 `-VersionName` / `-VersionCode` 调整。

### 复跑验证

```powershell
cd F:\python\BianceStrategy

# 1) Python 原策略导出参考（只读 live/re 数据，不写 live）
python APK\tools\export_python_reference.py --now "2026-12-15 20:47" --out APK\tools\_ref\reference.json

# 2) JS vs Python 对拍
node APK\tools\parity_test.js APK\tools\_ref\reference.json

# 3) 可选：手机视口 UI 自动化（需要 Node + 已安装 playwright-core + 系统 Chrome）
npm install --prefix APK\tools playwright-core
$env:CHROME_PATH = "C:\Program Files\Google\Chrome\Application\chrome.exe"
node APK\tools\ui_test.js
```

---

## 7. 已知限制

- **没有在真机上安装测试过**：本次在 Windows 上用 Android build-tools 34 编译并做了 APK 结构/签名校验，
  用桌面 Chrome 390×844 手机视口做了 UI 自动化，并用 mock 的原生桥跑通了扫描全流程；
  但没有连接 Android 手机/模拟器。你第一次安装后请实际点一次「开始扫描」验证网络。
- **构建机没有 Clash**，所以没有在 PC 上实测访问 `fapi.binance.com`；接口地址、参数、kline 数组字段
  沿用币安 U 本位合约公开接口的已知格式。手机有 Clash，实际首次扫描如果报错请把错误提示发我。
- **首次扫描较慢 / 消耗流量**：要拉全 41 个币从上市到现在的日线；之后只增量。失败会显示原因，不会悄悄伪造数据。
- **开空代理价格口径**：见上；不是实时可成交价。
- **参数快照**：`live/` 的规则以后更新不会自动同步到已安装 APK，需要改 `core.js` 重打。
- **“最近换线信号”只供复盘**：非换线日显示的旧信号不会当作今日新信号。
- **不连接币安账户**：没有持仓、盈亏、下单、API Key 等功能。
- **只支持 Android 8.0 及以上**；手机 WebView 建议保持较新版本。

---

*本 App 只做数据分析与提示，不构成投资建议。*
