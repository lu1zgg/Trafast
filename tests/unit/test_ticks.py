"""V4 P2 逐笔层：大单门槛、分钟摘要、大单流向标签、旧配置兼容。"""
import json
import logging
import math
import sqlite3
import tomllib

import pytest
from pydantic import ValidationError

from market_monitor_v3.cli import main as cli_main
from market_monitor_v3.config import REMOVED_TICK_KEYS, load_config
from market_monitor_v3.feeds.binance_trades import parse_agg_trade
from market_monitor_v3.migrate import migrate_file, migrate_text
from market_monitor_v3.render import to_plain
from market_monitor_v3.ticks import (
    N_BUCKETS,
    REF_MAX_TRADES_LONG,
    REF_MAX_TRADES_SHORT,
    DeviantFilter,
    TickHub,
    TickMinute,
    Trade,
    bucket_of,
    bucket_value,
    quantile,
)
from tests.helpers import Harness, et_ts, make_cfg, utc_ts

T0 = utc_ts(2026, 11, 24, 3, 0)
S = "BTCUSDT"
QQQ = "QQQ.US"


def hub(clock=None, **ticks):
    cfg = make_cfg(stocks={"enabled": False}, ticks={"min_trades": 100, "flow_min_samples": 10, **ticks})
    h = Harness(cfg)
    hb = TickHub(cfg.ticks, h.params, h.engine.session_for, clock=clock or (lambda: T0 + 86400))
    counts = [0] * N_BUCKETS
    counts[bucket_of(100.0)] = 5000
    hb.load_hists([(S, "2026-11-23", "*", counts)])
    return hb, h


def stock_hub(sym: str = QQQ, clock=None, **ticks):
    cfg = make_cfg(
        stocks={"enabled": True, "symbols": [sym]},
        crypto={"enabled": False},
        commodities={"enabled": False},
        ticks={"min_trades": 100, "flow_min_samples": 10, **ticks},
    )
    h = Harness(cfg)
    hb = TickHub(cfg.ticks, h.params, h.engine.session_for, clock=clock or (lambda: et_ts(2026, 11, 25, 0, 0)))
    counts = [0] * N_BUCKETS
    counts[bucket_of(50_000.0)] = 5000
    hb.load_hists([(sym, "2026-11-23", "REG", counts), (sym, "2026-11-23", "ON", counts)])
    return hb, h


def test_histogram_quantiles():
    counts = [0] * N_BUCKETS
    counts[bucket_of(100)] = 98
    counts[bucket_of(50_000)] = 2
    assert math.isclose(quantile(counts, 0.5), bucket_value(bucket_of(100)))
    assert quantile(counts, 0.99) == bucket_value(bucket_of(50_000))
    assert quantile([0] * N_BUCKETS, 0.5) is None
    assert 90 < bucket_value(bucket_of(100)) < 110


def test_minute_summary_and_big_flow():
    hb, _ = hub()
    hb.load_minutes([TickMinute(S, T0 - 3600 + 60 * i, "CWD", 10, 0, 0, 1, 1000.0, 0.0) for i in range(30)])
    t = T0 + 5
    for i in range(5):
        hb.on_trade(Trade(S, t + i, 100.0, 200.0, +1))  # 每笔 $20,000：大单，主动买
    hb.on_trade(Trade(S, t + 6, 100.0, 1.0, -1))  # $100：不是大单
    net, ratio = hb.flow(S, T0 + 60)
    assert net == 100_000 and ratio > 3
    hb.roll(T0 + 60 + 6)
    mins, hists = hb.drain()
    (m,) = mins
    assert (m.n, m.big_n, m.buy, m.sell, m.big_buy) == (6, 5, 100_000, 100, 100_000)
    assert hists and hists[0][0] == S


def test_flow_needs_baseline():
    hb, _ = hub(flow_min_samples=1000)
    hb.on_trade(Trade(S, T0 + 1, 100.0, 200.0, +1))
    assert hb.flow(S, T0 + 60) is None


