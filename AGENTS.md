# AGENTS.md · Trafast 开发约定（所有 AI 编码助手共用）

这是本仓库给 AI 编码助手（Claude Code、OpenAI Codex、Google Antigravity 等）的**唯一权威说明**。`CLAUDE.md` 和 `GEMINI.md` 只是指向本文件。改约定只改这里。

- 用户文档：[README.md](README.md)（中文，部署、命令、规则表）、[desktop/README.md](desktop/README.md)
- 交接和未完成工作：[docs/handoff.md](docs/handoff.md)（开工前先看）
- 文档语言：**中文**，技术名词（API、WebSocket、PR、commit 等）保留英文。代码注释同样中文为主。

---

## 1. 项目是什么

Trafast 是一个部署在 VPS 上的**行情异动监控**，每分钟判断价格是否出现“被市场接受的”异动，推送到 Telegram 群 / Discord 频道。

| 市场 | 数据源 | 标的（默认） |
|---|---|---|
| 美股正股（盘中、盘前、盘后、夜盘） | 长桥 OpenAPI 1m K 线（`feeds/longbridge.py`，SDK `longbridge` 5.5） | NVDA GOOGL MU SNDK META STX INTC BE TSLA SPCX |
| 加密货币现货 | Binance 现货 1m K 线 + aggTrade 逐笔 | BTC ETH SOL |
| 大宗商品 | Binance U 本位 **TradFi 永续**（`TRADIFI_PERPETUAL` / COMMODITY）1m K 线 | XAU XAG BZ CL（可加 XPT XPD COPPER） |

组成部分：

1. **监控进程** `market-monitor`（Python 3.11+，asyncio，SQLite）：检测、事件状态机、联动合并、发件箱、Telegram/Discord bot 命令、趋势监控、逐笔层、日报、健康检查。
2. **网页管理后台** `market-monitor-web`（FastAPI + Jinja2 服务端渲染，无前端构建步骤）：标的 / 规则 / 渠道 / TradingView / API 密钥管理，密码 + TOTP 登录。同一服务对外提供 `/api/v1` REST + `WS /api/v1/stream`。
3. **桌面版**（`desktop/`，Tauri 2 + Svelte 5，Mac universal + Windows x64）：连接**用户自己部署的后端**，填服务器地址 + API 密钥（`tfk_…`）。**绝不在客户端里硬编码默认服务器**。
4. **TradingView webhook 转发**：把用户自己的 TV 告警按同样卡片样式转发。

产品原则（来自实盘使用反馈，改规则时必须遵守）：

- **产品定位（维护者 2026-11-30）**：帮使用者抓住**短线交易的瞬间机会**（多空都算），**消息量不是约束**。由真实成交推动的价格动作都是有效信号，**逆大趋势的也算**：例如下跌趋势里 1–3% 的反抽，是空头的开单点，不是噪音。
- **一条都不能漏**：真实异动是很多笔成交连续推起来的，不能因为“推送太多”“只是反抽”“幅度不大”而不推。
- **噪音只指对交易没有意义的推送**：坏数据 / 错价（例如长桥盘后整段失真的 K 线）、没有真实成交支撑的瞬间跳动。边界是**每 100 条推送里噪音不超过 2–3 条（约 3%）**。
  - 降噪手段只能针对“数据是假的”（坏价识别、成交额 / 笔数校验、跨数据源核对），**不能**靠提高门槛或减少条数。
  - 噪音率的口径：维护者不常点 👍/👎，所以**以回放样例人工判断为准**（`mm replay --days 7 --show` 逐条看），👎 反馈只作参考。方案里写清楚样本范围和判断依据。
- **推送要能直接用于决策**：尽量带上下文（当前趋势方向，顺势还是逆势反抽、离关键支撑压力位多远），让使用者一眼判断做多还是做空。
- 周末 / 盘前**单根孤立的坏价小插针**（~0.5%，没有成交支撑）不是异动。
- **价格位移被接受（下一根还保留 ≥60%）是推送的必要条件**；放量、OI、资金费率只能加级别，不能单独触发。“只放量不动价”不推。
  - 例外（v4.6 已实现，PR #43）：有真实成交支撑的**大插针**（例如 BTC 3 分钟内冲出 ≥1% 又收回）单独作为一类提醒推送，不要求站稳。
