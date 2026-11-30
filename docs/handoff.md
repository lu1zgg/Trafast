# 交接说明（2026-11-30）

Trafast 从这天起在 Orca 里由三个助手协作：Claude Code 出方案和意见，Google Antigravity（agy）写所有代码和 UI，OpenAI Codex 对每个 PR 做安全审查，louis 拍板和合并。约定见 [AGENTS.md](../AGENTS.md)。本文件记录**现状**和**没做完的事**，每个助手开始或结束一项较大的工作时更新它。

## 现状

| 项 | 状态 |
|---|---|
| main 最新版本 | v4.2.1（`pyproject.toml`、`market_monitor_v3/__init__.py`），Release 已发布（Mac dmg、Windows exe/msi、服务器源码包、SHA256SUMS） |
| 规则版本 | `RULE_MAJOR = "v4.4"`（盘外坏价修复，PR #19） |
| GitHub 仓库 | `lu1zgg/Trafast`（旧地址 `louisg729-lgtm/trafast` 会重定向到这里），默认分支 `main` |
| CI | 只有 `.github/workflows/desktop.yml`（桌面版检查、打包、发版）。Python 测试没有 CI，本地跑 |
| 线上服务器 | louis 的德国 VPS，域名 `tf.516123.top`，前面是 **nginx**（不是 Caddy）。2026-11-28 时 VPS 上跑的还是 v3.0.0 代码，之后是否已升级未确认 |
| 美股数据 | 长桥 OpenAPI 适配器已写好。README「当前状态」表写的是“还没接通真实账号”；11-27 之后 louis 收到过 QQQ、STX 的盘外推送，说明线上可能已接通，未核实 |

### 已合并的主要 PR（时间顺序）

| PR | 内容 |
|---|---|
| #1 | Logo（方向 A “pulse”） |
| #3 | 网页管理后台 + Discord + TradingView 转发 + 新推送模板 |
| #4 | 盘前单根旧价误报修复（盘外 L3 也要确认，识别前收参考价回报） |
| #5、#6 | 趋势监控 15m/1h/4h + 支撑压力位；趋势页标的开关改为美股 / 加密两个列表 |
| #7 | V4 P0+P1：形态分类、放量标签、分类推送、自定义提醒（规则 v4.0） |
| #8 | V4 P2 逐笔层（规则 v4.1） |
| #9 | V4 P3：`/api/v1` + API 密钥、关键位突破、异动统计、指标提醒（规则 v4.2） |
| #10、#11、#12 | V4 P4 Tauri 桌面版 Mac + Windows，v4.0.0 Release 流程 |
| #13 | 大宗商品 XAU/XAG/BZ/CL（规则 v4.3） |
| #15、#16、#17 | 桌面版 Liquid Glass 重设计、v4.1.0、新 app 图标（v4.1.1） |
| #18、#19、#20 | 桌面版 Wall Street 风格界面、盘外坏价修复（规则 v4.4）、v4.2.0 |
| #21、#22 | 主题切换、屏幕行情条开关和尺寸、v4.2.1 |

## 未完成 / 待处理

### 1. PR #14：桌面版一直「重连中」（open）

- 原因：线上 `tf.516123.top` 前面是 nginx，没有转发 WebSocket 的 `Upgrade` / `Connection` 头，`wss://…/api/v1/stream` 握手即断（1006）。REST 正常，服务端代码没问题。
- PR #14 只改文档：新增 `deploy/nginx.conf.example`（`location = /api/v1/stream`，HTTP/1.1，Upgrade 头，1h 读超时），README 加排错说明。
- 11-28 给过 louis 一段自动修改 nginx 配置的一键脚本（项目文件 `nginx-ws/fix_nginx_ws.py`，会备份、`nginx -t` 失败自动还原）。**louis 是否已在 VPS 上执行、桌面版是否已连上，没有确认。**
- 下一步：问 louis 结果 → 确认能连上后合并 #14（合并前请 Codex 做安全审查）。PR 基于较旧的 main，合并前先同步 main，注意 README 冲突。

### 2. PR #2：README 改写为公开版本（open，2026-11-23）

- 内容：README 按开源项目重写、加 MIT `LICENSE`（版权方 “Trafast contributors”）、去掉个人信息（德国 VPS、私有仓库 Deploy key、内部文档链接），`pyproject.toml` 加 `license` / `readme`。
- 问题：基于 11-23 的 main，之后 README 增加了后台、Discord、TradingView、趋势、V4、大宗商品、桌面版等大量章节，**基本肯定冲突，不能直接合**。
- 下一步：等 louis 决定仓库是否公开。要公开的话，由 Antigravity 在最新 main 上重做一遍（保留现有全部章节，只去个人信息 + 加 LICENSE），Codex 重点审查有没有残留个人信息和密钥，然后关闭 #2。

### 3. 趋势监控线程的遗留项

- 趋势监控（#5）和趋势页 UI（#6）已合并。剩下的都需要 louis 在 VPS 上操作或确认：
  - 在 VPS 上跑 `sudo bash deploy/upgrade.sh` 让趋势监控上线（启动时自动补 130 天 15m 历史，期间不推送），然后在群里发 `/trend` 看各标的状态；“预热中 / 数据不足”时看 `sudo journalctl -u market-monitor -n 80`。
  - 美股的长桥 `history_15m` 还没用真实账号验证过。
  - 上线后用实盘信号复核回测（248 条，+0.59R vs 随机 +0.10R；加密 +1.04R，美股 +0.22R），尤其是美股表现。

### 4. 其他未验证项

- **盘外坏价修复（v4.4）** 没有拿 VPS 原始 K 线验证过；上线后建议跑 `sudo mm replay --days 7 --show` 看最近一周新规则下的推送。
- **逐笔层**：单笔冲涨跌还在影子模式，计划跑一周后看 `sudo mm tick-report --days 7` 再决定是否推送；Binance 逐笔在 VPS 上的 CPU 占用没测。
- **桌面安装包**没有代码签名，也没在真机上完整测过安装流程。
- Discord、TradingView 没有在真实服务器 / 付费账号上测过。
- CME 节假日（提前收盘）没有内置，大宗商品那几天按普通交易日处理。
- 升级旧配置的坑：V4 起 `l2_turnover_mult` 必须为 0（旧示例里是 3.0）。

## 进行中（开工时在这里登记，做完删掉）

| 助手 | 分支 | 在做什么 | 涉及文件 |
|---|---|---|---|
| — | — | — | — |

## 参考资料

设计文档（Claude Docs，中文，需 louis 的 claude.ai 账号访问）：

- V3 方案：https://claude.ai/artifact/6idFtZaapTC4MdtDQ3EKLG
- 网页后台：https://claude.ai/artifact/VhbHsEF9EQgfjGQqR7pRY6
- 趋势监控：https://claude.ai/artifact/PwSkXNs6ptuce4cgeqtMC6
- V4 高级版（含桌面版和 API 密钥设计）：https://claude.ai/artifact/VBywfyEFYLQ6sGcWm67YLc

回测脚本（项目共享文件，不在仓库里）：`trend/backtest-prototype.js`、`v4/study.js`，都是在浏览器里对 `fapi.binance.com` 运行的。
