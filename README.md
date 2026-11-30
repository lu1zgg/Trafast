<p align="center"><img src="assets/logo/trafast-logo-256.png" width="128" alt="Trafast"></p>

<h1 align="center">Trafast</h1>

<p align="center">自托管的行情异动监控：美股正股（含盘前、盘后、夜盘）、加密货币现货和大宗商品，实时推送到 Telegram / Discord，附网页管理后台和 Mac / Windows 桌面版。</p>

<p align="center"><em>A self-hosted price-anomaly monitor for US stocks (incl. pre-market, after-hours and overnight), crypto spot and commodities, with Telegram / Discord alerts, a web admin panel and a desktop app. Docs are in Chinese.</em></p>

---

## 它做什么

Trafast 每分钟检查一组标的。价格在短时间内出现**真实、站得住**的位移时，往 Telegram 群或 Discord 频道发一条告警；插针、只放量不动价、薄成交时段的跳价则尽量不报。它是一个常驻的 Python 服务，跑在一台小 VPS 上即可。

- **美股**：[长桥 OpenAPI](https://open.longbridge.com/) 1 分钟 K 线，覆盖盘中、盘前、盘后和夜盘（需要长桥账户和美股行情权限）
- **加密货币**：Binance 现货公开行情 1 分钟 K 线，不需要账号
- **大宗商品**：Binance U 本位 TradFi 永续合约（黄金、白银、布伦特、WTI 等），只在标的市场开市时检测，不需要账号
- **推送**：Telegram 和 Discord，可同时开、按渠道选择接收哪些消息；也能把 TradingView 告警用同样的卡片格式转发
- **管理**：网页后台（密码 + 两步验证）里增删标的、调规则、配渠道；对外 API 供桌面版和其他客户端使用

> 本项目只做行情监控和提醒，**不构成任何投资建议**，也不会下单。详见文末免责声明。

## 功能一览

- **价格异动**：1 / 5 / 15 分钟三个窗口，门槛同时参考固定地板和该时段的历史波动（Z 值）；下一根 K 线确认才推送，挡掉插针；联动合并、限流；事件延伸以回复挂在原消息下，结束时静默编辑原消息
- **异动类型**：V 反转、盘整突破、急拉急跌、持续推进、插针（加密大插针提醒），可以按全部、标的或分组开关
- **趋势监控**：15m / 1h / 4h 综合打分，只在趋势形成和结束时推送，附强支撑、强压力位；关键位突破提醒
- **逐笔层**：大单流向标签（作为告警证据）
- **自定义提醒**：价格、涨跌幅、成交额、EMA / RSI / MACD / 布林带指标提醒
- **异动统计**：各市场、各分组的涨跌异动数和多空比
- **网页管理后台**：标的、规则、推送渠道、TradingView、API 密钥、趋势、历史与审计
- **桌面版**（Tauri，Mac + Windows）：实时信号、系统通知、滚动行情条、K 线和支撑压力区，见 [desktop/README.md](desktop/README.md)
- **运维**：可靠发件箱（SQLite 持久化、自动重试）、断流 / 积压 / 卡顿 / 时钟偏差 / 凭据到期提醒、systemd 看门狗、每日备份、日报、可选外部心跳
- **回放和回测**：用历史 K 线或 CSV 回放，上线前先看清每天大概会发多少条

## 工作方式

```
Binance 现货 / 合约 WS ─┐
                        ├─> 补齐、去重 ─> 检测 ─> 事件状态机 ─> 合并限流 ─> 发件箱 ─┬─> Telegram
长桥 OpenAPI ───────────┘        │                                                   └─> Discord
                                 ├─> 趋势监控、关键位、自定义提醒
                                 └─> SQLite（K 线、判定、事件、静音、反馈）
                                          ▲
网页后台 / 对外 API（market-monitor-web）─┘ 本机 unix socket ──> 桌面版、其他客户端
```

监控进程（`market-monitor`）和网页后台（`market-monitor-web`）是两个独立的 systemd 服务，后台以单独的用户运行，只通过本机 unix socket 和监控进程通信。

### 判定规则（默认「灵敏」档）

每分钟收盘后，对 k ∈ {1, 5, 15} 分钟计算位移 d = ln(现价 / k 分钟前价格)：

- |d| 超过 `max(地板 × 标的系数, Z × 该时段近 20 个同类时段的波动)`，或超过「直推线」，即为候选
- 候选要等下一根 K 线：位移保留 60% 以上才推送。拉上去马上回来的插针在这一步被挡掉，回来的那一段也不会当成反向异动
- **加密大插针提醒**（v4.6，默认仅 `CRYPTO`，可配置加 `CMDTY`）：以 3 根 1 分钟 K 线的第 1 根开盘价为起点，3 根内最高或最低价离起点 ≥ `wick_min_pct × 标的系数`（默认 BTC 1.0% / ETH 1.2% / SOL 1.4%）、第 3 根收盘收回 ≥ 60%，且这 3 根成交额 ≥ 该时段 3 分钟成交额中位数 × 2 时单独推送（不要求站稳；≥ 门槛记 L2，≥ 1.5 倍记 L3；同标的 15 分钟去重，多币同时插针走联动合并，可用 `/types off 插针` 关闭）
- 超过直推线或得分 ≥ 2 的是 L3：盘中收盘即推；盘前、盘后、夜盘也要等下一根确认，挡住单根坏价
- 夜盘和美东 7 点前的盘前，成交额明显低于常态的跳价不推
- 只放量、价格不动，不推；成交量和大单流向只用来提高级别
- 同一事件后续再走一个 5 分钟地板，作为「延伸」回复在原消息下，最多 3 条
- 同一市场、同一方向 3 分钟内的多个标的合并成一条联动消息

| 时段 | 地板 1/5/15 分钟 | Z | 直推线 1/5/15 分钟 |
|---|---|---|---|
| 美股盘中 | 0.4% / 0.8% / 1.2% | 5 | 1.5% / 2.5% / 3% |
| 美股盘前、盘后 | 0.6% / 1.2% / 1.8% | 6 | 1.5% / 2.5% / 2.5% |
| 美股夜盘 | 0.8% / 1.5% / 2.2% | 6 | 1.5% / 2.5% / 2.5% |
| 加密工作日 | 0.5% / 1.0% / 1.5% | 5 | 1.5% / 2.5% / 3.5% |
| 加密周末 | 0.5% / 1.0% / 1.5% | 6 | 1.5% / 2.5% / 3.5% |
| 大宗商品开市 | 0.3% / 0.6% / 1.0% | 5 | 1.0% / 1.8% / 2.5% |
| 大宗商品休市 | 不检测 | | |

默认配置里 ETH 地板 × 1.2、SOL × 1.4；白银 × 2.0，布伦特、WTI × 1.8（黄金为基准）。另有「均衡」「克制」两档。`mm check-config` 会打印当前生效的完整门槛表。

### 推送样式

🟢 涨、🔴 跌；多窗口、成交额分块显示，成交额写成 `$845.30K`、`$3.62M`。Discord 里是同样内容的彩色卡片。

```
🔴 NVDA -1.9%｜平台跳水｜L3 剧烈
现价 $134.03（盘前）｜起点 $136.66
异动前 10 分钟振幅 0.3%，之后 4 分钟跌 1.9%
快速通道：位移很大，收盘即推
────────────────
多窗口
1 分钟 -1.9%｜5 分钟 -2.4%｜15 分钟 -2.7%
────────────────
📈 1h 上涨趋势中的回落｜下方支撑 $132.50–133.20（距 0.6%）（按昨日正常盘）
────────────────
成交额
1 分钟 $3.62M｜该时段常态的 2.1 倍
────────────────
北京 11-23 19:58｜美东 06:58
━━━━━━━━━━━━━━━━
同时异动（1）
🔴 INTC -1.8%｜急跌｜L2 显著
……
```

加密货币大插针提醒样式（复用同一行趋势上下文）：

```
⚡ BTC 插针 -1.42% 后收回｜L2 插针
最低 $59,120.00（3 分钟内）→ 现价 $59,880.00，收回 87%
3 分钟成交额 $73.70M｜该时段常态的 6.1 倍
📉 顺 1h 下跌趋势｜下方支撑 $59,000.00–59,200.00（距 1.1%）
────────────────
北京 11-24 11:03｜UTC 03:03
```

## 快速开始

### 环境要求

- Linux 服务器：Debian 12 或 Ubuntu 24.04（安装脚本基于 apt 和 systemd），1 核 1 GB 内存即可
- Python 3.11+
- 服务器能访问 Binance 和 Telegram / Discord（部分地区访问 Binance 受限，请先确认）
- 只跑监控**不需要开放入站端口**（机器人用长轮询 / Gateway 收消息）；开网页后台时放行 80 和 443
- 监控美股还需要长桥账户和美股行情权限；只监控加密货币和大宗商品不需要任何交易所账号

### 1. 安装

```bash
sudo git clone https://github.com/lu1zgg/Trafast.git /opt/market-monitor
cd /opt/market-monitor
sudo bash deploy/install.sh
```

也可以从 [Releases](../../releases) 下载服务器源码包 `trafast-server-<版本>.tar.gz` 解压后安装。

安装脚本会：安装 `python3-venv` 和 `chrony`（检测按分钟计算，时钟要准）；创建 `monitor` 系统用户和虚拟环境；生成 `/etc/market-monitor/config.toml` 和 `/etc/market-monitor/secrets.env`（权限 600）；安装 systemd 服务和运维命令 `mm`。可以重复运行，不会覆盖已改过的配置。仓库放在任意目录都可以，服务文件按实际路径生成。

`mm` 以 `monitor` 用户、带上 `secrets.env` 运行 `monitor` 的子命令，所以需要 `sudo`。

### 2. 设置 Telegram（或跳到 Discord）

1. 在 Telegram 找 [@BotFather](https://t.me/BotFather)，`/newbot` 建机器人，把 token 写进 `/etc/market-monitor/secrets.env`：`TELEGRAM_BOT_TOKEN="123456:ABC..."`
2. 建一个群，把机器人拉进去。想在群里直接发 `/status` 这类命令，在 BotFather 里 `/setprivacy` → Disable；否则命令要写成 `/status@机器人名`
3. 获取群 ID：在群里发一句话，然后执行
   ```bash
   curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | grep -o '"chat":{"id":-[0-9]*'
   ```
   把得到的负数填进 `config.toml` 的 `[telegram] chat_id`
4. 可选：把允许使用 `/mute` 等管理命令的 Telegram 用户 ID 填进 `admin_user_ids`（留空表示群里任何人都能用）
5. 可选：在 BotFather 里 `/setuserpic`，用 `assets/logo/trafast-logo-640.png` 做头像

> 同一个机器人 token 同时只能被一个程序轮询。如果别的程序也在用这个 token，先停掉它，否则 Telegram 返回 409，日志会持续报错。

### 3. 先跑加密货币和大宗商品

`config.toml` 里 `[stocks] enabled = false` 是默认值，美股要等接通长桥后再开。

```bash
sudo mm check-config                 # 校验配置，打印门槛表和密钥是否已设置
sudo mm test-telegram                # 往群里发一条测试消息
sudo mm backfill-crypto --days 14    # 提前拉 14 天 K 线做基线（服务启动时也会自动补）
sudo mm replay --days 7              # 用最近 7 天回放，看平均每天会发多少条
sudo mm replay --days 7 --show       # 把每条消息打印出来
sudo systemctl start market-monitor
journalctl -u market-monitor -f
```

启动后群里会收到启动消息，之后每天按 `[health] daily_report_time` 发日报。

### 4. 外部心跳（推荐）

服务挂掉或服务器断网时，它自己没法报警。在 [healthchecks.io](https://healthchecks.io/) 之类的服务建一个检查（周期 1 分钟、宽限 5 分钟），把 ping 地址写进 `secrets.env` 的 `HEARTBEAT_URL`，再 `sudo systemctl restart market-monitor`。Telegram 发不出去时服务会访问 `<地址>/fail`。

## 网页管理后台

在浏览器里增删标的、调规则、配置 Telegram / Discord / TradingView、管理 API 密钥、看运行状态和最近的告警。它是单独的服务（`market-monitor-web`），只监听本机 `127.0.0.1:8787`，由 Caddy 反向代理出 HTTPS。

### 开启

1. 准备一个域名或子域名，在 DNS 里加一条 A 记录指向服务器 IP
2. 在服务器上：
   ```bash
   cd /opt/market-monitor
   sudo bash deploy/install.sh                  # 安装后台依赖、建 mmweb 用户（已安装过的也重跑一次）
   sudo bash deploy/setup-web.sh panel.example.com   # 装 Caddy、自动申请证书、启动后台
   ```
   第一次运行会接着执行 `mm web-passwd`：设用户名和密码（至少 12 位），用手机验证器（Google Authenticator、Microsoft Authenticator、1Password 等）扫终端里的二维码，再输入一次 6 位数字确认
3. 浏览器打开 `https://panel.example.com`

不想对外开放：`sudo bash deploy/setup-web.sh --local-only`，然后在本地 `ssh -L 8787:127.0.0.1:8787 user@your-server`，浏览器打开 `http://localhost:8787`。

已经在用 nginx（或宝塔、1Panel 等面板）的，可以不用 Caddy，参照 [deploy/nginx.conf.example](deploy/nginx.conf.example) 配置反向代理。注意 `/api/v1/stream` 必须转发 WebSocket 的 `Upgrade` / `Connection` 头，否则桌面版会一直显示「重连中」。

忘记密码或换手机：再运行 `sudo mm web-passwd`，然后 `sudo systemctl restart market-monitor-web` 让旧登录全部失效。

### 安全设计

- 只有一个管理员账号，**只能在服务器上用 `mm web-passwd` 创建**，网页上没有注册入口；登录需要密码 + TOTP
- 同一来源连续输错 5 次锁 15 分钟，全站累计错误过多也会整体锁定；锁定和每次登录都会发运维消息
- 会话 12 小时过期；Cookie 仅 HTTPS、`HttpOnly`、`SameSite=Strict`；所有修改校验 CSRF
- 密钥只能写入，页面只显示「已设置，末 4 位」
- 保存前用和监控相同的规则完整校验；旧配置自动存档，可在「历史与审计」里对比和一键恢复；所有操作记审计日志
- 后台以单独的 `mmweb` 用户运行，监控进程对配置只读

### 改动什么时候生效

- 规则、渠道接收范围、TradingView 设置：保存后立即生效
- 标的、市场开关、渠道 token、数据源密钥：监控进程自动重启，十几秒后生效（启动时会补齐中间的 K 线）
- 也可以直接编辑 `config.toml`。网页保存时如果发现文件在打开页面后被改过，会拒绝覆盖并提示刷新

## 增删监控标的

**网页后台**：「标的」页直接添加或删除，保存后监控自动重启生效。添加大宗商品时会到 Binance 核对是否为大宗商品合约。

**配置文件**：

```toml
[stocks]
symbols = ["NVDA.US", "TSLA.US", "AAPL.US"]   # 长桥代码，必须带 .US

[crypto]
symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]   # Binance 现货交易对

[commodities]
symbols = ["XAUUSDT", "XAGUSDT", "BZUSDT", "CLUSDT"]   # Binance TradFi 永续
```

改完 `sudo mm check-config` 校验，再 `sudo systemctl restart market-monitor`。新标的启动时自动补历史 K 线（加密 14 天、美股 35 天），基线够数之前只按直推线判断。新加的美股建议跑一次 `sudo mm lb-check` 确认夜盘数据可用。

`[groups]` 定义分组（例如 `"芯片" = ["NVDA", "INTC"]`），用于统计、类型开关和静音。

## Discord 推送

1. 在 [Discord 开发者后台](https://discord.com/developers/applications) → New Application → Bot → Reset Token，复制 token
2. Discord 设置 → 高级 → 打开「开发者模式」，右键要推送的频道 →「复制频道 ID」
3. 网页后台「推送渠道」→ Discord：填 token 和频道 ID，启用并保存；点「检查连接」，用页面给出的邀请链接把机器人拉进服务器
   不用后台的话：token 写进 `secrets.env` 的 `DISCORD_BOT_TOKEN`，`config.toml` 里 `[discord] enabled = true`、`channel_id = "…"`，然后 `sudo mm test-discord`
4. 告警下有「有用 / 噪音」按钮，频道里可以用斜杠命令 `/status` `/mute` `/unmute` `/mutes` `/params` `/report`。不需要任何特权 intent

每个渠道可以单独选择接收哪些消息（异动告警、最低级别、市场、趋势、TradingView、运维消息、日报），例如 Telegram 收全部、Discord 只收 L3。

## TradingView 告警转发

把 TradingView 上的价格、指标、策略告警，用同样的卡片样式转发到 Telegram / Discord。

1. 网页后台「TradingView」页启用并保存，页面会生成带密钥的专用地址 `https://你的域名/hooks/tradingview/…`，泄露后可一键更换
2. TradingView 建告警 →「通知」→ 勾选 Webhook URL，粘贴这个地址（TradingView 要求付费套餐并开启两步验证）
3. 「消息」一栏推荐写 JSON：
   ```json
   {"ticker": "{{ticker}}", "exchange": "{{exchange}}", "price": {{close}}, "interval": "{{interval}}", "action": "buy", "message": "突破前高"}
   ```
   `action` 为 buy / long 显示 🟢，sell / short 显示 🔴；不是 JSON 的消息按原文转发

默认每分钟最多 20 条，相同内容 60 秒内只发一次。`deploy/Caddyfile.example` 里有按 TradingView 出口 IP 限制访问的示例。

## 接通长桥（美股）

需要长桥证券账户和美股行情权限（开放平台显示为 US LV1，夜盘行情包含在内）。登录 [长桥开放平台](https://open.longbridge.com/) 可查看「行情权限」；没有的话在长桥 App「我的 → 我的行情 → 商店」开通。凭据二选一：

**方式 A：OAuth（推荐，token 自动续期）**

1. 注册 OAuth 客户端（只做一次）：
   ```bash
   curl -s -X POST https://openapi.longbridge.com/oauth2/register \
     -H 'Content-Type: application/json' \
     -d '{"client_name":"trafast-monitor","redirect_uris":["http://localhost:60355/callback"],"grant_types":["authorization_code","refresh_token"],"response_types":["code"],"token_endpoint_auth_method":"none"}'
   ```
   把返回的 `client_id` 写进 `secrets.env` 的 `LONGBRIDGE_OAUTH_CLIENT_ID`，`config.toml` 的 `[stocks.longbridge]` 设 `auth = "oauth"`
2. 授权：在本地电脑开带端口转发的 SSH：`ssh -L 60355:127.0.0.1:60355 user@your-server`，在这个会话里执行 `sudo mm lb-login`，把打印出的授权链接在本地浏览器打开并同意。终端显示「授权完成」即可
3. token 保存在 `/var/lib/market-monitor/.longbridge/openapi/tokens/`，自动续期；日志提示重新授权时重复第 2 步

**方式 B：API Key（简单，约 90 天更换一次）**

在开放平台「用户中心」复制 App Key、App Secret、Access Token，写进 `secrets.env` 的 `LONGBRIDGE_APP_KEY`、`LONGBRIDGE_APP_SECRET`、`LONGBRIDGE_ACCESS_TOKEN`。把到期日写进 `[health] longbridge_token_expires`，到期前 7 天会提醒。

**核对并启用**

1. 最好在美股交易时段（含盘前、盘后或夜盘）运行 `sudo mm lb-check --symbol NVDA.US`，它会检查：能否连上和行情等级；标的是否在夜盘名单里；当天交易时段；K 线时间戳是开盘还是收盘时间（据此设置 `ts_is_close`）；订阅推送是否按时到达（收不到推送时把 `bar_source` 改成 `"trades"`）
2. `[stocks] enabled = true`，`sudo systemctl restart market-monitor`。启动后会在后台补 35 天历史 K 线做基线，期间只按直推线判断
3. 运行一两天后用 `sudo mm replay --days 2 --show` 检查消息量

## 大宗商品

数据来自 Binance U 本位 TradFi 永续合约，不需要账号。默认 `XAUUSDT`、`XAGUSDT`、`BZUSDT`、`CLUSDT`，还可以加 `XPTUSDT`、`XPDUSDT`、`COPPERUSDT`。

- 合约 7×24 交易，但标的市场（CME / 伦敦金银）只在美东周日 18:00 至周五 17:00 开市，每天 17:00–18:00 休市。休市时合约只在盘口上漂、成交很少，所以**休市时段不检测**；周日开盘后的跳空照常判断
- 基线按最近 20 个交易日的开市时段计算（`[commodities] baseline_days`），每天美东 17:05 重算
- CME 节假日（整天休市、提前停盘）按休市处理，内置 2026–2027 年，之后每年更新

## 趋势监控

用 15 分钟、1 小时、4 小时 K 线综合判断是否形成上涨或下跌趋势，只在**形成**和**结束**两个时刻推送，形成消息附最近的强支撑、强压力位。

- 每个周期打分（−3 到 +3）：波段结构 + EMA20/50 排列 + ADX 方向强度
- 形成需要 1h 结构和均线同向且总分 ≥ 2、4h 不反向、15m 连续 4 根满足，并且失效位离现价不超过 2.5 倍 4h ATR；结束是 1h 收盘越过失效位，或 1h 反转且 4h 结构不再同向
- 美股只用正常盘（09:30–16:00 美东）K 线；大宗商品休市时只跟踪不推送
- 支撑压力位来自 4h / 1h 波段高低点、前一天高低点、近 10 天成交密集区，按时间衰减加权并合并成区间
- **关键位突破**：15 分钟收盘越过强位边缘 0.25 倍 ATR(1h)、下一根仍在外面才推，同一区间 4 小时内不重复；关闭：`[trend] level_breaks = false`
- 服务启动时自动补 130 天 15m 历史，静默回放重建状态后才开始推送
- 回测：`sudo mm trend-backtest`，或 `sudo mm trend-backtest BTCUSDT --fetch --days 240 --show`（先从 Binance 拉数据）

## 逐笔层

加密货币另开一条 Binance aggTrade 连接，美股在长桥接通后复用同一连接订阅逐笔。逐笔不落库，库里只存分钟摘要和单笔成交额直方图。

- **大单流向**：5 分钟大单净额 ≥ 常态 3 倍且与价格异动同向时，卡片多一行「5 分钟大单净买入 $1.20M｜常态的 3.4 倍」。只作证据，不触发、不升级
- 关闭：`[ticks] enabled = false` 后重启

## 对外 API 和桌面版

网页后台服务同时提供 `/api/v1`，给桌面版和其他客户端使用，和后台共用 HTTPS，不用另开端口。

1. 生成密钥：网页后台「API 密钥」页，或 `sudo mm api-key create --name my-laptop`。密钥形如 `tfk_…`，只显示一次，服务器只存哈希
2. 桌面版从 [Releases](../../releases) 下载（Mac `.dmg`、Windows `.exe` / `.msi`），填服务器地址和密钥即可。详见 [desktop/README.md](desktop/README.md)
3. 吊销：后台一键吊销，或 `sudo mm api-key revoke <编号>`，已连接的客户端几秒内断开

| 接口 | 说明 |
|---|---|
| `GET /api/v1/ping` | 检查地址、密钥、版本 |
| `GET /api/v1/status` | 运行状态 |
| `GET /api/v1/signals?after=<序号>&limit=100&symbol=NVDA` | 信号历史（首发、延伸、升级、结束），按序号翻页 |
| `GET /api/v1/symbols`、`/quotes` | 标的、分组、最新价、当日涨跌 |
| `GET /api/v1/bars?symbol=BTC&tf=15m&limit=300` | K 线（`tf` 为 `1m` 或 `15m`） |
| `GET /api/v1/levels?symbol=NVDA`、`/trend` | 支撑压力区、趋势状态 |
| `GET /api/v1/stats` | 异动统计 |
| `GET/POST /api/v1/alerts`、`DELETE /api/v1/alerts/<编号>` | 自定义提醒（POST 的 `text` 与 `/alert` 写法相同） |
| `GET/POST /api/v1/types`、`POST /api/v1/mute`、`DELETE /api/v1/mute/<代码>`、`POST /api/v1/feedback` | 类型开关、静音、反馈 |
| `WS /api/v1/stream` | 连上后第一条发 `{"type":"auth","key":"tfk_…","after":<序号>}`，之后推送 `signal` 和每 5 秒一次 `quotes` |

请求头 `Authorization: Bearer tfk_…`。read 权限只读；write 还能改提醒、类型开关、静音、反馈。同一 IP 连续错 10 次封 15 分钟。

## 机器人命令

Telegram 和 Discord 通用（Discord 里是同名斜杠命令）：

| 命令 | 作用 |
|---|---|
| `/status` | 运行状态、数据源延迟、进行中的异动、静音列表、待发消息 |
| `/mute MU 2h`、`/mute all 30m`、`/mute 加密 1h` | 静音标的、全部或整个市场（默认 1 小时，最长 7 天） |
| `/unmute MU`、`/unmute all`、`/mutes` | 取消静音、查看静音列表 |
| `/params` | 当前门槛表 |
| `/report` | 立即生成最近 24 小时日报 |
| `/trend`、`/trend NVDA` | 趋势状态；带代码看三个周期的打分和支撑压力位 |
| `/types`、`/types off 急拉急跌 [代码\|分组]`、`/types on …` | 异动类型开关 |
| `/alert NVDA > 140`、`/alert BTC 5m -2%`、`/alert MU 5m $20M` | 自定义提醒；可加 `once` / `daily` / `always` 和 `touch`（触价即推） |
| `/alert BTC 1h ema 20 50 金叉`、`/alert NVDA 15m rsi > 70`、`/alert ETH 15m boll 上` | 指标提醒（1m / 5m / 15m / 1h，按该周期收盘计算） |
| `/alerts`、`/unalert 3`、`/unalert all` | 列出、删除自定义提醒 |
| `/stats` | 异动统计 |
| `/help` | 命令说明 |

告警下的 👍/👎 记录这条是否有用，进入日报，用于校准。

## 命令行

服务器上用 `sudo mm <子命令>`（开发环境里直接 `monitor <子命令>`）：

| 子命令 | 作用 |
|---|---|
| `check-config` | 校验配置，打印门槛表和密钥设置情况 |
| `migrate-config` | 为旧配置补齐新版本需要的段落（`upgrade.sh` 自动调用） |
| `test-telegram`、`test-discord` | 发一条测试消息 |
| `status`、`ctl mute MU 2h`、`ctl unmute all` | 和机器人命令相同 |
| `backfill-crypto --days N` | 从 Binance 拉加密货币和大宗商品历史 K 线 |
| `import-csv FILE...` | 导入 CSV K 线，列为 `symbol,ts,o,h,l,c,volume,turnover[,session]` |
| `replay [--days N] [--preset P] [--show]` | 回放历史 K 线，统计会发多少条；也支持 `--csv … --from … --to …` |
| `trend-backtest [代码...] [--days N] [--fetch] [--exit-lab] [--fee-bps N] [--slip-bps N] [--split R] [--show]` | 趋势规则回测并和随机入场对照；加 `--exit-lab` 对比 E0–E5 离场方式（默认单边手续费/滑点各 5 bps，`--split 0.67` 按时间切分样本内外） |
| `trend-live-report [--days N] [--since YYYY-MM-DD] [代码...] [--include-quiet] [--show]` | 复核线上趋势信号：按上线时间对齐与本地 15m 重跑对比，并统计实盘与同窗口重跑结果 |
| `bar-compare [--days N] [代码...] [--show]` | 逐分钟对比美股原始 K 线（`bars_1m`）与干净 K 线（`bars_1m_clean`），统计覆盖与价格差异，`--show` 列出差异最大的 30 根 |
| `report [--send]` | 打印最近 24 小时日报，`--send` 发到群里 |
| `web-passwd` | 创建或重置网页后台管理员 |
| `api-key create / list / revoke` | 管理对外 API 密钥 |
| `lb-check`、`lb-login` | 长桥接入检查、OAuth 授权 |
| `run`、`web` | 运行监控 / 网页后台（由 systemd 调用） |

## 配置和调参

配置在 `/etc/market-monitor/config.toml`（模板 [`deploy/config.example.toml`](deploy/config.example.toml)），密钥只放在 `/etc/market-monitor/secrets.env`（模板 [`deploy/secrets.env.example`](deploy/secrets.env.example)），不要写进配置文件或提交到 git。

- 最方便的是在网页后台「规则」页修改，保存即生效，旧版本自动存档
- 直接改文件时：`sudo mm check-config`，然后 `sudo systemctl reload market-monitor` 热加载规则参数；标的、推送渠道、市场开关的变化需要 `restart`
- 换档位：`[rules] preset = "sensitive"`（灵敏）/ `"balanced"`（均衡）/ `"conservative"`（克制）。改之前可以对比：`sudo mm replay --days 7 --preset balanced`
- 按时段微调，例如美股盘中 Z 改成 5.5（时段：`REG` 盘中、`PRE` 盘前、`POST` 盘后、`ON` 夜盘）：
  ```toml
  [rules.overrides.REG]
  z = 5.5
  ```
- 按标的放宽地板：`[stocks.multipliers]` 里写 `"BE.US" = 1.3`，加密和大宗商品同理
- 每条判定（包括没推送的）都记在数据库 `alerts` 表里，带位移、门槛、得分和结果；日报里有「挡下的候选」统计

## 运维

```bash
systemctl status market-monitor market-monitor-web
journalctl -u market-monitor -f            # 日志（token 等密钥会自动打码）
sudo mm status
sudo mm report
```

- 数据目录 `/var/lib/market-monitor/`：`monitor.db`（SQLite）；`backups/` 每天备份一次，默认保留 7 份；K 线默认保留 120 天
- 数据源断流、发件积压、事件循环卡顿、时钟偏差超过 1 秒、长桥 token 快到期，都会发运维消息，恢复时再发一条
- systemd 看门狗：主循环 60 秒没有心跳会自动重启；文件锁保证只运行一个实例

### 升级和回滚

```bash
cd /opt/market-monitor
sudo bash deploy/upgrade.sh           # 拉取 main 最新代码、补齐配置、重装、校验、重启
sudo bash deploy/upgrade.sh v4.2.1    # 切到指定标签或提交（回滚）
```

脚本最后会打印回滚用的命令。

## 开发

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[test,longbridge,web]" ruff
pytest -q
ruff check .
```

- `tests/golden/`：合成多天行情并注入各类事件（周末插针、站稳的台阶、联动下跌、大跌后回吐、只放量、夜盘薄成交跳价、盘前台阶等），断言该推的推、该挡的挡，随机噪声本身不触发消息。规则或文案有意改动后，用 `UPDATE_GOLDEN=1 pytest tests/golden` 重新生成，并在提交说明里写清原因
- `tests/fault/`：本地 WebSocket 服务器模拟 Binance 断线、重复推送、未收盘更新、中途丢推送
- 桌面版的开发和打包见 [desktop/README.md](desktop/README.md)；发版由 GitHub Actions 的 `desktop` 工作流完成，发版说明在 `.github/release-notes/`

### 代码结构

```
market_monitor_v3/
  config.py       配置模型、档位表、门槛计算
  sessions.py     美股交易日历和时段划分
  detector.py     触发规则（纯函数）
  episodes.py     事件状态机：待确认 → 进行中 → 结束 → 冷却
  merge.py        联动合并、限流
  engine.py       串起以上模块；补平 K 线、迟到 K 线处理
  patterns.py     异动类型分类
  custom.py       自定义提醒
  ticks.py        逐笔层
  stats.py        异动统计
  trend/          趋势监控：打分、状态机、支撑压力位、分桶、回测
  render.py       消息文案
  store.py        SQLite
  outbox.py       发件箱：每个渠道一个发送循环
  notifiers/      推送渠道：telegram.py、discord.py
  bot.py          命令和反馈按钮（Telegram 与 Discord 共用命令逻辑）
  tradingview.py  TradingView webhook
  control.py      本机控制通道（unix socket）
  api_backend.py  /api/v1 的监控进程侧数据
  health.py       健康检查、心跳、看门狗
  reporting.py    日报
  replay.py       回放
  feeds/          binance_spot.py、binance_trades.py、longbridge.py
  web/            网页管理后台（FastAPI + Jinja2）和 /api/v1
  app.py          运行时
  cli.py          monitor 命令
desktop/          桌面版（Tauri 2 + Svelte）
deploy/           systemd 服务、install.sh、upgrade.sh、setup-web.sh、Caddy 和 nginx 示例、mm、配置和密钥模板
assets/logo/      Logo（SVG 和多尺寸 PNG）
```

## 已知限制

- 长桥数据源按 SDK `longbridge` 5.x 实现并有模拟测试，用真实账号前请先用 `mm lb-check` 核对
- 内置美股和 CME 节假日日历均覆盖 2026–2027 年，之后美股依赖长桥每天刷新（或在 `[calendar] extra_holidays` 手动补充），CME 节假日按年更新
- 不包含财报、新闻等事件数据
- 桌面版安装包没有签名，首次打开需要手动放行（见 [desktop/README.md](desktop/README.md)）
- 界面、消息文案和日志目前只有中文

## 参与贡献

欢迎提 Issue 和 Pull Request。提交前请确保：

- `pytest -q` 和 `ruff check .` 通过；改了桌面版的，`npm test` 和 `npm run check` 通过
- 改动判定规则或消息文案的，更新金标测试并在 PR 说明里写清原因
- 不要在代码、测试或提交里放真实的 token、群 ID、域名或账户信息

## 许可证

本项目以 [MIT License](LICENSE) 发布。

## 免责声明

本项目仅用于技术研究和个人行情监控。告警由程序按固定规则自动产生，可能延迟、遗漏或误报，**不构成任何投资建议**。行情数据来自第三方（Binance、长桥），其可用性和准确性由数据提供方负责，使用时请遵守各平台的服务条款。据此做出的任何交易决定及其后果由使用者自行承担。
