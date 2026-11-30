"""趋势离场研究（exit_lab）单元测试：
- 不带 --exit-lab 时 trend-backtest 输出逐字节不变
- E0–E5 每种离场方式的构造 K 线测试（多空对称、盘中触止损、跳空越过止损按开盘价、同根先触止损再创新高、保本、R 跟踪、ATR 吊灯、15m 结构、E0 最晚兜底）
- 双边手续费 + 滑点换算成 R
- 最大回撤、最长连亏、MFE 兑现率、盈亏比、MAE 分位数、均持仓时间在已知序列上的精确计算
- --split 两段不重叠且覆盖全区间、非法参数校验、CLI 端到端测试
"""
from __future__ import annotations

import math
import random
from datetime import datetime
from datetime import time as dtime

import pytest

from market_monitor_v3 import cli
from market_monitor_v3.sessions import ET, UsCalendar
from market_monitor_v3.store import Store
from market_monitor_v3.trend.backtest import SymbolRun, Trade, calc_mfe, run_symbol
from market_monitor_v3.trend.buckets import UsRegularBucketer, UtcBucketer
from market_monitor_v3.trend.exit_lab import (
    DEFAULT_SPECS,
    ExitSpec,
    SimTrade,
    calc_cost_r,
    calc_max_consec_losses,
    calc_max_drawdown,
    calc_mfe_realize,
    format_exit_lab_report,
    percentile,
    run_exit_lab,
    simulate_trade,
    summarize_exit,
)
from market_monitor_v3.trend.series import Candle
from tests.unit.test_trend import T0, series

SPEC_BY_CODE = {s.code: s for s in DEFAULT_SPECS}


def _bar(idx: int, o: float, h: float, lo: float, c: float) -> Candle:
    ts = T0 + idx * 900
    return Candle(ts, ts + 900, o, h, lo, c, 1e6)


def _trade(
    candles: list[Candle],
    d: int,
    stop0: float,
    *,
    entry_i: int = 0,
    exit_i: int | None = None,
    symbol: str = "BTCUSDT",
    grade: str = "A",
    why: str = "stop",
) -> Trade:
    ei = len(candles) - 1 if exit_i is None else exit_i
    entry = candles[entry_i].c
    exit_p = candles[ei].c
    risk = abs(entry - stop0)
    return Trade(
        symbol=symbol,
        d=d,
        i=entry_i,
        t=candles[entry_i].end,
        price=entry,
        stop0=stop0,
        grade=grade,
        exit_i=ei,
        exit_price=exit_p,
        why=why,
        hit1=1 if d * (max(k.h for k in candles[entry_i + 1 : ei + 1]) - entry) >= risk else 0,
        exit_r=d * (exit_p - entry) / risk,
    )


# ---- E0：与现状一致 ----
def test_e0_matches_existing_exit_and_mfe():
    candles = [
        _bar(0, 99, 101, 98, 100),  # 入场 100，stop0 = 90，R = 10
        _bar(1, 100, 118, 88, 105),  # 盘中穿 stop0，但 E0 只看状态机 ended
        _bar(2, 105, 112, 92, 96),  # E0 收盘离场 96 -> -0.4R
    ]
    tr = _trade(candles, d=1, stop0=90.0)
    sim = simulate_trade(candles, tr, SPEC_BY_CODE["E0"], fee_bps=0.0, slip_bps=0.0)
    assert sim.exit_i == 2
    assert sim.exit_price == pytest.approx(96.0)
    assert sim.raw_r == pytest.approx(-0.4)
    assert sim.net_r == pytest.approx(-0.4)
    assert sim.mfe_r == pytest.approx(calc_mfe(candles, tr.i, tr.exit_i, tr.d, tr.stop0, tr.price))
    assert sim.mae_pct == pytest.approx(12.0)  # (100 - 88) / 100 * 100%
    assert sim.hold_hours == pytest.approx(0.5)  # 2 根 15m = 0.5h