- 不做：周末合约模块、财报和新闻、OKX、静默时段。
- 用户用中文，推送文案、运维消息、文档都是中文。

---

## 2. 目录结构

```
market_monitor_v3/        Python 包（名字沿用 V3，版本号已是 4.x）
  config.py               配置模型、档位表、门槛计算、RULE_MAJOR（规则版本）
  sessions.py             美股交易日历和时段（REG/PRE/POST/ON）、大宗商品 CMO/CMC
  detector.py             触发规则（纯函数）
  episodes.py             事件状态机：待确认 → 进行中 → 结束 → 冷却；插针、回吐保护
  engine.py               串起检测；补平 K 线、迟到 / 修订 K 线处理
  merge.py                联动合并、限流
  patterns.py             形态分类（V 反转、盘整突破、急拉急跌、持续推进）
  ticks.py                逐笔层（大单流向标签；DeviantFilter 剔除偏离市价的成交；单笔冲涨跌影子模式已下线，PR #31）
  trend/                  趋势监控（15m/1h/4h + 支撑压力位 + 关键位突破）
  custom.py               /alert 自定义提醒、指标提醒
  stats.py                异动统计
  render.py               推送文案
  store.py / outbox.py    SQLite、发件箱（每渠道一个发送循环）
  notifiers/              telegram.py、discord.py
  bot.py                  bot 命令和 👍/👎 反馈（Telegram 与 Discord 共用）
  control.py              本机 unix socket 控制通道（web ↔ monitor）
  api_backend.py / apikeys.py  /api/v1 的 monitor 侧数据、API 密钥（只存 SHA-256）
  feeds/                  binance_spot.py、binance_trades.py、longbridge.py
  web/                    后台（app.py、auth.py、api.py = /api/v1、templates/、static/）
  migrate.py              升级时的配置迁移（upgrade.sh 调用 monitor migrate-config）
  app.py / cli.py         运行时 / `monitor` 命令行
desktop/                  桌面版（见 desktop/README.md）
deploy/                   systemd 服务、install.sh、upgrade.sh、setup-web.sh、Caddy 示例、mm、配置示例
tests/                    unit/、fault/（本地 WS 服务器模拟 Binance 断线）、golden/（金标回放）
.github/workflows/desktop.yml   桌面版 CI + 正式 Release
.github/release-notes/vX.Y.Z.md Release 说明（中文）
assets/logo/              Logo（方向 A “pulse”）
```

---

## 3. 构建、测试、运行

