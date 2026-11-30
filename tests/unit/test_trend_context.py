"""v4.6 A：推送带交易上下文（TrendCtx、Engine._tag_trend、render.trend_context_line、美股盘外、持久化）。"""
from __future__ import annotations

import math

import pytest

from market_monitor_v3.config import RULE_MAJOR
from market_monitor_v3.models import Bar
from market_monitor_v3.render import DIVIDER, card_text, to_plain, trend_context_line
from market_monitor_v3.sessions import UsCalendar
from market_monitor_v3.store import Store
from market_monitor_v3.trend.engine import TrendCtx, TrendEngine
from market_monitor_v3.trend.levels import Zone
from market_monitor_v3.trend.machine import TrendParams
from market_monitor_v3.trend.series import Candle
from tests.helpers import Harness, et_ts, flat_baselines, make_cfg, utc_ts
from tests.unit.test_trend import series as trend_series

T0 = utc_ts(2026, 11, 24, 3, 0)
S = "BTCUSDT"


def _zone(lo: float, hi: float) -> Zone:
    z = Zone(lo, hi, 3.0, 2, {"4h"})
    z.score = 4.0
    return z


def _card(symbol: str = S, direction: int = 1, session: str = "CWD", **kw) -> dict:
    card = {
        "ep": "e1",
        "symbol": symbol,
        "market": "US" if symbol.endswith(".US") else "CRYPTO",
        "direction": direction,
        "level": "L2",
        "session": session,
        "k": 1,
        "d": math.log(1.01) * direction,
        "price": 100.0,
        "p0": 99.0 if direction > 0 else 101.0,
        "retained": 0.8,
        "hits": [[1, math.log(1.01) * direction]],
        "turnover": 1_000_000,
        "turnover_ratio": 1.5,
        "close_ts": T0 + 3600,
        "end": None,
        "pattern": "breakout",
        "tags": [],
        "reason": {},
    }
    card.update(kw)
    return card


def _us_reg_candles(cal: UsCalendar, n_days: int = 38, slope: float = 0.0018) -> list[Candle]:
    """构造足够让美股 TrendEngine 就绪（≥60 根 4h）且 1h 趋势明确的正常盘 15m K 线。"""
    out: list[Candle] = []
    # 从 2026-09-01 起按交易日生成 09:30–16:00 ET 的 26 根 15m K 线
    day_ts = et_ts(2026, 9, 1, 9, 30)
    days = 0
    x = 100.0
    idx = 0
    while days < n_days:
        if cal.session_at(day_ts) == "REG":
            for j in range(26):
                ts = day_ts + j * 900
                if cal.session_at(ts) != "REG":
                    break
                r = slope + 0.006 * math.sin(idx / 6)
                o = x
                c = x * (1 + r)
                h = max(o, c) * 1.003
                lo = min(o, c) * 0.997
                out.append(Candle(ts, ts + 900, o, h, lo, c, 2e6))
                x = c
                idx += 1
            days += 1
        day_ts += 86400
    return out


# ---- 1. 上涨趋势里的下跌异动（counter_trend）& 顺势 / 逆势 / 4h 反向 / 趋势不明 ----
def test_counter_trend_pullback_in_uptrend():
    h = Harness()
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=1, trend_4h=1, active=1, res=_zone(102.0, 102.5), sup=_zone(98.0, 98.5)
    )
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [99.3, 99.35])  # 1m 下跌 -0.7% 并站稳

    assert len(h.sends()) == 1
    sig = h.signals[0]
    assert sig.kind == "open" and sig.direction == -1
    assert "counter_trend" in sig.tags and "with_trend" not in sig.tags
    assert sig.reason["trend_1h"] == 1
    assert sig.reason["trend_4h"] == 1
    assert sig.reason["trend_active"] == 1
    assert sig.reason["ctx_lvl_lo"] == 98.0
    assert sig.reason["ctx_lvl_hi"] == 98.5
    assert sig.reason["ctx_lvl_dist"] == pytest.approx((99.3 - 98.5) / 99.3 * 100, rel=1e-3)
    # 原有 reason 字段未删改
    assert "pre_amp" in sig.reason

    text = to_plain(h.sends()[0].text)
    assert "📈 1h 上涨趋势中的回落｜下方支撑 $98.00–98.50（距 0.8%）" in text
    assert text.index("1h 上涨趋势中的回落") < text.index("成交额")