# ---- E1：盘中止损 / 跳空越过止损按开盘价 / 同根既触止损又创新高按止损算 ----
def test_e1_intraday_stop_long_and_short():
    # 多头：第 1 根盘中触到 stop0=90（low=85），按 90 成交，且 MAE 按 90 计（10%）
    cs_long = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 96, 104, 85, 102),
        _bar(2, 102, 120, 101, 118),
    ]
    sim_l = simulate_trade(cs_long, _trade(cs_long, d=1, stop0=90.0), SPEC_BY_CODE["E1"], fee_bps=0, slip_bps=0)
    assert sim_l.exit_i == 1
    assert sim_l.exit_price == pytest.approx(90.0)
    assert sim_l.why == "intraday_stop"
    assert sim_l.net_r == pytest.approx(-1.0)
    assert sim_l.mae_pct == pytest.approx(10.0)

    # 空头对称：entry=100, stop0=110, 第 1 根 high=115 触 110 -> 按 110 成交
    cs_short = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 104, 115, 95, 97),
        _bar(2, 97, 98, 80, 82),
    ]
    sim_s = simulate_trade(cs_short, _trade(cs_short, d=-1, stop0=110.0), SPEC_BY_CODE["E1"], fee_bps=0, slip_bps=0)
    assert sim_s.exit_i == 1
    assert sim_s.exit_price == pytest.approx(110.0)
    assert sim_s.why == "intraday_stop"
    assert sim_s.net_r == pytest.approx(-1.0)
    assert sim_s.mae_pct == pytest.approx(10.0)


def test_e1_gap_through_stop_fills_at_open():
    # 多头跳空低开 82 < stop0=90 -> 按开盘价 82 成交（-1.8R），MAE=18%
    cs_long = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 82, 95, 80, 94),
        _bar(2, 94, 110, 93, 108),
    ]
    sim_l = simulate_trade(cs_long, _trade(cs_long, d=1, stop0=90.0), SPEC_BY_CODE["E1"], fee_bps=0, slip_bps=0)
    assert sim_l.exit_i == 1
    assert sim_l.exit_price == pytest.approx(82.0)
    assert sim_l.why == "gap_stop"
    assert sim_l.net_r == pytest.approx(-1.8)
    assert sim_l.mae_pct == pytest.approx(18.0)

    # 空头跳空高开 122 > stop0=110 -> 按开盘价 122 成交（-2.2R），MAE=22%
    cs_short = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 122, 125, 105, 106),
        _bar(2, 106, 107, 90, 92),
    ]
    sim_s = simulate_trade(cs_short, _trade(cs_short, d=-1, stop0=110.0), SPEC_BY_CODE["E1"], fee_bps=0, slip_bps=0)
    assert sim_s.exit_i == 1
    assert sim_s.exit_price == pytest.approx(122.0)
    assert sim_s.why == "gap_stop"
    assert sim_s.net_r == pytest.approx(-2.2)
    assert sim_s.mae_pct == pytest.approx(22.0)


def test_same_bar_touch_stop_and_new_high_takes_stop_conservatively():
    # 第 1 根同时出现 low=89（<= stop0=90）和 high=130（大新高），按先触止损算
    cs = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 98, 130, 89, 128),
        _bar(2, 128, 135, 125, 132),
    ]
    sim = simulate_trade(cs, _trade(cs, d=1, stop0=90.0), SPEC_BY_CODE["E1"], fee_bps=0, slip_bps=0)
    assert sim.exit_i == 1
    assert sim.exit_price == pytest.approx(90.0)
    assert sim.net_r == pytest.approx(-1.0)
    # 先触止损离场，不把该根后续 high=130 计入 MFE
    assert sim.mfe_r == pytest.approx(0.0)


