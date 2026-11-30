"""v4.6 方案 C：美股干净 1 分钟 K 线（bars_1m_clean 影子运行）与 monitor bar-compare 测试。"""
from __future__ import annotations

import math
import sqlite3
import time
from datetime import UTC, datetime
from types import SimpleNamespace

from market_monitor_v3.app import Runtime, make_calendar
from market_monitor_v3.bar_compare import BarEntry, compare_bars, format_bar_compare
from market_monitor_v3.cli import main as cli_main
from market_monitor_v3.config import Secrets
from market_monitor_v3.engine import Engine
from market_monitor_v3.feeds.longbridge import LongbridgeFeed
from market_monitor_v3.models import Bar
from market_monitor_v3.store import Store
from market_monitor_v3.ticks import CLEAN_BAR_SOURCE, MINUTE_GRACE_S, CleanBar, TickHub, Trade
from tests.helpers import Harness, et_ts, make_cfg, utc_ts

MU = "MU.US"
NVDA = "NVDA.US"
BTC = "BTCUSDT"
XAU = "XAUUSDT"


def _make_hub(symbols: list[str] | None = None, *, clock=None, overnight: bool = True) -> tuple[TickHub, Harness]:
    cfg = make_cfg(
        stocks={"enabled": True, "symbols": symbols or [MU, NVDA], "overnight": overnight},
        crypto={"enabled": True, "symbols": [BTC]},
        commodities={"enabled": True, "symbols": [XAU]},
        ticks={"min_trades": 100, "flow_min_samples": 10},
    )
    h = Harness(cfg)
    hb = TickHub(
        cfg.ticks,
        h.params,
        h.engine.session_for,
        clock=clock or (lambda: et_ts(2026, 11, 28, 0, 0)),
        overnight=overnight,
    )
    return hb, h


def test_deviant_trades_excluded_from_clean_bars_reusing_same_filter():
    """偏离成交被 TickHub 共用的 DeviantFilter 剔除，既不进 tick_1m 也不进 bars_1m_clean。"""
    hb, _ = _make_hub([MU])
    t0 = et_ts(2026, 11, 27, 12, 37)  # 提前收盘日 12:37 ET（盘中 REG）

    # 模拟 11-27 MU 真实价在 634–635 期间夹杂固定错价 601.25（甚至在分钟末尾出现）
    hb.on_trade(Trade(MU, t0 + 1.0, 634.50, 100.0, +1, "REG"))
    hb.on_trade(Trade(MU, t0 + 10.0, 634.80, 50.0, +1, "REG"))
    hb.on_trade(Trade(MU, t0 + 20.0, 601.25, 200.0, -1, "REG"))  # 固定错价（-5.2%）：剔除
    hb.on_trade(Trade(MU, t0 + 30.0, 634.40, 80.0, -1, "REG"))
    hb.on_trade(Trade(MU, t0 + 55.0, 634.60, 70.0, +1, "REG"))
    hb.on_trade(Trade(MU, t0 + 59.0, 601.25, 500.0, -1, "REG"))  # 收盘前再冒出一次错价：剔除

    assert hb.stats["deviant"] == 2
    assert hb.stats["reanchor"] == 0

    hb.roll(t0 + 60 + MINUTE_GRACE_S)
    mins, _ = hb.drain()
    clean_bars = hb.drain_clean_bars()

    assert len(mins) == 1 and mins[0].n == 4
    assert len(clean_bars) == 1
    cb = clean_bars[0]
    assert isinstance(cb, CleanBar)
    assert cb.symbol == MU
    assert cb.ts == t0
    assert cb.session == "REG"
    assert cb.source == CLEAN_BAR_SOURCE == "trades_clean"
    assert cb.synthetic is False
    assert (cb.o, cb.h, cb.l, cb.c) == (634.50, 634.80, 634.40, 634.60)
    assert cb.volume == 300.0
    assert math.isclose(cb.turnover, 634.50 * 100 + 634.80 * 50 + 634.40 * 80 + 634.60 * 70, rel_tol=1e-9)
    assert cb.trades == 4
    assert hb.stats["clean_bars"] == 1


