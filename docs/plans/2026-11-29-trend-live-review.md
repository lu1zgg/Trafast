# 趋势监控：实盘信号复核工具 `mm trend-live-report`

- 状态：**方案待确认**（确认后由 Antigravity 实现）
- 对应 handoff：未完成 §1「趋势监控上线后的验证」
- 涉及：新增 CLI 子命令和一个纯函数模块；**不改趋势规则**

## 背景

趋势监控的回测结论是 248 条信号平均 +0.59R，随机入场 +0.10R（加密 +1.04R，美股 +0.22R）。上线后需要回答两个问题：

1. **实盘和回测是否一致**：同一时间窗口，线上状态机推出来的信号和 `trend-backtest` 在同一份 K 线上跑出来的信号是不是同一批？不一致说明线上数据有缺口（例如长桥 `history_15m` 没补齐）、或者重启 / 补数据的逻辑和回测不同。
2. **实盘效果**：线上真实推送的信号，按回测同样的指标（先到 +1R 的比例、按“趋势结束”离场的 R、24h 涨跌）算出来是多少，美股尤其要看。

现在只能靠 `/trend` 看当前状态，没有办法系统地做这两件事。数据其实都在库里：`trend_events`（形成 / 结束事件，`data` 里有 `entry_price`、`stop0`、`grade`、`quiet`）和 `trend_bars`（15m K 线）。

## 做法

### 1. 纯函数（新文件 `market_monitor_v3/trend/live_review.py`）

输入：某段时间的 `trend_events` 记录、同时段及之后的 `trend_bars`。输出两部分：

**A. 一致性对比**

- 用 `trend_bars` 在窗口内重跑一遍 `trend/backtest.py` 的 `run_symbol`（预热段从窗口前取，长度和回测一致）；
- 把线上 `formed` 事件和重跑得到的 `formed` 事件按（标的、方向、形成时间 ±1 根 15m）配对；
- 报告：两边都有 / 只在线上 / 只在重跑。只在一边的逐条列出（时间、标的、方向、等级、quiet 原因）。

**B. 实盘结果**

- 对线上**已推送**（`quiet` 为空）的 `formed` 事件，复用 `backtest.py` 里的 `_hit`、离场和 r24 计算，得到 `hit1`、`exit_r`、`r24`；
- 还没结束的趋势单独计数，按当前价格标成“进行中”，不计入平均；
- 按 加密 / 美股 / 大宗商品 分组，并附上回测基线（+0.59R / 加密 +1.04R / 美股 +0.22R）对照；
- 加 `--include-quiet`：把未推送的（追远、高潮量等）也算进去，和 `trend-backtest --include-quiet` 对应。

尽量复用 `backtest.py` 的函数，必要时把私有函数提成公共函数，**但不能改变它们的计算结果**（`trend-backtest` 的输出要保持完全一样）。

### 2. CLI（`market_monitor_v3/cli.py`）

```
monitor trend-live-report [--days 30] [symbols ...] [--include-quiet] [--show]
```

只读数据库，不需要网络，可以在服务器上 `sudo mm trend-live-report --days 30` 直接跑。`--show` 逐条列出信号和结果。输出全中文，格式参考 `trend-backtest`。

样例输出（示意）：

```
趋势实盘复核 2026-11-01 → 2026-11-30（30 天）
一致性：线上形成 18 条，重跑 19 条，配对 17；只在线上 1，只在重跑 2
  只在重跑  NVDA 涨  11-12 14:30 ET  A  （线上 11-12 当天 15m 缺 6 根）
实盘结果（已推送 15 条，进行中 2 条）
  全部  n=13  先到+1R 61.5%  平均 +0.48R  中位 +0.20R  24h +0.9%   回测 +0.59R
  加密  n=7   …                                                        回测 +1.04R
  美股  n=6   …                                                        回测 +0.22R
```

“只在一边”的条目尽量给出可能原因：窗口内该标的 15m K 线缺了几根（按交易时段算应有数量）。这一项能直接回答“长桥 `history_15m` 有没有补齐”。

### 3. 测试（`tests/unit/test_trend_live_review.py`）

- 用合成 15m K 线跑一遍状态机得到事件，作为“线上事件”写进临时库：一致性报告应全部配对；
- 删掉中间几根 K 线后再对比：出现“只在一边”，缺根数报对；
- 构造已知走势，验证 hit1 / exit_r 和直接调 `backtest.py` 得到的数一样；
- `trend-backtest` 原有测试不变（回归）。

## 取舍

- **不改趋势规则、不改 `RULE_MAJOR`**：这是观察工具。复核后如需改规则，另出方案并重跑回测。
- **不推送到群**：先在 CLI 里看。是否加进日报，等跑过一两个月再决定。
- **样本量**：一个月大约十几条信号，统计意义有限。报告里在 n < 30 时加一句“样本少，仅供参考”，不要据此改规则。

## 验收标准

- `pytest -q`、`ruff check .` 通过；`trend-backtest` 输出与改动前一致。
- 在有一段趋势历史的库上跑，能在几秒内出结果，内存不超过 `trend-backtest`。
- README 的 CLI 表格加上这个子命令。

## 边界（Antigravity 实现时）

- 改：新文件 `market_monitor_v3/trend/live_review.py`、`market_monitor_v3/cli.py`（加子命令）、`market_monitor_v3/trend/backtest.py`（只允许把需要复用的函数改成公共函数，不改计算）、新测试、README CLI 表。
- 不改：`trend/machine.py`、`trend/engine.py`、`store.py` 的表结构、任何规则阈值。
- 分支 `agy/trend-live-report`，PR 链接本方案。

## 维护者在 VPS 上要做的（工具合并后）

```bash
sudo bash deploy/upgrade.sh
sudo mm trend-live-report --days 30 --show
```

把输出贴回来，Claude 写复核结论并更新 handoff。

## 需要维护者决定

1. 子命令名用 `trend-live-report` 是否可以？