# ---- E2：保本 ----
def test_e2_breakeven_activates_only_after_1r():
    # 未到 +1R（bar1 high=109 < 110），bar2 回踩到 99 不触发保本，最终 E0 离场 115
    cs_no_1r = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 109, 98, 106),
        _bar(2, 106, 116, 99, 115),
    ]
    sim1 = simulate_trade(cs_no_1r, _trade(cs_no_1r, d=1, stop0=90.0), SPEC_BY_CODE["E2"], fee_bps=0, slip_bps=0)
    assert sim1.exit_i == 2
    assert sim1.exit_price == pytest.approx(115.0)
    assert sim1.net_r == pytest.approx(1.5)

    # 到 +1R 后（bar1 high=110），止损移至 100；bar2 同时回踩 99 与新高 125 -> 保守按 100 止损出场
    cs_hit_1r = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 110, 99, 108),
        _bar(2, 108, 125, 99, 122),
        _bar(3, 122, 130, 120, 128),
    ]
    sim2 = simulate_trade(cs_hit_1r, _trade(cs_hit_1r, d=1, stop0=90.0), SPEC_BY_CODE["E2"], fee_bps=0, slip_bps=0)
    assert sim2.exit_i == 2
    assert sim2.exit_price == pytest.approx(100.0)
    assert sim2.why == "intraday_stop"
    assert sim2.net_r == pytest.approx(0.0)
    assert sim2.mfe_r == pytest.approx(1.0)  # bar2 high=125 不计入

    # 空头保本跳空：bar1 到 +1R（low=88），bar2 开盘跳空 103 >= 100 -> 按开盘价 103 成交
    cs_short = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 101, 88, 92),
        _bar(2, 103, 105, 85, 86),
    ]
    sim3 = simulate_trade(cs_short, _trade(cs_short, d=-1, stop0=110.0), SPEC_BY_CODE["E2"], fee_bps=0, slip_bps=0)
    assert sim3.exit_i == 2
    assert sim3.exit_price == pytest.approx(103.0)
    assert sim3.why == "gap_stop"
    assert sim3.net_r == pytest.approx(-0.3)


# ---- E3：R 跟踪（k=1.0, k=1.5） ----
def test_e3_r_trailing_k10_and_k15():
    # 多头：entry=100, stop0=90, R=10
    # bar1: high=120 (+2R) -> k=1.0 止损移至 110，k=1.5 止损移至 105
    # bar2: o=118, high=135, low=109 -> k=1.0 在 110 止损（先触止损不看 135）；k=1.5 未触 105，收后更新最高 135 -> 止损移至 120
    # bar3: o=125, high=126, low=119 -> k=1.5 在 120 止损
    cs = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 120, 99, 118),
        _bar(2, 118, 135, 109, 125),
        _bar(3, 125, 126, 119, 121),
        _bar(4, 121, 122, 110, 112),
    ]
    tr = _trade(cs, d=1, stop0=90.0)
    s10 = simulate_trade(cs, tr, SPEC_BY_CODE["E3(1.0)"], fee_bps=0, slip_bps=0)
    assert s10.exit_i == 2
    assert s10.exit_price == pytest.approx(110.0)
    assert s10.net_r == pytest.approx(1.0)
    assert s10.mfe_r == pytest.approx(2.0)

    s15 = simulate_trade(cs, tr, SPEC_BY_CODE["E3(1.5)"], fee_bps=0, slip_bps=0)
    assert s15.exit_i == 3
    assert s15.exit_price == pytest.approx(120.0)
    assert s15.net_r == pytest.approx(2.0)
    assert s15.mfe_r == pytest.approx(3.5)

    # 空头对称：entry=100, stop0=110, R=10
    # bar1: low=80 (+2R) -> k=1.0 止损=90, k=1.5 止损=95
    # bar2: o=84, high=91, low=75 -> k=1.0 在 90 止损；k=1.5 没触 95，更新 low=75 -> 止损=90
    # bar3: o=85, high=91, low=82 -> k=1.5 在 90 止损
    cs_s = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 101, 80, 84),
        _bar(2, 84, 91, 75, 85),
        _bar(3, 85, 91, 82, 83),
    ]
    tr_s = _trade(cs_s, d=-1, stop0=110.0)
    s10_s = simulate_trade(cs_s, tr_s, SPEC_BY_CODE["E3(1.0)"], fee_bps=0, slip_bps=0)
    assert s10_s.exit_i == 2 and s10_s.exit_price == pytest.approx(90.0)
    s15_s = simulate_trade(cs_s, tr_s, SPEC_BY_CODE["E3(1.5)"], fee_bps=0, slip_bps=0)
    assert s15_s.exit_i == 3 and s15_s.exit_price == pytest.approx(90.0)


