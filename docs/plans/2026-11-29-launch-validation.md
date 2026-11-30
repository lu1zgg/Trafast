# 上线验证清单和判定标准（不涉及代码）

- 状态：**等维护者在 VPS 上跑命令、贴回结果**
- 对应 handoff：未完成 §1 的数据部分、§3「其他未验证项」
- 这份文档不需要 Antigravity 写代码。每一项写明：维护者跑什么、贴回什么、Claude 按什么标准下结论、结论会导向什么后续工作。

> 贴回结果前请自查：去掉服务器地址、域名、群 ID、token。

## 一、v4.4 盘外坏价修复：用最近一周真实 K 线复核

```bash
sudo mm replay --days 7 --show > /tmp/replay-v44.txt; tail -40 /tmp/replay-v44.txt
sudo mm status
```

贴回：`replay` 末尾的汇总（每个标的推送条数）、以及盘前 / 盘后 / 夜盘的推送条目全文。

判定标准：

| 结论 | 条件 | 后续 |
|---|---|---|
| 通过 | 美股盘外推送平均 ≤ 1 条 / 标的 / 天，且逐条看不到“单根坏价 + 下一根回去”的样子 | handoff 里把这一项标为已验证 |
| 需要调整 | 仍有坏价推送，或者真实的盘前大动（财报后跳空等）被挡掉 | Claude 拿样例出规则方案（v4.6），走正常改规则流程 |

另外看 `mm status` 里的 stat `outlier_late_bars`：一周内为 0 或个位数正常；很大说明长桥修订 K 线很频繁，需要单独排查。

## 二、逐笔层“单笔冲涨跌”：是否从影子模式转为推送

上线已满一周后：

```bash
sudo mm tick-report --days 7 --show
top -b -n 1 | grep -E "monitor|PID"
```

贴回：报告全文、`market-monitor` 进程的 CPU 和内存。

**转正的门槛（全部满足才建议转正）**：

1. 过入门门的跳价中，“之后有 K 线推送”的比例（matched / gate_pass）**≥ 70%**。低于这个值，提前推会多出很多 K 线本来不会推的消息，违背“只推被接受的位移”。
2. 配对上的信号，中位数**提前 ≥ 30 秒**。提前不到半分钟，带来的好处不值得增加的风险。
3. 没有 K 线推送的那部分（unmatched）**平均每天 ≤ 1 条**（所有标的合计）。
4. K 线推送的急拉急跌里，逐笔没有提前接受（missed）的比例 ≤ 50%，否则说明逐笔覆盖不全，转正收益有限。
5. 逐笔层开启后进程 CPU 平均 **< 30%**（单核）。

任何一条不满足：继续影子，再跑一周，或者 Claude 根据数据调整单笔判定条件后再观察。

满足后：Claude 出转正方案（去掉 `TicksCfg._shadow_only` 校验、推送文案、限流、`RULE_MAJOR` 提升、migrate 把旧配置保持影子并提示维护者手动开启），确认后再交给 Antigravity。**转正不在本期做。**

## 三、趋势监控：长桥 15m 历史和实盘效果

长桥 `history_15m` 是否补齐：

```bash
sudo journalctl -u market-monitor --since "-3 days" | grep -E "趋势|trend|history_15m" | tail -40
```

（发 `/trend` 看一下各标的状态，截图或文字都行。）

判定：所有美股标的都是“已就绪”，没有“预热中 / 数据不足”。有异常时贴出对应日志行，Claude 写排查报告。

实盘效果：等 `mm trend-live-report` 合并后（方案见 [2026-11-29-trend-live-review.md](2026-11-29-trend-live-review.md)），跑 `sudo mm trend-live-report --days 30 --show` 并贴回。判定标准写在那份方案里；不少于 30 条信号前只做观察，不改规则。

## 四、Discord 和 TradingView 转发

这两项不需要付费账号就能做最低限度的验证：

1. Discord：建一个私人测试服务器和频道，在后台“渠道”里加上，发一次测试消息，再等一条真实异动，看卡片样式和 Telegram 是否一致；回复 👍/👎 看反馈有没有记上。
2. TradingView：TV 免费账号不能用 webhook。可以先用 `curl` 往转发地址发一条和 TV 格式相同的 JSON（格式见 README 的 TradingView 章节），看转发卡片；真实 TV 告警等有付费账号时再测。

贴回：截图（打码频道名）和遇到的问题。

## 五、桌面安装包代码签名（需要维护者决定，暂不安排开发）

现状：Mac dmg 和 Windows 安装包都没签名。Mac 用户第一次打开要右键“打开”或在“隐私与安全性”里放行；Windows 会弹 SmartScreen 警告。

| 选项 | 成本 | 效果 |
|---|---|---|
| A. 保持不签名，README 写清楚放行步骤 | 0 | 用户第一次安装多两步，有一定劝退 |
| B. 只签 Mac（Apple Developer Program + notarize） | 每年 99 美元 | Mac 正常打开；CI 里要存证书和 App 专用密码（GitHub Secrets） |
| C. Mac + Windows（再买 OV / EV 代码签名证书，或用 Azure Trusted Signing） | 每年约 100–400 美元 | 两边都没有警告；EV 证书多为硬件令牌，CI 集成麻烦，Azure 方案对个人开发者有地区和身份限制 |

建议：用户量小的现阶段选 **A**，README 补放行截图；有对外推广计划时再选 B。选 B / C 后由 Claude 出 CI 签名方案（密钥只放 GitHub Secrets，Codex 重点审）。

**结论（2026-11-30）**：维护者选 A。`desktop/README.md` 已补上 macOS 15 及以后的放行步骤（右键打开不再有效，要到「隐私与安全性」点「仍要打开」）。

## 六、真机安装流程

在一台干净的 Mac 和一台 Windows 上，从 Release 下载安装 → 填服务器地址和 API 密钥 → 看到实时信号 → 收到一条系统通知 → 卸载。逐步记下卡住的地方，贴回后 Claude 汇总成问题清单交给 Antigravity。

## 结果回填

每一项有结论后，Claude 在 `docs/handoff.md` 的“未完成”里删掉或改写对应条目，并在本文件对应小节末尾写“结论（日期）”。