def test_counter_trend_bounce_and_4h_opposite():
    h = Harness()
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=-1, trend_4h=1, active=0, res=_zone(101.3, 101.6), sup=_zone(98.0, 98.5)
    )
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])

    sig = h.signals[0]
    assert "counter_trend" in sig.tags
    assert sig.reason["trend_1h"] == -1
    assert sig.reason["trend_4h"] == 1
    assert sig.reason["trend_active"] == 0
    text = to_plain(h.sends()[0].text)
    assert "📉 1h 下跌趋势中的反抽（4h 向上）｜上方压力 $101.30–101.60（距 0.6%）" in text


def test_with_trend_tags_and_wording():
    h = Harness()
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=1, trend_4h=1, active=1, res=_zone(101.5, 102.0), sup=_zone(98.0, 98.5)
    )
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])

    sig = h.signals[0]
    assert "with_trend" in sig.tags and "counter_trend" not in sig.tags
    text = to_plain(h.sends()[0].text)
    assert "📈 顺 1h 上涨趋势｜上方压力 $101.50–102.00（距 0.8%）" in text


def test_flat_1h_shows_only_level_or_nothing():
    # 1h 方向为 0 且有关键位：只写关键位，不打 with/counter 标签
    h = Harness()
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=0, trend_4h=1, active=0, res=_zone(101.5, 102.0), sup=None
    )
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])
    sig = h.signals[0]
    assert "with_trend" not in sig.tags and "counter_trend" not in sig.tags
    assert sig.reason["trend_1h"] == 0
    text = to_plain(h.sends()[0].text)
    assert "\n上方压力 $101.50–102.00（距 0.8%）\n" in text
    assert "1h " not in text and "4h" not in text

    # 1h 方向为 0 且没有关键位：不加这一行，也不多出分隔线
    h2 = Harness()
    h2.engine.trend_of = lambda sym: TrendCtx(trend_1h=0, trend_4h=0, active=0, res=None, sup=None)
    t2 = h2.seed(S, T0, 100.0)
    h2.bars(S, t2, [100.7, 100.65])
    text2 = to_plain(h2.sends()[0].text)
    assert "上方压力" not in text2 and "下方支撑" not in text2 and "1h " not in text2
    assert text2.count(DIVIDER) == 2  # 成交额 + 时间（单窗口无多窗口段）


def test_level_already_passed_or_inside_zone():
    # 现价已经越过压力区上沿：不把身后的压力区标成“上方压力”或负距离
    h = Harness()
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=1, trend_4h=1, active=1, res=_zone(100.1, 100.4), sup=None
    )
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])
    sig = h.signals[0]
    assert "ctx_lvl_lo" not in sig.reason and "ctx_lvl_dist" not in sig.reason
    text = to_plain(h.sends()[0].text)
    assert "📈 顺 1h 上涨趋势" in text and "上方压力" not in text

    # 现价落在压力区内部：距离记 0.0%
    h2 = Harness()
    h2.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=1, trend_4h=1, active=1, res=_zone(100.5, 101.0), sup=None
    )
    t2 = h2.seed(S, T0, 100.0)
    h2.bars(S, t2, [100.7, 100.65])
    assert h2.signals[0].reason["ctx_lvl_dist"] == 0.0
    assert "上方压力 $100.50–101.00（距 0.0%）" in to_plain(h2.sends()[0].text)


# ---- 2. 趋势预热中 / 未覆盖标的不加行 ----
def test_trend_engine_warmup_and_uncovered_return_none():
    te = TrendEngine([S], UsCalendar(), TrendParams(), lambda m: None)
    # 尚未 seed（预热中）
    assert te.trend_of(S) is None
    # 未覆盖标的
    assert te.trend_of("ETHUSDT") is None
    # seed 了但数据不够（not ready）
    cs = trend_series(1150)
    te.seed(S, cs[:500], now=cs[499].end)
    assert not te.machines[S].ready
    assert te.trend_of(S) is None

    # 引擎接上预热中的 trend_of：卡片不加行、reason 无 trend_1h
    h = Harness()
    h.engine.trend_of = te.trend_of
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])
    assert "trend_1h" not in h.signals[0].reason
    text = to_plain(h.sends()[0].text)
    assert "1h " not in text and "上方压力" not in text

    # 补齐到 ready：trend_of 返回完整 TrendCtx
    te2 = TrendEngine([S], UsCalendar(), TrendParams(), lambda m: None)
    te2.seed(S, cs[:1120], now=cs[1119].end)
    ctx = te2.trend_of(S)
    assert ctx is not None
    assert ctx.trend_1h in (-1, 0, 1)
    assert ctx.trend_4h in (-1, 0, 1)
    assert ctx.active == -1
    assert ctx.res is not None or ctx.sup is not None