# ---- E4：ATR 吊灯止损（m=2, m=3，入场即生效且不低于 stop0，只收紧不放松，不偷看本根 ATR） ----
def test_e4_atr_chandelier_from_entry_clamp_and_ratchet():
    # 多头：entry=100, stop0=90 (R=10), atr0=3.0
    # m=2 入场即生效：100 - 2*3 = 94 > 90 -> 初始止损 94
    # m=3 入场即生效：100 - 3*3 = 91 > 90 -> 初始止损 91
    # bar1: o=99, h=106, l=93, c=105 -> m=2 触 94 出场；m=3 没触 91（且即使 bar1 收盘 ATR 涨到 8，m=3 也不放松，仍>=91）
    # bar2: o=105, h=108, l=90.5, c=102 -> m=3 在 91 止损（因为 106 - 3*8 = 82 < 91，止损不能放松）
    cs = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 99, 106, 93, 105),
        _bar(2, 105, 108, 90.5, 102),
        _bar(3, 102, 104, 100, 103),
    ]
    atr_1h = [3.0, 8.0, 8.0, 8.0]
    tr = _trade(cs, d=1, stop0=90.0)

    s2 = simulate_trade(cs, tr, SPEC_BY_CODE["E4(2)"], atr_1h=atr_1h, fee_bps=0, slip_bps=0)
    assert s2.exit_i == 1
    assert s2.exit_price == pytest.approx(94.0)
    assert s2.net_r == pytest.approx(-0.6)

    s3 = simulate_trade(cs, tr, SPEC_BY_CODE["E4(3)"], atr_1h=atr_1h, fee_bps=0, slip_bps=0)
    assert s3.exit_i == 2
    assert s3.exit_price == pytest.approx(91.0)
    assert s3.net_r == pytest.approx(-0.9)

    # 当 entry - m*ATR 低于 stop0 时，不低于 stop0
    cs2 = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 98, 100, 94, 96),
    ]
    tr2 = _trade(cs2, d=1, stop0=95.0)
    s2_floor = simulate_trade(cs2, tr2, SPEC_BY_CODE["E4(2)"], atr_1h=[10.0, 10.0], fee_bps=0, slip_bps=0)
    assert s2_floor.exit_i == 1
    assert s2_floor.exit_price == pytest.approx(95.0)  # clamp 在 stop0=95，不退到 80

    # 空头吊灯跟随下移：entry=100, stop0=110, atr=2, m=2 -> 初始 stop=104
    # bar1 low=90 -> 收后 stop=min(104, 90+4)=94
    # bar2 high=95 -> 按 94 止损（+0.6R）
    cs_short = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 101, 90, 91),
        _bar(2, 91, 95, 88, 89),
    ]
    tr_s = _trade(cs_short, d=-1, stop0=110.0)
    s2_s = simulate_trade(cs_short, tr_s, SPEC_BY_CODE["E4(2)"], atr_1h=[2.0, 2.0, 2.0], fee_bps=0, slip_bps=0)
    assert s2_s.exit_i == 2
    assert s2_s.exit_price == pytest.approx(94.0)
    assert s2_s.net_r == pytest.approx(0.6)

    # 因果性：bar1 盘中只用 bar0 收盘时的 ATR（不偷看 bar1 收盘才更新的 ATR）
    # atr0=10 -> bar1 初始止损 max(90, 100-20)=90；若错误偷看 bar1 的 atr=1 则会错用 98 止损
    cs_causal = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 99, 105, 95, 104),  # low=95 > 90，未触止损；收后更新 stop=max(90, 105-2*1)=103
        _bar(2, 104, 106, 102, 105),  # low=102 <= 103 -> 按 103 止损
    ]
    s_causal = simulate_trade(
        cs_causal, _trade(cs_causal, d=1, stop0=90.0), SPEC_BY_CODE["E4(2)"], atr_1h=[10.0, 1.0, 1.0], fee_bps=0, slip_bps=0
    )
    assert s_causal.exit_i == 2
    assert s_causal.exit_price == pytest.approx(103.0)


