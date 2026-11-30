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
from market_monitor_v3.ticks import N_BUCKETS, TickHub, TickMinute, Trade, bucket_of, bucket_value, quantile
from tests.helpers import Harness, make_cfg, utc_ts

T0 = utc_ts(2026, 11, 24, 3, 0)
S = "BTCUSDT"


def hub(**ticks):
    cfg = make_cfg(stocks={"enabled": False}, ticks={"min_trades": 100, "flow_min_samples": 10, **ticks})
    h = Harness(cfg)
    hb = TickHub(cfg.ticks, h.engine.session_for)
    counts = [0] * N_BUCKETS
    counts[bucket_of(100.0)] = 5000
    hb.load_hists([(S, "2026-11-23", "*", counts)])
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
        assert "逐笔：" in status and "大单门槛就绪：BTC" in status and "影子" not in status
    finally:
        await rt.store.close()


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