# ---- 3. 美股盘前 / 盘后 / 夜盘用最近一次正常盘状态，并标（按昨日正常盘） ----
def test_us_premarket_uses_regular_session_trend_and_marks_note():
    cfg = make_cfg(stocks={"enabled": True, "symbols": ["NVDA.US"]}, crypto={"enabled": False})
    bl = flat_baselines({"NVDA.US": ["PRE", "REG", "POST", "ON"]}, 0.0006)
    h = Harness(cfg, baselines=bl)
    cal = h.cal

    candles = _us_reg_candles(cal, n_days=40, slope=0.0018)
    te = TrendEngine(["NVDA.US"], cal, TrendParams(), lambda m: None)
    te.seed("NVDA.US", candles, now=candles[-1].end)
    ctx_before = te.trend_of("NVDA.US")
    assert ctx_before is not None and ctx_before.trend_1h == 1

    h.engine.trend_of = te.trend_of
    # 在下一个交易日盘前（07:30 ET，非稀薄盘前）触发下跌异动
    pre_start = et_ts(2026, 11, 24, 7, 10)
    base_px = candles[-1].c
    t = h.seed("NVDA.US", pre_start, base_px, n=20, turnover=1e6)
    # 同步喂给 TrendEngine：盘前 K 线必须被忽略，保持正常盘趋势状态
    drop_px = base_px * 0.99
    for i, c in enumerate([drop_px, drop_px * 1.0005]):
        ts = t + 60 * i
        bar = Bar("NVDA.US", ts, c, c, c, c, 1.0, 1e6, "PRE", "t")
        te.on_bar(bar, ts + 61)
        h.bar("NVDA.US", ts, c, turnover=1e6)

    assert te.trend_of("NVDA.US") == ctx_before
    assert len(h.sends()) == 1
    sig = h.signals[0]
    assert sig.session == "PRE"
    assert "counter_trend" in sig.tags
    assert sig.reason["trend_1h"] == 1
    text = to_plain(h.sends()[0].text)
    assert "📈 1h 上涨趋势中的回落" in text
    assert text.splitlines()[text.splitlines().index("成交额") - 2].endswith("（按昨日正常盘）")

    # 正常盘（REG）不带（按昨日正常盘）
    reg_line = trend_context_line(
        _card(
            symbol="NVDA.US",
            direction=-1,
            session="REG",
            reason={"trend_1h": 1, "trend_4h": 1, "ctx_lvl_lo": 98.0, "ctx_lvl_hi": 98.5, "ctx_lvl_dist": 0.8},
        )
    )
    assert reg_line == "📈 1h 上涨趋势中的回落｜下方支撑 $98.00–98.50（距 0.8%）"
    assert "按昨日正常盘" not in reg_line

    # 盘后 / 夜盘也带（按昨日正常盘）
    for sess in ("POST", "ON"):
        ext_line = trend_context_line(
            _card(symbol="NVDA.US", direction=1, session=sess, reason={"trend_1h": -1, "trend_4h": -1})
        )
        assert ext_line == "📉 1h 下跌趋势中的反抽（按昨日正常盘）"


