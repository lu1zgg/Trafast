"""美股 1 分钟 K 线对比（bars_1m 真实 K 线 vs bars_1m_clean 干净 K 线）。

纯函数模块，不访问数据库、不改检测或推送；供 `monitor bar-compare` 统计覆盖率与价格差异。
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .config import SESSION_LABELS, STOCK_SESSIONS
from .models import display_name
from .sessions import ET, UsCalendar

DIFF_THRESHOLD = 0.003  # 最高价 / 最低价 / 收盘价差异统计门槛（0.3%）
TOP_DIFF_LIMIT = 30  # --show 最多列出的差异根数
MAX_VALID_TS = 4_102_444_800  # 2100-01-01 00:00:00 UTC
MAX_DAYS = 3650
MAX_SYMBOL_LEN = 32
MAX_SESSION_LEN = 16
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean_text(val: Any, max_len: int = MAX_SYMBOL_LEN) -> str:
    """清洗外部字符串：替换不可编码字符、去掉控制字符并截断。"""
    if not isinstance(val, str):
        return ""
    safe = val.encode("utf-8", "replace").decode("utf-8")
    return _CTRL_RE.sub("", safe)[:max_len]


def _finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        out = float(val)
    except (OverflowError, ValueError, TypeError):
        return None
    return out if math.isfinite(out) else None


def _valid_ts(val: Any) -> int | None:
    num = _finite_float(val)
    if num is None or not (0 < num < MAX_VALID_TS):
        return None
    return int(num)


def _nonneg_int(val: Any) -> int:
    num = _finite_float(val)
    if num is None or num < 0:
        return 0
    return int(num)


def _rel_diff(raw_v: float, clean_v: float) -> float:
    """以干净价格为基准计算相对差异；非正价格防除零。"""
    if clean_v > 0 and raw_v > 0:
        return abs(raw_v - clean_v) / clean_v
    if raw_v == clean_v:
        return 0.0
    return 1.0


def _fmt_price(v: float) -> str:
    s = f"{v:.4f}".rstrip("0")
    if s.endswith("."):
        return f"{v:.2f}"
    _, dec = s.split(".")
    if len(dec) < 2:
        return f"{v:.2f}"
    return s


def _fmt_ohlc(b: "BarEntry") -> str:
    return f"{_fmt_price(b.o)}/{_fmt_price(b.h)}/{_fmt_price(b.l)}/{_fmt_price(b.c)}"


def _fmt_et(ts: int) -> str:
    return datetime.fromtimestamp(ts, ET).strftime("%Y-%m-%d %H:%M")


@dataclass(frozen=True, slots=True)
class BarEntry:
    """单根 1 分钟 K 线（从 bars_1m 或 bars_1m_clean 校验后加载）。"""

    symbol: str
    ts: int
    o: float
    h: float
    l: float
    c: float
    volume: float = 0.0
    turnover: float = 0.0
    session: str = ""
    trades: int = 0


def parse_bar_row(symbol: str, row: Mapping[str, Any]) -> BarEntry | None:
    """安全解析单行 SQLite 记录（symbol 以查询参数为准，忽略残缺或非有限数值行）。"""
    ts = _valid_ts(row["ts"])
    o = _finite_float(row["o"])
    h = _finite_float(row["h"])
    lo = _finite_float(row["l"])
    c = _finite_float(row["c"])
    if ts is None or o is None or h is None or lo is None or c is None:
        return None
    vol = _finite_float(row["volume"])
    tov = _finite_float(row["turnover"])
    sess = clean_text(row["session"], MAX_SESSION_LEN).strip().upper()
    trades = _nonneg_int(row["trades"]) if "trades" in row.keys() else 0
    return BarEntry(
        symbol=symbol,
        ts=ts,
        o=o,
        h=h,
        l=lo,
        c=c,
        volume=vol if vol is not None else 0.0,
        turnover=tov if tov is not None else 0.0,
        session=sess,
        trades=trades,
    )


@dataclass
class SessionCompareStats:
    symbol: str
    session: str
    both: int = 0
    only_raw: int = 0
    only_clean: int = 0
    h_diff: int = 0  # 最高价差异 > threshold
    l_diff: int = 0  # 最低价差异 > threshold
    c_diff: int = 0  # 收盘价差异 > threshold
    session_mismatch: int = 0


@dataclass(frozen=True, slots=True)
class BarDiff:
    symbol: str
    ts: int
    session: str
    raw: BarEntry
    clean: BarEntry
    diff_h: float
    diff_l: float
    diff_c: float
    max_diff: float


@dataclass
class CompareReport:
    symbols: list[str]
    start_ts: int
    end_ts: int
    days: int
    threshold: float
    rows: list[SessionCompareStats]
    total: SessionCompareStats
    top_diffs: list[BarDiff]
    total_nonzero_diffs: int
    clean_min_ts: int | None
    clean_max_ts: int | None
    clean_total: int
    raw_total: int
    skipped_raw: int = 0
    skipped_clean: int = 0


def compare_bars(
    symbols: list[str],
    raw_by_sym: Mapping[str, Iterable[BarEntry]],
    clean_by_sym: Mapping[str, Iterable[BarEntry]],
    cal: UsCalendar,
    start_ts: int,
    end_ts: int,
    days: int,
    *,
    threshold: float = DIFF_THRESHOLD,
    top_limit: int = TOP_DIFF_LIMIT,
    skipped_raw: int = 0,
    skipped_clean: int = 0,
) -> CompareReport:
    """逐分钟对比美股 bars_1m（真实 K 线）与 bars_1m_clean。"""
    stats_map: dict[tuple[str, str], SessionCompareStats] = {}
    total = SessionCompareStats(symbol="合计", session="ALL")
    diffs: list[BarDiff] = []
    clean_min_ts: int | None = None
    clean_max_ts: int | None = None
    clean_total = 0
    raw_total = 0

    def get_stat(sym: str, sess: str) -> SessionCompareStats:
        key = (sym, sess)
        st = stats_map.get(key)
        if st is None:
            st = stats_map[key] = SessionCompareStats(symbol=sym, session=sess)
        return st

    for sym in symbols:
        raw_map: dict[int, BarEntry] = {b.ts: b for b in raw_by_sym.get(sym, ())}
        clean_map: dict[int, BarEntry] = {b.ts: b for b in clean_by_sym.get(sym, ())}
        raw_total += len(raw_map)
        clean_total += len(clean_map)
        if clean_map:
            lo_ts = min(clean_map)
            hi_ts = max(clean_map)
            clean_min_ts = lo_ts if clean_min_ts is None else min(clean_min_ts, lo_ts)
            clean_max_ts = hi_ts if clean_max_ts is None else max(clean_max_ts, hi_ts)

        for ts in sorted(set(raw_map) | set(clean_map)):
            rb = raw_map.get(ts)
            cb = clean_map.get(ts)
            raw_s = rb.session if (rb is not None and rb.session in STOCK_SESSIONS) else ""
            clean_s = cb.session if (cb is not None and cb.session in STOCK_SESSIONS) else ""
            sess = raw_s or clean_s or cal.session_at(ts)
            st = get_stat(sym, sess)

            if rb is not None and cb is not None:
                st.both += 1
                total.both += 1
                if raw_s and clean_s and raw_s != clean_s:
                    st.session_mismatch += 1
                    total.session_mismatch += 1
                dh = _rel_diff(rb.h, cb.h)
                dl = _rel_diff(rb.l, cb.l)
                dc = _rel_diff(rb.c, cb.c)
                if dh > threshold:
                    st.h_diff += 1
                    total.h_diff += 1
                if dl > threshold:
                    st.l_diff += 1
                    total.l_diff += 1
                if dc > threshold:
                    st.c_diff += 1
                    total.c_diff += 1
                md = max(dh, dl, dc)
                if md > 0.0:
                    diffs.append(BarDiff(sym, ts, sess, rb, cb, dh, dl, dc, md))
            elif rb is not None:
                st.only_raw += 1
                total.only_raw += 1
            else:
                st.only_clean += 1
                total.only_clean += 1

    sym_rank = {s: i for i, s in enumerate(symbols)}
    sess_rank = {s: i for i, s in enumerate(STOCK_SESSIONS)}
    rows = sorted(
        stats_map.values(),
        key=lambda r: (sym_rank.get(r.symbol, len(sym_rank)), sess_rank.get(r.session, len(sess_rank)), r.session),
    )
    diffs.sort(key=lambda d: (-d.max_diff, -d.ts, d.symbol))
    return CompareReport(
        symbols=list(symbols),
        start_ts=start_ts,
        end_ts=end_ts,
        days=days,
        threshold=threshold,
        rows=rows,
        total=total,
        top_diffs=diffs[:top_limit],
        total_nonzero_diffs=len(diffs),
        clean_min_ts=clean_min_ts,
        clean_max_ts=clean_max_ts,
        clean_total=clean_total,
        raw_total=raw_total,
        skipped_raw=skipped_raw,
        skipped_clean=skipped_clean,
    )


def _diff_fields(d: BarDiff, threshold: float) -> str:
    over = [lbl for lbl, val in (("H", d.diff_h), ("L", d.diff_l), ("C", d.diff_c)) if val > threshold]
    if over:
        return ",".join(over)
    # 全部未超过阈值时标出最大项
    best = max((("H", d.diff_h), ("L", d.diff_l), ("C", d.diff_c)), key=lambda x: x[1])
    return best[0]


def format_bar_compare(rep: CompareReport, show: bool = False) -> str:
    thr_pct = rep.threshold * 100
    lines = [
        "美股 K 线对比（bars_1m 真实 K 线 vs bars_1m_clean）",
        f"时间范围：{_fmt_et(rep.start_ts)} – {_fmt_et(rep.end_ts)} ET（最近 {rep.days} 天）｜差异阈值：{thr_pct:g}%",
    ]
    if rep.clean_min_ts is not None and rep.clean_max_ts is not None:
        lines.append(f"干净 K 线覆盖：{_fmt_et(rep.clean_min_ts)} – {_fmt_et(rep.clean_max_ts)} ET（共 {rep.clean_total} 根）")
    else:
        lines.append("干净 K 线覆盖：暂无数据（0 根）")

    if not rep.rows:
        lines.append("")
        lines.append("该时间范围内没有美股 K 线数据。")
        return "\n".join(lines)

    lines.append("")
    header = (
        f"{'标的':<8} {'时段':<4} {'共有':>7} {'仅原始':>7} {'仅干净':>7} "
        f"{f'高差>{thr_pct:g}%':>9} {f'低差>{thr_pct:g}%':>9} {f'收差>{thr_pct:g}%':>9}"
    )
    lines.append(header)
    for r in rep.rows:
        s_lbl = SESSION_LABELS.get(r.session, r.session)
        lines.append(
            f"{display_name(r.symbol):<8} {s_lbl:<4} {r.both:>7} {r.only_raw:>7} {r.only_clean:>7} "
            f"{r.h_diff:>9} {r.l_diff:>9} {r.c_diff:>9}"
        )
    lines.append("─" * 70)
    t = rep.total
    lines.append(
        f"{'合计':<8} {'全部':<4} {t.both:>7} {t.only_raw:>7} {t.only_clean:>7} "
        f"{t.h_diff:>9} {t.l_diff:>9} {t.c_diff:>9}"
    )

    notes = []
    if rep.clean_total == 0 and rep.raw_total > 0:
        notes.append("bars_1m_clean 暂无数据（确认 [ticks] enabled = true 且 stocks = true，并运行过美股时段）")
    if t.session_mismatch:
        notes.append(f"时段标记不一致 {t.session_mismatch} 根")
    if rep.skipped_raw or rep.skipped_clean:
        notes.append(f"跳过异常/残缺记录：原始 {rep.skipped_raw}、干净 {rep.skipped_clean}")
    if notes:
        lines.append("提示：" + "；".join(notes))

    if show:
        lines.append("")
        if not rep.top_diffs:
            lines.append("差异明细：无价格差异。")
        else:
            lines.append(
                f"差异最大的 {len(rep.top_diffs)} 根（共 {rep.total_nonzero_diffs} 根存在价格差异，按高/低/收最大相对差异排序）："
            )
            lines.append(
                f"{'时间(ET)':<17} {'标的':<7} {'时段':<4} {'最大差':>7} {'字段':<5} "
                f"{'原始 OHLC':<33} {'干净 OHLC':<33} {'笔数':>5}"
            )
            for d in rep.top_diffs:
                s_lbl = SESSION_LABELS.get(d.session, d.session)
                fields = _diff_fields(d, rep.threshold)
                trades_str = str(d.clean.trades) if d.clean.trades > 0 else "-"
                lines.append(
                    f"{_fmt_et(d.ts):<17} {display_name(d.symbol):<7} {s_lbl:<4} "
                    f"{d.max_diff * 100:>6.2f}% {fields:<5} "
                    f"{_fmt_ohlc(d.raw):<33} {_fmt_ohlc(d.clean):<33} {trades_str:>5}"
                )

    return "\n".join(lines)
