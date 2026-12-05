# 每天 08:00 · 币安 3 日线信号扫描

把「抓数据 → 汇总成 3 日线 → 用你原来的开多/开空规则判定 → 推送到 QQ」串成一条自动流水线。

**结论只有一句话：今天该开吗？开哪个币？为什么？**

> 📖 **完整说明书见 [说明书.md](说明书.md)**（策略细则、配置全表、故障排查都在里面）
> 这个文件只是速查。

### 先跑这两个

```powershell
python -m live.doctor      # 体检：网络/数据/权限/任务
python -m live.selftest    # 离线自检：9 项，不联网不写数据
```


---

## 1. 它每天做什么

```
08:00  触发
  ├─ 增量拉币安 U 本位 1d K 线（走 Clash 代理 127.0.0.1:7890）
  ├─ 按你 1mGroupBy3Day3.py 的锚点口径合成 3 日线
  ├─ 只对「今天 08:00 刚收完一根 3 日线」的币做判定
  │     开多：backtest_contract7_mtf_v11.py 的信号段
  │     开空：kong/kong_backtest_contract8.py 的信号段 + 4 道过滤
  ├─ 出 4 份产出（csv / md / json / qq 文本）
  └─ 推送（默认控制台+落盘，配好就能真推 QQ）
```

## 2. 文件结构

| 文件 | 作用 |
|---|---|
| `config.py` | **你只需要改这里**：币种清单、代理、推送通道 |
| `fetch.py` | 币安行情增量同步（1d） |
| `local1m.py` | 本地 1m → 日线（断网兜底，`--from-1m`） |
| `build.py` | 1d → 3d，复刻你的锚点分组口径 |
| sync_params.py | 从策略源文件自动抽取参数，防漂移 |
| parity_check.py | 规则一致性验收（对比原策略文件） |
| `params_long.py` / `params_short.py` | **自动生成**，别手改 |
| `rules_long.py` | 开多判定（来自 `backtest_contract7_mtf_v11.py`） |
| `rules_short.py` | 开空判定（来自 `kong/kong_backtest_contract8.py`） |
| `report.py` | 控制台 / Markdown / CSV / QQ 文本渲染 |
| `notify.py` | 推送通道（console / file / onebot / smtp） |
| `run_daily.py` | 主流程 |
| `run_daily.bat` | 双击就能跑 |
| `install_task.ps1` | 注册 Windows 计划任务 |

产出落在 `live/out/`：

- `scan_YYYY-MM-DD.csv` —— **全量汇总数据**：每个币的收盘、MA10/21/99/120/180/365、多空信号、理由、止损/止盈参考（Excel 直接开）
- `report_YYYY-MM-DD.md` —— 详细报告
- `report_YYYY-MM-DD.json` —— 结构化结果
- `qq_YYYY-MM-DD.txt` —— 推给 QQ 的那段文本

## 3. 怎么跑

```powershell
cd D:\Python\BianceStrategy

# 正常跑（联网更新数据 + 判定 + 推送）
python -m live.run_daily

# 不联网，用本地已有数据重算
python -m live.run_daily --no-fetch

# 复盘某一天（把"现在"当成那天 08:00，数据不会穿越）
python -m live.run_daily --asof 2026-10-28

# 只跑几个币
python -m live.run_daily --coins BTC,ETH,SOL

# 先看效果不推送
python -m live.run_daily --notify console
```

## 4. 数据口径（为什么不用 1m）

币安所有 K 线以 **UTC 00:00** 为界；你项目里的「日期」= `(time - 8h).date`，**正好也是 UTC 日界**。
所以：

```
1m → 日线 → 3日线   ≡   1d K线 → 3日线
```

两者 OHLC 完全相同、volume 是同一批分钟量求和。但 1m 要下 ~700MB（38 币 × 3 个月），1d 只要 ~2MB。

**已经验证过**：用币安 1d 重建你现有的 3 日线，744 根里 743 根 OHLC 完全一致，
唯一不一致的是你文件里最后一根（当时下载中断，只有半天数据）。
volume 有 11 根差 0.01% 以内（你 1m 聚合的浮点累加差），2 根差 1%（你 1m 数据本身缺了几分钟）。
这两个字段都不参与开仓判定。




### 币种清单：直接读你的 SYMBOLS

不让你抄第二遍。系统每次运行都去解析
`GetCoinKLineData/1mGroupBy3Day3.py` 顶部的 `SYMBOLS`：

| 你的写法 | 系统的理解 |
|---|---|
| `"AVAX": "2020-09-24",` | 扫 AVAX，3 日线从 2020-09-24 起线 |
| `"SOL": "2020-09-24",` | 扫 SOL，从 2020-09-24 起线 |
| `"BCH": None,` | 扫 BCH，按年锚点（每年 1/1） |
| `# "XRP": "2020-09-24",` | **忽略**，不扫 |

所以想加币、改起线日期，**改你自己的脚本就行**，不用告诉我。
解析走 AST，注释天然被忽略，不会把注释里的币扫进来。

查看当前读到了什么：

```
python -m live.symbols
```

`SYMBOLS` 读不到或为空时，自动退回 `config.COINS` 全量清单，不会让当天任务停摆。

### 起线日期（锚点）从哪来？

你的 `SYMBOLS = {"AVAX": "2020-09-24", ...}` 是手写的，系统不靠它猜。优先级：

| 顺序 | 来源 |
|---|---|
| 1 | `config.START_OVERRIDE`（人工钉住，默认空） |
| 2 | 该币现有 3d 文件里**每年第一根的日期** ← 等于你原来的 SYMBOLS |
| 3 | `live/cache/anchors.json`（上次算出来的，删了 3d 文件也不漂） |
| 4 | 兜底：该年 1 月 1 日，上市首年吸附到数据首日 |

