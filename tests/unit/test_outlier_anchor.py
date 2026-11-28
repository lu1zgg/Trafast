"""2026-11-27（黑五半天市）盘后误报回归：QQQ 推了“+7.1% 低位反弹 L3，起点 $607.04”，
真实 QQQ 整个下午都在 $649.5–650.4 之间。14:06 那根 1 分钟 K 线的收盘价是一笔 $607.04 的坏价，
15 分钟后它成了 15 分钟窗口的起点，价格只是“还在原地”，却被算成从 607 涨到 650。"""
import math

from market_monitor_v3.models import Bar
from tests.helpers import Harness, et_ts, flat_baselines, make_cfg

S = "QQQ.US"
P = 649.7
BAD = 607.04


def harness():
    cfg = make_cfg(stocks={"enabled": True, "symbols": [S]}, crypto={"symbols": ["BTCUSDT"]})
    h = Harness(cfg, flat_baselines({S: ["PRE", "REG", "POST", "ON"]}, 0.0004))
    h.engine.mutes.clear()
    return h


def test_late_revised_bad_bar_does_not_become_15m_anchor():
    """坏价是事后修订进 14:06 那根的（不经过检测），14:21 的 15 分钟窗口不能拿它当起点。"""
    h = harness()
    t = h.bars(S, et_ts(2026, 11, 27, 13, 40), [P] * 41, turnover=2e6)  # 13:40–14:20
    bad_ts = et_ts(2026, 11, 27, 14, 6)
    h.engine.on_bar(Bar(S, bad_ts, P, P, BAD, BAD, 1, 2e6, "", "t"), t + 30)
    h.bars(S, t, [650.02, 650.1], turnover=2e6)
    assert h.sends() == []
    assert h.engine.stats["outlier_late_bars"] == 1
    assert h.engine.hist[S].get(bad_ts).c == P


def test_bad_bar_already_in_history_is_not_used_as_anchor():
    """即使坏价已经在历史里（比如重启时从库里读回来），起点也用前后两根的价格。"""
    h = harness()
    start = et_ts(2026, 11, 27, 13, 40)
    closes = [P] * 26 + [BAD] + [P] * 14  # 14:06 是坏价
    h.engine.seed_history([Bar(S, start + 60 * i, c, c, c, c, 1, 2e6, "POST", "t") for i, c in enumerate(closes)])
    h.bars(S, start + 60 * len(closes), [650.02, 650.1], turnover=2e6)
    assert h.sends() == []
    assert not [d for d in h.decisions if d.outcome == "pushed"]


def test_live_bad_bar_rejected_and_return_not_a_rebound():
    h = harness()
    t = h.bars(S, et_ts(2026, 11, 27, 13, 40), [P] * 26, turnover=2e6)
    h.bars(S, t, [BAD] + [P] * 15 + [650.02], turnover=2e6)
    assert h.sends() == []
    assert h.outcomes() == ["rejected"]


def test_real_drop_that_holds_is_still_reported():
    """真的跌下去并站住（不是孤立的一根）：照常推送。"""
    h = harness()
    t = h.bars(S, et_ts(2026, 11, 27, 13, 40), [P] * 26, turnover=2e6)
    h.bars(S, t, [630.0, 629.5, 629.8, 629.6], turnover=2e6)
    pushed = [d for d in h.decisions if d.outcome == "pushed"]
    assert len(pushed) == 1 and pushed[0].d < 0


def test_real_move_after_one_bar_wick_measured_from_true_price():
    """插针之后真的涨了：照样报，但位移从插针前后的真实价格算，不从针尖算。"""
    h = harness()
    t = h.bars(S, et_ts(2026, 11, 27, 13, 40), [P] * 26, turnover=2e6)
    h.bars(S, t, [BAD, P] + [P] * 8 + [655.0, 660.0, 665.0, 668.0, 669.0, 670.0, 670.5], turnover=2e6)
    pushed = [d for d in h.decisions if d.outcome == "pushed"]
    assert pushed and all(d.d > 0 for d in pushed)
    assert all(abs(d.d) < math.log(671 / P) for d in pushed)
