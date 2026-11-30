"""核心引擎（同步、单线程）。

实盘和回放共用：输入是 1 分钟 K 线和时钟 tick，输出写进 Sink。
只有核心协程调用它，所以不需要锁，处理顺序在回放里能原样重现。
"""
from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

from .baseline import Baselines
from .config import AppConfig, Params
from .custom import CustomAlerts
from .detector import WICK_DEDUP_S, detect_wick, evaluate
from .episodes import EpisodeManager
from .merge import Merger, OpenAlert
from .models import Bar, Candidate, Decision, Episode, RootMessage, SignalEvent, display_name, market_of
from .sessions import UsCalendar, utc_market_session
from .sink import Sink
from .windows import SymbolHistory

if TYPE_CHECKING:
    from .trend.engine import TrendCtx

log = logging.getLogger(__name__)


class Engine:
    def __init__(
        self,
        cfg: AppConfig,
        params: Params,
        cal: UsCalendar,
        baselines: Baselines,
        sink: Sink,
        alive: Callable[[str, float], bool] = lambda market, now: False,
    ):
        self.cfg = cfg
        self.params = params
        self.cal = cal
        self.baselines = baselines
        self.sink = sink
        self.alive = alive
        self.hist: dict[str, SymbolHistory] = {s: SymbolHistory() for s in cfg.all_symbols()}
        self.stock_symbols = list(cfg.stocks.symbols) if cfg.stocks.enabled else []
        self.merger = Merger(params, sink, cfg.telegram.feedback_buttons)
        self.merger.groups_of = self.groups_of
        self.episodes = EpisodeManager(
            params, self.merger, sink, self.is_muted, cfg.telegram.silent_extension_replies, self.is_type_off,
            on_wick=self._scrub_wick,
        )
        self.mutes: dict[str, float] = {}
        # V4 类型开关：目标（"*"、标的代码、"group:分组名"）→ 关掉的类型。存在 kv 表 types_off
        self.types_off: dict[str, list[str]] = {}
        self.custom = CustomAlerts()
        # V4 P2：逐笔层给的大单流向 (净额, 相对常态的倍数)；没有逐笔时为 None
        self.flow: Callable[[str, int], tuple[float, float] | None] | None = None
        self.flow_mult = cfg.ticks.flow_mult
        self.flow_tag = cfg.ticks.flow_tag
        # V4 P3：趋势监控的强位（价格异动穿过强位时卡片加一行）
        self.levels_of: Callable[[str], object | None] | None = None
        # v4.6 A：趋势与关键位交易上下文（只写 reason 和顺/逆势标签，不改变触发和级别）
        self.trend_of: Callable[[str], TrendCtx | None] | None = None
        self.stats: Counter[str] = Counter()
        self.last_bar_at: dict[str, float] = {}
        self._last_eval: dict[str, tuple[int, bool]] = {}
        self._last_gc = 0.0
        # 每只美股最近一次盘中（REG）收盘价，用来识别盘外按前收回报的旧价
        self.ref_close: dict[str, float] = {}
        # v4.6 B：大插针提醒按标的 15 分钟去重（记录上次推送对应的 K 线收盘时间，不进 episodes 状态机）
        self._wick_last: dict[str, int] = {}

    # ---- 配置与状态 ----
    def set_params(self, params: Params) -> None:
        self.params = params
        self.merger.params = params
        self.episodes.params = params

    def session_for(self, symbol: str, ts: float) -> str:
        if market_of(symbol) == "US":
            return self.cal.session_at(ts)
        return utc_market_session(symbol, ts)

    def is_muted(self, symbol: str, now: float) -> bool:
        for key in (symbol, f"market:{market_of(symbol)}", "*"):
            until = self.mutes.get(key)
            if until is not None and until > now:
                return True
        return False

    def groups_of(self, symbol: str) -> list[str]:
        return self.cfg.groups_of(symbol)

    def is_type_off(self, symbol: str, pattern: str) -> bool:
        if not self.types_off:
            return False
        targets = ["*", symbol] + [f"group:{g}" for g in self.groups_of(symbol)]
        return any(pattern in self.types_off.get(t, ()) for t in targets)

    def seed_history(self, bars: Iterable[Bar]) -> int:
        n = 0
        for b in sorted(bars, key=lambda x: x.ts):
            h = self.hist.get(b.symbol)
            if h is None:
                continue
            if not b.session:
                b.session = self.session_for(b.symbol, b.ts)
            h.add(b)
            self._note_ref(b)
            self.custom.observe(b)
            n += 1
        return n

    def set_ref_close(self, symbol: str, price: float | None) -> None:
        if price and price > 0:
            self.ref_close[symbol] = price

    def _note_ref(self, bar: Bar) -> None:
        if bar.session == "REG" and not bar.synthetic and bar.c > 0 and market_of(bar.symbol) == "US":
            self.ref_close[bar.symbol] = bar.c

    def _stale_print(self, bar: Bar, h: SymbolHistory) -> bool:
        """盘外这根 K 线收在上一交易日盘中收盘价上，而上一根离那里还很远：多半是前收参考价成交，不是真实价格。"""
        if bar.session == "REG" or market_of(bar.symbol) != "US":
            return False
        ref = self.ref_close.get(bar.symbol)
        prev = h.get(bar.ts - 60)
        if not ref or prev is None or prev.c <= 0 or bar.c <= 0:
            return False
        tol = self.params.rules.stale_price_tol
        if abs(math.log(bar.c / ref)) > tol:
            return False
        return abs(math.log(prev.c / ref)) > max(4 * tol, self.params.floor(bar.symbol, bar.session, 1))

    def _scrub_wick(self, symbol: str, from_ts: int, to_ts: int) -> None:
        """盘外被拒绝的插针：把 from_ts..to_ts 这几根的价格抹成插针前一根的收盘价（成交额保留），只改内存里的窗口历史。"""
        h = self.hist.get(symbol)
        if h is None:
            return
        before = h.get(from_ts - 60)
        first = h.get(from_ts)
        # 只在盘外（成交稀薄、坏价多发的时段）抹；加密和盘中的插针是真实成交，留着给形态分类看
        if before is None or before.c <= 0 or first is None or first.session not in self.params.rules.fast_confirm_sessions:
            return
        pc = before.c
        n = 0
        for ts in range(from_ts, to_ts + 1, 60):
            b = h.get(ts)
            if b is not None and b.c != pc:
                h.add(replace(b, o=pc, h=pc, l=pc, c=pc))
                n += 1
        if n:
            self.stats["wick_scrubbed_bars"] += n

    def _outlier_late(self, bar: Bar, h: SymbolHistory) -> bool:
        sess = bar.session or self.session_for(bar.symbol, bar.ts)
        return h.outlier_fix(bar.ts, self.params.floor(bar.symbol, sess, 1), close=bar.c) is not None

    def restore(self, episodes: list[Episode], roots: list[RootMessage]) -> None:
        self.merger.restore(roots)
        self.episodes.restore(episodes)

    # ---- 输入 ----
    def on_bar(self, bar: Bar, now: float) -> None:
        sym = bar.symbol
        h = self.hist.get(sym)
        if h is None:
            self.stats["unknown_symbol"] += 1
            return
        if not bar.session:
            bar.session = self.session_for(sym, bar.ts)

        prev = h.get(bar.ts)
        if prev is not None and (prev.same_values(bar) or bar.synthetic):
            self.stats["dup_bars"] += 1
            return
        if (prev is not None or (h.last_ts is not None and bar.ts < h.last_ts)) and self._outlier_late(bar, h):
            # 事后补来 / 修订的旧 K 线，收盘价孤零零地偏离前后两根：多半是迟报成交（盘后常见），
            # 它不会再经过“下一分钟站稳”的确认，放进窗口会让 5 / 15 分钟后的“回到原价”变成假异动
            log.warning(
                "丢弃迟到的坏价 K 线 %s %s %s：收 %.4f（原来 %s），来源 %s",
                sym, bar.session, bar.ts, bar.c, f"{prev.c:.4f}" if prev is not None else "无", bar.source,
            )
            self.stats["outlier_late_bars"] += 1
            return
        if prev is not None:
            h.add(bar)
            self.sink.bar(bar)
            self.stats["revised_bars"] += 1
            # 补的平 K 线被真实 K 线覆盖：如果它还是最新一根、且之前没有候选，重新检测一次
            if not (
                prev.synthetic
                and bar.ts == h.last_ts
                and self.episodes.idle(sym)
                and self._last_eval.get(sym) == (bar.ts, False)
            ):
                return
        else:
            is_old = h.last_ts is not None and bar.ts < h.last_ts
            h.add(bar)
            self.sink.bar(bar)
            if is_old:
                self.stats["late_bars"] += 1
                return

        self.last_bar_at[sym] = now
        self.stats["synthetic_bars" if bar.synthetic else "bars"] += 1
        self._note_ref(bar)
        if bar.session == "CLOSED":
            return
        if bar.close_ts < now - self.params.merge.expiry_s:
            self.stats["stale_bars"] += 1
            return
        ev = evaluate(bar, h, self.params, self.baselines, self.cal.is_thin)
        if ev.candidate is not None and self._stale_print(bar, h):
            log.warning(
                "疑似旧价 %s %s %s：收 %.4f ≈ 前收 %.4f，上一根 %.4f，成交额 %.0f，来源 %s",
                sym, bar.session, bar.ts, bar.c, self.ref_close[sym], h.get(bar.ts - 60).c, bar.turnover, bar.source,
            )
            self.stats["stale_price"] += 1
            self.episodes.reject(ev.candidate, "stale_price")
            ev.candidate = None
            # 窗口里不留这根坏价，否则下一根“回到原价”会被当成反向异动，5/15 分钟窗口也会被污染 15 分钟
            pc = h.get(bar.ts - 60).c
            h.add(replace(bar, o=pc, h=pc, l=pc, c=pc))
        if ev.candidate is not None and self.flow is not None:
            self._tag_flow(ev.candidate)
        if ev.candidate is not None and self.levels_of is not None:
            self._tag_level(ev.candidate)
        if ev.candidate is not None and self.trend_of is not None:
            self._tag_trend(ev.candidate)
        self._last_eval[sym] = (bar.ts, ev.candidate is not None)
        self.episodes.on_bar(bar, ev, now)
        self._check_wick(h.get(bar.ts) or bar, h, now)
        if self.custom.rules:
            self.custom.on_bar(h.get(bar.ts) or bar, h, now, self._emit_custom)
        else:
            self.custom.observe(bar)

    def _tag_flow(self, cand) -> None:  # noqa: ANN001
        """大单流向只做证据：记进 reason；≥ 常态 flow_mult 倍且和价格同向时打标签。不改变触发和级别。"""
        assert self.flow is not None
        try:
            got = self.flow(cand.symbol, cand.close_ts)
        except Exception:  # noqa: BLE001
            log.exception("查询大单流向出错：%s", cand.symbol)
            return
        if got is None:
            return
        net, ratio = got
        cand.reason["flow_net"] = net
        cand.reason["flow_ratio"] = ratio
        if self.flow_tag and abs(ratio) >= self.flow_mult and net * cand.direction > 0:
            cand.tags.append("big_buy" if net > 0 else "big_sell")

    def _tag_level(self, cand) -> None:  # noqa: ANN001
        from .trend.breakout import crossing

        assert self.levels_of is not None
        try:
            z = crossing(self.levels_of(cand.symbol), cand.primary.p0, cand.price, cand.direction)  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001
            log.exception("查询强位出错：%s", cand.symbol)
            return
        if z is None:
            return
        cand.tags.append("level")
        cand.reason["lvl_lo"] = z.lo
        cand.reason["lvl_hi"] = z.hi
        cand.reason["lvl_stars"] = float(len(z.stars()))

    def _tag_trend(self, cand) -> None:  # noqa: ANN001
        """v4.6 A：交易上下文只做展示和记录，不改变触发和级别。"""
        assert self.trend_of is not None
        try:
            ctx = self.trend_of(cand.symbol)
        except Exception:  # noqa: BLE001
            log.exception("查询趋势上下文出错：%s", cand.symbol)
            return
        if ctx is None:
            return
        t1 = int(ctx.trend_1h)
        t4 = int(ctx.trend_4h)
        act = int(ctx.active)
        cand.reason["trend_1h"] = t1
        cand.reason["trend_4h"] = t4
        cand.reason["trend_active"] = act
        if t1 != 0:
            cand.tags.append("with_trend" if t1 * cand.direction > 0 else "counter_trend")
        z = ctx.res if cand.direction > 0 else ctx.sup
        if z is None or cand.price <= 0 or not (math.isfinite(z.lo) and math.isfinite(z.hi)) or z.lo > z.hi:
            return
        if cand.direction > 0 and cand.price <= z.hi:
            dist = max(0.0, (z.lo - cand.price) / cand.price * 100)
        elif cand.direction < 0 and cand.price >= z.lo:
            dist = max(0.0, (cand.price - z.hi) / cand.price * 100)
        else:
            return
        cand.reason["ctx_lvl_lo"] = z.lo
        cand.reason["ctx_lvl_hi"] = z.hi
        cand.reason["ctx_lvl_dist"] = round(dist, 4)

    def _check_wick(self, bar: Bar, h: SymbolHistory, now: float) -> None:
        """v4.6 B：大插针独立跟踪（不进 episodes 状态机，不影响冷却 / 回吐 / wick_return）。"""
        sym = bar.symbol
        last = self._wick_last.get(sym)
        if last is not None and bar.close_ts - last < WICK_DEDUP_S:
            return
        cand = detect_wick(bar, h, self.params, self.baselines)
        if cand is None:
            return
        if self.is_muted(sym, now):
            self._decide_wick(cand, "muted", "L0")
            return
        if self.is_type_off(sym, "wick"):
            self._decide_wick(cand, "type_off", "L0")
            return
        if self.trend_of is not None:
            self._tag_trend(cand)
        self._wick_last[sym] = bar.close_ts
        p = cand.primary
        ep = Episode(
            id=f"wick-{display_name(sym)}-{bar.close_ts}",
            symbol=sym,
            market=cand.market,
            direction=cand.direction,
            session=cand.session,
            k=p.k,
            anchor=p.p0,
            anchor_close_ts=p.anchor_close_ts,
            open_close_ts=bar.close_ts,
            first_d=p.d,
            level=cand.level,
            score=cand.score,
            retained=None,
            extreme=abs(p.d),
            last_report=abs(p.d),
            last_msg_at=now,
            last_extreme_at=bar.close_ts,
            last_price=bar.c,
            state="ended",
            end_reason="wick",
            ended_at=bar.close_ts,
            end_move=cand.direction * math.log(bar.c / p.p0),
            pattern="wick",
            tags=list(cand.tags),
        )
        self._decide_wick(cand, "pushed", cand.level, ep.id)
        self.merger.add(OpenAlert(ep, cand, cand.level, None, bar.c, bar.close_ts), now)
        self.sink.signal(
            SignalEvent(
                id=f"{ep.id}:open",
                ts=bar.close_ts,
                kind="open",
                symbol=sym,
                market=cand.market,
                session=cand.session,
                direction=cand.direction,
                level=cand.level,
                pattern="wick",
                tags=list(cand.tags),
                price=bar.c,
                anchor=p.p0,
                move=abs(p.d),
                k=p.k,
                score=cand.score,
                episode_id=ep.id,
                rule_version=self.params.rule_version,
                retained=None,
                reason=dict(cand.reason),
            )
        )
        self.stats["wick_alerts"] += 1

    def _decide_wick(self, c: Candidate, outcome: str, level: str, episode_id: str | None = None) -> None:
        p = c.primary
        self.sink.decision(
            Decision(
                ts=c.close_ts,
                symbol=c.symbol,
                session=c.session,
                level=level,
                outcome=outcome,
                k=p.k,
                d=p.d,
                threshold=p.threshold,
                sigma=p.sigma,
                floor=p.floor,
                bypass=p.bypass,
                score=c.score,
                retained=None,
                turnover_ratio=p.turnover_ratio,
                episode_id=episode_id,
                rule_version=self.params.rule_version,
                pattern="wick",
            )
        )

    def _emit_custom(self, rule, msg) -> None:  # noqa: ANN001
        self.sink.out(msg)
        self.sink.custom(rule)

    def on_tick(self, now: float) -> None:
        if self.stock_symbols and self.cfg.stocks.synthesize_missing:
            self._synthesize(now)
        self.episodes.on_tick(now)
        self.merger.tick(now)
        if now - self._last_gc >= 60:
            self._last_gc = now
            active = {ep.root_key for ep in self.episodes.active() if ep.root_key}
            self.merger.gc(active)
            for key in [k for k, until in self.mutes.items() if until <= now]:
                del self.mutes[key]

    def _synthesize(self, now: float) -> None:
        """交易时段内某一分钟没有成交：收盘 grace 秒后补一根平 K 线，让窗口和真实时间对齐。"""
        if not self.alive("US", now):
            return
        grace = self.cfg.stocks.grace_s
        for sym in self.stock_symbols:
            h = self.hist[sym]
            last = h.last()
            if last is None:
                continue
            m = last.ts + 60
            n = 0
            while m + 60 + grace <= now and n < 60:
                sess = self.cal.session_at(m)
                if sess == "CLOSED":
                    break
                c = last.c
                self.on_bar(Bar(sym, m, c, c, c, c, 0.0, 0.0, sess, "synthetic", True), now)
                m += 60
                n += 1