def test_clean_bar_ohlc_and_intra_minute_out_of_order():
    """正常成交聚合出的 OHLC、成交量、成交额、笔数正确；同分钟内轻微乱序仍按时间戳定开/收盘价。"""
    hb, _ = _make_hub([NVDA])
    t0 = et_ts(2026, 11, 24, 10, 15)

    # 故意先到 10:15:10，再到 10:15:02（更早，应成为 O），再到 10:15:50（最高/最后，应成为 H 和 C）
    hb.on_trade(Trade(NVDA, t0 + 10.0, 140.20, 10.0, +1, "REG"))
    hb.on_trade(Trade(NVDA, t0 + 2.0, 140.00, 20.0, -1, "REG"))
    hb.on_trade(Trade(NVDA, t0 + 30.0, 139.85, 30.0, -1, "REG"))
    hb.on_trade(Trade(NVDA, t0 + 50.0, 140.40, 40.0, +1, "REG"))
    hb.on_trade(Trade(NVDA, t0 + 40.0, 140.10, 5.0, +1, "REG"))  # 比 50s 早，不应覆盖 C

    hb.roll(t0 + 60 + MINUTE_GRACE_S)
    (cb,) = hb.drain_clean_bars()
    assert (cb.o, cb.h, cb.l, cb.c) == (140.00, 140.40, 139.85, 140.40)
    assert cb.volume == 105.0
    assert cb.trades == 5
    expected_turnover = 140.20 * 10 + 140.00 * 20 + 139.85 * 30 + 140.40 * 40 + 140.10 * 5
    assert math.isclose(cb.turnover, expected_turnover, rel_tol=1e-9)


def test_minute_boundaries_sessions_and_us_only():
    """分钟边界精确对齐整分钟、时段与 bars_1m 一致、只存美股（忽略加密和大宗商品）。"""
    hb, _ = _make_hub([MU])
    # 09:29:00 ET (PRE) -> 09:30:00 ET (REG) 跨时段与分钟边界
    t_pre = et_ts(2026, 11, 24, 9, 29)
    t_reg = et_ts(2026, 11, 24, 9, 30)
    t_post = et_ts(2026, 11, 24, 16, 0)
    t_on = et_ts(2026, 11, 24, 20, 0)
    t_closed = et_ts(2026, 11, 26, 10, 0)  # 感恩节休市

    # 不填 t.session 时走 session_for（与 bars_1m 使用同一 UsCalendar）
    hb.on_trade(Trade(MU, t_pre + 0.0, 600.0, 10.0, +1))
    hb.on_trade(Trade(MU, t_pre + 59.999, 600.5, 15.0, +1))
    hb.on_trade(Trade(MU, t_reg + 0.0, 601.0, 20.0, +1))
    hb.on_trade(Trade(MU, t_reg + 30.0, 601.2, 5.0, +1))
    hb.on_trade(Trade(MU, t_post + 1.0, 601.5, 8.0, +1))
    hb.on_trade(Trade(MU, t_on + 1.0, 602.0, 4.0, +1))
    hb.on_trade(Trade(MU, t_closed + 10.0, 602.0, 4.0, +1))  # CLOSED 忽略

    # 加密和大宗商品成交：只进 tick_1m，绝不进 bars_1m_clean
    hb.on_trade(Trade(BTC, t_reg + 5.0, 95000.0, 0.5, +1))
    hb.on_trade(Trade(XAU, t_reg + 5.0, 2700.0, 2.0, +1))

    # 宽限期未到不定稿
    hb.roll(t_pre + 60 + MINUTE_GRACE_S - 0.1)
    assert hb.drain_clean_bars() == []

    # 刚好到 09:29 宽限期：只定稿 09:29，09:30 仍未定稿
    hb.roll(t_pre + 60 + MINUTE_GRACE_S)
    b1 = hb.drain_clean_bars()
    assert len(b1) == 1
    assert b1[0].ts == t_pre and b1[0].session == "PRE" and (b1[0].o, b1[0].c) == (600.0, 600.5)

    # 重复 roll 不会重复产出同一根
    hb.roll(t_pre + 60 + MINUTE_GRACE_S)
    assert hb.drain_clean_bars() == []

    # 推进到全部结束
    hb.roll(t_on + 120)
    rest = hb.drain_clean_bars()
    assert [(b.symbol, b.ts, b.session) for b in rest] == [
        (MU, t_reg, "REG"),
        (MU, t_post, "POST"),
        (MU, t_on, "ON"),
    ]
    assert all(b.symbol == MU for b in rest)