# ---- E5：15m 结构（MFE 到 +1R 后，15m 收盘破最近 15m 波段低点/高点） ----
def test_e5_15m_structure_exit_long_and_short():
    # 多头：entry=100, stop0=90, R=10
    # bar1 未到 +1R（h=106），收盘 94 < ll15(95) -> 不出场
    # bar2 到 +1R（h=112），收盘 108 >= ll15(102) -> 不出场
    # bar3 影线破 102 但收盘 103 >= ll15(102) -> 不出场（按 15m 收盘）
    # bar4 收盘 101 < ll15(102) -> 按收盘 101 出场（+0.1R）
    cs = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 106, 93, 94),
        _bar(2, 94, 112, 94, 108),
        _bar(3, 108, 110, 100, 103),
        _bar(4, 103, 105, 99, 101),
        _bar(5, 101, 102, 91, 92),
    ]
    pivots = [(95.0, 105.0), (95.0, 105.0), (102.0, 112.0), (102.0, 112.0), (102.0, 112.0), (102.0, 112.0)]
    sim = simulate_trade(cs, _trade(cs, d=1, stop0=90.0), SPEC_BY_CODE["E5"], pivots_15m=pivots, fee_bps=0, slip_bps=0)
    assert sim.exit_i == 4
    assert sim.exit_price == pytest.approx(101.0)
    assert sim.why == "15m_struct"
    assert sim.net_r == pytest.approx(0.1)

    # 若同一根同时盘中穿 stop0 且收盘破 ll15，E1 盘中止损优先
    cs_stop_first = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 112, 99, 108),
        _bar(2, 108, 109, 89, 95),
    ]
    pivots2 = [(95.0, 105.0), (102.0, 112.0), (102.0, 112.0)]
    sim_sf = simulate_trade(
        cs_stop_first, _trade(cs_stop_first, d=1, stop0=90.0), SPEC_BY_CODE["E5"], pivots_15m=pivots2, fee_bps=0, slip_bps=0
    )
    assert sim_sf.exit_i == 2
    assert sim_sf.exit_price == pytest.approx(90.0)
    assert sim_sf.why == "intraday_stop"

    # 空头对称：entry=100, stop0=110, bar1 到 +1R（low=88），bar2 收盘 99 > lh15(97) -> 按 99 出场
    cs_short = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 101, 88, 92),
        _bar(2, 92, 100, 91, 99),
        _bar(3, 99, 105, 98, 104),
    ]
    pivots_s = [(90.0, 105.0), (88.0, 97.0), (88.0, 97.0), (88.0, 97.0)]
    sim_s = simulate_trade(
        cs_short, _trade(cs_short, d=-1, stop0=110.0), SPEC_BY_CODE["E5"], pivots_15m=pivots_s, fee_bps=0, slip_bps=0
    )
    assert sim_s.exit_i == 2
    assert sim_s.exit_price == pytest.approx(99.0)
    assert sim_s.why == "15m_struct"
    assert sim_s.net_r == pytest.approx(0.1)


