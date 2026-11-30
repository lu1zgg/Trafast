"""长桥适配器：不连网，只测转换逻辑（真实 SDK 已安装时也核对枚举）。"""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from market_monitor_v3.config import Params
from market_monitor_v3.feeds.longbridge import LongbridgeFeed, TradeBarBuilder, map_session
from market_monitor_v3.sessions import UsCalendar
from market_monitor_v3.ticks import TickHub
from tests.helpers import et_ts, make_cfg


class FakeTS:
    class Intraday: ...
    class Pre: ...
    class Post: ...
    class Overnight: ...


FAKE_SDK = SimpleNamespace(TradeSession=FakeTS)


def feed(**stock_over):
    cfg = make_cfg(stocks={"enabled": True, **stock_over})
    out = []
    f = LongbridgeFeed(
        cfg.stocks,
        UsCalendar(overnight=cfg.stocks.overnight),
        out.append,
        lambda n, t: None,
        stale_s=lambda now: 60,
        clock=lambda: et_ts(2026, 11, 25, 0, 0),
        sdk=FAKE_SDK,
        params=Params(cfg),
    )
    return f, out


def candle(ts, close, session):
    dt = datetime.fromtimestamp(ts, UTC).replace(tzinfo=None)  # SDK 返回不带时区的 UTC
    return SimpleNamespace(timestamp=dt, open=close, high=close, low=close, close=close, volume=100, turnover=close * 100, trade_session=session)


def test_map_session():
    assert map_session(FAKE_SDK, FakeTS.Pre) == "PRE"
    assert map_session(FAKE_SDK, FakeTS.Overnight) == "ON"
    assert map_session(FAKE_SDK, "TradeSession.Post") == "POST"
    assert map_session(FAKE_SDK, None) is None


def test_to_bar_and_session():
    f, _ = feed()
    ts = et_ts(2026, 11, 24, 21, 15)
    b = f.to_bar("MU.US", candle(ts, 612.5, FakeTS.Overnight))
    assert b.ts == ts and b.session == "ON" and b.turnover == 61250 and b.source == "longbridge"


def test_ts_is_close_and_overnight_disabled():
    f, _ = feed(longbridge={"ts_is_close": True})
    ts = et_ts(2026, 11, 24, 10, 1)
    assert f.to_bar("MU.US", candle(ts, 1, FakeTS.Intraday)).ts == ts - 60
    f2, _ = feed(overnight=False)
    assert f2.to_bar("MU.US", candle(et_ts(2026, 11, 24, 21, 0), 1, FakeTS.Overnight)) is None


def test_confirmed_only_and_dedup():
    f, out = feed()
    ts = et_ts(2026, 11, 24, 10, 0)
    f._on_candle("MU.US", SimpleNamespace(is_confirmed=False, candlestick=candle(ts, 1, FakeTS.Intraday)))
    f._on_candle("MU.US", SimpleNamespace(is_confirmed=True, candlestick=candle(ts, 1, FakeTS.Intraday)))
    f._on_candle("MU.US", SimpleNamespace(is_confirmed=True, candlestick=candle(ts, 1, FakeTS.Intraday)))
    assert len(out) == 1


def test_trade_bar_builder():
    b = TradeBarBuilder()
    t = et_ts(2026, 11, 24, 21, 0)
    b.add("MU.US", t + 5, 600, 10, "ON")
    b.add("MU.US", t + 30, 605, 5, "ON")
    b.add("MU.US", t + 59, 603, 1, "ON")
    assert b.flush(t + 60, 5) == []
    bars = b.flush(t + 66, 5)
    assert len(bars) == 1
    x = bars[0]
    assert (x.o, x.h, x.l, x.c, x.volume) == (600, 605, 600, 603, 16)


def test_trades_forwarded_to_tick_layer():
    class TD:
        class Up: ...
        class Down: ...
        class Neutral: ...

    f, out = feed()
    f._sdk = SimpleNamespace(TradeSession=FakeTS, TradeDirection=TD)
    got = []
    f.on_tick = got.append
    ts = et_ts(2026, 11, 24, 10, 0)
    dt = datetime.fromtimestamp(ts + 1.5, UTC).replace(tzinfo=None)
    trades = [
        SimpleNamespace(timestamp=dt, price=600, volume=10, trade_type="", trade_session=FakeTS.Intraday, direction=TD.Up),
        SimpleNamespace(timestamp=dt, price=601, volume=5, trade_type="", trade_session=FakeTS.Intraday, direction=TD.Down),
        SimpleNamespace(timestamp=dt, price=599, volume=1, trade_type="", trade_session=FakeTS.Intraday, direction=TD.Neutral),
        SimpleNamespace(timestamp=dt, price=500, volume=1, trade_type="P", trade_session=FakeTS.Intraday, direction=TD.Up),
    ]
    f._on_trades("MU.US", SimpleNamespace(trades=trades))
    assert [(t.price, t.side, t.session) for t in got] == [(600, 1, "REG"), (601, -1, "REG"), (599, 0, "REG")]
    assert got[0].ts == ts + 1.5
    # K 线来自 K 线推送（bar_source = candles）时，逐笔不合成 K 线
    assert f.flush_trades(ts + 120) is None and out == []


