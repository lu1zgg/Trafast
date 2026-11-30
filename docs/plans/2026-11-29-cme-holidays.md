# 大宗商品：内置 CME 节假日休市和提前收盘（规则 v4.5）

- 状态：**方案待确认**（确认后由 Antigravity 实现）
- 对应 handoff：未完成 §3「CME 节假日没有内置」
- 涉及规则核心：`sessions.py`、`config.py`（`RULE_MAJOR`）。实现期间不要并行开其他碰 `detector/episodes/engine/config` 的 PR

## 背景

`commodity_session()` 只按“美东周日 18:00 → 周五 17:00、每天 17:00–18:00 休市”划分 CMO / CMC，不认识节假日。CME 节假日那几天 Globex 全天不开或提前停盘，标的市场不更新，Binance TradFi 永续只在盘口漂，成交额和周末一样稀薄。当前代码把这些时段当成正常开市检测，周末小插针那类误报会在节假日重现，这正是 v4.3 设计 CMC 想挡掉的。

## 做法

### 1. 日历表（`market_monitor_v3/sessions.py`）

和 `NYSE_HOLIDAYS` 同样的写法，加两张表，覆盖 2026、2027：

```python
# CME Globex（金属 / 能源）休市：整天按 CMC 处理。
CME_CLOSED: set[date] = {...}
# 提前停盘：当天美东这个时刻起到 18:00 重新开盘前都按 CMC 处理。
CME_EARLY_HALT: dict[date, int] = {date(...): 13 * 60 + 30, ...}  # 分钟数（美东）
```

日期和时刻**必须按 CME Group 官方 Holiday Calendar 核对**，每一年在注释里写来源（页面名 + 核对日期，不贴私人链接）。大致规律，供核对时对照：

| 类型 | 节日 |
|---|---|
| 整天不开 | 元旦、耶稣受难日、圣诞 |
| 提前停盘（13:30 CT = **14:30 ET**，18:00 ET 照常开下一交易日；节日落在周五时为 12:00 CT = 13:00 ET 提前收盘） | 马丁路德金日、总统日、阵亡将士纪念日、六月节、独立日、劳动节、感恩节 |
| 提前收盘（感恩节次日 13:45 CT = 14:45 ET；平安夜 12:45 CT = 13:45 ET） | 感恩节次日、平安夜、除夕（视当年安排） |

> 更正（2026-11-29）：初稿把 CME 公布的 CT 时刻误写成 ET。CME 官方时刻都是美中时间，换算 ET = CT + 1h。实现（PR #28）已按 ET 换算。

BZ（布伦特）实际标的是 ICE，ICE 的节假日和 CME 有少量差别。**本期统一用 CME 表**，在注释里写明；以后如果 BZ 在英国节假日出问题再单独处理。

### 2. 判定（`commodity_session`）

```text
dt = 美东时间, d = 当前“日历日”
1. 原有规则判成 CMC → CMC
2. 属于 CME 交易日 D（18:00 以后算下一天，和 commodity_instance 一致）且 D ∈ CME_CLOSED → CMC
3. d ∈ CME_EARLY_HALT 且 分钟 ≥ 停盘时刻（且 < 18:00）→ CMC
4. 其他 → CMO
```

注意第 2 条要按 **CME 交易日** 判断：例如圣诞节是周五时，周四 18:00 之后到周五全天都不开；第 3 条按日历日。实现时把“交易日归属”抽成一个小函数，`commodity_instance` 一起用，避免两处不一致。

`commodity_session` 是模块级函数，被 `engine.py`、`app.py`、`replay.py`、`trend/engine.py`、`feeds/binance_spot.py` 调用，只改函数内部即可，**不改调用方**。`commodity_instance` 返回的时段前缀会随之变成 CMC，基线统计自然不会混入节假日数据。

### 3. 版本和文档

- `RULE_MAJOR = "v4.5"`，注释：`# v4.5：大宗商品按 CME 节假日休市 / 提前停盘`。
- README「大宗商品」规则说明：加一行“CME 节假日（整天休市、提前停盘）按休市处理，内置 2026–2027 年，之后每年更新”。
- AGENTS.md 第 4 节的版本历史和“大宗商品”小节、`docs/handoff.md`：去掉“CME 节假日没有内置”，加 v4.5 条目。（文档部分可以由 Claude 在实现合并后补，Antigravity 至少改 README。）
- 不需要 `migrate.py`：没有新增配置项。

### 4. 测试（新增 `tests/unit/test_cme_holidays.py`）

参考 `tests/unit/test_offhours_bad_prints.py` 的风格：

1. 2026-12-25（周五）：12-24 18:00 ET 起到 12-27 18:00 前全部 CMC；
2. 2026-11-26 感恩节：13:29 ET 是 CMO，13:30 ET 起 CMC，18:00 ET 起恢复 CMO；
3. 普通交易日（例如 2026-04-15）行为和改动前完全一样，包括 17:00–18:00 休市；
4. 2027 耶稣受难日（2027-03-26）全天 CMC；
5. `commodity_instance` 在节假日返回 `CMC:` 前缀，交易日归属和 `commodity_session` 一致；
6. 端到端：节假日内注入一个 1% 的大宗商品插针，不产生推送；同样的插针放在普通日照常推送。

Golden：合成行情是 2026-04-06 → 04-23，不含 CME 节假日（2026 耶稣受难日是 04-03），预期**只有规则版本字符串变化**，其他 diff 都是 bug。PR 里写明。

## 取舍

- **不读配置、不做在线日历**：Binance 没有提供标的市场的节假日接口，CME 官方页面不适合运行时抓取。内置表 + 每年更新最简单，和 NYSE 表一个做法。
- **不做 `extra_closed_days` 配置项**：一年就几天，内置表足够。如果维护者希望能临时加日期，再加配置项和迁移（见下方问题 2）。
- **提前停盘之后的时段算 CMC 而不是“稀薄 CMO”**：停盘后标的不更新，性质和周末一样。

## 验收标准

- 单元测试全部通过；`pytest -q`、`ruff check .` 通过；golden 只有版本号变化。
- `sudo mm check-config` 和启动消息里显示 `v4.5-…`。
- 上线后第一个 CME 节假日（2026-12-24 / 25），`/status` 中大宗商品显示休市，期间没有大宗商品推送。

## 边界（Antigravity 实现时）

- 改：`market_monitor_v3/sessions.py`、`market_monitor_v3/config.py`（只改 `RULE_MAJOR` 一行）、`tests/unit/test_cme_holidays.py`、`tests/golden/expected.json`（重新生成）、README。
- 不改：调用 `commodity_session` 的其他模块、阈值、档位表、版本号（`pyproject.toml` 等）。
- 分支 `agy/cme-holidays`，PR 链接本方案，写清 golden diff。

## 需要维护者决定

1. 规则版本升到 v4.5 是否同意？（建议同意：节假日时段的判定语义变了，回放对比时要能区分。）
2. 是否需要配置项让部署者临时追加休市日？（建议本期不做。）
