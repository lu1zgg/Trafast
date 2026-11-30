"""V4 P2 逐笔层：逐笔成交的内存聚合、大单流向标签、美股干净 1 分钟 K 线（影子运行）。

逐笔不落库。落库的只有：
- tick_1m：每分钟摘要（笔数、主动买额、主动卖额、大单笔数、大单主动买 / 卖额）；
- tick_hist：每个标的每天（美股按时段）的单笔成交额对数直方图，用来算大单门槛和单笔成交额中位数；
- bars_1m_clean：美股通过偏离过滤的成交聚合出的 1 分钟干净 K 线（影子运行，不改检测与推送）。

规则（设计文档第 6 节）：
- 偏离市价过滤：每个标的维护最近 30 秒和 5 秒正常成交的 VWAP 参考价；同时偏离两者的幅度都
  > max(0.5%, 该时段 1 分钟地板) 时判为偏离（5 秒内无正常成交时退化为 30 秒 VWAP），
  偏离成交不进直方图、不进分钟摘要、不更新参考价，只计数 stats["deviant"]。
  冷启动（30 秒内无正常成交）照常计入；连续 3 笔同向偏离且中间无正常成交时视为真实跳空，
  用这 3 笔重置 5 秒和 30 秒参考价（stats["reanchor"] += 1），这 3 笔本身仍保持剔除。
- 大单：单笔成交额 ≥ 该标的近 14 天（加密）/ 近 20 个同类时段（美股）单笔成交额的 99 分位。
- 大单流向：5 分钟大单净额 = 主动买大单额 − 主动卖大单额；与近期 |5 分钟净额| 中位数相比 ≥ 3 倍，
  且和价格异动同向，卡片加一行“大单净买入 / 净卖出”。只是证据，不触发、不升级。

同步代码、单线程：只在事件循环里调用，和引擎一样不需要锁。
"""
from __future__ import annotations

import math
import statistics
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .config import STOCK_SESSIONS, Params, TicksCfg
from .models import Bar, market_of

# 单笔成交额直方图：以 2 为底的对数，每倍 4 格，覆盖 $1 到约 $4×10⁹
BUCKETS_PER_OCTAVE = 4
N_BUCKETS = 128
REFRESH_S = 600  # 大单门槛、中位数多久重算一次
MINUTE_GRACE_S = 5  # 分钟结束后再等几秒才定稿（逐笔可能晚到）
CLEAN_BAR_SOURCE = "trades_clean"
DEVIANT_WINDOW_S = 30.0  # 偏离参考价长窗口（秒）
DEVIANT_SHORT_WINDOW_S = 5.0  # 偏离参考价短窗口（秒，防止大单锚定导致连续急跌误剔）
DEVIANT_MIN_PCT = 0.005  # 偏离市价的最小判定门槛（0.5%）
DEVIANT_REANCHOR_STREAK = 3  # 连续同向偏离这么多笔视为真实跳空，重置参考价
REF_MAX_TRADES_LONG = 4096  # 30 秒参考窗口容量上限（防止时间戳停滞时内存无限增长）
REF_MAX_TRADES_SHORT = 1024  # 5 秒参考窗口容量上限
DEVIANT_MAX_FUTURE_S = 60.0  # 成交时间比本机时钟超前超过该秒数时不进参考窗口


def bucket_of(notional: float) -> int:
    if notional <= 1.0:
        return 0
    return min(N_BUCKETS - 1, int(math.log2(notional) * BUCKETS_PER_OCTAVE))


def bucket_value(i: int) -> float:
    """格子的几何中点。"""
    return 2.0 ** ((i + 0.5) / BUCKETS_PER_OCTAVE)


def quantile(counts: list[int], q: float, upper: bool = False) -> float | None:
    """分位数所在格子的中点；upper = True 时取格子上沿（大单门槛用，宁可严一点）。"""
    total = sum(counts)
    if total <= 0:
        return None
    target = q * total
    acc = 0
    for i, c in enumerate(counts):
        acc += c
        if acc >= target:
            return 2.0 ** ((i + 1) / BUCKETS_PER_OCTAVE) if upper else bucket_value(i)
    return bucket_value(len(counts) - 1)


