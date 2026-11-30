# 交接说明（2026-11-30）

从 2026-11-30 起，三个 AI 助手分工协作：Claude Code 出方案和意见，Google Antigravity（agy）写所有代码和 UI，OpenAI Codex 对每个 PR 做安全审查，最后由维护者拍板和合并。约定见 [AGENTS.md](../AGENTS.md)。本文件记录**现状**和**没做完的事**，每个助手开始或结束一项较大的工作时都要更新。

> 仓库是公开的。这里只写工程状态，不写部署者的域名、服务器、个人信息或私有链接。

## 现状

| 项 | 状态 |
|---|---|
| main 最新版本 | v4.2.1（`pyproject.toml`、`market_monitor_v3/__init__.py`），Release 已发布（Mac dmg、Windows exe/msi、服务器源码包、SHA256SUMS） |
| 规则版本 | `RULE_MAJOR = "v4.4"`（盘外坏价修复，PR #19） |
| 默认分支 | `main` |
| CI | 只有 `.github/workflows/desktop.yml`（桌面版检查、打包、发版）。Python 测试没有 CI，要在本地跑 |
| 文档 | README 已改成面向公开用户的版本（PR #2），并加了 MIT `LICENSE`；nginx 反向代理示例 `deploy/nginx.conf.example`（PR #14） |
| 美股数据 | 长桥 OpenAPI 适配器已写好，自动化测试只用模拟数据；用真实账号的覆盖面见下面“未验证项” |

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

### 1. 趋势监控上线后的验证

- 趋势监控（#5）和趋势页 UI（#6）已合并。部署者运行 `sudo bash deploy/upgrade.sh` 后，服务会自动补齐 130 天的 15m 历史，补齐期间不推送。完成后在群里发 `/trend` 查看各标的状态；如果显示“预热中”或“数据不足”，看 `sudo journalctl -u market-monitor -n 80`。
- 美股的长桥 `history_15m` 还没有用真实账号验证过。
- 上线后要用实盘信号复核回测结果（248 条，+0.59R，随机入场为 +0.10R；其中加密 +1.04R，美股 +0.22R），重点看美股。

### 2. 桌面版实时推送

- PR #14 已合并，排错说明在 README 里。用 nginx 做反向代理的部署，如果没有转发 WebSocket 的 `Upgrade` / `Connection` 头，桌面版会一直显示「重连中」（WS 1006）。
- 可以改进的地方（需要先出方案）：桌面版检测到 WS 1006 但 REST 正常时，直接提示“反向代理没有转发 WebSocket”，不要只显示「重连中」。

### 3. 其他未验证项

- **盘外坏价修复（v4.4）** 没有用真实服务器的原始 K 线验证过；上线后建议跑 `sudo mm replay --days 7 --show` 看最近一周新规则下的推送。
- **逐笔层**：单笔冲涨跌还在影子模式，计划跑一周后看 `sudo mm tick-report --days 7` 再决定是否推送；Binance 逐笔在 VPS 上的 CPU 占用没测。
- **桌面安装包**没有代码签名，也没在真机上完整测过安装流程。
- Discord、TradingView 没有在真实服务器 / 付费账号上测过。
- CME 节假日（提前收盘）没有内置，大宗商品那几天按普通交易日处理。
- 升级旧配置的坑：V4 起 `l2_turnover_mult` 必须为 0（旧示例里是 3.0）。

## 进行中（开工时在这里登记，做完删掉）

| 助手 | 分支 | 在做什么 | 涉及文件 |
|---|---|---|---|
| Claude | `claude/handoff-plans` | 下面 4 份方案（待办 §1–§3） | `docs/plans/`、本文件 |
| Antigravity | `agy/desktop-ws-diagnosis` | 桌面版 WS 1006 提示，[方案](plans/2026-11-29-desktop-ws-diagnosis.md) | `desktop/src/lib/api.ts`、`state.svelte.ts`、`App.svelte`、`lib.test.ts` |
| Antigravity | `agy/cme-holidays` | CME 节假日休市（规则 v4.5），[方案](plans/2026-11-29-cme-holidays.md)。占用规则核心，期间不要开别的碰 `detector/episodes/engine/config` 的 PR | `sessions.py`、`config.py`（仅 `RULE_MAJOR`）、新单元测试、golden、README |
| Antigravity | `agy/trend-live-report` | 趋势实盘复核子命令，[方案](plans/2026-11-29-trend-live-review.md) | 新 `trend/live_review.py`、`cli.py`、`trend/backtest.py`（只提公共函数）、新测试、README |
| 维护者 | — | VPS 上跑验证命令并贴回结果，[清单](plans/2026-11-29-launch-validation.md)；决定代码签名选项 | — |

## 参考资料

- 规则、命令、API：README。
- 历史设计方案是在仓库外写的，不公开。今后新的方案统一放在 `docs/plans/`（见 AGENTS.md 第 7 节）。