为什么只需要管上市那年：你的分组是 `max(该年1月1日, 起线日)`，
所以除了上市当年，**之后每一年所有币都从 1 月 1 日起线**。实测 37 个币全部如此。

随时可以查每个币到底从哪天起线：

```
python -m live.build            # 全部
python -m live.build AVAX SUI   # 只看几个
```

输出直接写成 `live/cache/anchors.json`，长这样：

```json
"AVAXUSDT": { "2020": "2020-09-24", "2021": "2021-01-01", ..., "2026": "2026-01-01" }
```

**什么情况需要手填**：你想让某个币故意晚起线（比你数据首日晚 3 天以上）。
比如数据 2020-09-22 就有，但你想从 2020-09-24 开始算，就写
`START_OVERRIDE = {"AVAX": "2020-09-24"}`。其余情况一律不用管。

### 3 日线是"重算"还是"在你原文件上追加"？

**每次全量重算，但换线边界不动。** 具体是：

| 项目 | 做法 |
|---|---|
| 换线边界（锚点） | 从你现有 3d 文件里**每年第一根的日期**反推，不重新猜 |
| K 线数值 | 从币安 1d 重新聚合（与你原文件逐根一致，已验证） |
| 增量方式 | 不追加，整段重建后覆盖 |

为什么不追加：追加要自己判断"上一根是不是真的走完了""跨年要不要重新锚定"，
这两个坑一旦踩中就是静默错位。全量重算幂等——同样的输入永远得到同样的文件，不会累积漂移。
代价是每币几十毫秒。

安全措施（因为会覆盖你的文件）：

- 覆盖前把上一版复制到 3d/_prev/，随时能回滚
- 覆盖前比对历史区间，如果**已收盘**的 K 线被改动，会在报告和日志里告警
  （正常情况下只有最后一根没走完的会变）
- 更深的兜底是 git：git diff re/BianceData/<币>USDT/3d/ 能看到任何变动

实测：13 个币、约 1 万根历史 K 线，重建后**只有 1 根**与原文件不同（ETH 2019-12-09，差 0.4%），
其余差异全部落在各自文件的最后一根（那是当时下载中断留下的半天数据）。

> 想走原来的 1m 路径也可以：`GetBianceKLineData.py` 补月份 → `1mGroupBy3Day3.py` 重建，
> 本系统读的是同一个 3d 文件，不冲突。

## 5. 规则一致性（重要）

`rules_long.py` / `rules_short.py` 不是"照着重写"，是**逐行复刻**，并且有自动化验收：

```powershell
python -m live.parity_check BTC ETH SOL AVAX
```

它会把原策略文件里生成信号的那段代码 **原样 exec 出来**，和新规则逐根比对：

```
BTCUSDT  3日线 845 根
  开多：原文件信号 97 个，live 97 个，不一致 0 根
  开空：原文件基础信号 102 个，形态不一致 0 根，过滤函数不一致 0 处
```

6 个币全部 PASS。参数也不是手抄的——每次运行都会 `sync_params --check`，
发现源文件改了参数就提示你同步。

## 6. 接 QQ

代码已就绪，填凭据即可。推荐 **NapCat**（真·QQ 消息）：

1. 装 NapCat / LLOneBot，登录一个 QQ 小号
2. 打开 OneBot v11 的 HTTP 服务（默认 `http://127.0.0.1:3000`）
3. 设环境变量：

```powershell
setx BS_ONEBOT_BASE   "http://127.0.0.1:3000"
setx BS_ONEBOT_TARGET "你的QQ号"          # 群聊则填群号，并再设 BS_ONEBOT_IS_GROUP=1
setx BS_ONEBOT_TOKEN  "如果配了token就填"
setx BS_NOTIFY        "console+file+onebot"
```

或者 **QQ 邮箱**（零依赖）：

```powershell
setx BS_SMTP_USER "你的QQ邮箱@qq.com"
setx BS_SMTP_AUTH "16位授权码"            # QQ邮箱设置里开 SMTP 后给的，不是登录密码
setx BS_NOTIFY    "console+file+smtp"
```

`setx` 之后要重开终端（计划任务下次触发才生效）。
临时试：`python -m live.run_daily --notify console+onebot`

## 7. 定时

```powershell
powershell -ExecutionPolicy Bypass -File live\install_task.ps1
# 立刻试跑
schtasks /Run /TN BianceDailySignal
# 卸载
powershell -ExecutionPolicy Bypass -File live\install_task.ps1 -Uninstall
```

> 前提：08:00 时机器开着、Clash 在跑。
> 脚本自身会在 07:55~08:00 之间自动等到 08:00:05 再取数，避免拿到昨天那根。
> 错过触发时间的话，任务设置里开了 `StartWhenAvailable`，开机后会补跑一次。

## 8. 已知限制（老实说）

1. **开空是"确认后 3 天进场"**。你回测里空单是「信号 K 收盘确认 → 下一根 3 日线开盘成交」，
   对 3 日线就是 3 天后。live 保留了这个口径，并在报告里明确标注。
   如果你想改成"信号当根收盘就进"，告诉我，一行开关的事。
2. **不管持仓**。现在只回答"该不该开"，不跟踪你已经开的仓（止损/止盈提醒）。
   要做的话需要你告诉系统当前持仓，或者接币安账户只读 API。
3. **日线滞后**会报警但不会自动重试整轮；看到「日线滞后」提示，过几分钟重跑即可。
4. 币种清单目前是占位（37 个可交易的币），换成你的清单改 `config.py` 的 `COINS`。`SHIB`/`IDO` 在币安 U 本位没有永续合约（返回 -1121），已剔除，SHIB 用 `1000SHIB`。

---

*自动生成，不构成投资建议。*
