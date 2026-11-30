"""v4.6 B：加密货币大插针提醒（不要求站稳、不进 episodes 状态机、复用方案 A 上下文行）。"""
from __future__ import annotations

import math

import pytest

from market_monitor_v3.baseline import Baselines
from market_monitor_v3.bot import run_command
from market_monitor_v3.config import RULE_MAJOR, Params
from market_monitor_v3.models import Bar
from market_monitor_v3.notifiers.discord import html_to_markdown
from market_monitor_v3.patterns import PATTERN_LABELS, PATTERN_NAMES, PATTERNS, parse_pattern
from market_monitor_v3.render import to_plain
from market_monitor_v3.replay import key_market
from market_monitor_v3.store import Store
from market_monitor_v3.trend.engine import TrendCtx
from market_monitor_v3.trend.levels import Zone
from tests.helpers import Harness, et_ts, flat_baselines, make_cfg, utc_ts

T0 = utc_ts(2026, 11, 24, 3, 0)  # 周二 UTC，加密工作日 CWD
BTC = "BTCUSDT"
ETH = "ETHUSDT"
SOL = "SOLUSDT"


def _zone(lo: float, hi: float) -> Zone:
    z = Zone(lo, hi, 3.0, 2, {"4h"})
    z.score = 4.0
    return z


def _feed(
    h: Harness,
    sym: str,
    ts: int,
    o: float,
    hi: float,
    lo: float,
    c: float,
    turnover: float = 3e6,
    ticks: tuple[int, ...] = (3, 10, 30),
) -> None:
    now = ts + 61
    h.engine.on_bar(Bar(sym, ts, o, hi, lo, c, turnover / c, turnover, "", "t"), now)
    for dt in ticks:
        h.engine.on_tick(now + dt)
    h.collect()


def _feed_wick_3m(
    h: Harness,
    sym: str,
    t: int,
    p0: float,
    extreme: float,
    c_end: float,
    turnovers: tuple[float, float, float] = (3e6, 3e6, 3e6),
) -> int:
    """构造 3 根 1 分钟 K 线的大插针：第 1 根开盘 p0，第 2 根探出 extreme（收盘仅收回 45% < 60%），第 3 根收于 c_end。"""
    delta = extreme - p0
    c0 = p0 + 0.25 * delta
    c1 = extreme - 0.45 * delta  # 仅收回 45%，确保不会在第 2 根提前触发
    if delta < 0:
        _feed(h, sym, t, p0, p0, c0, c0, turnover=turnovers[0])
        _feed(h, sym, t + 60, c0, c0, extreme, c1, turnover=turnovers[1])
        _feed(h, sym, t + 120, c1, max(c1, c_end), min(c1, c_end), c_end, turnover=turnovers[2])
    else:
        _feed(h, sym, t, p0, c0, p0, c0, turnover=turnovers[0])
        _feed(h, sym, t + 60, c0, extreme, c0, c1, turnover=turnovers[1])
        _feed(h, sym, t + 120, c1, max(c1, c_end), min(c1, c_end), c_end, turnover=turnovers[2])
    return t + 180