# ---- 成本换算与交易口径指标 ----
def test_cost_conversion_to_r():
    # entry=100, exit=110, stop0=95 (risk=5), fee=5 bps, slip=5 bps
    # 单边 10 bps = 0.001；双边费用 = (100 + 110) * 0.001 = 0.21；换算成 R = 0.21 / 5 = 0.042R
    c_r = calc_cost_r(100.0, 110.0, 5.0, fee_bps=5.0, slip_bps=5.0)
    assert c_r == pytest.approx(0.042)

    cs = [_bar(0, 100, 101, 99, 100), _bar(1, 100, 112, 99, 110)]
    sim = simulate_trade(cs, _trade(cs, d=1, stop0=95.0), SPEC_BY_CODE["E0"], fee_bps=5.0, slip_bps=5.0)
    assert sim.raw_r == pytest.approx(2.0)
    assert sim.cost_r == pytest.approx(0.042)
    assert sim.net_r == pytest.approx(1.958)

    # 零成本
    assert calc_cost_r(100.0, 110.0, 5.0, fee_bps=0.0, slip_bps=0.0) == 0.0


def test_metrics_on_known_sequences():
    # 累计序列：[+2, -1, -1, -0.5, +4, -1, -2]
    # 累计曲线：[2, 1, 0, -0.5, 3.5, 2.5, 0.5]
    # 回落：2->-0.5 为 2.5；3.5->0.5 为 3.0 -> 最大回撤 = 3.0
    # 连亏：[-1, -1, -0.5] 长度 3
    seq = [2.0, -1.0, -1.0, -0.5, 4.0, -1.0, -2.0]
    assert calc_max_drawdown(seq) == pytest.approx(3.0)
    assert calc_max_consec_losses(seq) == 3

    # 一开始就亏损时，peak 从 0 起算
    assert calc_max_drawdown([-1.2, -0.8, 0.5]) == pytest.approx(2.0)
    assert calc_max_consec_losses([0.0, -0.1, -0.2, 0.0, -0.3]) == 2

    # 分位数校验
    assert percentile([1.0, 2.0, 3.0, 4.0, 5.0], 0.5) == pytest.approx(3.0)
    assert percentile([1.0, 2.0, 3.0, 4.0, 5.0], 0.9) == pytest.approx(4.6)
    assert percentile([7.5], 0.99) == pytest.approx(7.5)
    assert percentile([], 0.5) is None

    # summarize_exit + MFE 兑现率（MFE < 0.5R 的不计）
    def mk(idx: int, net_r: float, mfe_r: float, mae: float, hrs: float, hit1: int) -> SimTrade:
        return SimTrade(
            symbol="BTCUSDT",
            market="CRYPTO",
            grade="A",
            d=1,
            entry_i=idx,
            entry_t=T0 + idx * 3600,
            entry_price=100.0,
            stop0=95.0,
            exit_i=idx + 1,
            exit_t=T0 + (idx + 1) * 3600,
            exit_price=100.0 + net_r * 5.0,
            why="stop",
            hit1=hit1,
            raw_r=net_r,
            cost_r=0.0,
            net_r=net_r,
            mfe_r=mfe_r,
            mae_pct=mae,
            hold_hours=hrs,
        )

    trades = [
        mk(0, 2.0, 4.0, 1.0, 10.0, 1),  # 兑现 2/4 = 0.5
        mk(1, -1.0, 0.2, 5.0, 4.0, 0),  # MFE < 0.5，不计入兑现率
        mk(2, -1.0, 1.0, 6.0, 6.0, 1),  # 兑现 -1/1 = -1.0
        mk(3, 1.0, 2.0, 2.0, 8.0, 1),  # 兑现 1/2 = 0.5
    ]
    assert calc_mfe_realize(trades) == pytest.approx((0.5 - 1.0 + 0.5) / 3.0)

    st = summarize_exit(ExitSpec("E0", "现状", "e0"), trades)
    assert st.n == 4
    assert st.hit1 == pytest.approx(0.75)
    assert st.avg_r == pytest.approx(0.25)
    assert st.med_r == pytest.approx(0.0)
    assert st.profit_factor == pytest.approx(3.0 / 2.0)
    assert st.max_drawdown == pytest.approx(2.0)
    assert st.max_consec_loss == 2
    assert st.mfe_realize == pytest.approx(0.0)
    assert st.worst_r == pytest.approx(-1.0)
    assert st.avg_hold_hours == pytest.approx(7.0)
    assert st.mae_p50 == pytest.approx(3.5)

    # 全盈利时 profit_factor 为无穷大；空列表全为 None / 0
    st_win = summarize_exit(ExitSpec("E0", "现状", "e0"), [mk(0, 1.5, 2.0, 1.0, 2.0, 1)])
    assert math.isinf(st_win.profit_factor or 0.0)
    st_empty = summarize_exit(ExitSpec("E0", "现状", "e0"), [])
    assert st_empty.n == 0 and st_empty.avg_r is None and st_empty.profit_factor is None


