"""趋势离场研究：在同一批回测入场和 15m K 线上，对比 E0–E5 离场方式的交易口径指标。

离场方式（全部保留 E0 的 ended 作为最晚出场，先到先出）：
  E0        现状：状态机 ended（1h 收盘破失效位 / 结构翻转）
  E1        E0 + 初始失效位改为盘中止损（15m low / high 触 stop0 即按 stop0 出场）
  E2        E1 + 保本：MFE 到 +1R 后，止损移至入场价
  E3(1.0)   E1 + R 跟踪：MFE 到 +1R 后，止损 = 最高有利价 - 1.0 * R
  E3(1.5)   E1 + R 跟踪：MFE 到 +1R 后，止损 = 最高有利价 - 1.5 * R
  E4(2)     E1 + ATR 吊灯：止损 = 最高有利价 - 2 * ATR(1h)，入场即生效且不低于 stop0
  E4(3)     E1 + ATR 吊灯：止损 = 最高有利价 - 3 * ATR(1h)，入场即生效且不低于 stop0
  E5        E1 + 15m 结构：MFE 到 +1R 后，15m 收盘跌破最近确认的 15m 波段低点即出场（做空对称）

盘中止损口径：
  - 同一根 15m 里既触止损又创新高时，按先触止损算（用前一根收盘确定的止损位先检，保守）。
  - 跳空开盘越过止损时，按开盘价成交，不按止损价。
成本口径：
  - 开平仓双边各扣 fee_bps + slip_bps（默认各 5 bps = 单边 0.10%、双边 0.20%），按实际成交价换算成 R 扣除。
只用标准库。
"""
from __future__ import annotations

import math
import statistics
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from ..models import MARKET_LABELS, display_name, market_of
from .backtest import SymbolRun, Trade, random_trades
from .series import Candle

MARKET_ORDER: tuple[str, ...] = ("CRYPTO", "US", "CMDTY")
GRADE_ORDER: tuple[str, ...] = ("A", "B")
_EPS = 1e-12


@dataclass(frozen=True)
class ExitSpec:
    code: str
    label: str
    kind: str  # "e0" / "e1" / "e2" / "e3" / "e4" / "e5"
    param: float = 0.0


DEFAULT_SPECS: tuple[ExitSpec, ...] = (
    ExitSpec("E0", "现状（1h收盘）", "e0"),
    ExitSpec("E1", "盘中止损", "e1"),
    ExitSpec("E2", "E1+保本(+1R)", "e2"),
    ExitSpec("E3(1.0)", "E1+R跟踪 k=1.0", "e3", 1.0),
    ExitSpec("E3(1.5)", "E1+R跟踪 k=1.5", "e3", 1.5),
    ExitSpec("E4(2)", "E1+ATR吊灯 m=2", "e4", 2.0),
    ExitSpec("E4(3)", "E1+ATR吊灯 m=3", "e4", 3.0),
    ExitSpec("E5", "E1+15m结构(+1R)", "e5"),
)


@dataclass(slots=True)
class SimTrade:
    symbol: str
    market: str
    grade: str
    d: int
    entry_i: int
    entry_t: int
    entry_price: float
    stop0: float
    exit_i: int
    exit_t: int
    exit_price: float
    why: str
    hit1: int | None
    raw_r: float
    cost_r: float
    net_r: float
    mfe_r: float
    mae_pct: float
    hold_hours: float


@dataclass(frozen=True)
class ExitStats:
    code: str
    label: str
    n: int = 0
    hit1: float | None = None
    avg_r: float | None = None
    med_r: float | None = None
    profit_factor: float | None = None
    max_drawdown: float = 0.0
    max_consec_loss: int = 0
    mfe_realize: float | None = None
    worst_r: float | None = None
    avg_hold_hours: float | None = None
    mae_p50: float | None = None
    mae_p90: float | None = None
    mae_p99: float | None = None


