"""长桥适配器：不连网，只测转换逻辑与建连/重连回调顺序（真实 SDK 已安装时也核对枚举）。"""
import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from market_monitor_v3.config import Params
from market_monitor_v3.feeds import longbridge as lb_mod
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


class RecordingQuoteContext:
    """模拟 longbridge AsyncQuoteContext，记录 set_on_* / subscribe* 调用顺序。"""

    def __init__(
        self,
        *,
        fail_on_late_callback: bool = False,
        fail_on_subscribe: bool = False,
        push_quote_on_subscribe: bool = False,
    ) -> None:
        self.calls: list[str] = []
        self.subscribed = False
        self.fail_on_late_callback = fail_on_late_callback
        self.fail_on_subscribe = fail_on_subscribe
        self.push_quote_on_subscribe = push_quote_on_subscribe
        self._quote_cb = None

    def _record_cb(self, name: str) -> None:
        if self.fail_on_late_callback and self.subscribed:
            raise RuntimeError(f"死锁保护触发：已在 subscribe 之后调用 {name}")
        self.calls.append(name)

    def set_on_quote(self, cb) -> None:
        self._record_cb("set_on_quote")
        self._quote_cb = cb

    def set_on_trades(self, cb) -> None:
        self._record_cb("set_on_trades")

    def set_on_candlestick(self, cb) -> None:
        self._record_cb("set_on_candlestick")

    async def subscribe(self, symbols, sub_types) -> None:
        self.subscribed = True
        self.calls.append(f"subscribe:{','.join(str(t) for t in sub_types)}")
        if self.fail_on_subscribe:
            raise RuntimeError("模拟订阅中断")
        if self.push_quote_on_subscribe and self._quote_cb is not None and symbols:
            # 模拟订阅成功后 SDK 立即推来行情回调
            self._quote_cb(symbols[0], SimpleNamespace())

    async def subscribe_candlesticks(self, symbol, period, trade_sessions) -> None:
        self.subscribed = True
        self.calls.append(f"subscribe_candlesticks:{symbol}")

    async def candlesticks(self, *args, **kwargs):
        return []

    async def history_candlesticks_by_offset(self, *args, **kwargs):
        self.calls.append("history_candlesticks_by_offset")
        return []

    async def trading_days(self, market, start, end):
        return SimpleNamespace(trading_days=[start], half_trading_days=[])

    async def security_list(self, *args, **kwargs):
        return []


def _make_fake_connect_sdk(ctx_factory):
    created: list[RecordingQuoteContext] = []

    class FakeAsyncQuoteContext:
        @staticmethod
        def create(config, loop):
            ctx = ctx_factory(len(created))
            created.append(ctx)
            return ctx

    class FakeConfig:
        @staticmethod
        def from_apikey(key, secret, token, **kwargs):
            return SimpleNamespace(key=key, secret=secret, token=token, kwargs=kwargs)

    sdk = SimpleNamespace(
        TradeSession=FakeTS,
        PushCandlestickMode=SimpleNamespace(Confirmed="Confirmed"),
        Config=FakeConfig,
        AsyncQuoteContext=FakeAsyncQuoteContext,
        SubType=SimpleNamespace(Quote="Quote", Trade="Trade"),
        Period=SimpleNamespace(Min_1="Min_1", Min_15="Min_15"),
        TradeSessions=SimpleNamespace(All="All", Intraday="Intraday"),
        AdjustType=SimpleNamespace(NoAdjust="NoAdjust"),
        Market=SimpleNamespace(US="US"),
        SecurityListCategory=SimpleNamespace(Overnight="Overnight"),
    )
    return sdk, created


def _set_lb_env(monkeypatch) -> None:
    monkeypatch.setenv("LONGBRIDGE_APP_KEY", "k")
    monkeypatch.setenv("LONGBRIDGE_APP_SECRET", "s")
    monkeypatch.setenv("LONGBRIDGE_ACCESS_TOKEN", "t")


def _assert_callbacks_before_subscribes(calls: list[str]) -> None:
    cb_idxs = [i for i, c in enumerate(calls) if c.startswith("set_on_")]
    sub_idxs = [i for i, c in enumerate(calls) if c.startswith("subscribe")]
    assert cb_idxs and sub_idxs, f"缺少回调或订阅调用：{calls}"
    assert max(cb_idxs) < min(sub_idxs), f"存在 subscribe 之后调用 set_on_*：{calls}"


@pytest.mark.parametrize(
    ("bar_source", "subscribe_quotes", "with_tick", "expected_cbs", "expected_subs"),
    [
        (
            "candles",
            True,
            True,
            ["set_on_quote", "set_on_trades", "set_on_candlestick"],
            ["subscribe:Quote", "subscribe:Trade", "subscribe_candlesticks:NVDA.US", "subscribe_candlesticks:MU.US"],
        ),
        (
            "candles",
            True,
            False,
            ["set_on_quote", "set_on_candlestick"],
            ["subscribe:Quote", "subscribe_candlesticks:NVDA.US", "subscribe_candlesticks:MU.US"],
        ),
        (
            "trades",
            True,
            False,
            ["set_on_quote", "set_on_trades"],
            ["subscribe:Quote", "subscribe:Trade"],
        ),
        (
            "candles",
            False,
            True,
            ["set_on_trades", "set_on_candlestick"],
            ["subscribe:Trade", "subscribe_candlesticks:NVDA.US", "subscribe_candlesticks:MU.US"],
        ),
    ],
)
async def test_connect_registers_all_callbacks_before_any_subscribe(
    monkeypatch, bar_source, subscribe_quotes, with_tick, expected_cbs, expected_subs
):
    """connect() 必须在任意 subscribe / subscribe_candlesticks 之前注册完所有需要的 set_on_*。"""
    _set_lb_env(monkeypatch)
    sdk, created = _make_fake_connect_sdk(lambda _: RecordingQuoteContext())
    f, _ = feed(
        symbols=["NVDA.US", "MU.US"],
        bar_source=bar_source,
        longbridge={"subscribe_quotes": subscribe_quotes},
    )
    f._sdk = sdk
    if with_tick:
        f.on_tick = lambda _t: None

    await f.connect()

    assert len(created) == 1
    calls = created[0].calls
    _assert_callbacks_before_subscribes(calls)
    assert [c for c in calls if c.startswith("set_on_")] == expected_cbs
    assert [c for c in calls if c.startswith("subscribe")] == expected_subs