# ---- 1. 构造的 3 分钟插针能推（向下 / 向上、L2 / L3、标的系数、卡片样式与上下文行） ----
def test_crypto_down_wick_3m_pushed_with_context_and_signal():
    h = Harness()
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=-1, trend_4h=-1, active=-1, res=_zone(61000.0, 61200.0), sup=_zone(59000.0, 59200.0)
    )
    t = h.seed(BTC, T0, 60000.0, turnover=1e6)
    # 起点 60000，最低 59148（-1.42%），第 3 根收于 59880（收回 85.9%），3 分钟成交额 18.3M = 6.1 × 3M
    _feed_wick_3m(h, BTC, t, 60000.0, 59148.0, 59880.0, turnovers=(6.1e6, 6.1e6, 6.1e6))

    sends = h.sends()
    assert len(sends) == 1
    assert sends[0].key.startswith("w")
    assert key_market(sends[0].key) == "CRYPTO"
    assert sends[0].level == "L2"
    assert sends[0].direction == -1

    text = to_plain(sends[0].text)
    lines = text.splitlines()
    assert lines[0] == "⚡ BTC 插针 -1.42% 后收回｜L2 插针"
    assert lines[1] == "最低 $59,148.00（3 分钟内）→ 现价 $59,880.00，收回 86%"
    assert lines[2] == "3 分钟成交额 $18.30M｜该时段常态的 6.1 倍"
    assert lines[3] == "📉 顺 1h 下跌趋势｜下方支撑 $59,000.00–59,200.00（距 1.1%）"

    # Discord Markdown 保留关键内容
    md = html_to_markdown(sends[0].text)
    assert "⚡ **BTC** 插针 **-1.42%** 后收回｜L2 插针" in md
    assert "📉 顺 1h 下跌趋势｜下方支撑 $59,000.00–59,200.00（距 1.1%）" in md

    # SignalEvent（kind=open，只加字段）
    assert len(h.signals) == 1
    sig = h.signals[0]
    assert sig.kind == "open"
    assert sig.pattern == "wick"
    assert sig.level == "L2"
    assert sig.direction == -1
    assert sig.k == 3
    assert sig.anchor == 60000.0
    assert sig.price == 59880.0
    assert sig.move == pytest.approx(abs(math.log(59148.0 / 60000.0)))
    assert sig.retained is None
    assert sig.rule_version.startswith("v4.6-")
    assert "with_trend" in sig.tags
    assert sig.reason["wick_extreme"] == 59148.0
    assert sig.reason["wick_retrace"] == pytest.approx((59880.0 - 59148.0) / (60000.0 - 59148.0), abs=1e-4)
    assert sig.reason["wick_turnover"] == pytest.approx(18.3e6)
    assert sig.reason["wick_turnover_ratio"] == pytest.approx(6.1)
    assert sig.reason["trend_1h"] == -1
    assert sig.reason["ctx_lvl_lo"] == 59000.0
    assert sig.reason["ctx_lvl_hi"] == 59200.0


def test_crypto_up_wick_and_l3_level_and_multipliers():
    # BTC 1.0% / L3 1.5%；ETH 1.2% / L3 1.8%；SOL 1.4% / L3 2.1%
    h = Harness()
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=-1, trend_4h=1, active=-1, res=_zone(101.2, 101.5), sup=_zone(98.0, 98.5)
    )
    t = h.seed(BTC, T0, 100.0, turnover=1e6)
    # 向上插针 +1.6%（≥ 1.0% × 1.5 → L3），收回 80%（101.6 → 100.32）
    _feed_wick_3m(h, BTC, t, 100.0, 101.6, 100.32, turnovers=(3e6, 3e6, 3e6))

    assert len(h.sends()) == 1
    assert h.sends()[0].level == "L3"
    text = to_plain(h.sends()[0].text)
    assert "⚡ BTC 插针 +1.60% 后收回｜L3 插针" in text
    assert "最高 $101.60（3 分钟内）→ 现价 $100.32，收回 80%" in text
    assert "📉 1h 下跌趋势中的反抽（4h 向上）｜上方压力 $101.20–101.50（距 0.9%）" in text
    assert "counter_trend" in h.signals[0].tags

    # ETH 系数 1.2：1.15% 不触发（< 1.2%），1.25% 触发 L2，1.80% 触发 L3（含浮点边界）
    h_eth = Harness()
    t = h_eth.seed(ETH, T0, 100.0, turnover=1e6)
    t = _feed_wick_3m(h_eth, ETH, t, 100.0, 98.85, 99.85)  # -1.15% < 1.2%
    assert h_eth.sends() == []

    h_eth2 = Harness()
    t = h_eth2.seed(ETH, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_eth2, ETH, t, 100.0, 98.2, 99.8)  # 恰好 -1.80% = 1.2% × 1.5 → L3
    assert len(h_eth2.sends()) == 1 and h_eth2.sends()[0].level == "L3"

    # SOL 系数 1.4：1.35% 不触发，2.10% 触发 L3（含浮点边界）
    h_sol = Harness()
    t = h_sol.seed(SOL, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_sol, SOL, t, 100.0, 98.65, 99.85)  # -1.35% < 1.4%
    assert h_sol.sends() == []

    h_sol2 = Harness()
    t = h_sol2.seed(SOL, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_sol2, SOL, t, 100.0, 97.9, 99.8)  # 恰好 -2.10% = 1.4% × 1.5 → L3
    assert len(h_sol2.sends()) == 1 and h_sol2.sends()[0].level == "L3"


