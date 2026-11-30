"""趋势监控实盘复核：一致性对比（线上事件 vs 本地 15m 重跑）+ 实盘信号结果统计。

纯函数模块，不访问数据库、不发网络请求；复用 trend/backtest.py 的回测状态机与指标计算，
不改变任何趋势规则或回测口径。
"""
from __future__ import annotations

import json
import math
import re
import statistics
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from typing import Any

from ..models import MARKET_LABELS, display_name, market_of
from ..sessions import ET, UsCalendar
from .backtest import Summary, Trade, calc_exit_r, calc_hit1, calc_mfe, calc_r24, run_symbol, summarize
from .buckets import Bucketer, UsRegularBucketer, UtcBucketer
from .machine import DEFAULT_PARAMS, TrendEvent, TrendParams
from .series import Candle

M15 = 900
MATCH_TOL_S = M15  # 线上与重跑形成时间允许差 ±1 根 15m
MIN_SAMPLE_SIZE = 30  # 低于此样本量时提示“样本少，仅供参考”
DIFF_WARN_R = 0.5  # 配对信号 |live exit_r - replay exit_r| >= 0.5R 时标 ⚠
MAX_VALID_TS = 4_102_444_800  # 2100-01-01 00:00:00 UTC，时间戳上限
MAX_TEXT_LEN = 64  # quiet / reason 清洗后最大长度
MAX_GRADE_LEN = 4  # grade 清洗后最大长度
MAX_SYMBOL_LEN = 32  # symbol 清洗后最大长度
VALID_GRADES = frozenset({"A", "B"})  # 与 trend/machine.py 实际取值一致
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
MARKET_ORDER = ("CRYPTO", "US", "CMDTY")

# 回测基线（248 条信号：整体 +0.59R，加密 +1.04R，美股 +0.22R；大宗商品暂无独立回测基线）
BACKTEST_BASELINES: dict[str, float | None] = {
    "ALL": 0.59,
    "CRYPTO": 1.04,
    "US": 0.22,
    "CMDTY": None,
}


def _parse_finite_number(val: Any, name: str) -> float:
    """校验标量数值（仅 int/float，排除 bool），安全转 float 并检查有限性，溢出或非法统一抛 ValueError。"""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} 数值无效")
    try:
        out = float(val)
    except (OverflowError, ValueError, TypeError) as exc:
        raise ValueError(f"{name} 数值无效") from exc
    if not math.isfinite(out):
        raise ValueError(f"{name} 数值无效")
    return out


def _parse_ts(val: Any, name: str) -> int:
    num = _parse_finite_number(val, name)
    if not (0 < num < MAX_VALID_TS):
        raise ValueError(f"{name} 超出合理时间范围")
    return int(num)


def _parse_pos_float(val: Any, name: str) -> float:
    out = _parse_finite_number(val, name)
    if out <= 0:
        raise ValueError(f"{name} 必须大于 0")
    return out


def _parse_direction(val: Any) -> int:
    num = _parse_finite_number(val, "方向 d")
    if not isinstance(val, int) or num not in (1.0, -1.0):
        raise ValueError("方向 d 无效")
    return int(num)


def _clean_text(val: Any, max_len: int, name: str = "文本") -> str:
    """清洗外部字符串：非 str 判无效，替换不可编码 surrogate，去掉控制字符并截断。"""
    if not isinstance(val, str):
        raise ValueError(f"{name} 类型无效")
    safe = val.encode("utf-8", "replace").decode("utf-8")
    cleaned = _CTRL_RE.sub("", safe)
    return cleaned[:max_len]


def _parse_grade(val: Any) -> str:
    if val is None:
        return "B"
    cleaned = _clean_text(val, MAX_GRADE_LEN, "grade").strip()
    return cleaned if cleaned in VALID_GRADES else "?"


def _parse_opt_text(val: Any, max_len: int, name: str) -> str:
    if val is None:
        return ""
    return _clean_text(val, max_len, name)


@dataclass(frozen=True)
class SkippedEvent:
    """解析失败被跳过的趋势事件定位信息（不包含原始 data 内容）。"""

    event_id: int | None
    ts: int | None
    symbol: str
    reason: str