@dataclass(frozen=True)
class PeriodReport:
    label: str
    start_t: int
    end_t: int
    signals_all: tuple[ExitStats, ...]
    random_all: tuple[ExitStats, ...]
    by_market: dict[str, tuple[ExitStats, ...]]
    by_grade: dict[str, tuple[ExitStats, ...]]
    signal_trades: dict[str, tuple[SimTrade, ...]]
    random_trades_sim: dict[str, tuple[SimTrade, ...]]


@dataclass(frozen=True)
class ExitLabReport:
    start_t: int
    end_t: int
    days: float
    fee_bps: float
    slip_bps: float
    split: float | None
    split_t: int | None
    specs: tuple[ExitSpec, ...]
    present_markets: tuple[str, ...]
    full: PeriodReport
    splits: tuple[PeriodReport, PeriodReport] | None


def calc_cost_r(entry_price: float, exit_price: float, risk: float, fee_bps: float, slip_bps: float) -> float:
    """将双边手续费 + 滑点（单边 bps，开平仓各计一次）换算成 R。"""
    if risk <= 0:
        return 0.0
    rate = (fee_bps + slip_bps) / 10_000.0
    if rate <= 0:
        return 0.0
    return (abs(entry_price) + abs(exit_price)) * rate / risk


def percentile(values: Sequence[float], q: float) -> float | None:
    """线性插值分位数（0 <= q <= 1，兼容 n=1）。"""
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] + (xs[hi] - xs[lo]) * frac


def calc_max_drawdown(rs: Sequence[float]) -> float:
    """按给定顺序累计 R 的最大回落（返回非负数，单位 R）。"""
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in rs:
        cum += r
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    return max_dd


def calc_max_consec_losses(rs: Sequence[float]) -> int:
    """按给定顺序的最长连续亏损笔数（net_r < 0 计为亏损）。"""
    cur = 0
    best = 0
    for r in rs:
        if r < 0:
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 0
    return best


def calc_mfe_realize(trades: Sequence[SimTrade], min_mfe: float = 0.5) -> float | None:
    """平均（出场净 R / MFE），MFE < min_mfe 的不计。"""
    ratios = [t.net_r / t.mfe_r for t in trades if t.mfe_r + _EPS >= min_mfe and t.mfe_r > 0]
    if not ratios:
        return None
    return sum(ratios) / len(ratios)


def _clamp_stop(d: int, current: float, candidate: float) -> float:
    """止损只往有利方向收紧，绝不放松。"""
    return max(current, candidate) if d > 0 else min(current, candidate)