@dataclass(slots=True)
class Trade:
    symbol: str
    ts: float  # 成交时间（epoch 秒，带小数）
    price: float
    qty: float
    side: int  # +1 主动买，−1 主动卖，0 不知道
    session: str = ""

    @property
    def notional(self) -> float:
        return self.price * self.qty


@dataclass(slots=True)
class TickMinute:
    symbol: str
    ts: int  # 分钟开始
    session: str
    n: int = 0
    buy: float = 0.0  # 主动买成交额
    sell: float = 0.0
    big_n: int = 0
    big_buy: float = 0.0
    big_sell: float = 0.0

    @property
    def big_net(self) -> float:
        return self.big_buy - self.big_sell

    def row(self) -> tuple[Any, ...]:
        return (self.symbol, self.ts, self.session, self.n, self.buy, self.sell, self.big_n, self.big_buy, self.big_sell)


@dataclass
class _RefWin:
    """单个标的滑动窗口内的正常成交，用来算成交额加权均价（VWAP）。"""

    max_len: int = REF_MAX_TRADES_LONG
    trades: deque[tuple[float, float, float]] = field(default_factory=deque)  # (ts, notional, qty)
    amt: float = 0.0
    qty: float = 0.0
    max_ts: float = -1e18
    pops: int = 0

    def _clear(self) -> None:
        self.trades.clear()
        self.amt = 0.0
        self.qty = 0.0
        self.pops = 0

    def _recompute(self) -> None:
        self.amt = sum(a for _, a, _ in self.trades)
        self.qty = sum(q for _, _, q in self.trades)
        self.pops = 0

    def _evict(self, now_ts: float, window_s: float) -> None:
        cutoff = now_ts - window_s
        while self.trades and self.trades[0][0] < cutoff:
            _, a, q = self.trades.popleft()
            self.amt -= a
            self.qty -= q
            self.pops += 1
        if not self.trades:
            self._clear()
        elif self.pops >= 1024 and self.pops >= len(self.trades):
            # 定期重算，避免长期滑动加减积累浮点误差
            self._recompute()

    def _ref_at(self, now_ts: float, window_s: float) -> float | None:
        self._evict(now_ts, window_s)
        if not self.trades:
            return None
        ref = (
            self.amt / self.qty
            if (self.amt > 0 and self.qty > 0 and math.isfinite(self.amt) and math.isfinite(self.qty))
            else 0.0
        )
        if not (ref > 0 and math.isfinite(ref)):
            self._recompute()
            ref = (
                self.amt / self.qty
                if (self.amt > 0 and self.qty > 0 and math.isfinite(self.amt) and math.isfinite(self.qty))
                else 0.0
            )
            if not (ref > 0 and math.isfinite(ref)):
                self._clear()
                return None
        return ref

    def ref_price(self, ts: float, window_s: float) -> float | None:
        now_ts = ts if ts > self.max_ts else self.max_ts
        return self._ref_at(now_ts, window_s)

    def current_ref(self, window_s: float) -> float | None:
        if not self.trades:
            return None
        return self._ref_at(self.max_ts, window_s)

    def add(self, ts: float, price: float, qty: float, window_s: float) -> None:
        if not (price > 0 and qty > 0 and math.isfinite(price) and math.isfinite(qty)):
            return
        amt = price * qty
        if not (amt > 0 and math.isfinite(amt)):
            return
        if ts > self.max_ts:
            self.max_ts = ts
            if self.trades:
                self._evict(self.max_ts, window_s)
        elif self.max_ts - ts > window_s:
            return
        while len(self.trades) >= self.max_len:
            _, a, q = self.trades.popleft()
            self.amt -= a
            self.qty -= q
            self.pops += 1
        if not (math.isfinite(self.amt + amt) and math.isfinite(self.qty + qty)):
            self._recompute()
            if not (math.isfinite(self.amt + amt) and math.isfinite(self.qty + qty)):
                return
        self.trades.append((ts, amt, qty))
        self.amt += amt
        self.qty += qty
        if self.pops >= 1024 and self.pops >= len(self.trades):
            self._recompute()

    def reset(self, items: list[tuple[float, float, float]], window_s: float) -> None:
        self._clear()
        self.max_ts = -1e18
        if not items:
            return
        for ts, price, qty in sorted(items, key=lambda x: x[0]):
            self.add(ts, price, qty, window_s)


