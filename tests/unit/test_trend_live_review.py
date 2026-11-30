"""趋势实盘复核（trend/live_review.py 与 monitor trend-live-report）单元测试。"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from datetime import time as dtime

import pytest

from market_monitor_v3 import cli
from market_monitor_v3.sessions import ET, UsCalendar
from market_monitor_v3.store import Store
from market_monitor_v3.trend.backtest import calc_exit_r, calc_hit1, calc_r24, report, run_symbol, summarize
from market_monitor_v3.trend.buckets import UtcBucketer
from market_monitor_v3.trend.engine import TrendEngine
from market_monitor_v3.trend.live_review import (
    LiveEvent,
    _clean_text,
    count_missing_bars,
    day_missing_bars,
    evaluate_live_trades,
    format_report,
    pair_formed_events,
    review_live,
)
from market_monitor_v3.trend.machine import TrendEvent, TrendParams
from market_monitor_v3.trend.series import Candle
from tests.unit.test_trend import SYM, T0, minutes_of, series


def _write_min_config(tmp_path, db_path) -> str:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[general]
state_dir = "{tmp_path}"

[storage]
db_file = "{db_path.name}"

[telegram]
enabled = true
chat_id = -100123456

[stocks]
enabled = true
symbols = ["NVDA.US"]

[crypto]
enabled = true
symbols = ["BTCUSDT"]

[commodities]
enabled = false
symbols = []

[trend]
enabled = true
""".strip(),
        encoding="utf-8",
    )
    return str(cfg_path)


def _us_day_candles(cal: UsCalendar, year: int, month: int, day: int, price: float = 100.0) -> list[Candle]:
    d = datetime(year, month, day, tzinfo=ET).date()
    if not cal.is_trading_day(d):
        return []
    o = int(datetime.combine(d, dtime(9, 30), ET).timestamp())
    c_t = dtime(13, 0) if d in cal.early_closes else dtime(16, 0)
    c = int(datetime.combine(d, c_t, ET).timestamp())
    out = []
    t = o
    while t < c:
        out.append(Candle(t, min(t + 900, c), price, price + 0.5, price - 0.5, price, 1e6))
        t += 900
    return out