def test_engine_flow_tag_on_card():
    h = Harness()
    h.engine.flow = lambda sym, ts: (2e6, 4.0)
    t = h.seed(S, T0, 100.0)
    h.bars(S, t, [100.7, 100.65])
    text = to_plain(h.sends()[0].text)
    assert "5 分钟大单净买入 $2.00M｜常态的 4.0 倍" in text
    # 方向相反或倍数不够：只记在 reason 里，卡片不写
    h2 = Harness()
    h2.engine.flow = lambda sym, ts: (-2e6, -4.0)
    t = h2.seed(S, T0, 100.0)
    h2.bars(S, t, [100.7, 100.65])
    assert "大单" not in to_plain(h2.sends()[0].text)
    assert h2.signals[0].reason["flow_ratio"] == -4.0


def test_parse_agg_trade():
    msg = {"stream": "btcusdt@aggTrade", "data": {"e": "aggTrade", "s": "BTCUSDT", "p": "97000.5", "q": "0.25", "T": 1795491000123, "m": True}}
    t = parse_agg_trade(msg)
    assert t.symbol == S and t.side == -1 and t.price == 97000.5 and math.isclose(t.ts, 1795491000.123)
    msg["data"]["m"] = False
    assert parse_agg_trade(msg).side == 1
    assert parse_agg_trade({"data": {"e": "kline"}}) is None


