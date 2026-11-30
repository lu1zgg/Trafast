"""触发规则（纯函数）。

d_k = ln(P_t / P_{t-k})，k = 1, 5, 15 分钟，P 是 1 分钟收盘价。
起点 P_{t-k} 如果是孤立的一根坏价（前后两根彼此接近，只有它偏开 ≥ 1 分钟地板），改用三根的中位数（v4.4）。
候选：|d| ≥ max(F·m, Z·σ)（基线就绪时）或 |d| ≥ A（大幅直通，不依赖基线）。
窗口跨时段时，用两端时段里更严的门槛。
稀薄时段（夜盘、早盘前）还要求窗口成交额不低于该时段中位数的 25%，
并且“走出这段位移的那几根 K 线”（按 |收益| 加权）的成交额也不低于这个比例。
得分 = |d| / 门槛；只由直通线触发时 = 2·|d| / A。
score ≥ 2 或触发直通 → 快速通道 L3；否则 score ≥ 1.5 或多窗口同向 → L2；其余 L1。
（V3 的“成交额 ≥ 3 倍常态 → L2”在 V4 默认关闭，rules.l2_turnover_mult > 0 时恢复。）
候选最后交给 patterns.classify 打上形态类型和放量标签（V4），不改变是否触发和级别。
"""
from __future__ import annotations

import math
from collections.abc import Callable

from .baseline import Baselines
from .config import WINDOWS, Params
from .models import Bar, Candidate, Evaluation, WindowHit, market_of
from .patterns import classify
from .windows import SymbolHistory


def evaluate(
    bar: Bar,
    hist: SymbolHistory,
    params: Params,
    baselines: Baselines,
    is_thin: Callable[[float, str], bool],
) -> Evaluation:
    sym = bar.symbol
    mult = params.mult(sym)
    rules = params.rules
    hits: list[WindowHit] = []
    thin_blocked: list[WindowHit] = []
    warmup = False
    if bar.c <= 0:
        return Evaluation()

    for i, k in enumerate(WINDOWS):
        b0 = hist.get(bar.ts - 60 * k)
        if b0 is None or b0.c <= 0:
            continue
        p0 = b0.c
        # 起点是孤立的一根坏价（前后两根都正常）：用前后的价格当起点，否则价格“回到原位”会被当成 ±7% 的异动
        fix = hist.outlier_fix(b0.ts, params.floor(sym, b0.session or bar.session, 1))
        if fix is not None:
            p0 = fix
        d = math.log(bar.c / p0)
        if d == 0.0:
            continue
        sessions = [s for s in {bar.session, b0.session} if s in params.sessions]
        if not sessions:
            continue

        floor = 0.0
        bypass = 0.0
        threshold: float | None = 0.0
        sigma: float | None = None
        for s in sessions:
            st = params.sessions[s]
            f = st.floor[i] * mult
            floor = max(floor, f)
            bypass = max(bypass, st.bypass[i])
            bl = baselines.get(sym, s, k)
            if bl is None or not bl.ready:
                threshold = None
                continue
            t = max(f, st.z * bl.sigma)
            if threshold is not None and t >= threshold:
                threshold = t
                sigma = bl.sigma
        if threshold is None:
            warmup = True

        ad = abs(d)
        by_z = threshold is not None and ad >= threshold
        by_bypass = ad >= bypass
        if not (by_z or by_bypass):
            continue

        turnover = hist.turnover(bar.ts, k)
        bl_now = baselines.get(sym, bar.session, k)
        med = bl_now.turnover_median if bl_now is not None else None
        ratio = turnover / med if med else None
        score = ad / threshold if by_z and threshold else 2.0 * ad / bypass

        hit = WindowHit(
            k=k,
            d=d,
            p0=p0,
            anchor_close_ts=b0.close_ts,
            threshold=threshold,
            floor=floor,
            sigma=sigma,
            bypass=bypass,
            by_z=by_z,
            by_bypass=by_bypass,
            score=score,
            turnover=turnover,
            turnover_ratio=ratio,
        )
        if is_thin(bar.ts, bar.session) and med:
            need = rules.thin_turnover_frac * med
            moved = hist.move_turnover(bar.ts, k)
            if turnover < need or (moved is not None and moved < need):
                thin_blocked.append(hit)
                continue
        hits.append(hit)

    if not hits:
        return Evaluation(None, thin_blocked)

    primary = max(hits, key=lambda h: h.score)
    direction = 1 if primary.d > 0 else -1
    same = [h for h in hits if (h.d > 0) == (direction > 0)]
    fast = any(h.by_bypass or h.score >= rules.fast_score for h in same)
    if fast:
        level = "L3"
    elif (
        primary.score >= rules.l2_score
        or len(same) >= 2
        or (
            rules.l2_turnover_mult > 0
            and primary.turnover_ratio is not None
            and primary.turnover_ratio >= rules.l2_turnover_mult
        )
    ):
        level = "L2"
    else:
        level = "L1"
    cand = Candidate(
        symbol=sym,
        market=market_of(sym),
        bar_ts=bar.ts,
        close_ts=bar.close_ts,
        session=bar.session,
        price=bar.c,
        direction=direction,
        hits=same,
        primary=primary,
        score=primary.score,
        fast=fast,
        level=level,
        warmup=warmup,
    )
    info = classify(cand, bar, hist, params, baselines)
    cand.pattern = info.pattern
    cand.tags = info.tags
    cand.reason = info.reason()
    return Evaluation(cand, thin_blocked)