def test_overnight_disabled_and_mixed_session_within_minute():
    """关闭夜盘时不落 ON 干净 K 线；同分钟先来错误时段标签、后有匹配日历时段标签时自动纠正。"""
    hb_no_on, _ = _make_hub([MU], overnight=False)
    t_on = et_ts(2026, 11, 24, 21, 0)
    hb_no_on.on_trade(Trade(MU, t_on + 5.0, 600.0, 10.0, +1, "ON"))
    hb_no_on.roll(t_on + 120)
    assert hb_no_on.drain_clean_bars() == []

    hb, _ = _make_hub([MU], overnight=True)
    t_reg = et_ts(2026, 11, 24, 9, 30)
    # 09:30 分钟内首笔被标成 PRE，后续笔是 REG（符合日历）
    hb.on_trade(Trade(MU, t_reg + 0.1, 600.0, 10.0, +1, "PRE"))
    hb.on_trade(Trade(MU, t_reg + 1.0, 600.2, 20.0, +1, "REG"))
    hb.roll(t_reg + 120)
    (cb,) = hb.drain_clean_bars()
    assert cb.ts == t_reg and cb.session == "REG" and cb.trades == 2


def test_late_trade_after_finalization_and_future_trade_do_not_corrupt_clean_bar():
    """分钟已定稿后的迟到单笔不得覆盖整根干净 K 线；未来时间戳不进入干净 K 线。"""
    now_box = [float(et_ts(2026, 11, 24, 10, 1) + 10)]
    hb, _ = _make_hub([MU], clock=lambda: now_box[0])
    t0 = et_ts(2026, 11, 24, 10, 0)

    hb.on_trade(Trade(MU, t0 + 10.0, 600.0, 100.0, +1, "REG"))
    hb.on_trade(Trade(MU, t0 + 40.0, 600.5, 100.0, +1, "REG"))
    hb.roll(t0 + 60 + MINUTE_GRACE_S)
    first = hb.drain_clean_bars()
    assert len(first) == 1 and first[0].trades == 2

    # 已定稿后再来一笔 t0 的迟到成交：不得新建残缺的 1 笔干净 K 线
    hb.on_trade(Trade(MU, t0 + 55.0, 600.2, 1.0, +1, "REG"))
    # 超前本机 > 60 秒的未来时间戳也不得创建干净 K 线
    hb.on_trade(Trade(MU, now_box[0] + 120.0, 600.3, 10.0, +1, "REG"))
    hb.roll(now_box[0] + 600)
    assert hb.drain_clean_bars() == []


def test_store_clean_bars_roundtrip_and_maintenance_retention(tmp_path):
    """bars_1m_clean 与 bars_1m 字段兼容，且 maintenance 按相同 bars_days 清理过期数据。"""
    db = tmp_path / "m.db"
    st = Store(db)
    st.open_sync()
    try:
        now = float(et_ts(2026, 11, 30, 12, 0))
        old_ts = int(now) - 130 * 86400
        old_ts -= old_ts % 60
        new_ts = int(now) - 2 * 86400
        new_ts -= new_ts % 60

        st.insert_bars(
            [
                Bar(MU, old_ts, 500, 501, 499, 500, 100, 50000, "REG", "longbridge"),
                Bar(MU, new_ts, 634, 635, 633, 634.5, 200, 126900, "REG", "longbridge"),
            ]
        )
        old_cb = CleanBar(MU, old_ts, 500, 501, 499, 500, 100, 50000, "REG", CLEAN_BAR_SOURCE, False, 12)
        new_cb = CleanBar(MU, new_ts, 634, 635, 633, 634.5, 200, 126900, "REG", CLEAN_BAR_SOURCE, False, 25)
        st.tick_save([], [], [old_cb, new_cb])

        loaded = st.load_clean_bars(MU, 0)
        assert len(loaded) == 2
        assert loaded[1].source == "trades_clean" and loaded[1].c == 634.5 and loaded[1].synthetic is False
        trades_col = st.c.execute("SELECT trades FROM bars_1m_clean WHERE symbol=? AND ts=?", (MU, new_ts)).fetchone()
        assert trades_col["trades"] == 25

        # 维护清理：bars_days=120，130 天前的 bars_1m 和 bars_1m_clean 同步删除，2 天前的都保留
        st.maintenance(now, bars_days=120, l0_days=90, outbox_days=30, backup_dir=tmp_path / "bak", backup_keep=2)
        raw_left = [r["ts"] for r in st.c.execute("SELECT ts FROM bars_1m WHERE symbol=?", (MU,))]
        clean_left = [r["ts"] for r in st.c.execute("SELECT ts FROM bars_1m_clean WHERE symbol=?", (MU,))]
        assert raw_left == [new_ts]
        assert clean_left == [new_ts]
    finally:
        st.close_sync()