def test_exact_60pct_retrace_pushes_and_below_60pct_does_not():
    # 刚好收回 60%（99.0 → 99.6，浮点 99.6-99.0 略小于 0.6）：应能触发
    h_ok = Harness()
    t = h_ok.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_ok, BTC, t, 100.0, 99.0, 99.6, turnovers=(2e6, 2e6, 2e6))
    assert len(h_ok.sends()) == 1
    assert h_ok.signals[0].pattern == "wick"

    # 收回不到 60%（仅收回 55%：98.5 → 99.325）：插针不推（交给普通异动处理）
    h_low = Harness()
    t = h_low.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_low, BTC, t, 100.0, 98.5, 99.325, turnovers=(3e6, 3e6, 3e6))
    assert not any(s.pattern == "wick" for s in h_low.signals)


# ---- 2. 成交额不足 / 基线缺失不推 ----
def test_insufficient_turnover_or_missing_baseline_does_not_push():
    # 3 分钟中位数 = 3M，需要 ≥ 6M；给 5.5M 不推
    h = Harness()
    t = h.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h, BTC, t, 100.0, 98.5, 99.8, turnovers=(1.8e6, 1.9e6, 1.8e6))
    assert h.sends() == []
    assert h.signals == []

    # 刚好 2.0 倍（6.0M）：能推
    h2 = Harness()
    t = h2.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h2, BTC, t, 100.0, 98.5, 99.8, turnovers=(2e6, 2e6, 2e6))
    assert len(h2.sends()) == 1 and h2.signals[0].pattern == "wick"

    # 基线没有成交额中位数：不推
    h3 = Harness(baselines=Baselines())
    t = h3.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h3, BTC, t, 100.0, 98.5, 99.8, turnovers=(50e6, 50e6, 50e6))
    assert not any(s.pattern == "wick" for s in h3.signals)


# ---- 3. 同标的 15 分钟内去重 ----
def test_same_symbol_15m_dedup_and_rearms_after_15m():
    h = Harness()
    t = h.seed(BTC, T0, 100.0, turnover=1e6)
    # 第 1 次插针：在 t + 120 收盘（close_ts = t + 180）触发
    t = _feed_wick_3m(h, BTC, t, 100.0, 98.5, 99.8, turnovers=(3e6, 3e6, 3e6))
    assert len(h.sends()) == 1

    # 过了 10 分钟（仍在 15 分钟去重窗口内）再来一次更猛的反向插针：不推
    for i in range(7):
        _feed(h, BTC, t + 60 * i, 99.8, 99.8, 99.8, 99.8, turnover=1e6)
    t_mid = t + 60 * 7
    t_mid = _feed_wick_3m(h, BTC, t_mid, 99.8, 101.8, 99.9, turnovers=(4e6, 4e6, 4e6))
    assert len([s for s in h.signals if s.pattern == "wick"]) == 1

    # 补平到距离第 1 次触发满 15 分钟（第 1 次在 T_first = T0+30m+120，第 2 次在 T_first + 900）
    first_close = h.signals[0].ts
    while t_mid + 180 < first_close + 15 * 60:
        _feed(h, BTC, t_mid, 99.9, 99.9, 99.9, 99.9, turnover=1e6)
        t_mid += 60
    _feed_wick_3m(h, BTC, t_mid, 99.9, 98.3, 99.7, turnovers=(4e6, 4e6, 4e6))
    wick_sigs = [s for s in h.signals if s.pattern == "wick"]
    assert len(wick_sigs) == 2