def test_bar_source_trades_skips_deviant_prints():
    """stocks.bar_source = 'trades' 时，长桥合成 K 线复用同一偏离判断跳过假成交，不做出坏 K 线。"""

    class TD:
        class Up: ...
        class Down: ...
        class Neutral: ...

    cfg = make_cfg(stocks={"enabled": True, "symbols": ["QQQ.US"], "bar_source": "trades"})
    cal = UsCalendar(overnight=cfg.stocks.overnight)
    params = Params(cfg)
    out = []
    f = LongbridgeFeed(
        cfg.stocks,
        cal,
        out.append,
        lambda n, t: None,
        stale_s=lambda now: 60,
        clock=lambda: et_ts(2026, 11, 25, 0, 0),
        sdk=SimpleNamespace(TradeSession=FakeTS, TradeDirection=TD),
        params=params,
    )
    # 同时挂上逐笔层，验证两侧都过滤假成交且不互相重复污染参考价
    hb = TickHub(cfg.ticks, params, lambda sym, ts: cal.session_at(ts), clock=lambda: et_ts(2026, 11, 25, 0, 0))
    f.on_tick = hb.on_trade

    ts = et_ts(2026, 11, 24, 10, 30)

    def mk(offset_s: float, price: float, volume: float, direction):
        dt = datetime.fromtimestamp(ts + offset_s, UTC).replace(tzinfo=None)
        return SimpleNamespace(
            timestamp=dt, price=price, volume=volume, trade_type="", trade_session=FakeTS.Intraday, direction=direction
        )

    f._on_trades(
        "QQQ.US",
        SimpleNamespace(
            trades=[
                mk(5, 500.0, 100, TD.Up),
                mk(10, 500.5, 50, TD.Up),
                mk(15, 490.0, 133_483, TD.Down),  # -2% 假成交：应被跳过
                mk(20, 500.2, 40, TD.Down),
            ]
        ),
    )
    f.flush_trades(ts + 70)
    assert len(out) == 1
    bar = out[0]
    assert (bar.o, bar.h, bar.l, bar.c, bar.volume) == (500.0, 500.5, 500.0, 500.2, 190.0)
    assert f.deviant_trades == 1
    assert hb.stats["deviant"] == 1
    hb.roll(ts + 70)
    mins, _ = hb.drain()
    assert len(mins) == 1 and mins[0].n == 3 and mins[0].big_n == 0


def test_bar_source_trades_isolates_per_trade_exception(caplog):
    """bar_source = 'trades' 时单笔解析或 check 异常只跳过该笔并记日志，不中断同批次其余成交。"""
    import logging

    f, out = feed(symbols=["QQQ.US"], bar_source="trades")
    got = []
    f.on_tick = got.append
    ts = et_ts(2026, 11, 24, 10, 30)

    def mk(offset_s: float, price, volume):
        dt = datetime.fromtimestamp(ts + offset_s, UTC).replace(tzinfo=None)
        return SimpleNamespace(timestamp=dt, price=price, volume=volume, trade_type="", trade_session=FakeTS.Intraday, direction=None)

    orig_check = f._deviant.check

    def flaky_check(sym, t_ts, price, vol, sess):
        if price == 500.3:
            raise RuntimeError("boom")
        return orig_check(sym, t_ts, price, vol, sess)

    f._deviant.check = flaky_check  # type: ignore[method-assign]
    with caplog.at_level(logging.ERROR, logger="market_monitor_v3.feeds.longbridge"):
        f._on_trades(
            "QQQ.US",
            SimpleNamespace(
                trades=[
                    mk(5, 500.0, 10),
                    mk(6, "bad-price", 10),  # 解析异常：跳过
                    mk(7, 500.3, 10),  # check 异常：跳过
                    mk(10, 500.5, 20),  # 同批后续正常成交仍被处理
                ]
            ),
        )
    f.flush_trades(ts + 70)
    assert len(out) == 1
    assert (out[0].o, out[0].h, out[0].l, out[0].c, out[0].volume) == (500.0, 500.5, 500.0, 500.5, 30.0)
    assert [t.price for t in got] == [500.0, 500.5]
    assert sum("长桥逐笔处理出错" in r.message for r in caplog.records) == 2


def test_real_sdk_enums_if_installed():
    sdk = pytest.importorskip("longbridge.openapi")
    assert map_session(sdk, sdk.TradeSession.Pre) == "PRE"
    assert map_session(sdk, sdk.TradeSession.Intraday) == "REG"
    assert map_session(sdk, sdk.TradeSession.Overnight) == "ON"
    for name in ("AsyncQuoteContext", "PushCandlestickMode", "TradeSessions", "Period", "AdjustType", "SecurityListCategory"):
        assert hasattr(sdk, name)
    assert hasattr(sdk.TradeSessions, "All") and hasattr(sdk.PushCandlestickMode, "Confirmed")