@dataclass
class _DeviantState:
    win30: _RefWin = field(default_factory=lambda: _RefWin(max_len=REF_MAX_TRADES_LONG))
    win5: _RefWin = field(default_factory=lambda: _RefWin(max_len=REF_MAX_TRADES_SHORT))
    streak: list[tuple[float, float, float]] = field(default_factory=list)  # 连续同向偏离成交 (ts, price, qty)
    streak_dir: int = 0


class DeviantFilter:
    """按 30 秒 + 5 秒双窗口 VWAP 过滤偏离市价的异常成交（逐笔统计与 bar_source=trades 共用）。"""

    def __init__(
        self,
        params: Params | None = None,
        window_s: float = DEVIANT_WINDOW_S,
        short_window_s: float = DEVIANT_SHORT_WINDOW_S,
        min_pct: float = DEVIANT_MIN_PCT,
        reanchor_streak: int = DEVIANT_REANCHOR_STREAK,
        max_trades_long: int = REF_MAX_TRADES_LONG,
        max_trades_short: int = REF_MAX_TRADES_SHORT,
        max_future_s: float = DEVIANT_MAX_FUTURE_S,
        clock: Callable[[], float] = time.time,
    ):
        self.params = params
        self.window_s = window_s
        self.short_window_s = short_window_s
        self.min_pct = min_pct
        self.reanchor_streak = reanchor_streak
        self.max_trades_long = max_trades_long
        self.max_trades_short = max_trades_short
        self.max_future_s = max_future_s
        self.clock = clock
        self._states: dict[str, _DeviantState] = {}

    def threshold(self, symbol: str, session: str) -> float:
        if self.params is None or not session:
            return self.min_pct
        floor = self.params.floor(symbol, session, 1)
        if not math.isfinite(floor):
            return self.min_pct
        return max(self.min_pct, floor)

    def check(self, symbol: str, ts: float, price: float, qty: float, session: str) -> tuple[bool, bool]:
        """判断是否偏离市价，返回 (is_deviant, reanchored)。

        - 30 秒和 5 秒（有数据时）参考价都偏离 > max(0.5%, 时段 1 分钟地板) 才判偏离；
        - 正常成交（含冷启动）更新两个参考窗口并清空偏离连击；
        - 成交时间比本机时钟晚超过 max_future_s 或比窗口最新成交早超过一个窗口时，照旧按当前参考价判断，但不进参考窗口；
        - 连续 reanchor_streak 笔同向偏离且中间无正常成交，用这几笔重置两个参考窗口（这几笔本身仍判偏离）。
        """
        if not (price > 0 and qty > 0 and math.isfinite(price) and math.isfinite(qty) and math.isfinite(ts)):
            return False, False
        st = self._states.get(symbol)
        if st is None:
            st = self._states[symbol] = _DeviantState(
                win30=_RefWin(max_len=self.max_trades_long),
                win5=_RefWin(max_len=self.max_trades_short),
            )
        future = ts > self.clock() + self.max_future_s
        if future:
            ref30 = st.win30.current_ref(self.window_s)
            ref5 = st.win5.current_ref(self.short_window_s)
        else:
            ref30 = st.win30.ref_price(ts, self.window_s)
            ref5 = st.win5.ref_price(ts, self.short_window_s)
        if ref30 is not None:
            thr = self.threshold(symbol, session)
            dev30 = abs(price / ref30 - 1.0) > thr
            deviant = dev30 and (ref5 is None or abs(price / ref5 - 1.0) > thr)
            if deviant:
                stale_ooo = bool(st.win30.trades) and (st.win30.max_ts - ts > self.window_s)
                if future or stale_ooo:
                    return True, False
                direction = 1 if price > ref30 else -1
                if direction == st.streak_dir:
                    st.streak.append((ts, price, qty))
                else:
                    st.streak = [(ts, price, qty)]
                    st.streak_dir = direction
                if len(st.streak) >= self.reanchor_streak:
                    st.win30.reset(st.streak, self.window_s)
                    st.win5.reset(st.streak, self.short_window_s)
                    st.streak.clear()
                    st.streak_dir = 0
                    return True, True
                return True, False
        if future:
            return False, False
        st.streak.clear()
        st.streak_dir = 0
        st.win30.add(ts, price, qty, self.window_s)
        st.win5.add(ts, price, qty, self.short_window_s)
        return False, False