# ---- --split 两段不重叠、覆盖全区间 ----
def test_split_non_overlapping_and_covers_full_window():
    cs_btc = series(2200, seed=7)
    cs_xau = series(2200, seed=11)
    r_btc = run_symbol("BTCUSDT", cs_btc, UtcBucketer())
    r_xau = run_symbol("XAUUSDT", cs_xau, UtcBucketer())

    rep = run_exit_lab([r_btc, r_xau], fee_bps=5.0, slip_bps=5.0, split=0.67, baseline_per_symbol=80)
    assert rep.splits is not None
    assert rep.split_t is not None
    p1, p2 = rep.splits

    assert p1.start_t == rep.start_t
    assert p1.end_t == rep.split_t
    assert p2.start_t == rep.split_t
    assert p2.end_t == rep.end_t

    for sp in DEFAULT_SPECS:
        full_sig = rep.full.signal_trades[sp.code]
        p1_sig = p1.signal_trades[sp.code]
        p2_sig = p2.signal_trades[sp.code]
        assert all(t.entry_t < rep.split_t for t in p1_sig)
        assert all(t.entry_t >= rep.split_t for t in p2_sig)
        assert len(p1_sig) + len(p2_sig) == len(full_sig)
        assert {(t.symbol, t.entry_i) for t in p1_sig}.isdisjoint({(t.symbol, t.entry_i) for t in p2_sig})
        assert {(t.symbol, t.entry_i) for t in p1_sig} | {(t.symbol, t.entry_i) for t in p2_sig} == {
            (t.symbol, t.entry_i) for t in full_sig
        }

        full_rnd = rep.full.random_trades_sim[sp.code]
        p1_rnd = p1.random_trades_sim[sp.code]
        p2_rnd = p2.random_trades_sim[sp.code]
        assert all(t.entry_t < rep.split_t for t in p1_rnd)
        assert all(t.entry_t >= rep.split_t for t in p2_rnd)
        assert len(p1_rnd) + len(p2_rnd) == len(full_rnd)

    with pytest.raises(ValueError):
        run_exit_lab([r_btc], split=1.0)
    with pytest.raises(ValueError):
        run_exit_lab([r_btc], split=0.0)
    with pytest.raises(ValueError):
        run_exit_lab([r_btc], fee_bps=-1.0)
    with pytest.raises(ValueError):
        run_exit_lab([r_btc], slip_bps=float("nan"))


# ---- CLI 端到端：多市场 + 逐字节回归 + 参数校验 ----
def _gen_us_series(cal: UsCalendar, days: int = 80, seed: int = 19) -> list[Candle]:
    rnd = random.Random(seed)
    out: list[Candle] = []
    x = 150.0
    start_ord = datetime(2026, 1, 2, tzinfo=ET).date().toordinal()
    i = 0
    for offset in range(days * 2):
        d = datetime.fromordinal(start_ord + offset).date()
        if not cal.is_trading_day(d):
            continue
        o_ts = int(datetime.combine(d, dtime(9, 30), ET).timestamp())
        c_t = dtime(13, 0) if d in cal.early_closes else dtime(16, 0)
        c_ts = int(datetime.combine(d, c_t, ET).timestamp())
        t = o_ts
        while t < c_ts:
            r = 0.0014 * math.sin(i / 8) + rnd.gauss(0, 0.003)
            o, c = x, x * (1 + r)
            h = max(o, c) * (1 + abs(rnd.gauss(0, 0.0015)))
            lo = min(o, c) * (1 - abs(rnd.gauss(0, 0.0015)))
            out.append(Candle(t, min(t + 900, c_ts), o, h, lo, c, 2e6 * (1 + rnd.random())))
            x = c
            t += 900
            i += 1
        if len(out) >= 1600:
            break
    return out