# ---- 4. BTC、ETH 同时插针走现有联动合并成一条 ----
def test_btc_and_eth_simultaneous_wicks_merge_into_one_message():
    h = Harness()
    t = h.seed(BTC, T0, 60000.0, turnover=1e6)
    h.seed(ETH, T0, 3200.0, turnover=1e6)

    # 3 分钟同步向下插针（BTC -1.4%，ETH -1.6%），同分钟收盘
    bars_by_min = [
        (
            Bar(BTC, t, 60000.0, 60000.0, 59500.0, 59900.0, 50, 3e6, "", "t"),
            Bar(ETH, t, 3200.0, 3200.0, 3170.0, 3195.0, 900, 3e6, "", "t"),
        ),
        (
            Bar(BTC, t + 60, 59900.0, 59900.0, 59160.0, 59850.0, 60, 4e6, "", "t"),
            Bar(ETH, t + 60, 3195.0, 3195.0, 3148.8, 3190.0, 1200, 4e6, "", "t"),
        ),
        (
            Bar(BTC, t + 120, 59850.0, 59920.0, 59820.0, 59900.0, 50, 3e6, "", "t"),
            Bar(ETH, t + 120, 3190.0, 3196.0, 3185.0, 3192.0, 900, 3e6, "", "t"),
        ),
    ]
    for b_btc, b_eth in bars_by_min:
        now = b_btc.ts + 61
        h.engine.on_bar(b_btc, now)
        h.engine.on_bar(b_eth, now)
        for dt in (3, 10, 30):
            h.engine.on_tick(now + dt)
        h.collect()

    sends = h.sends()
    assert len(sends) == 1
    text = to_plain(sends[0].text)
    assert "BTC" in text and "ETH" in text and "同时异动（1）" in text
    assert text.count("插针") >= 4  # 两个标的各自有插针标题
    assert len(h.signals) == 2
    assert {s.symbol for s in h.signals} == {BTC, ETH}


def test_three_crypto_wicks_get_group_linkage_title():
    h = Harness()
    t = h.seed(BTC, T0, 100.0, turnover=1e6)
    h.seed(ETH, T0, 100.0, turnover=1e6)
    h.seed(SOL, T0, 100.0, turnover=1e6)

    for i, (btc_l, eth_l, sol_l, c) in enumerate(
        [(99.5, 99.4, 99.3, 99.85), (98.7, 98.5, 98.3, 99.85), (99.8, 99.8, 99.8, 99.9)]
    ):
        ts = t + 60 * i
        now = ts + 61
        for sym, lo in ((BTC, btc_l), (ETH, eth_l), (SOL, sol_l)):
            o = 100.0 if i == 0 else 99.85
            h.engine.on_bar(Bar(sym, ts, o, max(o, c), lo, c, 3e4, 3e6, "", "t"), now)
        for dt in (3, 10, 30):
            h.engine.on_tick(now + dt)
        h.collect()

    sends = h.sends()
    assert len(sends) == 1
    first_line = to_plain(sends[0].text).splitlines()[0]
    assert first_line == "⚡ 加密板块联动向下插针（3 只）"


# ---- 5. 美股默认不触发；wick_alert=false 关闭；配置可加 CMDTY（休市 CMC 不触发） ----
def test_us_stocks_do_not_trigger_wick_by_default():
    cfg = make_cfg(stocks={"enabled": True, "symbols": ["NVDA.US"]}, crypto={"enabled": False})
    bl = flat_baselines({"NVDA.US": ["PRE", "REG", "POST", "ON"]}, 0.0006, turnover_median=1e6)
    h = Harness(cfg, baselines=bl)
    t = h.seed("NVDA.US", et_ts(2026, 11, 24, 10, 0), 100.0, turnover=1e6)
    # 盘中单根大插针（收盘仅 -0.2%，不触发普通异动；默认 wick_markets 不含 US，也不触发插针）
    _feed(h, "NVDA.US", t, 100.0, 100.0, 98.0, 99.8, turnover=8e6)
    assert not any(s.pattern == "wick" for s in h.signals)
    assert h.sends() == []