def simulate_trade(
    candles: Sequence[Candle],
    trade: Trade,
    spec: ExitSpec,
    *,
    atr_1h: Sequence[float] | None = None,
    pivots_15m: Sequence[tuple[float | None, float | None]] | None = None,
    fee_bps: float = 5.0,
    slip_bps: float = 5.0,
) -> SimTrade:
    """在同一批 15m K 线上按指定离场方式逐根模拟单笔交易。"""
    d = trade.d
    entry_i = trade.i
    entry_t = trade.t
    entry_price = trade.price
    stop0 = trade.stop0
    risk = abs(entry_price - stop0)
    n_bars = len(candles)
    e0_exit_i = min(max(trade.exit_i, entry_i), n_bars - 1) if n_bars > 0 else entry_i

    best_price = entry_price
    best_fav = 0.0
    max_adv = 0.0
    reached_1r = False

    # 进入 bar entry_i + 1 之前生效的盘中止损位
    stop: float | None = None
    if spec.kind != "e0":
        stop = stop0
        if spec.kind == "e4" and atr_1h and 0 <= entry_i < len(atr_1h):
            atr0 = atr_1h[entry_i]
            if atr0 > 0:
                cand0 = entry_price - spec.param * atr0 if d > 0 else entry_price + spec.param * atr0
                stop = _clamp_stop(d, stop, cand0)

    sim_exit_i = e0_exit_i
    exit_price = trade.exit_price
    exit_reason = trade.why

    for k in range(entry_i + 1, e0_exit_i + 1):
        bar = candles[k]

        # 1) 盘中止损检查优先（用进入本根前已确定的 stop；同根既触止损又创新高时按先触止损算）
        if stop is not None:
            triggered = False
            if d > 0:
                if bar.o <= stop:
                    exit_price = bar.o
                    exit_reason = "gap_stop"
                    triggered = True
                elif bar.l <= stop:
                    exit_price = stop
                    exit_reason = "intraday_stop"
                    triggered = True
            else:
                if bar.o >= stop:
                    exit_price = bar.o
                    exit_reason = "gap_stop"
                    triggered = True
                elif bar.h >= stop:
                    exit_price = stop
                    exit_reason = "intraday_stop"
                    triggered = True

            if triggered:
                sim_exit_i = k
                best_fav = max(best_fav, d * (bar.o - entry_price), d * (exit_price - entry_price))
                max_adv = max(max_adv, d * (entry_price - bar.o), d * (entry_price - exit_price))
                break

        # 2) 本根未触盘中止损：完整经历本根高低点，更新极值与 MFE / MAE
        if d > 0:
            if bar.h > best_price:
                best_price = bar.h
            best_fav = max(best_fav, bar.h - entry_price)
            max_adv = max(max_adv, entry_price - bar.l)
        else:
            if bar.l < best_price:
                best_price = bar.l
            best_fav = max(best_fav, entry_price - bar.l)
            max_adv = max(max_adv, bar.h - entry_price)

        if not reached_1r and risk > 0 and best_fav >= risk * (1.0 - _EPS):
            reached_1r = True

        # 3) E5：MFE 到 +1R 后，15m 收盘跌破最近确认的 15m 波段低点（做空对称）
        if spec.kind == "e5" and reached_1r and pivots_15m and 0 <= k < len(pivots_15m):
            ll15, lh15 = pivots_15m[k]
            if d > 0 and ll15 is not None and bar.c < ll15:
                sim_exit_i = k
                exit_price = bar.c
                exit_reason = "15m_struct"
                break
            if d < 0 and lh15 is not None and bar.c > lh15:
                sim_exit_i = k
                exit_price = bar.c
                exit_reason = "15m_struct"
                break

        # 4) 最晚不超过 E0 的 ended
        if k == e0_exit_i:
            sim_exit_i = e0_exit_i
            exit_price = trade.exit_price
            exit_reason = trade.why
            break

        # 5) 本根收盘后，更新下一根生效的盘中跟踪止损
        if stop is not None:
            if spec.kind == "e2" and reached_1r:
                stop = _clamp_stop(d, stop, entry_price)
            elif spec.kind == "e3" and reached_1r:
                cand = best_price - spec.param * risk if d > 0 else best_price + spec.param * risk
                stop = _clamp_stop(d, stop, cand)
            elif spec.kind == "e4" and atr_1h and 0 <= k < len(atr_1h):
                atr_k = atr_1h[k]
                if atr_k > 0:
                    cand = best_price - spec.param * atr_k if d > 0 else best_price + spec.param * atr_k
                    stop = _clamp_stop(d, stop, cand)

    raw_r = d * (exit_price - entry_price) / risk if risk > 0 else 0.0
    cost_r = calc_cost_r(entry_price, exit_price, risk, fee_bps, slip_bps)
    net_r = raw_r - cost_r
    mfe_r = (best_fav / risk) if risk > 0 else 0.0
    mae_pct = (max_adv / entry_price * 100.0) if entry_price > 0 else 0.0
    exit_t = candles[sim_exit_i].end if (0 <= sim_exit_i < n_bars) else entry_t
    hold_hours = max(0.0, (exit_t - entry_t) / 3600.0)

    return SimTrade(
        symbol=trade.symbol,
        market=market_of(trade.symbol),
        grade=trade.grade,
        d=d,
        entry_i=entry_i,
        entry_t=entry_t,
        entry_price=entry_price,
        stop0=stop0,
        exit_i=sim_exit_i,
        exit_t=exit_t,
        exit_price=exit_price,
        why=exit_reason,
        hit1=trade.hit1,
        raw_r=raw_r,
        cost_r=cost_r,
        net_r=net_r,
        mfe_r=mfe_r,
        mae_pct=mae_pct,
        hold_hours=hold_hours,
    )