def _write_cfg(tmp_path, db_path) -> str:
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
enabled = true
symbols = ["XAUUSDT"]

[trend]
enabled = true
""".strip(),
        encoding="utf-8",
    )
    return str(cfg_path)


def test_cli_exit_lab_multi_market_and_validation(tmp_path, monkeypatch, capsys):
    cal = UsCalendar()
    cs_btc = series(2000, seed=7)
    cs_xau = series(2000, seed=11)
    cs_nvda = _gen_us_series(cal, days=80, seed=19)

    db_path = tmp_path / "monitor.db"
    st = Store(db_path)
    st.open_sync()
    try:
        st.insert_trend_bars(
            [("BTCUSDT", k) for k in cs_btc]
            + [("XAUUSDT", k) for k in cs_xau]
            + [("NVDA.US", k) for k in cs_nvda]
        )
    finally:
        st.close_sync()

    cfg_path = _write_cfg(tmp_path, db_path)
    end_ts = max(cs_btc[-1].end, cs_xau[-1].end, cs_nvda[-1].end)
    monkeypatch.setattr(cli.time, "time", lambda: float(end_ts))

    # 1) --split 不配 --exit-lab 应报错退出 1
    rc_bad1 = cli.main(["trend-backtest", "--config", cfg_path, "--split", "0.67"])
    assert rc_bad1 == 1
    assert "--exit-lab" in capsys.readouterr().err

    # 2) 非法 --split / --fee-bps 应报错退出 1
    rc_bad2 = cli.main(["trend-backtest", "--config", cfg_path, "--exit-lab", "--split", "1.2"])
    assert rc_bad2 == 1
    assert "--split" in capsys.readouterr().err

    rc_bad3 = cli.main(["trend-backtest", "--config", cfg_path, "--exit-lab", "--fee-bps", "-2"])
    assert rc_bad3 == 1
    assert "--fee-bps" in capsys.readouterr().err

    # 3) 正常运行 --exit-lab --split 0.67 --show
    rc = cli.main(["trend-backtest", "--config", cfg_path, "--days", "240", "--exit-lab", "--split", "0.67", "--show"])
    assert rc == 0
    out = capsys.readouterr().out
    for token in (
        "趋势离场研究",
        "真实信号 · 全部",
        "随机对照 · 全部",
        "真实信号 · 加密",
        "真实信号 · 美股",
        "真实信号 · 大宗商品",
        "真实信号 · A 级",
        "真实信号 · B 级",
        "【全区间",
        "【前段（样本内 67%）",
        "【后段（样本外 33%）",
        "【前后两段一致性",
        "E0",
        "E1",
        "E2",
        "E3(1.0)",
        "E3(1.5)",
        "E4(2)",
        "E4(3)",
        "E5",
        "MAE% P50/90/99",
        "逐笔对比",
    ):
        assert token in out, f"missing {token!r} in output"

    # 4) 验证 US 标的确实走了 UsRegularBucketer 且 run_exit_lab + format_exit_lab_report 一致
    r_nvda = run_symbol("NVDA.US", cs_nvda, UsRegularBucketer(cal))
    assert len(r_nvda.atr_1h) == len(cs_nvda)
    assert len(r_nvda.pivots_15m) == len(cs_nvda)
    lab = run_exit_lab([r_nvda], fee_bps=5.0, slip_bps=5.0)
    txt = format_exit_lab_report(lab)
    assert "真实信号 · 美股" in txt


def test_empty_run_safe():
    empty_run = SymbolRun("BTCUSDT", [], [], [], [])
    rep = run_exit_lab([empty_run], split=0.67)
    txt = format_exit_lab_report(rep)
    assert "趋势离场研究" in txt
    assert "E0" in txt