@dataclass(frozen=True)
class LiveEvent:
    """从 trend_events 表解析出的形成 / 结束事件。"""

    symbol: str
    kind: str  # "formed" / "ended"
    d: int
    t: int  # 触发时刻（对应 15m 收盘时间）
    price: float
    entry_t: int
    entry_price: float
    stop0: float
    grade: str = "B"
    quiet: str = ""
    reason: str = ""  # ended: "stop" / "flip"

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "LiveEvent":
        raw_sym = row.get("symbol")
        if not isinstance(raw_sym, str):
            raise ValueError("symbol 无效")
        symbol = _clean_text(raw_sym, MAX_SYMBOL_LEN, "symbol").strip().upper()
        if not symbol:
            raise ValueError("symbol 无效")

        raw_kind = row.get("kind")
        if not isinstance(raw_kind, str) or raw_kind not in ("formed", "ended"):
            raise ValueError("kind 无效")

        raw_data = row.get("data")
        if isinstance(raw_data, str):
            if not raw_data.strip():
                raise ValueError("data 为空")
            try:
                parsed_data = json.loads(raw_data)
            except (ValueError, TypeError) as exc:
                raise ValueError("data JSON 无法解析") from exc
            if not isinstance(parsed_data, Mapping):
                raise ValueError("data 不是对象")
            data: Mapping[str, Any] = parsed_data
        elif isinstance(raw_data, Mapping):
            data = raw_data
        else:
            raise ValueError("data 不是对象")

        ts = _parse_ts(row.get("ts"), "ts")
        t = _parse_ts(data["t"], "t") if "t" in data else ts
        entry_t = _parse_ts(data["entry_t"], "entry_t") if "entry_t" in data else t

        row_d = _parse_direction(row["d"]) if row.get("d") is not None else None
        data_d = _parse_direction(data["d"]) if "d" in data else None
        if row_d is None and data_d is None:
            raise ValueError("方向 d 缺失")
        if row_d is not None and data_d is not None and row_d != data_d:
            raise ValueError("方向 d 不一致")
        d = row_d if row_d is not None else data_d
        assert d is not None

        row_px = _parse_pos_float(row["price"], "price") if row.get("price") is not None else None
        data_px = _parse_pos_float(data["price"], "price") if "price" in data else None
        if row_px is None and data_px is None:
            raise ValueError("price 缺失")
        price = row_px if row_px is not None else data_px
        assert price is not None

        entry_price = _parse_pos_float(data["entry_price"], "entry_price") if "entry_price" in data else price
        if "stop0" not in data:
            raise ValueError("stop0 缺失")
        stop0 = _parse_pos_float(data["stop0"], "stop0")

        grade = _parse_grade(data.get("grade"))
        quiet = _parse_opt_text(data.get("quiet"), MAX_TEXT_LEN, "quiet")
        reason = _parse_opt_text(data.get("reason"), MAX_TEXT_LEN, "reason")

        return cls(
            symbol=symbol,
            kind=raw_kind,
            d=d,
            t=t,
            price=price,
            entry_t=entry_t,
            entry_price=entry_price,
            stop0=stop0,
            grade=grade,
            quiet=quiet,
            reason=reason,
        )


@dataclass(frozen=True)
class MatchedPair:
    live: LiveEvent
    replay: TrendEvent


@dataclass(frozen=True)
class UnmatchedEvent:
    side: str  # "live_only" / "replay_only"
    symbol: str
    d: int
    t: int
    grade: str
    quiet: str
    day_missing: int = 0
    window_missing: int = 0
    pre_missing: int = 0
    note: str = ""


@dataclass
class ConsistencySummary:
    live_formed: int = 0
    replay_formed: int = 0
    matched: int = 0
    live_only: int = 0
    replay_only: int = 0
    pre_launch_replay: int = 0
    unmatched: list[UnmatchedEvent] = field(default_factory=list)
    missing_bars: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class PairedDiffSummary:
    """配对信号的 exit_r 差值（线上 - 重跑）统计。"""

    n: int = 0
    median: float | None = None
    warn_count: int = 0


@dataclass
class LiveTrade:
    symbol: str
    market: str
    d: int
    t: int
    price: float
    stop0: float
    grade: str
    quiet: str
    ongoing: bool
    exit_t: int | None
    exit_price: float
    why: str
    hit1: int | None = None
    exit_r: float = 0.0
    r24: float | None = None
    mfe: float | None = None
    replay_exit_r: float | None = None
    exit_r_diff: float | None = None


@dataclass
class LiveReviewReport:
    start: int
    end: int
    days: int
    symbols: list[str]
    include_quiet: bool
    consistency: ConsistencySummary
    trades: list[LiveTrade]
    total_count: int
    ongoing_count: int
    overall: Summary
    by_market: dict[str, Summary]
    skipped: list[SkippedEvent] = field(default_factory=list)
    live_starts: dict[str, int | None] = field(default_factory=dict)
    compare_starts: dict[str, int | None] = field(default_factory=dict)
    since: int | None = None
    replay_overall: Summary = field(default_factory=Summary)
    replay_by_market: dict[str, Summary] = field(default_factory=dict)
    paired_diff: PairedDiffSummary = field(default_factory=PairedDiffSummary)


def _normalize_candles(candles: Sequence[Candle]) -> list[Candle]:
    by_ts: dict[int, Candle] = {}
    for k in candles:
        by_ts[k.ts] = k
    return [by_ts[ts] for ts in sorted(by_ts)]


def _safe_id(val: Any) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return None


def _safe_ts(val: Any) -> int | None:
    try:
        return _parse_ts(val, "ts")
    except ValueError:
        return None


