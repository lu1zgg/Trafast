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


# ---- 盘前盘后零星坏价（11-27 STX 盘后：十几分钟才一笔成交，一笔 ±0.8% 就推了 L1） ----
N = "NVDA.US"


def h2():
    cfg = make_cfg(stocks={"enabled": True, "symbols": [N]}, crypto={"symbols": ["BTCUSDT"]})
    h = Harness(cfg, flat_baselines({N: ["PRE", "REG", "POST", "ON"]}, 0.0004, turnover_median=5e5))
    h.engine.mutes.clear()
    return h


def gap(h, ts):
    """ts 这一分钟没有成交：引擎自己补平 K 线。"""
    h.engine.on_tick(ts + 60 + 10)
    h.collect()


def test_bad_print_followed_by_quiet_minute_not_confirmed():
    """坏价之后一分钟没成交，补的平 K 线抄的是坏价，不能当“站稳”。"""
    for start in ((8, 0), (17, 0)):
        h = h2()
        t = h.bars(N, et_ts(2026, 11, 24, *start), [180.0] * 20, turnover=5e5)
        h.bar(N, t, 171.0, turnover=5e5)
        gap(h, t + 60)
        h.bars(N, t + 120, [180.0, 180.1, 180.0], turnover=5e5)
        assert h.sends() == [], start


def test_sparse_odd_lot_prints_after_hours_not_pushed():
    """每隔十来分钟一笔零股、来回 ±0.8%，紧接着同价再来一笔：没有量，不是异动。"""
    h = h2()
    t = h.bars(N, et_ts(2026, 11, 24, 16, 0), [180.0] * 20, turnover=5e5)
    for p in [181.5, 180.2, 181.6, 179.9, 181.4]:
        h.bar(N, t, p, turnover=3e3)
        h.bar(N, t + 60, p, turnover=2e3)
        for j in range(2, 12):
            gap(h, t + 60 * j)
        t += 12 * 60
    assert h.sends() == []


def test_real_after_hours_move_with_volume_still_pushed():
    """财报这类真实的盘后异动带量，照常推（盘外 L3 等一根真实 K 线确认）。"""
    h = h2()
    t = h.bars(N, et_ts(2026, 11, 24, 16, 30), [180.0] * 20, turnover=5e5)
    h.bars(N, t, [190.0, 191.0, 191.5], turnover=4e6)
    sends = h.sends()
    assert len(sends) == 1 and "L3" in sends[0].text


def test_real_premarket_move_confirmed_after_quiet_minute():
    """真实移动之后一分钟没成交：等下一笔真实成交确认，站住就推。"""
    h = h2()
    t = h.bars(N, et_ts(2026, 11, 24, 8, 0), [180.0] * 20, turnover=5e5)
    h.bar(N, t, 171.0, turnover=3e6)
    gap(h, t + 60)
    assert h.sends() == []
    h.bars(N, t + 120, [170.8, 170.5], turnover=2e6)
    assert len(h.sends()) == 1