async def test_runtime_saves_us_clean_bars_without_touching_alerts(tmp_path):
    """Runtime 接线：长桥逐笔 → TickHub → bars_1m_clean，不产生任何告警或推送。"""

    class FakeTS:
        class Intraday: ...

    class FakeTD:
        class Up: ...
        class Down: ...

    t0 = et_ts(2026, 11, 24, 10, 30)
    now_box = [float(t0 + 10)]
    cfg = make_cfg(
        stocks={"enabled": True, "symbols": [MU]},
        crypto={"enabled": False},
        commodities={"enabled": False},
        general={"state_dir": str(tmp_path), "control_socket": str(tmp_path / "c.sock")},
        ticks={"enabled": True, "stocks": True, "crypto": False},
    )
    rt = Runtime(cfg, None, Secrets("x", None), clock=lambda: now_box[0])
    await rt.store.open()
    try:
        rt.lb = LongbridgeFeed(
            cfg.stocks,
            rt.cal,
            rt._emit,
            rt._seen,
            stale_s=lambda now: 60,
            clock=rt.clock,
            sdk=SimpleNamespace(TradeSession=FakeTS, TradeDirection=FakeTD),
            params=rt.params,
        )
        rt.engine = Engine(cfg, rt.params, rt.cal, rt.baselines, rt.sink)
        await rt._start_ticks()
        assert rt.ticks is not None and rt.lb.on_tick is not None

        def mk(off: float, px: float, vol: float, d):
            dt = datetime.fromtimestamp(t0 + off, UTC).replace(tzinfo=None)
            return SimpleNamespace(timestamp=dt, price=px, volume=vol, trade_type="", trade_session=FakeTS.Intraday, direction=d)

        rt.lb._on_trades(
            MU,
            SimpleNamespace(
                trades=[
                    mk(5, 634.5, 100, FakeTD.Up),
                    mk(10, 601.25, 500, FakeTD.Down),  # 偏离错价
                    mk(15, 634.9, 50, FakeTD.Up),
                ]
            ),
        )
        now_box[0] = float(t0 + 60 + MINUTE_GRACE_S + 1)
        rt.ticks.roll(now_box[0])
        await rt.save_ticks(force=True)

        bars = await rt.store.call(Store.load_clean_bars, MU, t0 - 60)
        assert len(bars) == 1
        assert (bars[0].o, bars[0].h, bars[0].l, bars[0].c) == (634.5, 634.9, 634.5, 634.9)
        assert bars[0].source == "trades_clean" and bars[0].session == "REG"
        # 不产生任何检测信号或推送
        eff = rt.sink.drain()
        assert eff.outs == [] and eff.signals == [] and eff.decisions == []
    finally:
        await rt.store.close()


def test_bar_compare_finds_phantom_low_and_cli_end_to_end(tmp_path, monkeypatch, capsys):
    """monitor bar-compare 能统计覆盖率、按标的/时段统计 >0.3% 差异，并用 --show 精准找出错价那根。"""
    now = et_ts(2026, 11, 28, 12, 0)
    monkeypatch.setattr(time, "time", lambda: float(now))

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[general]
state_dir = "{tmp_path}"

[telegram]
chat_id = -100123

[stocks]
enabled = true
symbols = ["MU.US", "NVDA.US"]

[crypto]
enabled = true
symbols = ["BTCUSDT"]