def _safe_symbol(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    return _clean_text(val, MAX_SYMBOL_LEN, "symbol").strip().upper()


def _sanitize_live_event(ev: LiveEvent) -> LiveEvent:
    symbol = _clean_text(ev.symbol, MAX_SYMBOL_LEN, "symbol").strip().upper()
    if not symbol:
        raise ValueError("symbol 无效")
    if not isinstance(ev.kind, str) or ev.kind not in ("formed", "ended"):
        raise ValueError("kind 无效")
    return LiveEvent(
        symbol=symbol,
        kind=ev.kind,
        d=_parse_direction(ev.d),
        t=_parse_ts(ev.t, "t"),
        price=_parse_pos_float(ev.price, "price"),
        entry_t=_parse_ts(ev.entry_t, "entry_t"),
        entry_price=_parse_pos_float(ev.entry_price, "entry_price"),
        stop0=_parse_pos_float(ev.stop0, "stop0"),
        grade=_parse_grade(ev.grade),
        quiet=_parse_opt_text(ev.quiet, MAX_TEXT_LEN, "quiet"),
        reason=_parse_opt_text(ev.reason, MAX_TEXT_LEN, "reason"),
    )


def _parse_level_row(row: Mapping[str, Any]) -> tuple[str, int]:
    """校验 kind='level' 的趋势事件行，返回 (symbol, t)；非法数据统一抛 ValueError。"""
    raw_sym = row.get("symbol")
    if not isinstance(raw_sym, str):
        raise ValueError("symbol 无效")
    symbol = _clean_text(raw_sym, MAX_SYMBOL_LEN, "symbol").strip().upper()
    if not symbol:
        raise ValueError("symbol 无效")

    raw_kind = row.get("kind")
    if not isinstance(raw_kind, str) or raw_kind != "level":
        raise ValueError("kind 无效")

    ts = _parse_ts(row.get("ts"), "ts")
    row_d = _parse_direction(row["d"]) if row.get("d") is not None else None
    if row.get("price") is not None:
        _parse_pos_float(row["price"], "price")

    t = ts
    if "data" in row:
        raw_data = row["data"]
        if isinstance(raw_data, str):
            if not raw_data.strip():
                raise ValueError("data 为空")
            try:
                parsed_data = json.loads(raw_data)
            except (ValueError, TypeError) as exc:
                raise ValueError("data JSON 无法解析") from exc
            if not isinstance(parsed_data, Mapping):
                raise ValueError("data 不是对象")
            data: Mapping[str, Any] = parsed_data
        elif isinstance(raw_data, Mapping):
            data = raw_data
        else:
            raise ValueError("data 不是对象")
        if "t" in data:
            t = _parse_ts(data["t"], "t")
        if "d" in data:
            data_d = _parse_direction(data["d"])
            if row_d is not None and row_d != data_d:
                raise ValueError("方向 d 不一致")
        if "price" in data:
            _parse_pos_float(data["price"], "price")

    return symbol, t


def extract_valid_event_ts(row: Mapping[str, Any]) -> int | None:
    """校验单条 trend_events 行（formed / ended / level），合法时返回其时间戳，否则返回 None。"""
    raw_kind = row.get("kind")
    try:
        if raw_kind == "level":
            _, t = _parse_level_row(row)
            return t
        if raw_kind in ("formed", "ended"):
            return LiveEvent.from_row(row).t
    except ValueError:
        return None
    return None


def _parse_events(
    events: Sequence[LiveEvent | Mapping[str, Any]], sym_set: set[str] | None = None
) -> tuple[list[LiveEvent], dict[str, list[int]], list[SkippedEvent]]:
    out: list[LiveEvent] = []
    event_ts_by_sym: dict[str, list[int]] = defaultdict(list)
    skipped: list[SkippedEvent] = []
    for ev in events:
        if isinstance(ev, LiveEvent):
            if ev.kind not in ("formed", "ended"):
                continue
            sym = _safe_symbol(ev.symbol)
            if sym_set is not None and sym and sym not in sym_set:
                continue
            try:
                clean_ev = _sanitize_live_event(ev)
            except ValueError as exc:
                skipped.append(SkippedEvent(None, _safe_ts(ev.t), sym, str(exc)))
                continue
            out.append(clean_ev)
            event_ts_by_sym[clean_ev.symbol].append(clean_ev.t)
            continue

        if not isinstance(ev, Mapping):
            skipped.append(SkippedEvent(None, None, "", "事件记录格式无效"))
            continue

        raw_kind = ev.get("kind")
        if isinstance(raw_kind, str) and raw_kind not in ("formed", "ended", "level"):
            continue
        sym = _safe_symbol(ev.get("symbol"))
        if sym_set is not None and sym and sym not in sym_set:
            continue
        if raw_kind == "level":
            try:
                lvl_sym, lvl_t = _parse_level_row(ev)
            except ValueError as exc:
                skipped.append(SkippedEvent(_safe_id(ev.get("id")), _safe_ts(ev.get("ts")), sym, str(exc)))
                continue
            event_ts_by_sym[lvl_sym].append(lvl_t)
            continue
        try:
            parsed = LiveEvent.from_row(ev)
        except ValueError as exc:
            skipped.append(SkippedEvent(_safe_id(ev.get("id")), _safe_ts(ev.get("ts")), sym, str(exc)))
            continue
        out.append(parsed)
        event_ts_by_sym[parsed.symbol].append(parsed.t)

    out.sort(key=lambda e: (e.t, 0 if e.kind == "formed" else 1, e.symbol))
    return out, event_ts_by_sym, skipped


def count_missing_bars(
    symbol: str, candles: Sequence[Candle], start: int, end: int, cal: UsCalendar
) -> tuple[int, int]:
    """统计 [start, end] 窗口内按交易时段应有但缺失的 15m K 线数量，返回 (缺失根数, 应有根数)。"""
    if end <= start:
        return 0, 0
    have = {k.ts for k in candles if k.ts >= start and k.end <= end}
    if market_of(symbol) == "US":
        d_start = datetime.fromtimestamp(start, ET).date()
        d_end = datetime.fromtimestamp(end, ET).date()
        expected = 0
        missing = 0
        d = d_start
        while d <= d_end:
            if cal.is_trading_day(d):
                o = int(datetime.combine(d, dtime(9, 30), ET).timestamp())
                c_t = dtime(13, 0) if d in cal.early_closes else dtime(16, 0)
                c = int(datetime.combine(d, c_t, ET).timestamp())
                t = o
                while t < c:
                    bar_end = min(t + M15, c)
                    if t >= start and bar_end <= end:
                        expected += 1
                        if t not in have:
                            missing += 1
                    t += M15
            d += timedelta(days=1)
        return missing, expected

    # 加密与大宗商品（Binance 7×24 合约）都按 UTC 15m 切分
    first = start if start % M15 == 0 else start + (M15 - start % M15)
    last_start = ((end - M15) // M15) * M15
    if last_start < first:
        return 0, 0
    expected = (last_start - first) // M15 + 1
    present = sum(1 for ts in have if first <= ts <= last_start and ts % M15 == 0)
    return max(0, expected - present), expected


def day_missing_bars(
    symbol: str, candles: Sequence[Candle], event_t: int, end: int, cal: UsCalendar
) -> tuple[int, str]:
    """统计事件所在交易日（截断到 end）缺失的 15m K 线根数，返回 (缺失根数, 日期标签 MM-DD)。"""
    tz = ET if market_of(symbol) == "US" else UTC
    # 用 event_t - 1 归属日期，避免 UTC 00:00 收盘的最后一根落到次日
    d = datetime.fromtimestamp(max(0, event_t - 1), tz).date()
    day_start = int(datetime.combine(d, dtime(0, 0), tz).timestamp())
    day_end = int(datetime.combine(d + timedelta(days=1), dtime(0, 0), tz).timestamp())
    missing, _ = count_missing_bars(symbol, candles, day_start, min(day_end, end), cal)
    return missing, d.strftime("%m-%d")


def pair_formed_events(
    live: Sequence[LiveEvent], replay: Sequence[TrendEvent], tol_s: int = MATCH_TOL_S
) -> tuple[list[MatchedPair], list[LiveEvent], list[TrendEvent]]:
    """按 (标的, 方向, 形成时间 ±tol_s) 一对一配对线上与重跑的 formed 事件，优先匹配时间差最小的。"""
    live_by_key: dict[tuple[str, int], list[int]] = defaultdict(list)
    replay_by_key: dict[tuple[str, int], list[int]] = defaultdict(list)
    for i, ev in enumerate(live):
        live_by_key[(ev.symbol, ev.d)].append(i)
    for j, ev in enumerate(replay):
        replay_by_key[(ev.symbol, ev.d)].append(j)

    used_l: set[int] = set()
    used_r: set[int] = set()
    matched: list[MatchedPair] = []

    for key in sorted(set(live_by_key) & set(replay_by_key)):
        cands: list[tuple[int, int, int, int, int]] = []
        for li in live_by_key[key]:
            lt = live[li].t
            for ri in replay_by_key[key]:
                rt = replay[ri].t
                diff = abs(lt - rt)
                if diff <= tol_s:
                    cands.append((diff, lt, rt, li, ri))
        cands.sort()
        for _, _, _, li, ri in cands:
            if li in used_l or ri in used_r:
                continue
            used_l.add(li)
            used_r.add(ri)
            matched.append(MatchedPair(live[li], replay[ri]))

    matched.sort(key=lambda m: (m.live.t, m.live.symbol))
    live_only = [ev for i, ev in enumerate(live) if i not in used_l]
    replay_only = [ev for j, ev in enumerate(replay) if j not in used_r]
    return matched, live_only, replay_only


def _build_missing_note(
    day_missing: int, day_label: str, window_missing: int, pre_missing: int, replay_ready: bool
) -> str:
    if day_missing > 0:
        if window_missing > day_missing:
            return f"线上 {day_label} 当天 15m 缺 {day_missing} 根，窗口内共缺 {window_missing} 根"
        return f"线上 {day_label} 当天 15m 缺 {day_missing} 根"
    if window_missing > 0:
        return f"窗口内 15m 缺 {window_missing} 根"
    if pre_missing > 0:
        return f"预热段 15m 缺 {pre_missing} 根"
    if not replay_ready:
        return "重跑预热历史不足"
    return ""


def evaluate_live_trades(
    live_events: Sequence[LiveEvent],
    candles_by_symbol: Mapping[str, Sequence[Candle]],
    start: int,
    end: int,
    include_quiet: bool = False,
    replay_trades_by_live: Mapping[int, Trade] | None = None,
) -> list[LiveTrade]:
    """对窗口内的线上 formed 事件匹配 ended 事件，并用 backtest.py 同口径计算 hit1 / exit_r / r24 / mfe。"""
    formed_all = [ev for ev in live_events if ev.kind == "formed" and start <= ev.t <= end]
    ended_by_sym: dict[str, list[LiveEvent]] = defaultdict(list)
    formed_times_by_sym: dict[str, list[int]] = defaultdict(list)
    for ev in live_events:
        if ev.kind == "ended":
            ended_by_sym[ev.symbol].append(ev)
        elif ev.kind == "formed":
            formed_times_by_sym[ev.symbol].append(ev.t)

    for ts_list in formed_times_by_sym.values():
        ts_list.sort()
    for e_list in ended_by_sym.values():
        e_list.sort(key=lambda e: e.t)

    ends_by_sym: dict[str, list[int]] = {
        sym: [k.end for k in cs] for sym, cs in candles_by_symbol.items()
    }
    used_ended: set[tuple[str, int]] = set()
    trades: list[LiveTrade] = []

    for f in formed_all:
        if f.quiet and not include_quiet:
            continue
        ended: LiveEvent | None = None
        sym_ended = ended_by_sym.get(f.symbol, [])
        # 优先按 entry_t 精确匹配对应的结束事件
        for idx_e, e in enumerate(sym_ended):
            if (f.symbol, idx_e) in used_ended:
                continue
            if e.d == f.d and e.entry_t == f.entry_t and e.t >= f.t:
                ended = e
                used_ended.add((f.symbol, idx_e))
                break
        if ended is None:
            # 兜底：若历史记录缺 entry_t（from_row 会回退为 e.t），取下一次同标的形成前的首个同向 ended
            f_times = formed_times_by_sym.get(f.symbol, [])
            next_pos = bisect_right(f_times, f.t)
            next_formed_t = f_times[next_pos] if next_pos < len(f_times) else None
            for idx_e, e in enumerate(sym_ended):
                if (f.symbol, idx_e) in used_ended:
                    continue
                if e.entry_t == e.t and e.d == f.d and e.t > f.t and (next_formed_t is None or e.t <= next_formed_t):
                    ended = e
                    used_ended.add((f.symbol, idx_e))
                    break

        candles = candles_by_symbol.get(f.symbol, ())
        ends = ends_by_sym.get(f.symbol, [])
        entry_i = bisect_right(ends, f.entry_t) - 1 if ends else -1
        risk = abs(f.entry_price - f.stop0)

        hit1: int | None = None
        if candles and risk > 0 and f.entry_price > 0:
            hit1 = calc_hit1(candles, entry_i, f.d, f.stop0, entry_price=f.entry_price)
        r24: float | None = None
        if candles and entry_i >= 0 and f.entry_price > 0:
            r24 = calc_r24(candles, entry_i, f.d, f.entry_price)

        if ended is not None:
            ongoing = False
            exit_t: int | None = ended.t
            exit_price = ended.price
            why = ended.reason or "ended"
            exit_i = bisect_right(ends, ended.t) - 1 if ends else -1
        else:
            ongoing = True
            exit_t = None
            exit_price = candles[-1].c if candles else f.entry_price
            why = "open"
            exit_i = len(candles) - 1 if candles else -1

        mfe: float | None = None
        if candles and risk > 0 and f.entry_price > 0:
            mfe = calc_mfe(candles, entry_i, exit_i, f.d, f.stop0, entry_price=f.entry_price)

        exit_r = calc_exit_r(f.d, f.entry_price, f.stop0, exit_price)
        r_tr = replay_trades_by_live.get(id(f)) if replay_trades_by_live else None
        replay_exit_r = r_tr.exit_r if r_tr is not None else None
        exit_r_diff = (exit_r - replay_exit_r) if replay_exit_r is not None else None

        trades.append(
            LiveTrade(
                symbol=f.symbol,
                market=market_of(f.symbol),
                d=f.d,
                t=f.t,
                price=f.entry_price,
                stop0=f.stop0,
                grade=f.grade,
                quiet=f.quiet,
                ongoing=ongoing,
                exit_t=exit_t,
                exit_price=exit_price,
                why=why,
                hit1=hit1,
                exit_r=exit_r,
                r24=r24,
                mfe=mfe,
                replay_exit_r=replay_exit_r,
                exit_r_diff=exit_r_diff,
            )
        )

    trades.sort(key=lambda tr: (tr.t, tr.symbol))
    return trades


def _as_backtest_trades(trades: Sequence[LiveTrade]) -> list[Trade]:
    return [
        Trade(
            symbol=t.symbol,
            d=t.d,
            i=0,
            t=t.t,
            price=t.price,
            stop0=t.stop0,
            grade=t.grade,
            exit_i=0,
            exit_price=t.exit_price,
            why=t.why,
            hit1=t.hit1,
            exit_r=t.exit_r,
            r24=t.r24,
        )
        for t in trades
    ]


def review_live(
    symbols: Sequence[str],
    candles_by_symbol: Mapping[str, Sequence[Candle]],
    events: Sequence[LiveEvent | Mapping[str, Any]],
    start: int,
    end: int,
    cal: UsCalendar,
    params: TrendParams = DEFAULT_PARAMS,
    include_quiet: bool = False,
    days: int | None = None,
    since: int | None = None,
) -> LiveReviewReport:
    """运行实盘一致性对比与实盘信号结果统计（按上线时间对齐，附同窗口重跑结果、MFE 与配对差值）。"""
    sym_list = [_safe_symbol(s) for s in symbols if _safe_symbol(s)]
    sym_set = set(sym_list)
    norm_candles: dict[str, list[Candle]] = {
        sym: _normalize_candles(candles_by_symbol.get(sym, ())) for sym in sym_list
    }
    parsed, event_ts_by_sym, skipped = _parse_events(events, sym_set=sym_set)

    eff_start = since if since is not None else start
    live_starts: dict[str, int | None] = {}
    compare_starts: dict[str, int | None] = {}
    for sym in sym_list:
        ts_list = [t for t in event_ts_by_sym.get(sym, ()) if t <= end]
        ls = min(ts_list) if ts_list else None
        live_starts[sym] = ls
        if since is not None:
            compare_starts[sym] = since
        else:
            compare_starts[sym] = max(start, ls) if ls is not None else None

    live_formed = [
        ev
        for ev in parsed
        if ev.kind == "formed"
        and (c_start := compare_starts.get(ev.symbol)) is not None
        and c_start <= ev.t <= end
    ]

    us_bk: Bucketer = UsRegularBucketer(cal)
    utc_bk: Bucketer = UtcBucketer()

    replay_formed: list[TrendEvent] = []
    replay_trade_by_ev_id: dict[int, Trade] = {}
    replay_closed_trades: list[Trade] = []
    pre_launch_replay = 0
    missing_bars: dict[str, int] = {}
    pre_missing_map: dict[str, int] = {}
    replay_ready_map: dict[str, bool] = {}

    for sym in sym_list:
        cs = norm_candles[sym]
        win_miss, _ = count_missing_bars(sym, cs, eff_start, end, cal)
        missing_bars[sym] = win_miss
        if cs and cs[0].ts < eff_start:
            pre_miss, _ = count_missing_bars(sym, cs, cs[0].ts, eff_start, cal)
            pre_missing_map[sym] = pre_miss
        else:
            pre_missing_map[sym] = 0

        c_start = compare_starts[sym]
        if c_start is None:
            replay_ready_map[sym] = False
            continue

        bk = us_bk if market_of(sym) == "US" else utc_bk
        cs_upto_end = [k for k in cs if k.end <= end]
        if cs_upto_end:
            run = run_symbol(sym, cs_upto_end, bk, params, include_quiet=True)
            h4_count = len({bk.hkey("4h", k.ts) for k in cs_upto_end})
            replay_ready_map[sym] = (
                len(cs_upto_end) >= params.min_15m
                and len(run.stops_1h) >= params.min_1h
                and h4_count >= params.min_4h
            )
            sym_formed_evs = [ev for ev in run.events if ev.kind == "formed"]
            for ev, tr in zip(sym_formed_evs, run.trades, strict=True):
                if start <= ev.t < c_start:
                    pre_launch_replay += 1
                elif c_start <= ev.t <= end:
                    replay_formed.append(ev)
                    replay_trade_by_ev_id[id(ev)] = tr
                    if (not ev.quiet or include_quiet) and tr.why != "open":
                        replay_closed_trades.append(tr)
        else:
            replay_ready_map[sym] = False

    matched, live_only, replay_only = pair_formed_events(live_formed, replay_formed)
    unmatched: list[UnmatchedEvent] = []
    for ev in live_only:
        cs = norm_candles.get(ev.symbol, ())
        day_miss, day_lbl = day_missing_bars(ev.symbol, cs, ev.t, end, cal)
        win_miss = missing_bars.get(ev.symbol, 0)
        pre_miss = pre_missing_map.get(ev.symbol, 0)
        note = _build_missing_note(day_miss, day_lbl, win_miss, pre_miss, replay_ready_map.get(ev.symbol, False))
        unmatched.append(
            UnmatchedEvent(
                side="live_only",
                symbol=ev.symbol,
                d=ev.d,
                t=ev.t,
                grade=ev.grade,
                quiet=ev.quiet,
                day_missing=day_miss,
                window_missing=win_miss,
                pre_missing=pre_miss,
                note=note,
            )
        )
    for ev in replay_only:
        cs = norm_candles.get(ev.symbol, ())
        day_miss, day_lbl = day_missing_bars(ev.symbol, cs, ev.t, end, cal)
        win_miss = missing_bars.get(ev.symbol, 0)
        pre_miss = pre_missing_map.get(ev.symbol, 0)
        note = _build_missing_note(day_miss, day_lbl, win_miss, pre_miss, replay_ready_map.get(ev.symbol, False))
        unmatched.append(
            UnmatchedEvent(
                side="replay_only",
                symbol=ev.symbol,
                d=ev.d,
                t=ev.t,
                grade=ev.grade,
                quiet=ev.quiet,
                day_missing=day_miss,
                window_missing=win_miss,
                pre_missing=pre_miss,
                note=note,
            )
        )
    unmatched.sort(key=lambda u: (u.t, u.symbol, u.side))

    consistency = ConsistencySummary(
        live_formed=len(live_formed),
        replay_formed=len(replay_formed),
        matched=len(matched),
        live_only=len(live_only),
        replay_only=len(replay_only),
        pre_launch_replay=pre_launch_replay,
        unmatched=unmatched,
        missing_bars=missing_bars,
    )

    replay_by_live = {
        id(m.live): replay_trade_by_ev_id[id(m.replay)]
        for m in matched
        if id(m.replay) in replay_trade_by_ev_id
    }
    trades = evaluate_live_trades(
        parsed,
        norm_candles,
        eff_start,
        end,
        include_quiet=include_quiet,
        replay_trades_by_live=replay_by_live,
    )
    closed = [t for t in trades if not t.ongoing]
    ongoing_count = len(trades) - len(closed)

    overall = summarize(_as_backtest_trades(closed))
    replay_overall = summarize(replay_closed_trades)
    present_markets = {market_of(s) for s in sym_list} | {t.market for t in trades}
    by_market: dict[str, Summary] = {}
    replay_by_market: dict[str, Summary] = {}
    for m in MARKET_ORDER:
        if m in present_markets:
            by_market[m] = summarize(_as_backtest_trades([t for t in closed if t.market == m]))
            replay_by_market[m] = summarize([tr for tr in replay_closed_trades if market_of(tr.symbol) == m])

    diffs = [t.exit_r_diff for t in trades if t.exit_r_diff is not None]
    paired_diff = PairedDiffSummary(
        n=len(diffs),
        median=statistics.median(diffs) if diffs else None,
        warn_count=sum(1 for diff in diffs if abs(diff) >= DIFF_WARN_R - 1e-9),
    )

    span_days = days if days is not None else max(1, round((end - eff_start) / 86400))
    return LiveReviewReport(
        start=eff_start,
        end=end,
        days=span_days,
        symbols=sym_list,
        include_quiet=include_quiet,
        consistency=consistency,
        trades=trades,
        total_count=len(trades),
        ongoing_count=ongoing_count,
        overall=overall,
        by_market=by_market,
        skipped=skipped,
        live_starts=live_starts,
        compare_starts=compare_starts,
        since=since,
        replay_overall=replay_overall,
        replay_by_market=replay_by_market,
        paired_diff=paired_diff,
    )


def _fmt_time(symbol: str, ts: int, with_year: bool = False) -> str:
    fmt = "%Y-%m-%d %H:%M" if with_year else "%m-%d %H:%M"
    if market_of(symbol) == "US":
        return datetime.fromtimestamp(ts, ET).strftime(fmt) + " ET"
    return datetime.fromtimestamp(ts, UTC).strftime(fmt) + " UTC"


def _fmt_baseline(key: str) -> str:
    val = BACKTEST_BASELINES.get(key)
    return "回测 —" if val is None else f"回测 {val:+.2f}R"


def _fmt_replay_win(s: Summary) -> str:
    avg = "—" if s.exit_r is None else f"{s.exit_r:+.2f}R"
    return f"重跑同窗口 n={s.n} 平均 {avg}"


def format_report(rep: LiveReviewReport, show: bool = False) -> str:
    """将复核结果格式化为中文终端报告。"""
    s_date = datetime.fromtimestamp(rep.start, UTC).strftime("%Y-%m-%d")
    e_date = datetime.fromtimestamp(rep.end, UTC).strftime("%Y-%m-%d")
    c = rep.consistency
    lines = [
        f"趋势实盘复核 {s_date} → {e_date}（{rep.days} 天）",
    ]
    if rep.skipped:
        lines.append(f"跳过 {len(rep.skipped)} 条无法解析的趋势事件")
    if rep.since is not None:
        since_txt = datetime.fromtimestamp(rep.since, UTC).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(f"对比起点：{since_txt}（--since 手动指定）")
    if rep.symbols:
        lines.append("线上开始时间：")
        for sym in rep.symbols:
            ls = rep.live_starts.get(sym)
            if ls is None:
                st = "线上无记录" if rep.since is not None else "线上无记录（不参与对比）"
            else:
                st = _fmt_time(sym, ls, with_year=True)
            lines.append(f"  {display_name(sym):<6} {st}")
    lines.append(
        f"一致性：线上形成 {c.live_formed} 条，重跑 {c.replay_formed} 条，配对 {c.matched}；只在线上 {c.live_only}，只在重跑 {c.replay_only}"
    )
    if c.pre_launch_replay > 0:
        lines.append(f"上线前（不计入对比）：重跑形成 {c.pre_launch_replay} 条")
    for u in c.unmatched:
        side_lbl = "只在线上" if u.side == "live_only" else "只在重跑"
        d_lbl = "涨" if u.d > 0 else "跌"
        when = _fmt_time(u.symbol, u.t)
        parts = [f"  {side_lbl}  {display_name(u.symbol):<5} {d_lbl}  {when:<15}  {u.grade}"]
        if u.quiet:
            parts.append(f"未推送:{u.quiet}")
        if u.note:
            parts.append(f"（{u.note}）")
        lines.append("  ".join(parts))

    scope_lbl = "含未推送共" if rep.include_quiet else "已推送"
    lines.append(f"实盘结果（{scope_lbl} {rep.total_count} 条，进行中 {rep.ongoing_count} 条）")
    lines.append(f"  全部      {rep.overall.line()}   {_fmt_replay_win(rep.replay_overall)}   {_fmt_baseline('ALL')}")
    for m in MARKET_ORDER:
        if m not in rep.by_market:
            continue
        label = MARKET_LABELS.get(m, m)
        pad = "  " if len(label) == 4 else "      "
        r_sum = rep.replay_by_market.get(m, Summary())
        lines.append(f"  {label}{pad}{rep.by_market[m].line()}   {_fmt_replay_win(r_sum)}   {_fmt_baseline(m)}")

    med_txt = "—" if rep.paired_diff.median is None else f"{rep.paired_diff.median:+.2f}R"
    lines.append(f"配对信号 exit_r 差值：中位 {med_txt}，|差| ≥ 0.5R 的 {rep.paired_diff.warn_count} 条")

    if rep.overall.n < MIN_SAMPLE_SIZE:
        lines.append(f"注：已结束样本仅 {rep.overall.n} 条（< {MIN_SAMPLE_SIZE}），样本少，仅供参考。")

    if show and rep.trades:
        lines.append("")
        for t in rep.trades:
            when = _fmt_time(t.symbol, t.t, with_year=True)
            d_lbl = "涨" if t.d > 0 else "跌"
            quiet_txt = f"  （未推送：{t.quiet}）" if t.quiet else ""
            mfe_txt = "MFE —" if t.mfe is None else f"MFE +{t.mfe:.2f}R"
            if t.replay_exit_r is not None and t.exit_r_diff is not None:
                replay_txt = f"  重跑 {t.replay_exit_r:+.2f}R（差 {t.exit_r_diff:+.2f}R）"
                warn_txt = "  ⚠" if abs(t.exit_r_diff) >= DIFF_WARN_R - 1e-9 else ""
            else:
                replay_txt = "  重跑 —"
                warn_txt = ""
            if t.ongoing:
                status = f"进行中（现价 {t.exit_price:.2f}，{t.exit_r:+.2f}R）  {mfe_txt}"
            else:
                hit_txt = "—" if t.hit1 is None else ("是" if t.hit1 else "否")
                r24_txt = "—" if t.r24 is None else f"{t.r24:+.2f}%"
                status = f"{t.exit_r:+.2f}R  {mfe_txt}  先到+1R {hit_txt}  24h {r24_txt}  {t.why}"
            lines.append(
                f"{when:<20} {display_name(t.symbol):<6} {d_lbl} {t.grade} "
                f"{t.price:>10.2f} 失效位 {t.stop0:>10.2f}  {status}{replay_txt}{quiet_txt}{warn_txt}"
            )
    if show and rep.skipped:
        lines.append("")
        lines.append("已跳过的异常事件：")
        for sk in rep.skipped:
            id_txt = f"id={sk.event_id}" if sk.event_id is not None else "id=—"
            sym_txt = display_name(sk.symbol) if sk.symbol else "—"
            if sk.ts is not None and sk.symbol:
                when_txt = _fmt_time(sk.symbol, sk.ts, with_year=True)
            elif sk.ts is not None:
                when_txt = datetime.fromtimestamp(sk.ts, UTC).strftime("%Y-%m-%d %H:%M UTC")
            else:
                when_txt = "时间无效"
            lines.append(f"  {id_txt}  {when_txt:<20}  {sym_txt:<6}  {sk.reason}")
    return "\n".join(lines)