def test_tick_tables_roundtrip_and_drops_legacy_shadow_table(tmp_path):
    from market_monitor_v3.store import Store

    db = tmp_path / "t.db"
    # 模拟旧库里残留的 tick_shadow 表，启动时应自动清理
    raw = sqlite3.connect(str(db))
    raw.execute("CREATE TABLE tick_shadow (id INTEGER PRIMARY KEY, ts REAL, data TEXT)")
    raw.execute("INSERT INTO tick_shadow (ts, data) VALUES (1.0, '{}')")
    raw.commit()
    raw.close()

    hb, _ = hub()
    hb.on_trade(Trade(S, T0 + 5, 100.0, 200.0, +1))
    hb.on_trade(Trade(S, T0 + 200, 101.1, 1.0, +1))
    hb.roll(T0 + 400)
    mins, hists = hb.drain()
    st = Store(db)
    st.open_sync()
    try:
        tables = {r["name"] for r in st.c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "tick_shadow" not in tables
        st.tick_save(mins, hists)
        st.tick_save(mins, hists)  # 重复写不报错
        assert len(st.tick_minutes(T0 - 60)) == len(mins)
        assert {h[1] for h in st.tick_hists("2026-11-01")} >= {"2026-11-24"}
    finally:
        st.close_sync()


async def test_runtime_wires_tick_layer(tmp_path):
    from market_monitor_v3.app import Runtime
    from market_monitor_v3.config import Secrets
    from market_monitor_v3.engine import Engine
    from market_monitor_v3.store import Store

    cfg = make_cfg(
        stocks={"enabled": False},
        general={"state_dir": str(tmp_path), "control_socket": str(tmp_path / "c.sock")},
        ticks={"min_trades": 100},
    )
    rt = Runtime(cfg, None, Secrets("x", None), clock=lambda: T0 + 30)
    await rt.store.open()
    try:
        counts = [0] * N_BUCKETS
        counts[bucket_of(100.0)] = 5000
        await rt.store.call(Store.tick_save, [], [(S, "2026-11-23", "*", counts)])
        rt.engine = Engine(cfg, rt.params, rt.cal, rt.baselines, rt.sink)
        await rt._start_ticks()
        assert rt.binance_trades is not None and rt.engine.flow is not None
        rt.binance_trades.handle(
            json.dumps({"data": {"e": "aggTrade", "s": S, "p": "100", "q": "500", "T": (T0 + 1) * 1000, "m": False}})
        )
        assert rt.ticks.syms[S].big_thr is not None and rt.ticks.stats["big"] == 1
        rt.ticks.roll(T0 + 70)
        await rt.save_ticks(force=True)
        assert len(await rt.store.call(Store.tick_minutes, T0 - 60)) == 1
        status = rt.ticks_text(T0 + 30)
        assert "逐笔：" in status and "大单门槛就绪：BTC" in status and "剔除偏离成交 0 笔（重锚 0 次）" in status and "影子" not in status
        # 紧接着来一笔偏离市价 2% 的成交：被剔除并在 /status 里显示
        rt.binance_trades.handle(
            json.dumps({"data": {"e": "aggTrade", "s": S, "p": "98", "q": "500", "T": (T0 + 5) * 1000, "m": True}})
        )
        assert rt.ticks.stats["deviant"] == 1 and rt.ticks.stats["reanchor"] == 0
        assert "剔除偏离成交 1 笔（重锚 0 次）" in rt.ticks_text(T0 + 30)
    finally:
        await rt.store.close()


def test_deviant_repeated_phantom_prints_excluded():
    """复现 QQQ 每隔十几分钟出现一次、偏离市价约 2% 的 $65,406,627 假成交：全部剔除，不进大单和直方图，不拉偏参考价。"""
    hb, _ = stock_hub(QQQ)
    t_start = et_ts(2026, 11, 24, 10, 30)  # 美东正常盘 REG
    phantom_notional = 65_406_627.0
    phantom_price = 490.0
    phantom_qty = phantom_notional / phantom_price
    phantom_bucket = bucket_of(phantom_notional)
    phantom_minutes = {5, 19, 33, 47}
    normal_count = 0

    # 回放 50 分钟：每 10 秒一笔贴市价成交，市价在 $500 附近微幅上行
    for sec in range(0, 50 * 60, 10):
        px = 500.0 + (sec / (50 * 60)) * 2.0
        hb.on_trade(Trade(QQQ, t_start + sec, px, 100.0, +1, "REG"))
        normal_count += 1
        minute_idx, sec_in_min = divmod(sec, 60)
        if minute_idx in phantom_minutes and sec_in_min == 20:
            hb.on_trade(Trade(QQQ, t_start + sec + 1, phantom_price, phantom_qty, -1, "REG"))
            # 假成交之后紧跟一笔正常成交：参考价未被拉偏，正常成交照常计入
            hb.on_trade(Trade(QQQ, t_start + sec + 2, px, 100.0, +1, "REG"))
            normal_count += 1

    assert hb.stats["deviant"] == len(phantom_minutes)
    assert hb.stats["big"] == 0
    hb.roll(t_start + 52 * 60)
    mins, hists = hb.drain()
    assert sum(m.n for m in mins) == normal_count
    assert sum(m.sell for m in mins) == 0.0
    assert sum(m.big_sell for m in mins) == 0.0
    assert sum(m.big_n for m in mins) == 0
    # 假成交金额所在的直方图格子保持为 0
    day_hists = [counts for sym, day, skey, counts in hists if sym == QQQ and day == "2026-11-24" and skey == "REG"]
    assert len(day_hists) == 1
    assert day_hists[0][phantom_bucket] == 0
    assert sum(day_hists[0]) == normal_count


def test_deviant_near_market_big_trade_and_session_floor():
    """贴着市价的大单照常计入；偏离门槛取 max(0.5%, 该时段 1 分钟地板)。"""
    hb, _ = stock_hub(QQQ)
    t_reg = et_ts(2026, 11, 24, 10, 30)
    hb.on_trade(Trade(QQQ, t_reg + 1, 500.0, 100.0, +1, "REG"))  # 建参考价 $500
    # 贴市价 -0.2% 的大单（$5M）：远小于 REG 门槛 0.5%，应正常计入大单卖出
    hb.on_trade(Trade(QQQ, t_reg + 5, 499.0, 10_000.0, -1, "REG"))
    assert hb.stats["deviant"] == 0
    assert hb.stats["big"] == 1
    hb.roll(t_reg + 70)
    mins, _ = hb.drain()
    assert len(mins) == 1
    assert mins[0].big_n == 1 and math.isclose(mins[0].big_sell, 4_990_000.0)

    # 夜盘 ON 的 1 分钟地板是 0.8%（> 0.5%）：偏离 0.9% 被剔除，偏离 0.7% 照常计入
    t_on = et_ts(2026, 11, 24, 21, 0)
    hb.on_trade(Trade(QQQ, t_on + 1, 500.0, 100.0, +1, "ON"))
    hb.on_trade(Trade(QQQ, t_on + 2, 504.5, 10_000.0, +1, "ON"))  # +0.9% > 0.8% -> 剔除
    assert hb.stats["deviant"] == 1
    hb.on_trade(Trade(QQQ, t_on + 3, 503.5, 10.0, +1, "ON"))  # +0.7% <= 0.8%（且 > 0.5%）-> 计入
    assert hb.stats["deviant"] == 1


def test_deviant_continuous_3pct_drop_not_filtered():
    """价格连续下跌 3%（每笔只差一点）：参考价 30 秒内跟上，所有成交（含大单）都不被误剔。"""
    hb, _ = stock_hub(QQQ)
    t = et_ts(2026, 11, 24, 11, 0)
    steps = 60
    big_steps = {15, 35, 55}
    expected_big_sell = 0.0
    for i in range(steps):
        # 2 分钟内均匀下跌 3%（每 2 秒跌 0.05%，30 秒内仅差 ~0.375% < 0.5%）
        px = 500.0 * (1.0 - 0.03 * i / (steps - 1))
        qty = 2000.0 if i in big_steps else 100.0
        if i in big_steps:
            expected_big_sell += px * qty
        hb.on_trade(Trade(QQQ, t + i * 2, px, qty, -1, "REG"))

    assert hb.stats["deviant"] == 0
    assert hb.stats["big"] == len(big_steps)
    hb.roll(t + 300)
    mins, _ = hb.drain()
    assert sum(m.n for m in mins) == steps
    assert sum(m.big_n for m in mins) == len(big_steps)
    assert math.isclose(sum(m.big_sell for m in mins), expected_big_sell, rel_tol=1e-9)


def test_deviant_cold_start_and_window_expiry():
    """冷启动第一笔及静默超过 30 秒后的第一笔（无参考价）照常计入。"""
    hb, _ = hub()
    # 冷启动第一笔即是大单：无参考价，照常计入
    hb.on_trade(Trade(S, T0 + 1, 100.0, 200.0, +1))
    assert hb.stats["deviant"] == 0 and hb.stats["big"] == 1
    # 5 秒内偏离 -2%（> 0.5%）：剔除
    hb.on_trade(Trade(S, T0 + 6, 98.0, 200.0, -1))
    assert hb.stats["deviant"] == 1 and hb.stats["big"] == 1
    # 静默 35 秒（超过 30 秒窗口，参考价过期）：跳价 2% 也照常计入并建立新参考价
    hb.on_trade(Trade(S, T0 + 40, 102.0, 200.0, +1))
    assert hb.stats["deviant"] == 1 and hb.stats["big"] == 2
    # 紧接着以新参考价 $102 为准，回归旧价 $100（偏离 ~2%）会被剔除
    hb.on_trade(Trade(S, T0 + 45, 100.0, 200.0, -1))
    assert hb.stats["deviant"] == 2 and hb.stats["big"] == 2


def test_deviant_instant_gap_reanchors_after_three_trades():
    """1 秒内瞬间跳空 -1% 后持续成交：最多前 3 笔被剔除并触发重锚（不回补），第 4 笔起全部正常计入。"""
    hb, _ = stock_hub(QQQ)
    t = et_ts(2026, 11, 24, 11, 10)
    # 跳空前在 $500 正常成交
    for i in range(5):
        hb.on_trade(Trade(QQQ, t + i * 0.2, 500.0, 100.0, +1, "REG"))

    # 1 秒内瞬间跳空 -1% 至 $495 并持续成交（共 10 笔，含大单）
    gap_prices = [495.0, 494.9, 495.1, 495.0, 494.8, 494.7, 494.9, 495.0, 494.8, 494.6]
    for i, px in enumerate(gap_prices):
        qty = 2000.0 if i in (0, 3, 6) else 100.0  # 第 1 笔大单在重锚前被剔除；第 4、7 笔大单正常计入
        hb.on_trade(Trade(QQQ, t + 2.0 + i * 0.1, px, qty, -1, "REG"))

    assert hb.stats["deviant"] == 3
    assert hb.stats["reanchor"] == 1
    assert hb.stats["big"] == 2
    hb.roll(t + 120)
    mins, _ = hb.drain()
    assert len(mins) == 1
    # 5 笔跳空前 + 7 笔重锚后 = 12 笔；前 3 笔跳空保持剔除不回补
    assert mins[0].n == 12
    assert mins[0].big_n == 2
    assert math.isclose(mins[0].big_sell, 495.0 * 2000.0 + 494.9 * 2000.0, rel_tol=1e-9)

    # 方向相反的偏离（+2%、-2%、-2%）不能触发重锚
    t2 = et_ts(2026, 11, 24, 11, 15)
    hb.on_trade(Trade(QQQ, t2, 500.0, 100.0, +1, "REG"))
    hb.on_trade(Trade(QQQ, t2 + 0.1, 510.0, 100.0, +1, "REG"))  # +2%
    hb.on_trade(Trade(QQQ, t2 + 0.2, 490.0, 100.0, -1, "REG"))  # -2%（反向，连击重置为 1）
    hb.on_trade(Trade(QQQ, t2 + 0.3, 490.0, 100.0, -1, "REG"))  # -2%（连击 2 < 3）
    assert hb.stats["reanchor"] == 1
    assert hb.stats["deviant"] == 6


def test_deviant_interleaved_and_same_second_phantom_prints_never_reanchor():
    """假成交每隔几笔正常成交出现一次、甚至同一秒内出现 2 笔但夹着正常成交：全部剔除、不重锚、参考价不被带偏。"""
    hb, _ = stock_hub(QQQ)
    t = et_ts(2026, 11, 24, 11, 20)
    phantom_qty = 65_406_627.0 / 490.0
    normal_n = 0
    phantom_n = 0

    # 先建参考价
    for i in range(4):
        hb.on_trade(Trade(QQQ, t + i * 0.2, 500.0, 100.0, +1, "REG"))
        normal_n += 1

    # 场景 1：每 3 笔正常成交夹 1 笔假成交，重复 5 轮
    ts = t + 2.0
    for _ in range(5):
        hb.on_trade(Trade(QQQ, ts, 490.0, phantom_qty, -1, "REG"))
        phantom_n += 1
        ts += 0.1
        for _ in range(3):
            hb.on_trade(Trade(QQQ, ts, 500.1, 100.0, +1, "REG"))
            normal_n += 1
            ts += 0.1

    # 场景 2：同一秒内出现 2 笔假成交，中间夹正常成交；以及连着 2 笔假成交后紧跟正常成交
    base = t + 10.0
    hb.on_trade(Trade(QQQ, base + 0.1, 490.0, phantom_qty, -1, "REG"))
    hb.on_trade(Trade(QQQ, base + 0.2, 500.0, 100.0, +1, "REG"))
    hb.on_trade(Trade(QQQ, base + 0.3, 490.0, phantom_qty, -1, "REG"))
    hb.on_trade(Trade(QQQ, base + 0.4, 500.0, 100.0, +1, "REG"))
    # 连着 2 笔假成交（< 3 笔）后跟正常成交，连击被清空
    hb.on_trade(Trade(QQQ, base + 0.5, 490.0, phantom_qty, -1, "REG"))
    hb.on_trade(Trade(QQQ, base + 0.6, 490.0, phantom_qty, -1, "REG"))
    hb.on_trade(Trade(QQQ, base + 0.7, 500.0, 100.0, +1, "REG"))
    hb.on_trade(Trade(QQQ, base + 0.8, 490.0, phantom_qty, -1, "REG"))
    hb.on_trade(Trade(QQQ, base + 0.9, 500.0, 100.0, +1, "REG"))
    phantom_n += 5
    normal_n += 4

    assert hb.stats["deviant"] == phantom_n
    assert hb.stats["reanchor"] == 0
    assert hb.stats["big"] == 0
    hb.roll(t + 120)
    mins, _ = hb.drain()
    assert sum(m.n for m in mins) == normal_n
    assert sum(m.big_sell for m in mins) == 0.0
    assert sum(m.sell for m in mins) == 0.0


def test_deviant_fixed_timestamp_bounded_memory():
    """同一时间戳连续 10 万笔成交，长短两个参考窗口都不超过容量上限，且偏离判断保持有效。"""
    hb, _ = hub(clock=lambda: T0 + 10)
    for _ in range(100_000):
        hb.on_trade(Trade(S, T0, 100.0, 1.0, +1, "CWD"))
    st = hb.deviant._states[S]
    assert len(st.win30.trades) == REF_MAX_TRADES_LONG
    assert len(st.win5.trades) == REF_MAX_TRADES_SHORT
    assert math.isclose(st.win30.current_ref(hb.deviant.window_s), 100.0, rel_tol=1e-9)
    assert math.isclose(st.win5.current_ref(hb.deviant.short_window_s), 100.0, rel_tol=1e-9)
    # 满容量后偏离 2% 的假成交依然被剔除
    hb.on_trade(Trade(S, T0, 98.0, 200.0, -1, "CWD"))
    assert hb.stats["deviant"] == 1


def test_deviant_future_and_out_of_order_timestamps():
    """未来时间戳（> 本机 +60s）与过期乱序时间戳不进参考窗口、不撑大窗口、不触发重锚，仍按当前参考价判断偏离。"""
    now_box = [T0 + 100.0]
    hb, _ = stock_hub(QQQ, clock=lambda: now_box[0])
    t = T0 + 95.0
    for i in range(3):
        hb.on_trade(Trade(QQQ, t + i, 500.0, 100.0, +1, "REG"))
    st = hb.deviant._states[QQQ]
    assert (len(st.win30.trades), len(st.win5.trades)) == (3, 3)

    # 未来时间戳（超前本机 61 秒）：正常价不进窗、不淘汰已有正常数据；偏离价照常剔除且不触发重锚
    future_ts = now_box[0] + 61.0
    for _ in range(20):
        hb.on_trade(Trade(QQQ, future_ts, 500.0, 100.0, +1, "REG"))
    assert (len(st.win30.trades), len(st.win5.trades)) == (3, 3)
    assert st.win30.max_ts == t + 2
    for _ in range(5):
        hb.on_trade(Trade(QQQ, future_ts, 490.0, 100.0, -1, "REG"))
    assert hb.stats["deviant"] == 5 and hb.stats["reanchor"] == 0
    assert (len(st.win30.trades), len(st.win5.trades)) == (3, 3)

    # 比 30 秒窗最新成交早超过 30 秒的乱序成交：不进窗、不触发重锚，仍按当前参考价判断
    old_ts = t - 40.0
    for _ in range(10):
        hb.on_trade(Trade(QQQ, old_ts, 500.0, 100.0, +1, "REG"))
    assert (len(st.win30.trades), len(st.win5.trades)) == (3, 3)
    for _ in range(4):
        hb.on_trade(Trade(QQQ, old_ts, 490.0, 100.0, -1, "REG"))
    assert hb.stats["deviant"] == 9 and hb.stats["reanchor"] == 0

    # 早于 5 秒窗但在 30 秒窗内的轻微乱序：只进 30 秒窗，不进 5 秒窗
    mid_ts = t - 10.0
    hb.on_trade(Trade(QQQ, mid_ts, 500.0, 100.0, +1, "REG"))
    assert (len(st.win30.trades), len(st.win5.trades)) == (4, 3)


def test_deviant_extreme_numeric_values_no_crash():
    """极端浮点值（1e-308 × 1e308、下溢、上溢、异常窗口状态）不引发 ZeroDivisionError 且不污染窗口。"""
    _, h = hub()
    df = DeviantFilter(h.params, clock=lambda: T0 + 100.0)

    # Codex 复现场景：连续两笔 price=1e-308, qty=1e308，接着一笔正常价成交
    assert df.check(S, T0 + 1, 1e-308, 1e308, "CWD") == (False, False)
    assert df.check(S, T0 + 2, 1e-308, 1e308, "CWD") == (False, False)
    # 第 3 笔正常价成交不得抛 ZeroDivisionError
    dev, _ = df.check(S, T0 + 3, 100.0, 1.0, "CWD")
    assert dev is True

    # 乘积下溢为 0 或上溢为 inf 的成交不进入参考窗口
    df2 = DeviantFilter(h.params, clock=lambda: T0 + 100.0)
    assert df2.check(S, T0 + 1, 1e-200, 1e-200, "CWD") == (False, False)
    assert df2.check(S, T0 + 2, 1e200, 1e200, "CWD") == (False, False)
    st2 = df2._states[S]
    assert len(st2.win30.trades) == 0 and len(st2.win5.trades) == 0

    # 窗口内部状态已异常（例如累计 qty 溢出成 inf 导致 ref=0）时重算一次，仍异常则清空并回退为无参考价
    st2.win30.trades.extend([(T0 + 1, 1.0, 1e308), (T0 + 2, 1.0, 1e308)])
    st2.win30.amt = 2.0
    st2.win30.qty = float("inf")
    st2.win30.max_ts = T0 + 2
    assert st2.win30.ref_price(T0 + 3, 30.0) is None
    assert len(st2.win30.trades) == 0
    assert df2.check(S, T0 + 3, 100.0, 1.0, "CWD") == (False, False)


LEGACY_TICKS_TOML = """\
[telegram]
chat_id = -100123

[commodities]
enabled = true

[ticks]                         # V4 逐笔层注释
enabled = true
crypto = true
stocks = false
shadow = true                   # 旧配置项
jump_min_pct = 1.5
jump_floor_mult = 2.0
jump_notional_mult = 5.0
accept_s = 20
accept_min_trades = 3
accept_retain = 0.6
big_quantile = 0.98             # 保留项
flow_mult = 4.5
flow_tag = false

[weekend_perp]
enabled = false
"""


def test_legacy_tick_keys_ignored_with_warning(tmp_path, caplog):
    p = tmp_path / "config.toml"
    p.write_text(LEGACY_TICKS_TOML, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="market_monitor_v3.config"):
        cfg = load_config(p)
    assert cfg.ticks.enabled is True
    assert cfg.ticks.stocks is False
    assert cfg.ticks.big_quantile == 0.98
    assert cfg.ticks.flow_mult == 4.5
    assert cfg.ticks.flow_tag is False
    assert any("已下线的配置项" in r.message and "shadow" in r.message for r in caplog.records)
    # 真正未知的键仍被 extra="forbid" 拦截
    with pytest.raises(ValidationError):
        make_cfg(ticks={"unknown_key": 1})


def test_check_config_with_legacy_tick_keys(tmp_path, caplog, capsys):
    p = tmp_path / "config.toml"
    p.write_text(LEGACY_TICKS_TOML, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="market_monitor_v3.config"):
        rc = cli_main(["check-config", "--config", str(p)])
    assert rc == 0
    assert "配置有效" in capsys.readouterr().out
    assert any("已下线的配置项" in r.message for r in caplog.records)


def test_migrate_removes_legacy_tick_keys_and_preserves_rest(tmp_path):
    new, notes = migrate_text(LEGACY_TICKS_TOML)
    assert len(notes) == 1 and "[ticks]" in notes[0]
    for k in REMOVED_TICK_KEYS:
        assert f"{k} =" not in new
    # 其他 [ticks] 键、注释和其他段落原样保留
    assert "# V4 逐笔层注释" in new
    assert "stocks = false" in new
    assert "big_quantile = 0.98" in new
    assert "flow_mult = 4.5" in new
    assert "flow_tag = false" in new
    assert "[weekend_perp]" in new
    # 幂等
    again, notes2 = migrate_text(new)
    assert again == new and notes2 == []
    # migrate_file 落盘后加载无 warning
    p = tmp_path / "config.toml"
    p.write_text(LEGACY_TICKS_TOML, encoding="utf-8")
    file_notes = migrate_file(p)
    assert len(file_notes) == 1
    cfg = load_config(p)
    assert cfg.ticks.big_quantile == 0.98 and cfg.ticks.flow_mult == 4.5 and cfg.ticks.flow_tag is False


def test_migrate_preserves_multiline_string_in_groups():
    text = (
        '[telegram]\nchat_id = -100123\n\n[commodities]\nenabled = true\n\n'
        '[groups]\nDemo = ["""\n[ticks]\nshadow = true\n"""]\n'
    )
    new, notes = migrate_text(text)
    assert new == text
    assert notes == ["[ticks] 旧配置项未自动清理，启动时会被忽略，可手动删除"]
    assert tomllib.loads(new)["groups"]["Demo"] == ["[ticks]\nshadow = true\n"]


def test_migrate_skips_multiline_tick_shadow_and_still_loads(tmp_path, caplog):
    text = (
        '[telegram]\nchat_id = -100123\n\n[commodities]\nenabled = true\n\n'
        '[ticks]\nenabled = true\nshadow = """\ntrue\n"""\nflow_mult = 4.0\n'
    )
    new, notes = migrate_text(text)
    assert new == text
    assert notes == ["[ticks] 旧配置项未自动清理，启动时会被忽略，可手动删除"]
    parsed = tomllib.loads(new)
    assert parsed["ticks"]["shadow"] == "true\n"

    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    file_notes = migrate_file(p)
    assert file_notes == ["[ticks] 旧配置项未自动清理，启动时会被忽略，可手动删除"]
    assert p.read_text(encoding="utf-8") == text
    with caplog.at_level(logging.WARNING, logger="market_monitor_v3.config"):
        cfg = load_config(p)
    assert cfg.ticks.enabled is True and cfg.ticks.flow_mult == 4.0
    assert any("已下线的配置项" in r.message and "shadow" in r.message for r in caplog.records)