# ---- 一致性：全量回放 + CLI 端到端 ----
async def test_live_matches_replay_full_roundtrip_via_store_and_cli(tmp_path, monkeypatch, capsys):
    cs = series(2000, seed=7)
    db_path = tmp_path / "monitor.db"
    store = Store(db_path)
    await store.open()
    try:
        # 写入预热段 + 用引擎跑出线上事件与 K 线
        await store.call(Store.insert_trend_bars, [(SYM, k) for k in cs[:1000]])
        eng = TrendEngine([SYM], UsCalendar(), TrendParams(), lambda m: None)
        eng.seed(SYM, cs[:1000], now=cs[999].end)
        eng.drain()
        for k in cs[1000:]:
            for bar in minutes_of(k):
                eng.on_bar(bar, bar.ts + 60)
        await store.call(Store.apply_trend, eng.drain())
        # 插入一条关键位突破事件（kind='level'），验证不会被当成 formed/ended
        await store.call(
            lambda st: st.c.execute(
                "INSERT INTO trend_events (ts, symbol, kind, d, price, data) VALUES (?,?,?,?,?,?)",
                (cs[1200].end, SYM, "level", 1, cs[1200].c, "{}"),
            )
            and st.c.commit()
        )
    finally:
        await store.close()

    cfg_path = _write_min_config(tmp_path, db_path)
    monkeypatch.setattr(cli.time, "time", lambda: float(cs[-1].end))

    rc = cli.main(["trend-live-report", "--config", cfg_path, "BTC", "--days", "12", "--show"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "趋势实盘复核" in out
    assert "一致性：线上形成 4 条，重跑 4 条，配对 4；只在线上 0，只在重跑 0" in out
    assert "实盘结果（已推送 2 条，进行中 0 条）" in out
    assert "回测 +0.59R" in out
    assert "回测 +1.04R" in out
    assert "样本少，仅供参考" in out

    # --include-quiet 包含 2 条未推送（其中 1 条仍在进行中）
    rc2 = cli.main(["trend-live-report", "--config", cfg_path, "BTCUSDT", "--days", "12", "--include-quiet", "--show"])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "实盘结果（含未推送共 4 条，进行中 1 条）" in out2
    assert "n=3" in out2
    assert "进行中" in out2
    assert "未推送：" in out2


# ---- 缺 K 线导致不一致并准确报缺根数 ----
def test_missing_bars_causes_unmatched_and_reports_exact_gap():
    cs = series(1300, seed=7)
    cal = UsCalendar()
    # 完整序列跑出线上事件（在第 1114 根形成下跌趋势）
    full_run = run_symbol(SYM, cs, UtcBucketer(), TrendParams(), include_quiet=True)
    formed = [ev for ev in full_run.events if ev.kind == "formed"]
    assert len(formed) == 1
    f_ev = formed[0]
    live_rows = [
        {"ts": ev.t, "symbol": ev.symbol, "kind": ev.kind, "d": ev.d, "price": ev.price, "data": ev.to_json()}
        for ev in full_run.events
    ]

    # 删掉形成当天里包含形成时刻的连续 6 根 15m K 线
    drop_idx = next(i for i, k in enumerate(cs) if k.end == f_ev.t)
    drop_set = set(range(drop_idx - 5, drop_idx + 1))
    gapped = [k for i, k in enumerate(cs) if i not in drop_set]
    # 确认这 6 根在同一 UTC 日内，便于验证当天缺根数
    drop_days = {datetime.fromtimestamp(cs[i].ts, UTC).date() for i in drop_set}
    assert len(drop_days) == 1

    start = cs[1000].ts
    end = cs[-1].end
    rep = review_live([SYM], {SYM: gapped}, live_rows, start, end, cal)
    assert rep.consistency.live_formed == 1
    assert rep.consistency.missing_bars[SYM] == 6
    assert rep.consistency.live_only == 1
    assert len(rep.consistency.unmatched) >= 1
    live_u = next(u for u in rep.consistency.unmatched if u.side == "live_only")
    assert live_u.window_missing == 6
    assert live_u.day_missing == 6
    assert "缺 6 根" in live_u.note

    txt = format_report(rep)
    assert "只在线上" in txt and "缺 6 根" in txt


def test_us_missing_bars_respects_regular_session_holidays_and_half_day():
    cal = UsCalendar()
    # 2026-11-25（周三正常盘 26 根）、11-26（感恩节休市 0 根）、11-27（提前 13:00 收盘 14 根）、11-28/29（周末 0 根）
    c25 = _us_day_candles(cal, 2026, 11, 25)
    c26 = _us_day_candles(cal, 2026, 11, 26)
    c27 = _us_day_candles(cal, 2026, 11, 27)
    assert len(c25) == 26 and len(c26) == 0 and len(c27) == 14
    all_bars = c25 + c27
    start = int(datetime(2026, 11, 25, 0, 0, tzinfo=ET).timestamp())
    end = int(datetime(2026, 11, 30, 0, 0, tzinfo=ET).timestamp())

    miss, exp = count_missing_bars("NVDA.US", all_bars, start, end, cal)
    assert (miss, exp) == (0, 40)

    # 删掉 11-25 的 6 根
    gapped = c25[:-6] + c27
    miss2, exp2 = count_missing_bars("NVDA.US", gapped, start, end, cal)
    assert (miss2, exp2) == (6, 40)
    ev_t = int(datetime(2026, 11, 25, 14, 30, tzinfo=ET).timestamp())
    d_miss, d_lbl = day_missing_bars("NVDA.US", gapped, ev_t, end, cal)
    assert (d_miss, d_lbl) == (6, "11-25")


# ---- 指标与 backtest.py 完全一致 ----
def test_metrics_match_backtest_exactly_on_known_price_paths():
    # 1) 已知手工走势：上涨先到 +1R（hit1=1），下跌先破失效位（hit1=0）
    candles_up = [Candle(T0 + i * 900, T0 + (i + 1) * 900, 100.0, 100.5, 99.5, 100.0, 1e6) for i in range(110)]
    # 入场在 i=0: entry=100, stop0=98 (R=2)
    # i=2 冲到 high=102.2 (>= 102 -> +1R)，i=5 结束价=103.0 (+1.5R)，i=96 收盘=105.0 (+5%)
    candles_up[2] = Candle(T0 + 2 * 900, T0 + 3 * 900, 100.0, 102.2, 99.8, 101.5, 1e6)
    candles_up[5] = Candle(T0 + 5 * 900, T0 + 6 * 900, 101.5, 103.2, 101.0, 103.0, 1e6)
    candles_up[96] = Candle(T0 + 96 * 900, T0 + 97 * 900, 104.0, 105.5, 103.5, 105.0, 1e6)

    ev_up_formed = LiveEvent(SYM, "formed", 1, candles_up[0].end, 100.0, candles_up[0].end, 100.0, 98.0, "A")
    ev_up_ended = LiveEvent(SYM, "ended", 1, candles_up[5].end, 103.0, candles_up[0].end, 100.0, 98.0, "A", reason="stop")

    # 下跌走势：entry=100, stop0=102 (R=2)，i=1 收盘 102.5 突破失效位（hit1=0），结束价 102.5 (-1.25R)
    candles_dn = [Candle(T0 + i * 900, T0 + (i + 1) * 900, 100.0, 100.5, 99.5, 100.0, 1e6) for i in range(110)]
    candles_dn[1] = Candle(T0 + 900, T0 + 2 * 900, 100.0, 102.8, 99.9, 102.5, 1e6)
    candles_dn[96] = Candle(T0 + 96 * 900, T0 + 97 * 900, 97.0, 97.5, 96.5, 96.0, 1e6)
    ev_dn_formed = LiveEvent("ETHUSDT", "formed", -1, candles_dn[0].end, 100.0, candles_dn[0].end, 100.0, 102.0, "B")
    ev_dn_ended = LiveEvent("ETHUSDT", "ended", -1, candles_dn[1].end, 102.5, candles_dn[0].end, 100.0, 102.0, "B", reason="stop")

    trs = evaluate_live_trades(
        [ev_up_formed, ev_up_ended, ev_dn_formed, ev_dn_ended],
        {SYM: candles_up, "ETHUSDT": candles_dn},
        start=T0,
        end=candles_up[-1].end,
    )
    assert len(trs) == 2
    by_sym = {t.symbol: t for t in trs}
    assert by_sym[SYM].hit1 == calc_hit1(candles_up, 0, 1, 98.0) == 1
    assert by_sym[SYM].exit_r == pytest.approx(calc_exit_r(1, 100.0, 98.0, 103.0))
    assert by_sym[SYM].exit_r == pytest.approx(1.5)
    assert by_sym[SYM].r24 == pytest.approx(calc_r24(candles_up, 0, 1, 100.0))
    assert by_sym[SYM].r24 == pytest.approx(5.0)

    assert by_sym["ETHUSDT"].hit1 == calc_hit1(candles_dn, 0, -1, 102.0) == 0
    assert by_sym["ETHUSDT"].exit_r == pytest.approx(calc_exit_r(-1, 100.0, 102.0, 102.5))
    assert by_sym["ETHUSDT"].exit_r == pytest.approx(-1.25)
    assert by_sym["ETHUSDT"].r24 == pytest.approx(calc_r24(candles_dn, 0, -1, 100.0))
    assert by_sym["ETHUSDT"].r24 == pytest.approx(4.0)

    # 2) 与 backtest.run_symbol 在同一组合成数据上的全部推送交易逐条核对
    cs = series(2000, seed=7)
    bt_run = run_symbol(SYM, cs, UtcBucketer(), TrendParams(), include_quiet=False)
    live_rows = [
        {"ts": ev.t, "symbol": ev.symbol, "kind": ev.kind, "d": ev.d, "price": ev.price, "data": ev.to_json()}
        for ev in bt_run.events
    ]
    rep = review_live([SYM], {SYM: cs}, live_rows, cs[0].ts, cs[-1].end, UsCalendar(), include_quiet=False)
    assert len(rep.trades) == len(bt_run.trades)
    for lt, bt in zip(rep.trades, bt_run.trades, strict=True):
        assert lt.hit1 == bt.hit1
        assert lt.exit_r == pytest.approx(bt.exit_r, abs=1e-12)
        assert lt.r24 == pytest.approx(bt.r24, abs=1e-12)
    bt_sum = summarize(bt_run.trades)
    assert rep.overall.line() == bt_sum.line()


# ---- 进行中趋势单独计数、不计入平均 ----
def test_ongoing_trade_counted_separately_and_excluded_from_average():
    cs = [Candle(T0 + i * 900, T0 + (i + 1) * 900, 100.0, 100.5, 99.5, 100.0, 1e6) for i in range(20)]
    cs[-1] = Candle(cs[-1].ts, cs[-1].end, 100.0, 100.0, 99.0, 99.0, 1e6)  # 当前价 99 -> 进行中亏 -0.5R
    events = [
        LiveEvent(SYM, "formed", 1, cs[0].end, 100.0, cs[0].end, 100.0, 98.0, "A"),
        LiveEvent(SYM, "ended", 1, cs[4].end, 104.0, cs[0].end, 100.0, 98.0, "A", reason="stop"),  # +2.0R
        LiveEvent(SYM, "formed", 1, cs[10].end, 100.0, cs[10].end, 100.0, 98.0, "B"),  # 未结束
    ]
    rep = review_live([SYM], {SYM: cs}, events, cs[0].ts, cs[-1].end, UsCalendar())
    assert rep.total_count == 2
    assert rep.ongoing_count == 1
    assert rep.overall.n == 1
    assert rep.overall.exit_r == pytest.approx(2.0)
    ongoing = next(t for t in rep.trades if t.ongoing)
    assert ongoing.exit_price == pytest.approx(99.0)
    assert ongoing.exit_r == pytest.approx(-0.5)
    txt = format_report(rep, show=True)
    assert "实盘结果（已推送 2 条，进行中 1 条）" in txt
    assert "进行中（现价 99.00，-0.50R）" in txt


# ---- ±1 根 15m 配对边界 ----
def test_pairing_tolerance_plus_minus_one_15m_bar():
    def _mk_live(sym, d, t):
        return LiveEvent(sym, "formed", d, t, 100.0, t, 100.0, 98.0, "A")

    def _mk_rep(sym, d, t):
        return TrendEvent("formed", sym, d, t, 100.0, t, 100.0, 98.0, 98.0, "A")

    live = [
        _mk_live(SYM, 1, T0 + 10 * 900),   # 精确匹配
        _mk_live(SYM, 1, T0 + 30 * 900),   # +1 根 15m 匹配
        _mk_live(SYM, -1, T0 + 50 * 900),  # 差 2 根 15m 不匹配
        _mk_live("NVDA.US", 1, T0 + 70 * 900),  # 方向相反不匹配
    ]
    replay = [
        _mk_rep(SYM, 1, T0 + 10 * 900),
        _mk_rep(SYM, 1, T0 + 31 * 900),
        _mk_rep(SYM, -1, T0 + 52 * 900),
        _mk_rep("NVDA.US", -1, T0 + 70 * 900),
    ]
    matched, live_only, replay_only = pair_formed_events(live, replay)
    assert len(matched) == 2
    assert len(live_only) == 2
    assert len(replay_only) == 2


# ---- 市场分组、回测基线、样本量提示 ----
def test_market_grouping_baselines_and_sample_size_warning():
    cs_c = [Candle(T0 + i * 900, T0 + (i + 1) * 900, 100.0, 101.0, 99.0, 100.0, 1e6) for i in range(10)]
    cs_u = _us_day_candles(UsCalendar(), 2026, 11, 25)
    events = [
        LiveEvent("BTCUSDT", "formed", 1, cs_c[0].end, 100.0, cs_c[0].end, 100.0, 98.0, "A"),
        LiveEvent("BTCUSDT", "ended", 1, cs_c[4].end, 102.0, cs_c[0].end, 100.0, 98.0, "A", reason="stop"),
        LiveEvent("NVDA.US", "formed", 1, cs_u[0].end, 100.0, cs_u[0].end, 100.0, 98.0, "B"),
        LiveEvent("NVDA.US", "ended", 1, cs_u[4].end, 101.0, cs_u[0].end, 100.0, 98.0, "B", reason="stop"),
        LiveEvent("XAUUSDT", "formed", 1, cs_c[0].end, 100.0, cs_c[0].end, 100.0, 98.0, "A"),
        LiveEvent("XAUUSDT", "ended", 1, cs_c[4].end, 103.0, cs_c[0].end, 100.0, 98.0, "A", reason="stop"),
    ]
    rep = review_live(
        ["BTCUSDT", "NVDA.US", "XAUUSDT"],
        {"BTCUSDT": cs_c, "NVDA.US": cs_u, "XAUUSDT": cs_c},
        events,
        start=min(cs_c[0].ts, cs_u[0].ts),
        end=max(cs_c[-1].end, cs_u[-1].end),
        cal=UsCalendar(),
    )
    assert set(rep.by_market) == {"CRYPTO", "US", "CMDTY"}
    txt = format_report(rep)
    assert "回测 +0.59R" in txt
    assert "回测 +1.04R" in txt
    assert "回测 +0.22R" in txt
    assert "大宗商品" in txt and "回测 —" in txt
    assert "样本少，仅供参考" in txt

    # n >= 30 时不再打印“样本少，仅供参考”
    many_events = []
    for k in range(30):
        t_f = T0 + (k * 4 + 1) * 900
        t_e = T0 + (k * 4 + 3) * 900
        many_events.append(LiveEvent(SYM, "formed", 1, t_f, 100.0, t_f, 100.0, 98.0, "A"))
        many_events.append(LiveEvent(SYM, "ended", 1, t_e, 101.0, t_f, 100.0, 98.0, "A", reason="stop"))
    rep30 = review_live([SYM], {SYM: cs_c}, many_events, T0, T0 + 200 * 900, UsCalendar())
    assert rep30.overall.n == 30
    assert "样本少，仅供参考" not in format_report(rep30)


# ---- trend-backtest 回归：重构公共函数后输出必须与改动前完全一致 ----
def test_backtest_output_unchanged_regression():
    cs = series(2000, seed=7)
    r1 = run_symbol(SYM, cs, UtcBucketer())
    r2 = run_symbol(SYM, cs, UtcBucketer(), include_quiet=True)
    rep = report([r1])

    assert len(r1.trades) == 2
    assert len(r2.trades) == 4
    assert r1.trades[0].t == 1768229100 and r1.trades[0].hit1 == 0
    assert r1.trades[0].exit_r == pytest.approx(-1.1506572075022088, abs=1e-12)
    assert r1.trades[0].r24 == pytest.approx(-0.34072006757521756, abs=1e-12)
    assert r1.trades[1].t == 1768555800 and r1.trades[1].hit1 == 1
    assert r1.trades[1].exit_r == pytest.approx(-1.0321951043851316, abs=1e-12)
    assert r1.trades[1].r24 == pytest.approx(-1.4084436512698195, abs=1e-12)

    assert rep["signals"].line() == "n=2  先到+1R 50.0%  平均 -1.09R  中位 -1.09R  24h -0.87%"
    assert rep["random"].line() == "n=138  先到+1R 57.7%  平均 -0.89R  中位 -0.27R  24h -0.20%"
    assert rep["grade_A"].line() == "n=1  先到+1R 0.0%  平均 -1.15R  中位 -1.15R  24h -0.34%"
    assert rep["grade_B"].line() == "n=1  先到+1R 100.0%  平均 -1.03R  中位 -1.03R  24h -1.41%"
    assert rep["up"].line() == "n=1  先到+1R 100.0%  平均 -1.03R  中位 -1.03R  24h -1.41%"
    assert rep["down"].line() == "n=1  先到+1R 0.0%  平均 -1.15R  中位 -1.15R  24h -0.34%"
    assert rep["per_symbol_week"][SYM] == pytest.approx(0.672, abs=1e-12)


# ---- CLI 边界检查 ----
async def test_cli_missing_db_invalid_days_and_empty_db(tmp_path, capsys):
    db_path = tmp_path / "monitor.db"
    cfg_path = _write_min_config(tmp_path, db_path)

    # 数据库不存在
    assert cli.main(["trend-live-report", "--config", cfg_path]) == 1
    assert "不存在" in capsys.readouterr().err

    # --days <= 0
    assert cli.main(["trend-live-report", "--config", cfg_path, "--days", "0"]) == 1
    assert "--days" in capsys.readouterr().err

    # 空数据库（表已建好，无数据）正常输出
    st = Store(db_path)
    await st.open()
    await st.close()
    assert cli.main(["trend-live-report", "--config", cfg_path, "--days", "30"]) == 0
    out = capsys.readouterr().out
    assert "一致性：线上形成 0 条，重跑 0 条，配对 0；只在线上 0，只在重跑 0" in out
    assert "实盘结果（已推送 0 条，进行中 0 条）" in out
    assert "样本少，仅供参考" in out


# ---- 异常 / 损坏事件 JSON 逐条跳过，不中断报告、不泄露原始 data ----
async def test_corrupt_event_rows_are_skipped_without_crashing_or_leaking_data(tmp_path, monkeypatch, capsys):
    cs = [Candle(T0 + i * 900, T0 + (i + 1) * 900, 100.0, 101.0, 99.0, 100.0, 1e6) for i in range(20)]
    valid_formed_t = cs[1].end
    valid_ended_t = cs[5].end

    db_path = tmp_path / "monitor.db"
    st = Store(db_path)
    await st.open()
    try:
        await st.call(Store.insert_trend_bars, [(SYM, k) for k in cs])
        huge_int = str(10**400)
        bad_rows = [
            # 1) data 是数组 '[]'
            (cs[2].end, SYM, "formed", 1, 100.0, "[]"),
            # 2) data 是 'null'
            (cs[3].end, SYM, "formed", 1, 100.0, "null"),
            # 3) data 是数字 '1'
            (cs[4].end, SYM, "formed", 1, 100.0, "1"),
            # 4) entry_price="invalid"（附带哨兵文本，验证 --show 不泄露原始 data）
            (cs[6].end, SYM, "formed", 1, 100.0, '{"entry_price": "invalid", "stop0": 98.0, "extra": "RAW_DATA_SECRET"}'),
            # 5) t=1e309（OverflowError / 非有限数）
            (cs[7].end, SYM, "formed", 1, 100.0, '{"t": 1e309, "entry_price": 100.0, "stop0": 98.0}'),
            # 6) d=0
            (cs[8].end, SYM, "formed", 0, 100.0, '{"d": 0, "entry_price": 100.0, "stop0": 98.0}'),
            # 7) stop0 缺失
            (cs[9].end, SYM, "formed", 1, 100.0, '{"entry_price": 100.0}'),
            # 8) stop0 为 0
            (cs[10].end, SYM, "formed", 1, 100.0, '{"entry_price": 100.0, "stop0": 0}'),
            # 9) 损坏 JSON 语法
            (cs[11].end, SYM, "formed", 1, 100.0, "{broken_json"),
            # 10) d 为 bool（True 在 Python 里是 int 子类，必须拒绝）
            (cs[12].end, SYM, "formed", 1, 100.0, '{"d": true, "entry_price": 100.0, "stop0": 98.0}'),
            # 11-13) JSON 大整数 10**400（int->float 溢出）：t、entry_price、stop0
            (cs[13].end, SYM, "formed", 1, 100.0, f'{{"t": {huge_int}, "entry_price": 100.0, "stop0": 98.0}}'),
            (cs[14].end, SYM, "formed", 1, 100.0, f'{{"entry_price": {huge_int}, "stop0": 98.0}}'),
            (cs[15].end, SYM, "formed", 1, 100.0, f'{{"entry_price": 100.0, "stop0": {huge_int}}}'),
        ]
        good_rows = [
            (
                valid_formed_t,
                SYM,
                "formed",
                1,
                100.0,
                f'{{"t": {valid_formed_t}, "entry_t": {valid_formed_t}, "entry_price": 100.0, "stop0": 98.0, "grade": "A", "quiet": ""}}',
            ),
            (
                valid_ended_t,
                SYM,
                "ended",
                1,
                102.0,
                f'{{"t": {valid_ended_t}, "entry_t": {valid_formed_t}, "entry_price": 100.0, "stop0": 98.0, "grade": "A", "reason": "stop"}}',
            ),
        ]

        def _insert(store: Store) -> list[int]:
            bad_ids = []
            for r in good_rows:
                store.c.execute(
                    "INSERT INTO trend_events (ts, symbol, kind, d, price, data) VALUES (?,?,?,?,?,?)", r
                )
            for r in bad_rows:
                cur = store.c.execute(
                    "INSERT INTO trend_events (ts, symbol, kind, d, price, data) VALUES (?,?,?,?,?,?)", r
                )
                bad_ids.append(int(cur.lastrowid))
            store.c.commit()
            return bad_ids

        bad_ids = await st.call(_insert)
    finally:
        await st.close()

    cfg_path = _write_min_config(tmp_path, db_path)
    monkeypatch.setattr(cli.time, "time", lambda: float(cs[-1].end))

    rc = cli.main(["trend-live-report", "--config", cfg_path, "BTC", "--days", "2", "--show"])
    assert rc == 0
    out = capsys.readouterr().out
    lines = out.splitlines()

    # 报告顶部紧跟标题行显示跳过条数
    assert lines[0].startswith("趋势实盘复核 ")
    assert lines[1] == f"跳过 {len(bad_rows)} 条无法解析的趋势事件"
    # 只有 1 条合法事件进入一致性与实盘结果统计，坏记录均未混入
    assert "一致性：线上形成 1 条" in out
    assert "实盘结果（已推送 1 条，进行中 0 条）" in out
    assert "n=1" in out and "平均 +1.00R" in out
    # --show 列出每条跳过记录的 id、时间、标的，且绝不输出原始 data 内容
    assert "已跳过的异常事件：" in out
    for bid in bad_ids:
        assert f"id={bid}" in out
    assert "RAW_DATA_SECRET" not in out
    assert "broken_json" not in out
    assert "1e309" not in out


def test_from_row_rejects_out_of_range_ts_and_non_finite_values():
    huge = 10**400
    huge_s = str(huge)
    base = {"id": 1, "ts": T0 + 900, "symbol": SYM, "kind": "formed", "d": 1, "price": 100.0}
    bad_cases = [
        {**base, "data": "[]"},
        {**base, "data": "null"},
        {**base, "data": "1"},
        {**base, "data": '{"entry_price": "invalid", "stop0": 98.0}'},
        {**base, "data": '{"t": 1e309, "stop0": 98.0}'},
        {**base, "data": f'{{"t": {huge_s}, "entry_price": 100.0, "stop0": 98.0}}'},
        {**base, "data": f'{{"entry_t": {huge_s}, "entry_price": 100.0, "stop0": 98.0}}'},
        {**base, "data": f'{{"entry_price": {huge_s}, "stop0": 98.0}}'},
        {**base, "data": f'{{"entry_price": 100.0, "stop0": {huge_s}}}'},
        {**base, "data": f'{{"price": {huge_s}, "stop0": 98.0}}'},
        {**base, "data": f'{{"d": {huge_s}, "stop0": 98.0}}'},
        {**base, "ts": huge, "data": '{"stop0": 98.0}'},
        {**base, "data": '{"t": 0, "stop0": 98.0}'},
        {**base, "data": '{"t": 4102444800, "stop0": 98.0}'},
        {**base, "data": '{"entry_t": -1, "stop0": 98.0}'},
        {**base, "d": 0, "data": '{"stop0": 98.0}'},
        {**base, "data": '{"entry_price": 100.0}'},
        {**base, "data": '{"entry_price": 100.0, "stop0": 0}'},
        {**base, "data": '{"entry_price": 100.0, "stop0": -5}'},
        {**base, "data": '{"entry_price": NaN, "stop0": 98.0}'},
        {**base, "ts": 0, "data": '{"stop0": 98.0}'},
    ]
    for row in bad_cases:
        with pytest.raises(ValueError):
            LiveEvent.from_row(row)

    rep = review_live([SYM], {SYM: []}, bad_cases, T0, T0 + 86400, UsCalendar())
    assert len(rep.skipped) == len(bad_cases)
    assert rep.consistency.live_formed == 0
    assert rep.total_count == 0
    assert rep.overall.n == 0
    txt = format_report(rep, show=True)
    assert f"跳过 {len(bad_cases)} 条无法解析的趋势事件" in txt
    assert huge_s not in txt


# ---- 字符串字段清洗（surrogate / 控制字符 / 超长 / grade 兜底）与真实 UTF-8 子进程 CLI 输出 ----
def test_clean_text_and_grade_sanitization():
    with pytest.raises(ValueError):
        _clean_text(123, 64)
    assert _clean_text("a \ud800\x00\x1b[31m\x7fb", 64) == "a ?[31mb"
    assert len(_clean_text("x" * 200, 64)) == 64

    base = {"id": 1, "ts": T0 + 900, "symbol": SYM, "kind": "formed", "d": 1, "price": 100.0}
    # 非法 grade 字符串不判整条无效，显示为 "?"
    for raw_grade in ("\\ud800", "C", "Z", "TOOLONG"):
        ev = LiveEvent.from_row({**base, "data": f'{{"stop0": 98.0, "grade": "{raw_grade}"}}'})
        assert ev.grade == "?"
    assert LiveEvent.from_row({**base, "data": '{"stop0": 98.0, "grade": "A"}'}).grade == "A"
    assert LiveEvent.from_row({**base, "data": '{"stop0": 98.0, "grade": "B"}'}).grade == "B"

    # 非 str 仍判无效
    for bad_data in (
        '{"stop0": 98.0, "grade": 123}',
        '{"stop0": 98.0, "quiet": ["a"]}',
        '{"stop0": 98.0, "reason": 456}',
    ):
        with pytest.raises(ValueError):
            LiveEvent.from_row({**base, "data": bad_data})

    # quiet / reason 含 surrogate、控制字符与超长字符串会被清洗并截断到 64
    ev_q = LiveEvent.from_row(
        {
            **base,
            "data": f'{{"stop0": 98.0, "quiet": "追远 \\ud800\\u0000\\u001b\\u007f{"长" * 100}", "reason": "stop \\ud800\\u0007{"因" * 100}"}}',
        }
    )
    assert len(ev_q.quiet) == 64 and ev_q.quiet.startswith("追远 ?")
    assert len(ev_q.reason) == 64 and ev_q.reason.startswith("stop ?")
    ev_q.quiet.encode("utf-8")
    ev_q.reason.encode("utf-8")


async def test_cli_subprocess_utf8_handles_surrogates_controls_and_long_strings(tmp_path):
    now = int(time.time())
    end = now - now % 900
    t_start = end - 20 * 900
    cs = [Candle(t_start + i * 900, t_start + (i + 1) * 900, 100.0, 101.0, 99.0, 100.0, 1e6) for i in range(20)]

    db_path = tmp_path / "monitor.db"
    st = Store(db_path)
    await st.open()
    try:
        await st.call(Store.insert_trend_bars, [(SYM, k) for k in cs])
        long_q = "长" * 100
        long_r = "因" * 100
        rows = [
            # 未推送事件：grade 含孤立 surrogate，quiet 含 surrogate + 控制字符 + 超长文本
            (
                cs[2].end,
                SYM,
                "formed",
                1,
                100.0,
                f'{{"t": {cs[2].end}, "entry_t": {cs[2].end}, "entry_price": 100.0, "stop0": 98.0, '
                f'"grade": "\\ud800", "quiet": "追远 \\ud800\\u0000\\u001b[31m\\u007f{long_q}"}}',
            ),
            # 已推送并结束事件：grade 非 A/B 且含控制字符，ended reason 含 surrogate + 控制字符 + 超长文本
            (
                cs[5].end,
                SYM,
                "formed",
                1,
                100.0,
                f'{{"t": {cs[5].end}, "entry_t": {cs[5].end}, "entry_price": 100.0, "stop0": 98.0, '
                f'"grade": "X\\u001b[31m", "quiet": ""}}',
            ),
            (
                cs[10].end,
                SYM,
                "ended",
                1,
                102.0,
                f'{{"t": {cs[10].end}, "entry_t": {cs[5].end}, "entry_price": 100.0, "stop0": 98.0, '
                f'"grade": "A", "reason": "stop \\ud800\\u0007\\u001b[31m\\u007f{long_r}"}}',
            ),
        ]

        def _insert(store: Store) -> None:
            for r in rows:
                store.c.execute(
                    "INSERT INTO trend_events (ts, symbol, kind, d, price, data) VALUES (?,?,?,?,?,?)", r
                )
            store.c.commit()

        await st.call(_insert)
    finally:
        await st.close()

    cfg_path = _write_min_config(tmp_path, db_path)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "market_monitor_v3.cli",
            "trend-live-report",
            "--config",
            cfg_path,
            "BTC",
            "--days",
            "30",
            "--include-quiet",
            "--show",
        ],
        capture_output=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stderr == b""
    out = proc.stdout.decode("utf-8")  # 严格 UTF-8 解码，不能有异常或未替换 surrogate
    assert "趋势实盘复核" in out
    assert "跳过" not in out
    assert "实盘结果（含未推送共 2 条，进行中 1 条）" in out
    assert " 涨 ? " in out
    assert "追远 ?[31m" in out
    assert "stop ?[31m" in out
    assert "长" * 70 not in out
    assert "因" * 70 not in out
    for ch in ("\x00", "\x07", "\x1b", "\x7f"):
        assert ch not in out
