# 下线逐笔层“单笔冲涨跌”影子功能

- 状态：**维护者已决定下线（2026-11-30）**，由 Antigravity 实现
- 依据：[上线验证清单](2026-11-29-launch-validation.md) 第二节，7 天真实数据
- 不影响推送：影子功能从来不推送，下线后推送内容不变，**不升 `RULE_MAJOR`**，golden 不应变化

## 为什么下线

7 天数据（`mm tick-report --days 7`）：

- 跳价 168 次，其中 124 次在美股盘外（本来就不做），市场接受 24，过入门门 4；
- 过入门门的 4 次，**之后一次 K 线推送都没有**（配对率 0%，转正要求 ≥ 70%）；
- K 线推送的 23 次急拉急跌，**逐笔一次都没有提前接受**（漏掉 100%）。

真实的异动是很多笔成交连续推上去的，单笔跳 1% 的情况很少，偶尔出现的多是坏价、错序成交（例如 QQQ 同一笔 $65,406,627 在一个多小时里反复出现，见 [QQQ 排查报告](2026-11-30-qqq-phantom-prints.md)）。这个判定方式抓不到想要的东西，继续跑只增加代码和 CPU 负担。维护者决定直接下线。

## 做法

### 删除

| 位置 | 删什么 |
|---|---|
| `market_monitor_v3/ticks.py` | `TickShadow`、跳价检测和接受判定（`on_trade` 里“单笔冲涨跌”整段、`out_shadows`、`drain()` 返回值里的 shadows）、`stats` 里的 `jumps` / `accepted` / `gate_pass`。模块文档字符串去掉第 3 项 |
| `market_monitor_v3/tick_report.py` | 整个文件 |
| `market_monitor_v3/cli.py` | `cmd_tick_report` 和 `tick-report` 子命令 |
| `market_monitor_v3/reporting.py` | 日报里的影子段（约 196–212 行） |
| `market_monitor_v3/app.py` | `/status` 里“单笔冲涨跌（影子）…”那一行（约 802 行）；`drain()` / `tick_save` 调用改成不带 shadows |
| `market_monitor_v3/store.py` | `tick_save` 的 shadows 参数、`tick_shadows()`、清理语句里的 `tick_shadow`；建表语句去掉 `tick_shadow`，启动时执行一次 `DROP TABLE IF EXISTS tick_shadow`（数据没有后续用途） |
| `market_monitor_v3/config.py` | `TicksCfg` 的 `shadow`、`jump_min_pct`、`jump_floor_mult`、`jump_notional_mult`、`accept_s`、`accept_min_trades`、`accept_retain` 和 `_shadow_only` 校验 |
| `deploy/config.example.toml` | 对应的配置项和注释 |
| 测试 | `tests/unit/test_ticks.py` 里影子相关用例删掉，大单 / 大单流向用例保留并全部通过 |

### 保留（不要动）

- 逐笔接入（Binance aggTrade、长桥逐笔）、`tick_1m` 分钟摘要、`tick_hist` 直方图；
- 大单门槛和**大单流向标签**（`big_*`、`flow_*` 配置、`engine.py` 里的 `flow_net` / `flow_ratio`、`render.flow_line`）。

### 旧配置兼容（必须）

`_M` 是 `extra="forbid"`，旧配置里的 `[ticks] shadow = true` 等 7 个键在删字段后会让服务**起不来**。两层保护：

1. `migrate.py` 加一次性迁移：删掉 `[ticks]` 下这 7 个键（`upgrade.sh` 会自动跑 `migrate-config`）；
2. `TicksCfg` 加 `model_validator(mode="before")`：遇到这 7 个键直接丢弃并记一条 warning（“已下线的配置项，忽略”），保证没跑迁移也能启动。保留一个版本后再删这段兼容代码（在注释里写明）。

两层都要有单元测试：带旧键的配置能加载；迁移后配置里没有这些键；其他 `[ticks]` 键原样保留。

### 文档

- README：功能概览第 28 行、逐笔层章节（约 284–287 行）、CLI 表 `tick-report` 一行，改为只描述大单流向。
- AGENTS.md 的目录说明和第 4 节版本历史由 Claude 在合并后同步。

## 验收

- `TMPDIR=/tmp NO_PROXY=127.0.0.1,localhost pytest -q` 全量通过，`ruff check .` 通过；
- **golden 无任何 diff**（影子功能不推送，有 diff 就是 bug）；
- 用带旧 `[ticks]` 键的配置跑 `monitor check-config` 能通过并打印 warning；
- `grep -rn "shadow\|tick_report\|jump_" market_monitor_v3` 只剩无关的命中（例如 K 线影线 wick 相关）。

## 边界

- 分支 `agy/remove-tick-shadow`，PR 链接本方案。
- 不改大单 / 大单流向的任何判定（那是 [QQQ 排查](2026-11-30-qqq-phantom-prints.md) 的事，等数据回来另开 PR）。
- 不升 `RULE_MAJOR`，不改版本号。
- `cli.py` 是热点文件，同时在做的 [趋势复核 v2](2026-11-30-trend-live-report-v2.md) 也会改它：只动 `tick-report` 相关的函数和注册行，合并时注意不要丢对方的改动。

## VPS 操作

合并后 `cd /opt/market-monitor && sudo bash deploy/upgrade.sh`。迁移会自动删掉旧配置键。