def test_wick_alert_can_be_disabled_or_enabled_for_cmdty():
    # wick_alert = False 关闭
    cfg_off = make_cfg(stocks={"enabled": False}, rules={"wick_alert": False})
    h_off = Harness(cfg_off)
    t = h_off.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_off, BTC, t, 100.0, 98.2, 99.8, turnovers=(4e6, 4e6, 4e6))
    assert h_off.sends() == []

    # 配置 wick_markets 加入 CMDTY：开市 CMO 触发，休市 CMC 不触发
    cfg_cm = make_cfg(
        stocks={"enabled": False},
        crypto={"enabled": False},
        commodities={"enabled": True, "symbols": ["XAUUSDT"]},
        rules={"wick_markets": ["CRYPTO", "CMDTY"]},
    )
    bl_cm = flat_baselines({"XAUUSDT": ["CMO"]}, 0.0004, turnover_median=1e6)
    h_cm = Harness(cfg_cm, baselines=bl_cm)
    # 周二美东 10:00（CMO 开市）：单根下探 -1.23% 后收回 88%（收盘仅 -0.15%，不触普通异动）
    t_open = h_cm.seed("XAUUSDT", et_ts(2026, 11, 24, 10, 0), 2600.0, turnover=1e6)
    _feed(h_cm, "XAUUSDT", t_open, 2600.0, 2600.0, 2568.0, 2596.0, turnover=6e6)
    assert len(h_cm.sends()) == 1
    assert h_cm.sends()[0].key.startswith("w")
    assert key_market(h_cm.sends()[0].key) == "CMDTY"
    assert h_cm.signals[0].pattern == "wick"

    # 周六（CMC 休市）：即使价格剧烈插针也不触发
    h_closed = Harness(cfg_cm, baselines=bl_cm)
    t_sat = h_closed.seed("XAUUSDT", et_ts(2026, 11, 28, 12, 0), 2600.0, turnover=1e6)
    _feed(h_closed, "XAUUSDT", t_sat, 2600.0, 2600.0, 2550.0, 2596.0, turnover=8e6)
    assert h_closed.sends() == []


# ---- 6. /types 可关掉 & /mute 静音生效 ----
async def test_types_command_and_type_off_and_mute_block_wick():
    assert "wick" in PATTERNS
    assert PATTERN_LABELS["wick"] == "插针"
    assert PATTERN_NAMES["wick"] == ("向上插针", "向下插针")
    for alias in ("wick", "插针", "向上插针", "向下插针", "上插针", "下插针"):
        assert parse_pattern(alias) == "wick"

    class Hooks:
        def __init__(self):
            self.off: dict[str, list[str]] = {}

        def types_text(self):
            return "ok"

        def resolve_target(self, s):
            return {"BTC": BTC, "加密": "group:加密"}.get(s)

        async def set_type(self, target, pattern, off):
            cur = set(self.off.get(target, ()))
            (cur.add if off else cur.discard)(pattern)
            self.off[target] = sorted(cur)

    hk = Hooks()
    res = await run_command(hk, "types", ["off", "插针"], 1, "u", set())
    assert "已关闭全部标的的「插针」" in res and hk.off == {"*": ["wick"]}

    # 引擎关闭插针类型：不推送并记 L0 type_off
    h = Harness()
    h.engine.types_off = {"*": ["wick"]}
    t = h.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h, BTC, t, 100.0, 98.5, 99.8, turnovers=(3e6, 3e6, 3e6))
    assert h.sends() == [] and "type_off" in h.outcomes()

    # 按分组关闭（加密）同样生效
    h_grp = Harness()
    h_grp.engine.types_off = {"group:加密": ["wick"]}
    t = h_grp.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_grp, BTC, t, 100.0, 98.5, 99.8, turnovers=(3e6, 3e6, 3e6))
    assert h_grp.sends() == [] and "type_off" in h_grp.outcomes()

    # 静音时不推送并记 muted
    h_mute = Harness()
    h_mute.engine.mutes[BTC] = 1e12
    t = h_mute.seed(BTC, T0, 100.0, turnover=1e6)
    _feed_wick_3m(h_mute, BTC, t, 100.0, 98.5, 99.8, turnovers=(3e6, 3e6, 3e6))
    assert h_mute.sends() == [] and "muted" in h_mute.outcomes()