async def test_reconnect_paths_register_callbacks_before_subscribe(monkeypatch):
    """run() 在异常断线与推送超时重连路径重建 AsyncQuoteContext 时，同样严格先 set_on_* 后 subscribe*。"""
    _set_lb_env(monkeypatch)
    # 第 0 次订阅时抛错触发重连；第 1 次连接成功但随后时钟推进触发超时重建；第 2 次连接成功后停止
    now = [et_ts(2026, 11, 24, 10, 0)]

    def make_ctx(idx: int) -> RecordingQuoteContext:
        return RecordingQuoteContext(
            fail_on_late_callback=True,
            fail_on_subscribe=(idx == 0),
            push_quote_on_subscribe=True,
        )

    sdk, created = _make_fake_connect_sdk(make_ctx)
    cfg = make_cfg(
        stocks={
            "enabled": True,
            "symbols": ["NVDA.US", "MU.US"],
            "bar_source": "candles",
            "longbridge": {"subscribe_quotes": True},
        }
    )
    f = LongbridgeFeed(
        cfg.stocks,
        UsCalendar(overnight=cfg.stocks.overnight),
        lambda _b: None,
        lambda _n, _t: None,
        stale_s=lambda _now: 60.0,
        clock=lambda: now[0],
        sdk=sdk,
        params=Params(cfg),
    )
    f.on_tick = lambda _t: None

    stop = asyncio.Event()
    orig_wait_for = asyncio.wait_for

    async def fast_wait_for(coro, timeout):
        # 跳过真实 5s 等待；第 2 次建连成功后推进时钟触发 stale 重连，第 3 次建连成功后停机
        if len(created) == 2 and f.connected:
            now[0] += 120
        elif len(created) >= 3 and f.connected:
            stop.set()
        return await orig_wait_for(coro, 0.001)

    monkeypatch.setattr(lb_mod.asyncio, "wait_for", fast_wait_for)

    await f.run(stop)

    assert len(created) == 3
    assert f.reconnects >= 2
    for ctx in created:
        _assert_callbacks_before_subscribes(ctx.calls)
        assert [c for c in ctx.calls if c.startswith("set_on_")] == [
            "set_on_quote",
            "set_on_trades",
            "set_on_candlestick",
        ]


async def test_deadlock_guard_rejects_set_on_after_subscribe(monkeypatch):
    """模拟 SDK 锁顺序约束：subscribe 后再调用任何 set_on_* 直接报错，验证建连、重连与历史拉取路径均不触发。"""
    _set_lb_env(monkeypatch)
    now = [et_ts(2026, 11, 24, 10, 0)]

    sdk, created = _make_fake_connect_sdk(
        lambda _: RecordingQuoteContext(fail_on_late_callback=True, push_quote_on_subscribe=True)
    )
    cfg = make_cfg(
        stocks={
            "enabled": True,
            "symbols": ["NVDA.US", "MU.US"],
            "bar_source": "candles",
            "longbridge": {"subscribe_quotes": True, "history_pause_s": 0.0},
        }
    )
    seen_calls: list[tuple[str, float]] = []
    f = LongbridgeFeed(
        cfg.stocks,
        UsCalendar(overnight=cfg.stocks.overnight),
        lambda _b: None,
        lambda n, t: seen_calls.append((n, t)),
        stale_s=lambda _now: 60.0,
        clock=lambda: now[0],
        sdk=sdk,
        params=Params(cfg),
    )
    f.on_tick = lambda _t: None

    # 1) warmup / history_15m 在 self.ctx is None 时重建上下文：只查历史，不订阅也不触发死锁守卫
    async def noop_insert(_bars):
        return None

    async def no_first_ts(_sym, _since):
        return None

    await f.warmup(noop_insert, no_first_ts, days=1)
    f.ctx = None
    await f.history_15m("NVDA.US", int(now[0]) - 3600)
    assert len(created) == 2
    for hist_ctx in created:
        assert not any(c.startswith(("set_on_", "subscribe")) for c in hist_ctx.calls)

    # 2) 初次 connect() + 再次 connect()（重连）均在 subscribe 时立即回调 quote，且全程不触发死锁守卫
    await f.connect()
    assert f.connected
    await asyncio.sleep(0)
    assert len(seen_calls) >= 1
    f.ctx = None
    await f.connect()
    assert f.connected

    # 验证最后两次 connect 的上下文全部先注册回调再订阅
    for ctx in created[-2:]:
        _assert_callbacks_before_subscribes(ctx.calls)

    # 3) 反向核对守卫本身有效：已订阅后再调任意 set_on_* 必须抛出异常
    for method in (created[-1].set_on_quote, created[-1].set_on_trades, created[-1].set_on_candlestick):
        with pytest.raises(RuntimeError, match="死锁保护触发"):
            method(lambda *_a: None)