@dataclass(slots=True)
class CleanBar:
    """美股通过偏离过滤的成交聚合出的 1 分钟干净 K 线（写入 bars_1m_clean）。"""

    symbol: str
    ts: int  # 分钟开始时间（epoch 秒，整分钟）
    o: float
    h: float
    l: float
    c: float
    volume: float = 0.0
    turnover: float = 0.0
    session: str = ""
    source: str = CLEAN_BAR_SOURCE
    synthetic: bool = False
    trades: int = 0
    _first_ts: float = field(default=float("inf"), repr=False, compare=False)
    _last_ts: float = field(default=float("-inf"), repr=False, compare=False)

    def add(self, ts: float, price: float, qty: float, notional: float, session: str, cal_session: str) -> None:
        if not (math.isfinite(self.volume + qty) and math.isfinite(self.turnover + notional)):
            return
        if self.trades == 0:
            self.o = self.h = self.l = self.c = price
            self._first_ts = ts
            self._last_ts = ts
            self.session = session
        else:
            if ts < self._first_ts:
                self._first_ts = ts
                self.o = price
            if ts >= self._last_ts:
                self._last_ts = ts
                self.c = price
            if price > self.h:
                self.h = price
            if price < self.l:
                self.l = price
            if session != self.session and session == cal_session:
                self.session = session
        self.volume += qty
        self.turnover += notional
        self.trades += 1

    def to_bar(self) -> Bar:
        return Bar(
            symbol=self.symbol,
            ts=self.ts,
            o=self.o,
            h=self.h,
            l=self.l,
            c=self.c,
            volume=self.volume,
            turnover=self.turnover,
            session=self.session,
            source=self.source,
            synthetic=self.synthetic,
        )

    def row(self) -> tuple[Any, ...]:
        return (
            self.symbol,
            self.ts,
            self.o,
            self.h,
            self.l,
            self.c,
            self.volume,
            self.turnover,
            self.session,
            self.source,
            int(self.synthetic),
            self.trades,
        )


@dataclass
class _Sym:
    minutes: dict[int, TickMinute] = field(default_factory=dict)
    clean_bars: dict[int, CleanBar] = field(default_factory=dict)
    clean_waterline: int | None = None  # 已定稿并弹出的最高分钟 ts，防止迟到单笔覆盖整根干净 K 线
    last_ts: float = 0.0
    net5: deque[float] = field(default_factory=deque)  # 每分钟定稿时的 5 分钟大单净额
    big_thr: float | None = None
    median: float | None = None
    flow_med: float | None = None
    refreshed_at: float = -1e18
    refreshed_skey: str = ""
    hist_total: int = 0