def summarize_exit(spec: ExitSpec, trades: Sequence[SimTrade]) -> ExitStats:
    """汇总某一种离场方式在一组交易上的全部交易口径指标。"""
    if not trades:
        return ExitStats(code=spec.code, label=spec.label)

    # 按平仓时间顺序排列计算累计回撤和连亏（同平仓时刻按入场时间、标的稳定排序）
    ordered = sorted(trades, key=lambda t: (t.exit_t, t.entry_t, t.symbol, t.entry_i))
    rs = [t.net_r for t in ordered]
    hits = [t.hit1 for t in ordered if t.hit1 is not None]
    gross_profit = sum(r for r in rs if r > 0)
    gross_loss = sum(-r for r in rs if r < 0)
    if gross_loss > 0:
        pf: float | None = gross_profit / gross_loss
    elif gross_profit > 0:
        pf = math.inf
    else:
        pf = None

    maes = [t.mae_pct for t in ordered]
    return ExitStats(
        code=spec.code,
        label=spec.label,
        n=len(ordered),
        hit1=(sum(hits) / len(hits)) if hits else None,
        avg_r=sum(rs) / len(rs),
        med_r=statistics.median(rs),
        profit_factor=pf,
        max_drawdown=calc_max_drawdown(rs),
        max_consec_loss=calc_max_consec_losses(rs),
        mfe_realize=calc_mfe_realize(ordered),
        worst_r=min(rs),
        avg_hold_hours=sum(t.hold_hours for t in ordered) / len(ordered),
        mae_p50=percentile(maes, 0.50),
        mae_p90=percentile(maes, 0.90),
        mae_p99=percentile(maes, 0.99),
    )


def _validate_params(fee_bps: float, slip_bps: float, split: float | None) -> None:
    if not math.isfinite(fee_bps) or fee_bps < 0:
        raise ValueError("--fee-bps 必须为非负有限数值")
    if not math.isfinite(slip_bps) or slip_bps < 0:
        raise ValueError("--slip-bps 必须为非负有限数值")
    if split is not None and (not math.isfinite(split) or not (0.0 < split < 1.0)):
        raise ValueError("--split 必须在 (0, 1) 之间（例如 0.67）")


def _build_period(
    label: str,
    start_t: int,
    end_t: int,
    specs: tuple[ExitSpec, ...],
    present_markets: tuple[str, ...],
    sig_by_spec: dict[str, list[SimTrade]],
    rnd_by_spec: dict[str, list[SimTrade]],
) -> PeriodReport:
    signals_all = tuple(summarize_exit(sp, sig_by_spec[sp.code]) for sp in specs)
    random_all = tuple(summarize_exit(sp, rnd_by_spec[sp.code]) for sp in specs)
    by_market = {
        m: tuple(summarize_exit(sp, [t for t in sig_by_spec[sp.code] if t.market == m]) for sp in specs)
        for m in present_markets
    }
    by_grade = {
        g: tuple(summarize_exit(sp, [t for t in sig_by_spec[sp.code] if t.grade == g]) for sp in specs)
        for g in GRADE_ORDER
    }
    return PeriodReport(
        label=label,
        start_t=start_t,
        end_t=end_t,
        signals_all=signals_all,
        random_all=random_all,
        by_market=by_market,
        by_grade=by_grade,
        signal_trades={code: tuple(ts) for code, ts in sig_by_spec.items()},
        random_trades_sim={code: tuple(ts) for code, ts in rnd_by_spec.items()},
    )