# ---- 4. 触发与级别零变化 + 异常隔离 + 不改变 rule_version ----
def test_does_not_change_triggers_levels_or_rule_major():
    assert RULE_MAJOR == "v4.6"

    h_plain = Harness()
    t1 = h_plain.seed(S, T0, 100.0)
    h_plain.bars(S, t1, [100.7, 100.65, 100.65, 99.8, 99.7])

    h_ctx = Harness()
    h_ctx.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=-1, trend_4h=1, active=-1, res=_zone(101.2, 101.5), sup=_zone(98.0, 98.5)
    )
    t2 = h_ctx.seed(S, T0, 100.0)
    h_ctx.bars(S, t2, [100.7, 100.65, 100.65, 99.8, 99.7])

    assert [(s.kind, s.ts, s.direction, s.level, s.pattern) for s in h_ctx.signals] == [
        (s.kind, s.ts, s.direction, s.level, s.pattern) for s in h_plain.signals
    ]
    assert [m.key for m in h_ctx.outs] == [m.key for m in h_plain.outs]
    assert h_ctx.params.rule_version == h_plain.params.rule_version


def test_trend_of_exception_does_not_break_push():
    h = Harness()

    def boom(sym: str) -> TrendCtx | None:
        raise RuntimeError("boom")

    h.engine.trend_of = boom
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])
    assert len(h.sends()) == 1
    assert "trend_1h" not in h.signals[0].reason


# ---- 5. SignalEvent.reason 新字段完整落库并经 /api/v1 返回 ----
async def test_signal_event_reason_persisted_for_api(tmp_path):
    cfg = make_cfg(stocks={"enabled": False}, general={"state_dir": str(tmp_path)})
    h = Harness(cfg)
    h.engine.trend_of = lambda sym: TrendCtx(
        trend_1h=-1, trend_4h=1, active=-1, res=_zone(101.3, 101.6), sup=_zone(98.0, 98.5)
    )
    h.collect = lambda: None  # 留在 sink 里
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])

    store = Store(tmp_path / "m.db")
    await store.open()
    try:
        await store.call(Store.apply_effects, h.sink.drain())
        items = await store.call(Store.api_signals, 0, 10)
        assert len(items) == 1
        r = items[0]["reason"]
        assert r["trend_1h"] == -1
        assert r["trend_4h"] == 1
        assert r["trend_active"] == -1
        assert r["ctx_lvl_lo"] == 101.3
        assert r["ctx_lvl_hi"] == 101.6
        assert r["ctx_lvl_dist"] == pytest.approx((101.3 - 100.7) / 100.7 * 100, rel=1e-3)
        assert "counter_trend" in items[0]["tags"]
    finally:
        await store.close()


# ---- 6. render.py 渲染与旧卡片兼容 + Discord 转换 + app.py 接线 ----
def test_render_legacy_card_without_trend_fields_unchanged():
    c = _card()
    assert trend_context_line(c) == ""
    text = card_text(c)
    assert "1h " not in text and text.count(DIVIDER) == 2


def test_discord_markdown_preserves_trend_context_line():
    from market_monitor_v3.notifiers.discord import html_to_markdown

    c = _card(
        symbol="NVDA.US",
        direction=-1,
        session="PRE",
        reason={"trend_1h": 1, "trend_4h": -1, "ctx_lvl_lo": 131.2, "ctx_lvl_hi": 132.0, "ctx_lvl_dist": 1.5},
    )
    md = html_to_markdown(card_text(c))
    assert "📈 1h 上涨趋势中的回落（4h 向下）｜下方支撑 $131.20–132.00（距 1.5%）（按昨日正常盘）" in md


async def test_runtime_wires_trend_of_alongside_levels_of(tmp_path, monkeypatch):
    from market_monitor_v3.app import Runtime
    from market_monitor_v3.config import Secrets
    from market_monitor_v3.feeds.binance_spot import BinanceSpotFeed

    async def fake_warmup(self, *args, **kwargs):
        return 0

    monkeypatch.setattr(BinanceSpotFeed, "warmup", fake_warmup)
    cfg = make_cfg(
        stocks={"enabled": False},
        crypto={"enabled": True, "symbols": [S]},
        commodities={"enabled": False},
        general={"state_dir": str(tmp_path)},
    )
    rt = Runtime(cfg, None, Secrets("123:test-token", None), clock=lambda: float(T0))
    await rt.start()
    try:
        assert rt.engine is not None and rt.trend is not None
        assert rt.engine.levels_of == rt.trend.levels
        assert rt.engine.trend_of == rt.trend.trend_of
    finally:
        if rt.tg is not None:
            await rt.tg.aclose()
        if rt.tg_poll is not None:
            await rt.tg_poll.aclose()
        await rt.store.close()