# v4.6 B：加密货币大插针提醒（不要求站稳）
WICK_WINDOW = 3
WICK_RETRACE_MIN = 0.6
WICK_TURNOVER_MULT = 2.0
WICK_L3_MULT = 1.5
WICK_DEDUP_S = 15 * 60
_WICK_EPS = 1e-12


def _median_3m_turnover(baselines: Baselines, symbol: str, session: str) -> float | None:
    """该时段 3 分钟成交额中位数：优先用 k=3，默认基线只算 1/5/15 时按 3 × 1 分钟中位数折算。"""
    bl3 = baselines.get(symbol, session, WICK_WINDOW)
    if bl3 is not None and bl3.turnover_median and math.isfinite(bl3.turnover_median) and bl3.turnover_median > 0:
        return bl3.turnover_median
    bl1 = baselines.get(symbol, session, 1)
    if bl1 is not None and bl1.turnover_median and math.isfinite(bl1.turnover_median) and bl1.turnover_median > 0:
        return bl1.turnover_median * WICK_WINDOW
    bl5 = baselines.get(symbol, session, 5)
    if bl5 is not None and bl5.turnover_median and math.isfinite(bl5.turnover_median) and bl5.turnover_median > 0:
        return bl5.turnover_median * (WICK_WINDOW / 5.0)
    return None


def detect_wick(
    bar: Bar,
    hist: SymbolHistory,
    params: Params,
    baselines: Baselines,
) -> Candidate | None:
    """v4.6 B：大插针检测（纯函数，不要求站稳）。

    以 3 根 1 分钟 K 线的第 1 根开盘价为起点，3 根内最高/最低价离起点 ≥ wick_min_pct × 标的系数，
    且第 3 根收盘时收回 ≥ 60%，且 3 根成交额 ≥ 该时段 3 分钟成交额中位数 × 2。
    """
    rules = params.rules
    if not rules.wick_alert:
        return None
    market = market_of(bar.symbol)
    if market not in rules.wick_markets:
        return None
    if bar.synthetic or bar.session not in params.sessions:
        return None

    bars: list[Bar] = []
    for j in range(WICK_WINDOW - 1, -1, -1):
        b = bar if j == 0 else hist.get(bar.ts - 60 * j)
        if b is None or b.synthetic or b.session not in params.sessions:
            return None
        if not (
            b.o > 0
            and b.h > 0
            and b.l > 0
            and b.c > 0
            and b.h >= b.l
            and math.isfinite(b.o)
            and math.isfinite(b.h)
            and math.isfinite(b.l)
            and math.isfinite(b.c)
            and math.isfinite(b.turnover)
            and b.turnover >= 0
        ):
            return None
        bars.append(b)

    p0 = bars[0].o
    c = bar.c
    hi = max(b.h for b in bars)
    lo = min(b.l for b in bars)
    thr = (rules.wick_min_pct / 100.0) * params.mult(bar.symbol)
    if thr <= 0 or not math.isfinite(thr):
        return None

    best: tuple[int, float, float, float] | None = None  # (direction, excursion, extreme, retrace)
    up_ex = (hi - p0) / p0
    if up_ex + _WICK_EPS >= thr and hi > p0:
        up_rec = (hi - c) / (hi - p0)
        if up_rec + _WICK_EPS >= WICK_RETRACE_MIN:
            best = (1, up_ex, hi, up_rec)

    down_ex = (p0 - lo) / p0
    if down_ex + _WICK_EPS >= thr and p0 > lo:
        down_rec = (c - lo) / (p0 - lo)
        if down_rec + _WICK_EPS >= WICK_RETRACE_MIN and (best is None or down_ex > best[1]):
            best = (-1, down_ex, lo, down_rec)

    if best is None:
        return None

    med3 = _median_3m_turnover(baselines, bar.symbol, bar.session)
    if med3 is None:
        return None
    turnover = sum(b.turnover for b in bars)
    ratio = turnover / med3
    if ratio + _WICK_EPS < WICK_TURNOVER_MULT:
        return None

    direction, ex, extreme, retrace = best
    d = math.log(extreme / p0)
    score = ex / thr
    level = "L3" if ex + _WICK_EPS >= thr * WICK_L3_MULT else "L2"
    hit = WindowHit(
        k=WICK_WINDOW,
        d=d,
        p0=p0,
        anchor_close_ts=bars[0].ts,
        threshold=thr,
        floor=thr,
        sigma=None,
        bypass=thr * WICK_L3_MULT,
        by_z=False,
        by_bypass=level == "L3",
        score=score,
        turnover=turnover,
        turnover_ratio=ratio,
    )
    return Candidate(
        symbol=bar.symbol,
        market=market,
        bar_ts=bar.ts,
        close_ts=bar.close_ts,
        session=bar.session,
        price=c,
        direction=direction,
        hits=[hit],
        primary=hit,
        score=score,
        fast=level == "L3",
        level=level,
        pattern="wick",
        tags=[],
        reason={
            "wick_extreme": extreme,
            "wick_retrace": round(retrace, 4),
            "wick_turnover": turnover,
            "wick_turnover_ratio": round(ratio, 4),
        },
    )