def run_exit_lab(
    runs: Sequence[SymbolRun],
    *,
    fee_bps: float = 5.0,
    slip_bps: float = 5.0,
    split: float | None = None,
    baseline_per_symbol: int = 150,
    specs: Sequence[ExitSpec] = DEFAULT_SPECS,
) -> ExitLabReport:
    """对一组 SymbolRun 运行 E0–E5 离场实验，含随机入场对照与可选样本内外时间切分。"""
    _validate_params(fee_bps, slip_bps, split)
    spec_tuple = tuple(specs)
    non_empty_runs = [r for r in runs if r.candles]
    if non_empty_runs:
        start_t = min(r.candles[0].ts for r in non_empty_runs)
        end_t = max(r.candles[-1].end for r in non_empty_runs)
    else:
        start_t, end_t = 0, 0
    days = max(0.0, (end_t - start_t) / 86400.0)

    present_set = {market_of(r.symbol) for r in runs}
    present_markets = tuple(m for m in MARKET_ORDER if m in present_set)

    # 随机对照入场沿用 backtest.report 的种子规则，便于与原回测对齐
    random_by_run = [random_trades(r, baseline_per_symbol, seed=1000 + idx) for idx, r in enumerate(runs)]

    sig_all: dict[str, list[SimTrade]] = {sp.code: [] for sp in spec_tuple}
    rnd_all: dict[str, list[SimTrade]] = {sp.code: [] for sp in spec_tuple}
    for r, r_base in zip(runs, random_by_run, strict=True):
        for sp in spec_tuple:
            sig_all[sp.code].extend(
                simulate_trade(
                    r.candles,
                    tr,
                    sp,
                    atr_1h=r.atr_1h,
                    pivots_15m=r.pivots_15m,
                    fee_bps=fee_bps,
                    slip_bps=slip_bps,
                )
                for tr in r.trades
            )
            rnd_all[sp.code].extend(
                simulate_trade(
                    r.candles,
                    tr,
                    sp,
                    atr_1h=r.atr_1h,
                    pivots_15m=r.pivots_15m,
                    fee_bps=fee_bps,
                    slip_bps=slip_bps,
                )
                for tr in r_base
            )

    full = _build_period("全区间", start_t, end_t, spec_tuple, present_markets, sig_all, rnd_all)

    split_t: int | None = None
    splits: tuple[PeriodReport, PeriodReport] | None = None
    if split is not None:
        split_t = start_t + int((end_t - start_t) * split)
        sig_p1 = {code: [t for t in ts if t.entry_t < split_t] for code, ts in sig_all.items()}
        sig_p2 = {code: [t for t in ts if t.entry_t >= split_t] for code, ts in sig_all.items()}
        rnd_p1 = {code: [t for t in ts if t.entry_t < split_t] for code, ts in rnd_all.items()}
        rnd_p2 = {code: [t for t in ts if t.entry_t >= split_t] for code, ts in rnd_all.items()}
        p1_pct = round(split * 100)
        p2_pct = 100 - p1_pct
        p1 = _build_period(f"前段（样本内 {p1_pct}%）", start_t, split_t, spec_tuple, present_markets, sig_p1, rnd_p1)
        p2 = _build_period(f"后段（样本外 {p2_pct}%）", split_t, end_t, spec_tuple, present_markets, sig_p2, rnd_p2)
        splits = (p1, p2)

    return ExitLabReport(
        start_t=start_t,
        end_t=end_t,
        days=days,
        fee_bps=fee_bps,
        slip_bps=slip_bps,
        split=split,
        split_t=split_t,
        specs=spec_tuple,
        present_markets=present_markets,
        full=full,
        splits=splits,
    )


# ---- 终端报告排版 ----
def _disp_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _ljust(s: str, width: int) -> str:
    return s + " " * max(0, width - _disp_width(s))


def _rjust(s: str, width: int) -> str:
    return " " * max(0, width - _disp_width(s)) + s


