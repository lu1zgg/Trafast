# 排查报告：QQQ 重复出现的 $65,406,627 单笔成交

- 状态：**排查中，等维护者在 VPS 上跑诊断命令**（2026-11-30）
- 关注点：这类成交会不会污染正在推送的**大单流向标签**（`5 分钟大单净买入 / 净卖出`）

## 现象

`mm tick-report --days 7 --show`（时间是服务器本地时间 CST，下面换算成美东）：

| CST | 美东 | 跳幅 | 结果 |
|---|---|---|---|
| 11-27 23:36:22 | 10:36 | -1.57% | rejected |
| 11-27 23:50:18 | 10:50 | -1.72% | rejected |
| 11-28 00:04:33 | 11:04 | -1.78% | rejected |
| 11-28 00:20:56 | 11:20 | -1.72% | **accepted**（保留 86%） |
| 11-28 00:32:21 | 11:32 | -1.79% | rejected |
| 11-28 00:36:49 | 11:36 | -2.00% | rejected |
| 11-28 00:55:05 | 11:55 | -2.21% | rejected |
| 11-28 00:59:57 | 11:59 | -1.96% | rejected |

8 次的单笔成交额**完全相同**：$65,406,627，都在 11-27（感恩节次日，半日市）的**正常盘**里，价格比当时市价低约 2%。跳幅每次不同，是因为市价在变，而这笔成交的价格和数量一直不变。

## 判断

同一价格、同一数量、隔十几分钟反复出现，又明显偏离市价，几乎可以肯定**不是真实的新成交**，而是同一笔成交被反复推送，或者是带特殊成交条件的报告。常见的有：盘后补报的大宗交易、错序成交（out-of-sequence）、按衍生价格成交（derivatively priced）、ETF 申赎相关的报告。长桥逐笔里带有 `trade_type`（成交条件代码），但目前代码只过滤了 `P`（前一交易日参考价）和 `W`（均价成交）（`feeds/longbridge.py` 第 32 行），其余全部照收。

## 影响

逐笔层的**大单流向**是线上在用的功能（v4.1 起）：

- 单笔成交额 ≥ 近 20 个同类时段 99 分位就算大单，按长桥给的方向（Up / Down）计入主动买 / 主动卖（`ticks.py` 约 282 行）；
- 5 分钟大单净额相对常态 ≥ 3 倍、且和价格异动同向时，推送卡片会加一行“大单净卖出 $X｜常态的 N 倍”。

如果这 8 笔被长桥标成 Down（价格在市价下方，可能性不小），QQQ 每次大约会多算 $65M 的“主动卖出大单”，足以让那段时间任何 QQQ 下跌推送都带上“大单净卖出”，而且倍数被严重夸大。这条标签只是“证据”，不触发推送、不升级别，所以**不会多推或漏推**，但会误导读卡片的人。

另外它们会进单笔成交额直方图，抬高 QQQ 的大单门槛，影响很小。

## 需要的数据（请在 VPS 上跑）

```bash
# 1. 那段时间 QQQ 每分钟的大单记录：$65M 有没有被算进大单买 / 卖
sudo /opt/market-monitor/.venv/bin/python -c "
import sqlite3; c=sqlite3.connect('file:/var/lib/market-monitor/monitor.db?mode=ro', uri=True)
for r in c.execute(\"select datetime(ts,'unixepoch'), session, n, big_n, round(big_buy), round(big_sell) from tick_1m where symbol='QQQ.US' and ts between strftime('%s','2026-11-27 15:30:00') and strftime('%s','2026-11-27 17:05:00') and big_n>0\"): print(r)
"

# 2. 最近 14 天带大单流向标签的推送（看是否有单笔 $65M 级别撑起来的标签）
sudo /opt/market-monitor/.venv/bin/python -c "
import sqlite3; c=sqlite3.connect('file:/var/lib/market-monitor/monitor.db?mode=ro', uri=True)
for r in c.execute(\"select datetime(ts,'unixepoch'), symbol, json_extract(data,'$.tags'), round(json_extract(data,'$.reason.flow_net')), round(json_extract(data,'$.reason.flow_ratio'),1) from signals where kind='open' and (data like '%big_buy%' or data like '%big_sell%') and ts > strftime('%s','now','-14 days') order by ts\"): print(r)
"
```

（第 1 条的时间是 UTC：美东 10:30–12:05 = UTC 15:30–17:05。）

## 修复候选（等数据确认后选，再由 Antigravity 实现）

1. **大单统计排除偏离市价的成交**（推荐，不依赖成交条件代码）：单笔价格偏离最近 30 秒成交均价超过 `max(0.5%, 该时段 1 分钟地板)` 的，不计入大单买卖额和直方图。真实的大单会推动价格、紧挨着市价成交，偏离很远的多半是补报或特殊条件成交。
2. **按成交条件过滤**：先加诊断（大单成交时把 `trade_type` 记进日志，或者给 `lb-check` 加 `--trades` 打印一段时间内的成交条件分布），确认这类成交的代码后扩充 `SKIP_TRADE_TYPES`。
3. 两者都做：1 兜底，2 精确。

这两种修法都只影响大单流向标签，**不影响触发和级别**，不需要升 `RULE_MAJOR`。

## 和下线影子功能的关系

单笔冲涨跌影子功能已决定下线（[方案](2026-11-30-remove-tick-shadow.md)）。修复候选 1 不复用影子功能的跳价检测，单独在大单统计里判断偏离，两件事互不依赖。下线 PR 先合，修复 PR 在它之后开，避免同时改 `ticks.py`。