[commodities]
enabled = false
""",
        encoding="utf-8",
    )

    st = Store(tmp_path / "monitor.db")
    st.open_sync()
    try:
        t_reg_bad = et_ts(2026, 11, 27, 12, 37)  # 11-27 MU 错价 601.25（L 与 C 同时错价）
        t_reg_ok = et_ts(2026, 11, 27, 12, 38)  # 正常分钟：差异 0.05% (< 0.3%)
        t_reg_only_raw = et_ts(2026, 11, 27, 12, 39)  # 仅在 bars_1m
        t_reg_synth = et_ts(2026, 11, 27, 12, 40)  # synthetic=1 补平 K 线：不应算进 only_raw
        t_pre_only_clean = et_ts(2026, 11, 27, 8, 10)  # 仅在 bars_1m_clean
        t_post_h_bad = et_ts(2026, 11, 27, 14, 5)  # 盘后高价错价（提前收盘日 13:00–17:00 为 POST）

        st.insert_bars(
            [
                Bar(MU, t_reg_bad, 634.50, 634.80, 601.25, 601.25, 1000, 630_000, "REG", "longbridge"),
                Bar(MU, t_reg_ok, 634.60, 634.90, 634.40, 634.70, 800, 507_700, "REG", "longbridge"),
                Bar(MU, t_reg_only_raw, 634.70, 635.00, 634.50, 634.80, 500, 317_400, "REG", "longbridge"),
                Bar(MU, t_reg_synth, 634.80, 634.80, 634.80, 634.80, 0, 0, "REG", "synthetic", True),
                Bar(MU, t_post_h_bad, 635.00, 642.00, 634.90, 635.10, 300, 191_000, "POST", "longbridge"),
                Bar(NVDA, t_reg_ok, 140.00, 140.20, 139.90, 140.10, 2000, 280_000, "REG", "longbridge"),
            ]
        )
        st.insert_clean_bars(
            [
                CleanBar(MU, t_reg_bad, 634.50, 634.80, 634.40, 634.60, 800, 507_600, "REG", "trades_clean", False, 312),
                CleanBar(MU, t_reg_ok, 634.60, 634.95, 634.40, 634.70, 790, 501_400, "REG", "trades_clean", False, 280),
                CleanBar(MU, t_pre_only_clean, 633.00, 633.20, 632.90, 633.10, 50, 31_650, "PRE", "trades_clean", False, 9),
                CleanBar(MU, t_post_h_bad, 635.00, 635.30, 634.90, 635.10, 250, 158_775, "POST", "trades_clean", False, 42),
                CleanBar(NVDA, t_reg_ok, 140.00, 140.20, 139.90, 140.10, 2000, 280_000, "REG", "trades_clean", False, 500),
            ]
        )
    finally:
        st.close_sync()

    # 1. 指定简称 MU + --show
    rc = cli_main(["bar-compare", "--config", str(cfg_path), "--days", "7", "MU", "--show"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "美股 K 线对比" in out
    assert "MU" in out and "NVDA" not in out
    # 盘中共有 2、仅原始 1（synthetic=1 被排除）、低差>0.3% 1、收差>0.3% 1
    assert "601.25" in out
    assert "634.50/634.80/601.25/601.25" in out
    assert "634.50/634.80/634.40/634.60" in out
    detail = out.split("差异最大的")[1]
    assert "2026-11-27 12:37" in detail
    assert "5.26%" in detail  # |601.25 - 634.60| / 634.60 = 5.255% -> 5.26%，排第 1
    assert detail.index("2026-11-27 12:37") < detail.index("2026-11-27 14:05")
    # 核对按时段的汇总数字（盘前仅干净 1，盘中共有 2 / 仅原始 1 / 低收差各 1，盘后共有 1 / 高差 1）
    table_lines = [ln for ln in out.splitlines() if ln.startswith("MU")]
    assert len(table_lines) == 3
    assert table_lines[0].split() == ["MU", "盘前", "0", "0", "1", "0", "0", "0"]
    assert table_lines[1].split() == ["MU", "盘中", "2", "1", "0", "0", "1", "1"]
    assert table_lines[2].split() == ["MU", "盘后", "1", "0", "0", "1", "0", "0"]

    # 2. 不传标的：默认对比全部配置的美股（MU + NVDA）
    rc = cli_main(["bar-compare", "--config", str(cfg_path), "--days", "7"])
    assert rc == 0
    out2 = capsys.readouterr().out
    assert "MU" in out2 and "NVDA" in out2 and "合计" in out2
    assert "差异最大的" not in out2  # 未传 --show 不输出明细

    # 3. 传非美股代码（BTC / BTCUSDT）：提示跳过并返回非 0
    rc = cli_main(["bar-compare", "--config", str(cfg_path), "BTC", "BTCUSDT"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "跳过非美股标的" in err

    # 4. 非法 --days
    rc = cli_main(["bar-compare", "--config", str(cfg_path), "--days", "0"])
    assert rc == 1
    assert "--days" in capsys.readouterr().err


def test_bar_compare_top_30_cap_and_malformed_rows_safe(tmp_path, monkeypatch, capsys):
    """--show 最多列出差异最大的 30 根；库中含 NULL/控制字符异常行不崩溃且不输出控制字符。"""
    cfg = make_cfg(stocks={"enabled": True, "symbols": [MU]}, crypto={"enabled": False}, commodities={"enabled": False})
    cal = make_calendar(cfg)
    t0 = et_ts(2026, 11, 24, 10, 0)
    raw_entries = []
    clean_entries = []
    for i in range(45):
        ts = t0 + 60 * i
        # 第 i 根最低价偏离 (i + 1) * 0.1%
        bad_l = 100.0 * (1.0 - (i + 1) * 0.001)
        raw_entries.append(BarEntry(MU, ts, 100.0, 100.0, bad_l, 100.0, 100, 10_000, "REG"))
        clean_entries.append(BarEntry(MU, ts, 100.0, 100.0, 100.0, 100.0, 100, 10_000, "REG", trades=10))

    rep = compare_bars([MU], {MU: raw_entries}, {MU: clean_entries}, cal, t0 - 60, t0 + 60 * 50, 1)
    assert rep.total.both == 45
    assert rep.total.l_diff == 42  # 0.1%, 0.2%, 0.3% 不超过 0.3%；0.4%..4.5% 共 42 根
    assert rep.total_nonzero_diffs == 45
    assert len(rep.top_diffs) == 30
    assert math.isclose(rep.top_diffs[0].max_diff, 0.045, rel_tol=1e-9)
    assert math.isclose(rep.top_diffs[-1].max_diff, 0.016, rel_tol=1e-9)
    text = format_bar_compare(rep, show=True)
    assert "差异最大的 30 根" in text

    # 测 CLI 对缺表与坏行的安全处理
    now = utc_ts(2026, 11, 28, 12, 0)
    monkeypatch.setattr(time, "time", lambda: float(now))
    cfg_path = tmp_path / "c.toml"
    cfg_path.write_text(
        f'[general]\nstate_dir = "{tmp_path}"\n[telegram]\nchat_id = -100123\n[stocks]\nenabled = true\nsymbols = ["MU.US"]\n[crypto]\nenabled = false\n[commodities]\nenabled = false\n',
        encoding="utf-8",
    )
    # 先建一个没有 bars_1m_clean 的旧库
    raw = sqlite3.connect(str(tmp_path / "monitor.db"))
    raw.execute("CREATE TABLE bars_1m (symbol TEXT, ts INTEGER, o REAL, h REAL, l REAL, c REAL, volume REAL, turnover REAL, session TEXT, source TEXT, synthetic INTEGER DEFAULT 0)")
    raw.commit()
    raw.close()
    rc = cli_main(["bar-compare", "--config", str(cfg_path)])
    assert rc == 1
    assert "bars_1m_clean" in capsys.readouterr().err

    # 建全表并写入 NULL 行与含 ANSI 控制字符的 session 行
    st = Store(tmp_path / "monitor.db")
    st.open_sync()
    try:
        ts_ok = et_ts(2026, 11, 27, 10, 0)
        st.c.execute(
            "INSERT INTO bars_1m (symbol, ts, o, h, l, c, volume, turnover, session, source, synthetic) "
            "VALUES (?, ?, NULL, NULL, NULL, NULL, 0, 0, 'REG', 'longbridge', 0)",
            (MU, ts_ok - 60),
        )
        st.c.execute(
            "INSERT INTO bars_1m (symbol, ts, o, h, l, c, volume, turnover, session, source, synthetic) "
            "VALUES (?, ?, 634, 635, 601.25, 634, 100, 63400, ?, 'longbridge', 0)",
            (MU, ts_ok, "\x1b[31mREG\x00"),
        )
        st.insert_clean_bars([CleanBar(MU, ts_ok, 634, 635, 634, 634, 100, 63400, "REG", "trades_clean", False, 5)])
        st.c.commit()
    finally:
        st.close_sync()

    rc = cli_main(["bar-compare", "--config", str(cfg_path), "--days", "7", "--show"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x00" not in out
    assert "跳过异常/残缺记录：原始 1、干净 0" in out