# ---- 7. 独立跟踪：不进 episodes 状态机，不影响冷却 / 回吐 / wick_return / 重启恢复 ----
async def test_wick_isolated_from_episodes_and_persisted_for_api_and_feedback(tmp_path):
    cfg = make_cfg(stocks={"enabled": False}, general={"state_dir": str(tmp_path)})
    h = Harness(cfg)
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=1, trend_4h=1, active=1, res=_zone(101.5, 102.0), sup=_zone(98.0, 98.5)
    )
    t = h.seed(BTC, T0, 100.0, turnover=1e6)
    # 单根大插针（收盘仅 -0.1%，不触发普通候选，只触发大插针提醒）
    _feed(h, BTC, t, 100.0, 100.0, 98.5, 99.9, turnover=6e6)
    t += 60
    assert len(h.sends()) == 1
    assert h.signals[0].pattern == "wick"
    # 不进 episodes 状态机：无进行中事件、idle 为 True、无冷却、无 wick_return 保护
    assert h.engine.episodes.active() == []
    assert h.engine.episodes.idle(BTC)
    tr = h.engine.episodes.tracker(BTC)
    assert tr.cooldown_until == 0.0 and tr.guard_until == 0

    # 紧接着出现真实的站稳异动（前 10 分钟刚经历 1.5% 振幅，会被归类为 spike，需额外确认 2 根）：不被大插针阻塞
    h.bars(BTC, t, [99.1, 99.05, 99.05, 99.05])
    assert len(h.sends()) == 2
    assert h.signals[-1].pattern != "wick" and h.signals[-1].kind == "open"

    # 若普通候选被拒绝并设了 wick_return 保护，同期大插针推送不会覆盖或清除该保护
    h_guard = Harness(cfg)
    tg = h_guard.seed(BTC, T0, 100.0, turnover=1e6)
    _feed(h_guard, BTC, tg, 100.0, 100.0, 99.2, 99.2, turnover=4e6)  # 触发普通下跌待确认（L2）
    _feed(h_guard, BTC, tg + 60, 99.2, 99.9, 98.5, 99.9, turnover=4e6)  # 下一根收回 → 普通候选 rejected + 设 guard，同时触发大插针
    tr_g = h_guard.engine.episodes.tracker(BTC)
    assert tr_g.guard_until > 0 and tr_g.guard_dir == -1
    assert any(s.pattern == "wick" for s in h_guard.signals)
    assert "rejected" in h_guard.outcomes()

    # 落库验证：SignalEvent 经 /api/v1 返回、桌面反馈 episode_root 可查、重启 active_episodes 不含插针
    h2 = Harness(cfg)
    h2.engine.trend_of = h.engine.trend_of
    h2.collect = lambda: None  # 留在 sink 里统一落库
    t2 = h2.seed(BTC, T0, 100.0, turnover=1e6)
    _feed(h2, BTC, t2, 100.0, 100.0, 98.5, 99.9, turnover=6e6)

    store = Store(tmp_path / "m.db")
    await store.open()
    try:
        await store.call(Store.apply_effects, h2.sink.drain())
        items = await store.call(Store.api_signals, 0, 10)
        assert len(items) == 1
        assert items[0]["pattern"] == "wick" and items[0]["kind"] == "open"
        assert items[0]["reason"]["wick_extreme"] == 98.5
        assert items[0]["reason"]["trend_1h"] == 1
        # 重启恢复：插针不是 active episode
        assert await store.call(Store.active_episodes) == []
        # 桌面反馈：仍能通过 episode_id 找到 root_key
        root = await store.call(Store.episode_root, items[0]["episode_id"])
        assert root is not None and root.startswith("w")
    finally:
        await store.close()


def test_rule_major_and_wick_config_affects_rule_version():
    assert RULE_MAJOR == "v4.6"
    a = Params(make_cfg()).rule_version
    b = Params(make_cfg(rules={"wick_alert": False})).rule_version
    c = Params(make_cfg(rules={"wick_min_pct": 1.5})).rule_version
    d = Params(make_cfg(rules={"wick_markets": ["CRYPTO", "CMDTY"]})).rule_version
    assert len({a, b, c, d}) == 4
    assert a.startswith("v4.6-灵敏-")
