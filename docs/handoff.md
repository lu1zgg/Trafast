# 交接说明（2026-11-30）

从 2026-11-30 起，三个 AI 助手分工协作：Claude Code 出方案和意见，Google Antigravity（agy）写所有代码和 UI，OpenAI Codex 对每个 PR 做安全审查，最后由维护者拍板和合并。约定见 [AGENTS.md](../AGENTS.md)。本文件记录**现状**和**没做完的事**，每个助手开始或结束一项较大的工作时都要更新。

> 仓库是公开的。这里只写工程状态，不写部署者的域名、服务器、个人信息或私有链接。

## 现状

| 项 | 状态 |
|---|---|
| main 最新版本 | v4.2.1（`pyproject.toml`、`market_monitor_v3/__init__.py`），Release 已发布（Mac dmg、Windows exe/msi、服务器源码包、SHA256SUMS） |
| 规则版本 | `RULE_MAJOR = "v4.5"`（CME 节假日休市，PR #28；上一版 v4.4 盘外坏价修复，PR #19） |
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
| #25 | 处理 handoff 待办的 4 份方案（`docs/plans/2026-11-29-*`） |
| #26 | 桌面版：WS 握手连续失败且 REST 正常时提示“反向代理没有转发 WebSocket” |
| #27 | `mm trend-live-report`：趋势实盘复核（线上 vs 重跑一致性 + 实盘 R） |
| #28 | 大宗商品 CME 节假日休市 / 提前停盘（规则 v4.5） |

> #26–#28 已合并但**尚未发版**（main 仍是 v4.2.1）。服务器端改动（#27、#28）需要维护者跑 `sudo bash deploy/upgrade.sh` 才生效；桌面版改动（#26）要等下一次发版。

## 未完成 / 待处理

### 1. 趋势监控上线后的验证

- 趋势监控（#5）和趋势页 UI（#6）已合并。部署者运行 `sudo bash deploy/upgrade.sh` 后，服务会自动补齐 130 天的 15m 历史，补齐期间不推送。完成后在群里发 `/trend` 查看各标的状态；如果显示“预热中”或“数据不足”，看 `sudo journalctl -u market-monitor -n 80`。
- 美股的长桥 `history_15m` 还没有用真实账号验证过。
- 复核工具 `mm trend-live-report` 已合并（#27）。升级后跑 `sudo mm trend-live-report --days 30 --show`，判定标准见 [方案](plans/2026-11-29-trend-live-review.md) 和 [验证清单](plans/2026-11-29-launch-validation.md) 第三节。回测基线：248 条，+0.59R，随机入场 +0.10R；加密 +1.04R，美股 +0.22R。

### 2. 桌面版实时推送

- 已完成：#26 合并，桌面版遇到反向代理挡住 WebSocket 时会直接提示，并给出可复制的 nginx 配置。随下一次桌面版发版生效。
- 打包版真机还没测过“复制 nginx 配置”和真实代理故障下的提示。

### 3. 其他未验证项

- 下面几项的命令、要贴回的内容和判定标准都在 [上线验证清单](plans/2026-11-29-launch-validation.md)。
- **盘外坏价修复（v4.4）**：2026-11-30 用 7 天真实 K 线回放验证**通过**（盘外首发每标的每天约 0.81 条，坏价被挡住）。
- **逐笔层**：单笔冲涨跌影子功能 7 天实测无效，2026-11-30 决定下线（[方案](plans/2026-11-30-remove-tick-shadow.md)）。大单流向标签保留，但 QQQ 出现疑似重复推送的 $65M 成交，可能污染标签（[排查中](plans/2026-11-30-qqq-phantom-prints.md)）。进程 CPU 还没测准。
- **桌面安装包**没有代码签名，也没在真机上完整测过安装流程。代码签名：维护者 2026-11-30 选定 **A（暂不签名）**，放行步骤写在 `desktop/README.md`；有对外推广计划时再考虑 B（只签 Mac）。
- Discord、TradingView 没有在真实服务器 / 付费账号上测过。
- **CME 节假日（v4.5）**：2026-12-24 平安夜提前收盘时刻和 2027 年各停盘时刻是按往年规律暂定的（代码里标“待核对”），需要在节前按 CME 官方公告核对，平安夜请在 12 月 10 日前后核对。有出入时开一个只改 `sessions.py` 日历表的小 PR，不升规则版本。BZ 实际标的是 ICE，英国节假日没有单独处理。
- 升级旧配置的坑：V4 起 `l2_turnover_mult` 必须为 0（旧示例里是 3.0）。

## 进行中（开工时在这里登记，做完删掉）

| 助手 | 分支 | 在做什么 | 涉及文件 |
|---|---|---|---|
| Antigravity | `agy/remove-tick-shadow` | 下线单笔冲涨跌影子功能，[方案](plans/2026-11-30-remove-tick-shadow.md) | `ticks.py`、`tick_report.py`（删）、`cli.py`、`reporting.py`、`app.py`、`store.py`、`config.py`、`migrate.py`、配置示例、测试、README |
| Antigravity | `agy/trend-live-report-v2` | 趋势复核工具 v2，[方案](plans/2026-11-30-trend-live-report-v2.md) | `trend/live_review.py`、`cli.py`、测试、README |
| Antigravity（待开） | `agy/tick-deviant-filter` | QQQ 异常成交已确认，大单统计剔除偏离市价的成交，[报告和方案](plans/2026-11-30-qqq-phantom-prints.md)。等 `agy/remove-tick-shadow` 合并后再开 | `ticks.py`、`feeds/longbridge.py`、`app.py`（/status 一行）、测试 |
| 维护者 | — | VPS 上跑验证命令并贴回结果，[清单](plans/2026-11-29-launch-validation.md)；决定代码签名选项 | — |

## 参考资料

- 规则、命令、API：README。
- 历史设计方案是在仓库外写的，不公开。今后新的方案统一放在 `docs/plans/`（见 AGENTS.md 第 7 节）。