class TickHub:
    def __init__(
        self,
        cfg: TicksCfg,
        params: Params,
        session_for: Callable[[str, float], str],
        clock: Callable[[], float] = time.time,
        overnight: bool = True,
    ):
        self.cfg = cfg
        self.session_for = session_for
        self.clock = clock
        self.overnight = overnight
        self.deviant = DeviantFilter(params, clock=clock)
        self.syms: dict[str, _Sym] = {}
        # (symbol, 日期 YYYY-MM-DD, 时段键) → 直方图；加密时段键为 "*"
        self.hists: dict[tuple[str, str, str], list[int]] = {}
        self._dirty_hists: set[tuple[str, str, str]] = set()
        self.out_minutes: list[TickMinute] = []
        self.out_clean_bars: list[CleanBar] = []
        self.stats: dict[str, float] = {"trades": 0, "big": 0, "deviant": 0, "reanchor": 0, "clean_bars": 0, "cpu_s": 0.0}
        self.first_trade_at: float | None = None

    @property
    def params(self) -> Params | None:
        return self.deviant.params

    @params.setter
    def params(self, value: Params | None) -> None:
        self.deviant.params = value

    # ---- 状态恢复 ----
    def load_hists(self, rows: list[tuple[str, str, str, list[int]]]) -> None:
        for sym, day, skey, counts in rows:
            c = list(counts)[:N_BUCKETS]
            c += [0] * (N_BUCKETS - len(c))
            self.hists[(sym, day, skey)] = c
        for s in {r[0] for r in rows}:
            self._sym(s).refreshed_at = -1e18

    def load_minutes(self, rows: list[TickMinute]) -> None:
        """用库里的分钟摘要重建每个标的的 5 分钟大单净额序列（大单流向的常态）。"""
        by_sym: dict[str, list[TickMinute]] = {}
        for m in rows:
            by_sym.setdefault(m.symbol, []).append(m)
        win = self.cfg.flow_window_min
        for sym, ms in by_sym.items():
            st = self._sym(sym)
            ms.sort(key=lambda m: m.ts)
            q: deque[TickMinute] = deque()
            for m in ms:
                q.append(m)
                while q and q[0].ts <= m.ts - 60 * win:
                    q.popleft()
                self._push_net(st, sum(x.big_net for x in q))
            st.refreshed_at = -1e18

    def _sym(self, symbol: str) -> _Sym:
        st = self.syms.get(symbol)
        if st is None:
            st = self.syms[symbol] = _Sym()
        return st

    def _push_net(self, st: _Sym, v: float) -> None:
        st.net5.append(v)
        cap = self.cfg.big_days_crypto * 1440
        while len(st.net5) > cap:
            st.net5.popleft()

    # ---- 门槛 ----
    @staticmethod
    def _skey(symbol: str, session: str) -> str:
        return session if market_of(symbol) == "US" else "*"

    def _refresh(self, symbol: str, session: str, now: float) -> None:
        st = self._sym(symbol)
        skey = self._skey(symbol, session)
        st.refreshed_at = now
        st.refreshed_skey = skey
        days = sorted({d for (s, d, k) in self.hists if s == symbol and k == skey}, reverse=True)
        keep = days[: self.cfg.big_sessions_us if skey != "*" else self.cfg.big_days_crypto]
        counts = [0] * N_BUCKETS
        for d in keep:
            for i, c in enumerate(self.hists[(symbol, d, skey)]):
                counts[i] += c
        st.hist_total = sum(counts)
        if st.hist_total >= self.cfg.min_trades:
            st.big_thr = quantile(counts, self.cfg.big_quantile, upper=True)
            st.median = quantile(counts, 0.5)
        else:
            st.big_thr = st.median = None
        nets = [abs(x) for x in st.net5 if x != 0.0]
        st.flow_med = statistics.median(nets) if len(nets) >= self.cfg.flow_min_samples else None

    # ---- 输入 ----
    def on_trade(self, t: Trade) -> None:
        if not (t.price > 0 and t.qty > 0 and math.isfinite(t.price) and math.isfinite(t.qty) and math.isfinite(t.ts)):
            return
        notional = t.notional
        if not (notional > 0 and math.isfinite(notional)):
            return
        sym = t.symbol
        st = self._sym(sym)
        if not t.session:
            t.session = self.session_for(sym, t.ts)
        if t.session == "CLOSED":
            return
        if self.first_trade_at is None:
            self.first_trade_at = t.ts
        self.stats["trades"] += 1
        deviant, reanchored = self.deviant.check(sym, t.ts, t.price, t.qty, t.session)
        if deviant:
            self.stats["deviant"] += 1
            if reanchored:
                self.stats["reanchor"] += 1
            return
        if t.ts - st.refreshed_at >= REFRESH_S or st.refreshed_skey != self._skey(sym, t.session):
            self._refresh(sym, t.session, t.ts)
        notional = t.notional

        # 直方图
        day = datetime.fromtimestamp(t.ts, UTC).strftime("%Y-%m-%d")
        key = (sym, day, self._skey(sym, t.session))
        h = self.hists.get(key)
        if h is None:
            h = self.hists[key] = [0] * N_BUCKETS
        h[bucket_of(notional)] += 1
        self._dirty_hists.add(key)

        # 分钟摘要
        m_ts = int(t.ts) // 60 * 60
        m = st.minutes.get(m_ts)
        if m is None:
            m = st.minutes[m_ts] = TickMinute(sym, m_ts, t.session)
        m.n += 1
        if t.side > 0:
            m.buy += notional
        elif t.side < 0:
            m.sell += notional
        if st.big_thr is not None and notional >= st.big_thr:
            self.stats["big"] += 1
            m.big_n += 1
            if t.side > 0:
                m.big_buy += notional
            elif t.side < 0:
                m.big_sell += notional

        # 美股干净 1 分钟 K 线（影子运行）：复用上方同一 DeviantFilter，只存美股，分钟边界与时段同 bars_1m
        if (
            market_of(sym) == "US"
            and t.session in STOCK_SESSIONS
            and (self.overnight or t.session != "ON")
            and t.ts > 0
            and t.ts <= self.clock() + self.deviant.max_future_s
            and (st.clean_waterline is None or m_ts > st.clean_waterline)
        ):
            cal_sess = self.session_for(sym, m_ts)
            cb = st.clean_bars.get(m_ts)
            if cb is None:
                cb = st.clean_bars[m_ts] = CleanBar(sym.upper(), m_ts, t.price, t.price, t.price, t.price, session=t.session)
            cb.add(t.ts, t.price, t.qty, notional, t.session, cal_sess)

        st.last_ts = t.ts

    # ---- 时钟 ----
    def roll(self, now: float) -> None:
        """每秒调用：定稿已经结束的分钟。"""
        win = self.cfg.flow_window_min
        for st in self.syms.values():
            done = [ts for ts in st.minutes if ts + 60 + MINUTE_GRACE_S <= now]
            for ts in sorted(done):
                m = st.minutes[ts]
                self.out_minutes.append(m)
                net = sum(x.big_net for x in st.minutes.values() if ts - 60 * win < x.ts <= ts)
                self._push_net(st, net)
            # 只留最近 win+2 分钟在内存里（流向查询要用）
            for ts in [ts for ts in st.minutes if ts < now - 60 * (win + 2)]:
                del st.minutes[ts]
            clean_done = [ts for ts in st.clean_bars if ts + 60 + MINUTE_GRACE_S <= now]
            for ts in sorted(clean_done):
                self.out_clean_bars.append(st.clean_bars.pop(ts))
                self.stats["clean_bars"] += 1
                if st.clean_waterline is None or ts > st.clean_waterline:
                    st.clean_waterline = ts

    # ---- 查询 ----
    def flow(self, symbol: str, end_ts: int) -> tuple[float, float] | None:
        """[end_ts − 5 分钟, end_ts) 内的大单净额和它相对常态的倍数（带符号）。没有数据或常态未就绪时 None。"""
        st = self.syms.get(symbol)
        if st is None or st.flow_med is None or st.flow_med <= 0:
            return None
        start = end_ts - 60 * self.cfg.flow_window_min
        ms = [m for m in st.minutes.values() if start <= m.ts < end_ts]
        if not ms:
            return None
        net = sum(m.big_net for m in ms)
        return net, net / st.flow_med

    # ---- 输出 ----
    def drain(self) -> tuple[list[TickMinute], list[tuple[str, str, str, list[int]]]]:
        mins, self.out_minutes = self.out_minutes, []
        hists = [(k[0], k[1], k[2], list(self.hists[k])) for k in self._dirty_hists]
        self._dirty_hists = set()
        # 内存里只留最近 31 天的直方图
        if self.hists:
            days = sorted({k[1] for k in self.hists})
            cutoff = days[-1] if len(days) <= 31 else days[-31]
            for k in [k for k in self.hists if k[1] < cutoff]:
                del self.hists[k]
        return mins, hists

    def drain_clean_bars(self) -> list[CleanBar]:
        bars, self.out_clean_bars = self.out_clean_bars, []
        return bars

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"stats": dict(self.stats), "symbols": {}}
        for sym, st in sorted(self.syms.items()):
            out["symbols"][sym] = {
                "big_thr": st.big_thr,
                "median": st.median,
                "flow_med": st.flow_med,
                "hist_total": st.hist_total,
                "samples": len(st.net5),
                "last_ts": st.last_ts,
            }
        return out