def _fmt_date(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def _fmt_opt(val: float | None, fmt: str, suffix: str = "") -> str:
    if val is None:
        return "—"
    if math.isinf(val):
        return "∞"
    return f"{val:{fmt}}{suffix}"


def _fmt_mae(st: ExitStats) -> str:
    if st.mae_p50 is None or st.mae_p90 is None or st.mae_p99 is None:
        return "—"
    return f"{st.mae_p50:.1f}/{st.mae_p90:.1f}/{st.mae_p99:.1f}%"


_COLS: tuple[tuple[str, int, bool], ...] = (
    ("方式", 9, False),
    ("n", 5, True),
    ("先到+1R", 8, True),
    ("平均R", 8, True),
    ("中位R", 8, True),
    ("盈亏比", 7, True),
    ("最大回撤", 9, True),
    ("连亏", 5, True),
    ("MFE兑现", 8, True),
    ("最差R", 8, True),
    ("均持仓", 7, True),
    ("MAE% P50/90/99", 16, True),
)


def _format_row(cells: Sequence[str]) -> str:
    parts = []
    for text, (_, width, right) in zip(cells, _COLS, strict=True):
        parts.append(_rjust(text, width) if right else _ljust(text, width))
    return " ".join(parts)


def _format_table(title: str, stats_list: Sequence[ExitStats]) -> list[str]:
    lines = [f"--- {title} ---", _format_row([h for h, _, _ in _COLS])]
    for st in stats_list:
        cells = (
            st.code,
            str(st.n),
            _fmt_opt(None if st.hit1 is None else st.hit1 * 100.0, ".1f", "%"),
            _fmt_opt(st.avg_r, "+.2f", "R"),
            _fmt_opt(st.med_r, "+.2f", "R"),
            _fmt_opt(st.profit_factor, ".2f"),
            "—" if st.n == 0 else f"{st.max_drawdown:.2f}R",
            str(st.max_consec_loss),
            _fmt_opt(None if st.mfe_realize is None else st.mfe_realize * 100.0, ".1f", "%"),
            _fmt_opt(st.worst_r, "+.2f", "R"),
            _fmt_opt(st.avg_hold_hours, ".1f", "h"),
            _fmt_mae(st),
        )
        lines.append(_format_row(cells))
    return lines


def _delta_vs_e0(stats_list: Sequence[ExitStats]) -> dict[str, float | None]:
    by_code = {s.code: s for s in stats_list}
    e0 = by_code.get("E0")
    base = e0.avg_r if e0 is not None else None
    out: dict[str, float | None] = {}
    for s in stats_list:
        if s.code == "E0":
            continue
        out[s.code] = None if (base is None or s.avg_r is None) else (s.avg_r - base)
    return out


def _format_period(pr: PeriodReport, present_markets: tuple[str, ...]) -> list[str]:
    span = f"{_fmt_date(pr.start_t)} → {_fmt_date(pr.end_t)}" if pr.end_t > pr.start_t else "—"
    lines = [f"【{pr.label}  {span}】"]
    lines.extend(_format_table("真实信号 · 全部", pr.signals_all))
    lines.append("")
    lines.extend(_format_table("随机对照 · 全部", pr.random_all))

    # 相对 E0 提升：真实信号 vs 随机对照
    sig_d = _delta_vs_e0(pr.signals_all)
    rnd_d = _delta_vs_e0(pr.random_all)
    lines.append("相对 E0 提升（全部信号 vs 随机对照）：")
    for st in pr.signals_all:
        if st.code == "E0":
            continue
        sd = sig_d.get(st.code)
        rd = rnd_d.get(st.code)
        excess = None if (sd is None or rd is None) else (sd - rd)
        lines.append(
            f"  {_ljust(st.code, 9)} 真实 {_rjust(_fmt_opt(sd, '+.2f', 'R'), 7)}"
            f" | 随机 {_rjust(_fmt_opt(rd, '+.2f', 'R'), 7)}"
            f" | 净超额 {_rjust(_fmt_opt(excess, '+.2f', 'R'), 7)}"
        )

    for m in present_markets:
        if m in pr.by_market:
            lines.append("")
            lines.extend(_format_table(f"真实信号 · {MARKET_LABELS.get(m, m)}", pr.by_market[m]))

    for g in GRADE_ORDER:
        if g in pr.by_grade:
            lines.append("")
            lines.extend(_format_table(f"真实信号 · {g} 级", pr.by_grade[g]))
    return lines


def _format_split_check(p1: PeriodReport, p2: PeriodReport) -> list[str]:
    lines = ["【前后两段一致性（相对 E0 平均净 R）】"]
    d1_sig = _delta_vs_e0(p1.signals_all)
    d1_rnd = _delta_vs_e0(p1.random_all)
    d2_sig = _delta_vs_e0(p2.signals_all)
    d2_rnd = _delta_vs_e0(p2.random_all)

    header = (
        f"{_ljust('方式', 9)} {_rjust('前段信号Δ', 10)} {_rjust('前段随机Δ', 10)}"
        f" {_rjust('后段信号Δ', 10)} {_rjust('后段随机Δ', 10)}  判定"
    )
    lines.append(header)
    for st in p1.signals_all:
        if st.code == "E0":
            continue
        s1, r1 = d1_sig.get(st.code), d1_rnd.get(st.code)
        s2, r2 = d2_sig.get(st.code), d2_rnd.get(st.code)
        if s1 is None or s2 is None:
            verdict = "样本不足"
        elif s1 > 0 and s2 > 0:
            ex1 = None if r1 is None else (s1 - r1)
            ex2 = None if r2 is None else (s2 - r2)
            if ex1 is not None and ex2 is not None and ex1 > 0 and ex2 > 0:
                verdict = "两段均优于E0且超额为正"
            else:
                verdict = "两段均优于E0"
        else:
            verdict = "未两段同时优于E0"
        lines.append(
            f"{_ljust(st.code, 9)} {_rjust(_fmt_opt(s1, '+.2f', 'R'), 10)} {_rjust(_fmt_opt(r1, '+.2f', 'R'), 10)}"
            f" {_rjust(_fmt_opt(s2, '+.2f', 'R'), 10)} {_rjust(_fmt_opt(r2, '+.2f', 'R'), 10)}  {verdict}"
        )
    return lines


def format_exit_lab_report(rep: ExitLabReport, show: bool = False) -> str:
    """将离场研究报告格式化为中文终端文本。"""
    span = f"{_fmt_date(rep.start_t)} → {_fmt_date(rep.end_t)}（{rep.days:.0f} 天）" if rep.end_t > rep.start_t else "—"
    round_trip_bps = 2.0 * (rep.fee_bps + rep.slip_bps)
    lines = [
        f"趋势离场研究  {span}",
        f"成本：单边手续费 {rep.fee_bps:g} bps + 滑点 {rep.slip_bps:g} bps（双边合计 {round_trip_bps:g} bps，按开平仓价换算成 R 扣除）",
        "离场说明：" + "；".join(f"{sp.code}={sp.label}" for sp in rep.specs),
        "杠杆爆仓参考：3x ≈ 33% / 5x ≈ 20%（未扣维持保证金，对照 MAE% P90/P99）",
    ]
    if rep.split is not None and rep.split_t is not None:
        split_dt = datetime.fromtimestamp(rep.split_t, UTC).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(f"时间切分：--split {rep.split:g}，切分点 {split_dt}")

    lines.append("")
    lines.extend(_format_period(rep.full, rep.present_markets))

    if rep.splits is not None:
        p1, p2 = rep.splits
        lines.append("")
        lines.extend(_format_period(p1, rep.present_markets))
        lines.append("")
        lines.extend(_format_period(p2, rep.present_markets))
        lines.append("")
        lines.extend(_format_split_check(p1, p2))

    if show and rep.full.signal_trades.get("E0"):
        lines.append("")
        lines.append("逐笔对比（扣成本后净 R）：")
        codes = [sp.code for sp in rep.specs]
        e0_list = rep.full.signal_trades["E0"]
        per_code = {c: rep.full.signal_trades[c] for c in codes}
        for idx, base in enumerate(e0_list):
            when = datetime.fromtimestamp(base.entry_t, UTC).strftime("%Y-%m-%d %H:%M")
            side = "涨" if base.d > 0 else "跌"
            r_parts = " ".join(f"{c}:{per_code[c][idx].net_r:+.2f}" for c in codes)
            lines.append(
                f"  {when} UTC {display_name(base.symbol):<6} {side} {base.grade} "
                f"入 {base.entry_price:>8.2f} 止 {base.stop0:>8.2f} | {r_parts}"
            )
    return "\n".join(lines)