### Python（服务器端）

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[test,longbridge,web]" ruff
pytest -q            # 单元 + 故障 + 金标回放，约 25 秒
ruff check .
```

- **仓库没有 Python CI**，PR 前必须自己跑 `pytest -q` 和 `ruff check .`，并在 PR 描述里写结果。
- 金标测试 `tests/golden/`：合成 5 天行情注入 7 类事件，消息清单和 `expected.json` 逐条比对。**规则或文案有意改动**后用 `UPDATE_GOLDEN=1 pytest tests/golden` 重新生成，并在 commit / PR 里写清原因。无意的 golden diff = bug。
- 开发环境（云容器）通常**连不上 Binance / Yahoo / 长桥**，测试全部用合成数据。需要真实行情时，请维护者在能访问 Binance 的环境里运行脚本（例如浏览器里对 `fapi.binance.com` 的公开 REST 跑 JS），或在服务器上用 `mm replay` / `mm trend-backtest --fetch`。
- 本地跑：`monitor --help`；服务器上统一用 `sudo mm <子命令>`（`check-config`、`replay --days 7 --show`、`status`、`trend-backtest`、`trend-live-report`、`bar-compare`、`api-key`、`web-passwd`）。

### 桌面版

```bash
cd desktop
npm ci
npm run check        # svelte-check 类型检查
npm test             # vitest
npm run tauri dev    # 需要 Rust stable + Tauri 系统依赖
```

改动 `desktop/**` 的 PR 会自动触发 `desktop.yml`（check + Mac/Windows 打包）。CI 绿了才能合。

---

## 4. 检测规则与版本

- 当前规则主版本：**`RULE_MAJOR = "v4.6"`**（`market_monitor_v3/config.py`）。运行时完整版本 = `v4.6-<档位>-<参数哈希8位>`，会写进每条判定记录、启动消息和 `/status`。
- 档位：默认**灵敏**。门槛表见 README「判定规则」，`sudo mm check-config` 打印生效值。
- 版本历史（简）：
  - v4.0 形态分类 + 放量标签，turnover→L2 取消（升级时 `l2_turnover_mult` 必须为 0）
  - v4.1 逐笔层（大单流向标签；单笔冲涨跌只在影子模式，7 天实测配对 0%、漏抓 100%，2026-11-30 决定下线）
  - v4.2 `/api/v1` + API 密钥、关键位突破、异动统计、指标提醒
  - v4.3 大宗商品（市场代码 `CMDTY`）
  - v4.4 盘外坏价修复（PR #19）：
    1. 孤立单根坏价不当窗口起点（`SymbolHistory.outlier_fix`，检测用三根中位数）；
    2. 迟到 / 修订的坏价 K 线不进历史（stat `outlier_late_bars`）；
    3. 合成的平盘 K 线（抄上一根收盘）**不能确认**候选，只有真实成交能确认；
    4. `rules.thin_all_extended = true`：整段盘前 / 盘后都按稀薄时段要求成交额；
    5. 盘外被挡掉的插针（保留 ≤25%）从内存历史里抹平。
  - v4.5 大宗商品按 CME 节假日休市 / 提前停盘（PR #28，`sessions.CME_CLOSED` / `CME_EARLY_HALT`，内置 2026–2027，时刻按 CT 换算成 ET）
  - v4.6 加密货币大插针提醒（PR #43，`detector.detect_wick`，pattern `wick`）：3 根 1m 内冲出 ≥ `wick_min_pct` × 标的系数（BTC 1.0 / ETH 1.2 / SOL 1.4%）且收回 ≥60%、3 分钟成交额 ≥ 常态 ×2，不要求站稳；默认只开 `CRYPTO`。**不要对 US 开启**：长桥 K 线的 high/low 有固定错价，要等干净 K 线验证。同期（不改规则）：推送带交易上下文（PR #42）、美股干净 K 线影子表 `bars_1m_clean` + `mm bar-compare`（PR #41）。
- **改规则的硬要求**（先有 Claude 的方案并经维护者确认，再由 Antigravity 实现）：
  1. 改阈值 / 逻辑时提升 `RULE_MAJOR`（新语义）并在旁边注释一句改了什么；
  2. 同步更新 README 的规则说明 / 门槛表、本文件第 4 节、`docs/handoff.md`；
  3. 需要改旧用户配置时，在 `migrate.py` 里加一次性迁移（`upgrade.sh` 会跑）；
  4. 加针对性的单元测试（参考 `tests/unit/test_offhours_bad_prints.py`），并说明 golden 变化；
  5. 能拿到真实数据时，报告“每标的每天推送条数”和被挡掉的样例。

### 大宗商品

- Binance 合约 7×24 交易，但标的市场只在**美东周日 18:00 → 周五 17:00** 开，每天 17:00–18:00 休市。开市 = `CMO`，休市 = `CMC`，**休市不检测**（休市成交额只有 3–5%）。
- 门槛以黄金为基准：地板 0.3/0.6/1.0%，Z 5，直推 1.0/1.8/2.5%；XAG ×2.0，BZ/CL ×1.8。
- `/mute 大宗商品` 静音整个市场（target `market:CMDTY`）。CME 节假日（整天休市、提前停盘）按 CMC 处理，表在 `sessions.py`，每年更新；标“待核对”的时刻要在节前按 CME 官方公告核对，改表只需一个小 PR，不升规则版本。
- 期货 K 线 WS 必须用 `wss://fstream.binance.com/market/stream`（旧 `/stream` 已于 2026-04-23 退役）。

### 趋势监控（`trend/`）

- 1h 为核心（ATR-zigzag 波段结构 + EMA20/50 + ADX），4h 方向过滤，15m 连续 4 根确认。只推**形成**和**结束**。
- 离均线太远 / 离失效位太远 / 高潮量：**照样跟踪但不推送**（直接跳过会在更差的位置重新触发，回测更差）。
- 美股只用正常盘，“4h” = 每天两根（09:30–13:30、13:30–16:00 ET）。
- 回测：248 条信号平均 +0.59R，随机入场 +0.10R。改趋势规则必须重跑 `mm trend-backtest` 并对比这组数字。

---

## 5. 部署

- 目标：Debian 12 / Ubuntu 24.04 的 VPS。代码在 `/opt/market-monitor`，配置 `/etc/market-monitor/`（`config.toml`、`secrets.env`），数据 `/var/lib/market-monitor/`。
- 安装 `sudo bash deploy/install.sh`；后台 `sudo bash deploy/setup-web.sh <域名>`（自带 Caddy）；升级 / 回滚 `sudo bash deploy/upgrade.sh [提交或标签]`。
- 权限模型：monitor 用户对配置只读；web 以 `mmweb` 运行，二者只经 `/run/market-monitor/control.sock` 通信。改标的 / 渠道 / 密钥 = monitor 自己退出由 systemd 拉起；规则 / 路由热加载。
- 不少部署用 nginx（或宝塔、1Panel）而不是自带的 Caddy。`WS /api/v1/stream` 必须配 `proxy_http_version 1.1` + `Upgrade` / `Connection` 头，否则桌面版一直「重连中」（WS 1006）。示例见 `deploy/nginx.conf.example`。排查实时推送问题先看反向代理配置。
- **AI 助手不能也不应直接登录 VPS**。上线 = 合并到 main → 让维护者在 VPS 上跑 `sudo bash deploy/upgrade.sh`，并在回复里给出这条命令和需要的配置改动。

---

## 6. 发版流程

由 Antigravity 执行（维护者要求发版时），Codex 照常审查版本号 PR。

1. 开一个“版本号 PR”：同时改
   `desktop/package.json`（+ `package-lock.json`）、`desktop/src-tauri/Cargo.toml`（+ `Cargo.lock`）、`desktop/src-tauri/tauri.conf.json`、`pyproject.toml`、`market_monitor_v3/__init__.py`，
   并新增 `.github/release-notes/vX.Y.Z.md`（中文，版式照抄上一版）。
2. desktop CI 绿了再合并。
3. 在 main 上手动运行 workflow `desktop.yml`，输入 `release_tag=vX.Y.Z`：打 Mac dmg、Windows exe/msi、服务器源码 tar/zip、`SHA256SUMS.txt` 并发布 Release（约 5 分钟）。
4. 发版前先看 main 上自上次发版以来**所有**合并的 PR（多个助手并行合并），release notes 要覆盖全部。
- 当前最新：**v4.3.0**（2026-11-30，桌面版 WebSocket 反向代理诊断；服务器端规则 v4.5、CME 节假日、`trend-live-report`、下线影子功能、偏离成交过滤；`pyproject.toml` 改用 SPDX license 写法，需要 setuptools>=77）。默认 bump minor，除非维护者另说。

---

## 7. 多助手协作约定

### 角色分工（2026-11-30 起）

| 助手 | 负责 | 不做 |
|---|---|---|
| **Claude Code** | 出方案和意见：需求分析、技术方案、规则设计和回测论证、排查报告、对 PR 的设计层面意见；写 `docs/` 下的方案文档，维护 AGENTS.md / `docs/handoff.md` | 不写生产代码（`market_monitor_v3/`、`desktop/`、`deploy/`、`tests/`） |
| **Antigravity（agy）** | 所有代码和 UI 设计：服务端、规则实现、网页后台、`/api/v1`、桌面版、部署脚本、测试、golden 更新、版本号 PR 和发版；实现后同步 README | 不跳过方案直接改检测规则 |
| **Codex** | 每个 PR 的**代码安全审查**（PR 更新后再审一次），在 PR 上留 review | 不写代码、不推 commit、不合并 |
| **维护者（人）** | 拍板方案、合并 PR、在 VPS 上执行升级 | |

### 工作流程

1. **方案**（Claude）：较大的功能、规则改动、排查，先在 `docs/plans/YYYY-MM-DD-<主题>.md` 写方案（背景、做法、取舍、回测 / 数据依据、验收标准、需要维护者决定的问题），开 PR 给维护者看。小 bug 修复可以跳过这一步。
2. **确认**：维护者批准方案（含对开放问题的选择）。
3. **实现**（Antigravity）：按方案写代码和 UI，PR 描述链接方案文档，写清测试结果和需要的 VPS 操作。和方案有出入时在 PR 里说明，必要时请 Claude 更新方案。
4. **安全审查**（Codex）：每个 PR 开出和每次更新后审一次，重点看：密钥 / token 泄露、日志打码、认证和权限（后台登录、TOTP、CSRF、API 密钥 scope、WS 鉴权）、注入（SQL、命令、模板、路径穿越）、SSRF（webhook、添加标的时访问外部）、反序列化、依赖版本、部署脚本的权限和文件模式、桌面版的 Tauri capabilities 和 HTTPS 限制。结论写成 PR review：发现问题用 “Request changes”，标明严重级别；没问题写 “安全审查通过” 并列出看过的范围。
5. **合并**：CI 绿（改了 `desktop/` 时）+ Codex 审查通过 + 维护者同意，由维护者合并。需要 VPS 操作时维护者跑 `sudo bash deploy/upgrade.sh`。
6. **收尾**：Claude 视需要更新 `docs/handoff.md` 和方案文档的状态。

### 分支和 PR

- **不要直接 push 到 `main`**。所有改动走 PR，由维护者合并（除非维护者明确授权）。
- 分支前缀：Claude `claude/<主题>`（方案和文档）、Antigravity `agy/<主题>`（代码和 UI）、人工 `<用户名>/<主题>`。Codex 不建分支。
- **小 PR**：一个 PR 一件事（一个修复、一个功能阶段、一次发版）。不要在功能 PR 里顺手重构无关代码或批量格式化。
- PR 描述写：为什么（链接方案）、改了什么、测试结果（`pytest -q` / `ruff` / `npm test`）、是否需要 VPS 操作（升级命令、配置改动）。
- 开 PR 前先 `git fetch origin main` 并 rebase / merge，**解决冲突时不要丢别人的改动**。
- 版本号只在“版本号 PR”里改，功能 PR 不要碰版本号。
- **跨边界契约**（`/api/v1` 的 JSON 字段、WS 消息格式、`SignalEvent`）只能**加字段**，删 / 改名必须同一个 PR 里同时改服务端和桌面版。

### 避免冲突

- 开工前看 [docs/handoff.md](docs/handoff.md) 的“进行中”和 GitHub 上 open 的 PR；有人在改同一文件就先别动，或在 handoff 里登记。
- 代码只由 Antigravity 写，所以代码冲突主要来自 Antigravity 自己的并行分支：同一时间尽量只开一个碰规则核心（`detector/episodes/engine/config`）的 PR。
- 热点文件（多人常改，改动要尽量小、局部）：`market_monitor_v3/app.py`、`config.py`、`README.md`、`deploy/config.example.toml`、`tests/golden/expected.json`。
- `tests/golden/expected.json` 冲突时**不要手工合并**：合并代码后重新跑 `UPDATE_GOLDEN=1 pytest tests/golden`，再核对 diff 是否都是预期。

### 文档同步（必须）

- 改规则 / 阈值 → README 规则表 + 本文件第 4 节 + `RULE_MAJOR`。
- 加 bot 命令 / CLI 子命令 / API 接口 → README 对应表格。
- 改部署方式 → README 部署章节 + 本文件第 5 节。
- 开始或结束一项较大的工作 → 更新 `docs/handoff.md`。

### 安全和隐私

- 永远不提交密钥、token、`config.toml`、`secrets.env`、`*.db`（`.gitignore` 已覆盖，仍要自查）。
- **仓库是公开的**：代码、文档、配置示例、commit 信息里不写个人域名、服务器地址、个人信息、私有文档链接；示例域名用 `panel.example.com`。
- 密钥只能写入不能回显；API 密钥只存哈希；桌面版密钥存系统钥匙串。

### 沟通

- 和维护者沟通用中文，先说结论 / 需要对方做什么。
- 需要对方在 VPS 上操作时，给一条可以直接复制粘贴的命令。
