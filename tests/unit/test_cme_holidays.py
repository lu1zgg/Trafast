"""v4.5 大宗商品 CME 节假日休市与提前停盘回归测试。"""
from __future__ import annotations

import pytest

from market_monitor_v3.sessions import commodity_instance, commodity_session, utc_market_instance, utc_market_session
from tests.helpers import Harness, et_ts, flat_baselines, make_cfg

XAU = "XAUUSDT"


def _harness() -> Harness:
    cfg = make_cfg(stocks={"enabled": False}, crypto={"enabled": False})
    bl = flat_baselines({s: ["CMO"] for s in cfg.commodities.symbols}, 0.0003)
    return Harness(cfg, bl)


def test_christmas_2026_closed_from_eve_early_close_until_sunday_open():
    """2026-12-25（周五）休市：12-24 13:45 ET 起提前收盘，12-24 18:00 ET 起至 12-27 18:00 前全部 CMC。"""
    assert commodity_session(et_ts(2026, 12, 24, 13, 44)) == "CMO"
    assert commodity_session(et_ts(2026, 12, 24, 13, 45)) == "CMC"
    for when in (
        (2026, 12, 24, 18, 0),
        (2026, 12, 24, 23, 59),
        (2026, 12, 25, 0, 0),
        (2026, 12, 25, 10, 0),
        (2026, 12, 25, 16, 59),
        (2026, 12, 25, 18, 0),
        (2026, 12, 26, 12, 0),
        (2026, 12, 27, 17, 59),
    ):
        assert commodity_session(et_ts(*when)) == "CMC", when
    assert commodity_session(et_ts(2026, 12, 27, 18, 0)) == "CMO"


def test_thanksgiving_2026_early_halt_and_black_friday_early_close():
    """2026-11-26 感恩节：13:30 CT（14:30 ET）停盘，18:00 ET 复盘；次日黑五 13:45 CT（14:45 ET）收盘。"""
    assert commodity_session(et_ts(2026, 11, 26, 14, 29)) == "CMO"
    assert commodity_session(et_ts(2026, 11, 26, 14, 30)) == "CMC"
    assert commodity_session(et_ts(2026, 11, 26, 17, 59)) == "CMC"
    assert commodity_session(et_ts(2026, 11, 26, 18, 0)) == "CMO"
    assert commodity_session(et_ts(2026, 11, 27, 14, 44)) == "CMO"
    assert commodity_session(et_ts(2026, 11, 27, 14, 45)) == "CMC"
    assert commodity_session(et_ts(2026, 11, 27, 18, 0)) == "CMC"


@pytest.mark.parametrize(
    ("when", "sess"),
    [
        ((2026, 4, 15, 0, 0), "CMO"),
        ((2026, 4, 15, 13, 30), "CMO"),
        ((2026, 4, 15, 16, 59), "CMO"),
        ((2026, 4, 15, 17, 0), "CMC"),
        ((2026, 4, 15, 17, 59), "CMC"),
        ((2026, 4, 15, 18, 0), "CMO"),
        ((2026, 4, 15, 23, 59), "CMO"),
    ],
)
def test_regular_trading_day_unchanged(when, sess):
    """普通交易日（2026-04-15）行为与改动前一致，包含 17:00–18:00 每日休市。"""
    ts = et_ts(*when)
    assert commodity_session(ts) == sess
    assert utc_market_session(XAU, ts) == sess


def test_2027_good_friday_and_other_full_closures():
    """2027 耶稣受难日（2027-03-26）全天 CMC；元旦周四 18:00 ET 复盘；2027 圣诞补休（12-24）全天 CMC。"""
    # 2027 耶稣受难日：周四 18:00 ET 起进入 03-26 交易日，全程 CMC 至周日 18:00 ET
    assert commodity_session(et_ts(2027, 3, 25, 16, 59)) == "CMO"
    assert commodity_session(et_ts(2027, 3, 25, 18, 0)) == "CMC"
    assert commodity_session(et_ts(2027, 3, 26, 10, 0)) == "CMC"
    assert commodity_session(et_ts(2027, 3, 26, 16, 59)) == "CMC"
    assert commodity_session(et_ts(2027, 3, 28, 17, 59)) == "CMC"
    assert commodity_session(et_ts(2027, 3, 28, 18, 0)) == "CMO"

    # 2026 元旦（周四）：前晚 18:00 起 CMC，当天 18:00 ET 开启 01-02 交易日恢复 CMO
    assert commodity_session(et_ts(2025, 12, 31, 16, 59)) == "CMO"
    assert commodity_session(et_ts(2025, 12, 31, 18, 0)) == "CMC"
    assert commodity_session(et_ts(2026, 1, 1, 12, 0)) == "CMC"
    assert commodity_session(et_ts(2026, 1, 1, 18, 0)) == "CMO"

    # 2027 圣诞补休（周五 12-24）：前晚 18:00 起至周日 18:00 前全天 CMC
    assert commodity_session(et_ts(2027, 12, 23, 18, 0)) == "CMC"
    assert commodity_session(et_ts(2027, 12, 24, 12, 0)) == "CMC"
    assert commodity_session(et_ts(2027, 12, 26, 18, 0)) == "CMO"


def test_commodity_instance_holiday_prefix_and_trade_date():
    """commodity_instance 在节假日返回 CMC: 前缀，且 18:00 ET 换日逻辑与 commodity_session 一致。"""
    assert commodity_instance(et_ts(2026, 12, 24, 13, 44)) == "CMO:2026-12-24"
    assert commodity_instance(et_ts(2026, 12, 24, 14, 0)) == "CMC:2026-12-24"
    assert commodity_instance(et_ts(2026, 12, 24, 18, 0)) == "CMC:2026-12-25"
    assert commodity_instance(et_ts(2026, 12, 25, 10, 0)) == "CMC:2026-12-25"
    assert commodity_instance(et_ts(2026, 11, 26, 15, 0)) == "CMC:2026-11-26"
    assert commodity_instance(et_ts(2026, 11, 26, 18, 0)) == "CMO:2026-11-27"
    assert utc_market_instance(XAU, et_ts(2027, 3, 26, 12, 0)) == "CMC:2027-03-26"


def test_e2e_holiday_move_suppressed_while_regular_day_pushes():
    """端到端：节假日（全天休市、提前停盘后）注入 1% 位移不推送；普通交易日同样位移照常推送。"""
    # 全天休市（2026 圣诞节）
    h_closed = _harness()
    t = h_closed.seed(XAU, et_ts(2026, 12, 25, 10, 0), 3650.0)
    h_closed.bars(XAU, t, [3650 * 1.01] * 4)
    assert h_closed.sends() == []

    # 提前停盘后（2026 感恩节 14:30 ET 停盘后）
    h_halt = _harness()
    t = h_halt.seed(XAU, et_ts(2026, 11, 26, 14, 30), 3650.0)
    h_halt.bars(XAU, t, [3650 * 1.01] * 4)
    assert h_halt.sends() == []

    # 普通交易日同一时刻照常推送
    h_reg = _harness()
    t = h_reg.seed(XAU, et_ts(2026, 4, 15, 10, 0), 3650.0)
    h_reg.bars(XAU, t, [3650 * 1.01] * 4)
    sends = h_reg.sends()
    assert len(sends) == 1 and "XAU" in sends[0].text
