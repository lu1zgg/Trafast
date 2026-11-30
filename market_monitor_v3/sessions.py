"""交易时段日历。

美股（美东时间）：
  盘前 PRE  04:00–09:30
  盘中 REG  09:30–16:00（提前收盘日 09:30–13:00）
  盘后 POST 16:00–20:00（提前收盘日 13:00–17:00）
  夜盘 ON   20:00–次日 04:00，只有“次日”是交易日时才开（周日晚到周四晚）
加密货币按 UTC 分工作日 CWD 和周末 CWE。
大宗商品（Binance TradFi 永续，合约本身 7×24 交易）按标的市场（CME Globex / 伦敦金银）的时间分：
  开市 CMO  美东周日 18:00 – 周五 17:00，每天 17:00–18:00 及 CME 节假日除外
  休市 CMC  每天 17:00–18:00、周末以及 CME 节假日休市 / 提前停盘时段。休市时指数价不更新，合约只在 Binance 盘口上漂，
            成交额只有开市时的 3%–5%，不做检测（避免周末和节假日小插针误报）。

休市日先用内置表，接通长桥后每天用 trading_days 接口刷新（以交易所为准）。
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = UTC

# NYSE 休市日。2027 年按规则推算，接通长桥后会被交易所数据覆盖。
NYSE_HOLIDAYS: set[date] = {
    # 2026
    date(2026, 1, 1),
    date(2026, 1, 19),
    date(2026, 2, 16),
    date(2026, 4, 3),
    date(2026, 5, 25),
    date(2026, 6, 19),
    date(2026, 7, 3),
    date(2026, 9, 7),
    date(2026, 11, 26),
    date(2026, 12, 25),
    # 2027（待核对）
    date(2027, 1, 1),
    date(2027, 1, 18),
    date(2027, 2, 15),
    date(2027, 3, 26),
    date(2027, 5, 31),
    date(2027, 6, 18),
    date(2027, 7, 5),
    date(2027, 9, 6),
    date(2027, 11, 25),
    date(2027, 12, 24),
}
NYSE_EARLY_CLOSES: set[date] = {
    date(2026, 11, 27),
    date(2026, 12, 24),
    date(2027, 11, 26),
}

PRE_START = 4 * 60
REG_START = 9 * 60 + 30
REG_END = 16 * 60
REG_END_EARLY = 13 * 60
POST_END = 20 * 60
POST_END_EARLY = 17 * 60


def crypto_session(ts: float) -> str:
    return "CWE" if datetime.fromtimestamp(ts, UTC).weekday() >= 5 else "CWD"


def crypto_instance(ts: float) -> str:
    d = datetime.fromtimestamp(ts, UTC).date()
    return f"{'CWE' if d.weekday() >= 5 else 'CWD'}:{d.isoformat()}"


CM_BREAK_START = 17 * 60
CM_BREAK_END = 18 * 60

# CME Globex（金属 / 能源）休市日：该 CME 交易日整天按 CMC 处理（含前一晚 18:00 ET 起）。
# 说明：BZ（布伦特）实际标的是 ICE，ICE 节假日与 CME 有少量差别，本期统一用 CME 表。
# 来源：CME Group Holiday Calendar（官方以 CT 发布，本表统一换算为 ET = CT + 1h）；
# 2026 年于 2026-11-29 经 CME 官方公告及 FCM 汇总（Discount Trading / Ironbeam）逐日核对；
# 2027 年日期经 CME 2027 节假日日历核对，提前停盘时刻按 CME 往年规律暂定（CME 通常在节前约两周公布最终时刻，届时需核对）。
CME_CLOSED: set[date] = {
    # 2026（来源：CME Group Holiday Calendar，核对日期 2026-11-29）
    date(2026, 1, 1),  # 元旦（周四；周三 18:00 ET 起休市，周四 18:00 ET 复盘）
    date(2026, 4, 3),  # 耶稣受难日（周五）
    date(2026, 12, 25),  # 圣诞节（周五）
    # 2027（来源：CME Group Holiday Calendar，日期已核对，核对日期 2026-11-29）
    date(2027, 1, 1),  # 元旦（周五）
    date(2027, 3, 26),  # 耶稣受难日（周五）
    date(2027, 12, 24),  # 圣诞节补休（周五，12-25 为周六）
}

# CME Globex（金属 / 能源）提前停盘 / 提前收盘：当天美东该时刻起到 18:00 ET 重新开盘前按 CMC 处理。
# 值为美东分钟数（CME 官方以 CT 发布，均已 +1h 换算为 ET）。
CME_EARLY_HALT: dict[date, int] = {
    # 2026（来源：CME Group Holiday Calendar，核对日期 2026-11-29；平安夜最终时刻待节前两周官方公告核对）
    date(2026, 1, 19): 14 * 60 + 30,  # 马丁路德金日（13:30 CT / 14:30 ET 停盘，18:00 ET 复盘）
    date(2026, 2, 16): 14 * 60 + 30,  # 总统日（13:30 CT / 14:30 ET 停盘，18:00 ET 复盘）
    date(2026, 5, 25): 14 * 60 + 30,  # 阵亡将士纪念日（13:30 CT / 14:30 ET 停盘，18:00 ET 复盘）
    date(2026, 6, 19): 13 * 60,  # 六月节（周五，12:00 CT / 13:00 ET 提前收盘）
    date(2026, 7, 3): 13 * 60,  # 独立日补休（周五，12:00 CT / 13:00 ET 提前收盘）
    date(2026, 9, 7): 14 * 60 + 30,  # 劳动节（13:30 CT / 14:30 ET 停盘，18:00 ET 复盘）
    date(2026, 11, 26): 14 * 60 + 30,  # 感恩节（13:30 CT / 14:30 ET 停盘，18:00 ET 复盘）
    date(2026, 11, 27): 14 * 60 + 45,  # 感恩节次日 / 黑五（13:45 CT / 14:45 ET 提前收盘）
    date(2026, 12, 24): 13 * 60 + 45,  # 平安夜（12:45 CT / 13:45 ET 提前收盘，待节前官方公告核对）
    # 2027（来源：CME Group Holiday Calendar，核对日期 2026-11-29；以下时刻按往年规律暂定，待核对）
    date(2027, 1, 18): 14 * 60 + 30,  # 马丁路德金日（13:30 CT / 14:30 ET，待核对）
    date(2027, 2, 15): 14 * 60 + 30,  # 总统日（13:30 CT / 14:30 ET，待核对）
    date(2027, 5, 31): 14 * 60 + 30,  # 阵亡将士纪念日（13:30 CT / 14:30 ET，待核对）
    date(2027, 6, 18): 13 * 60,  # 六月节补休（周五，12:00 CT / 13:00 ET，待核对）
    date(2027, 7, 5): 14 * 60 + 30,  # 独立日补休（周一，13:30 CT / 14:30 ET，待核对）
    date(2027, 9, 6): 14 * 60 + 30,  # 劳动节（13:30 CT / 14:30 ET，待核对）
    date(2027, 11, 25): 14 * 60 + 30,  # 感恩节（13:30 CT / 14:30 ET，待核对）
    date(2027, 11, 26): 14 * 60 + 45,  # 感恩节次日 / 黑五（13:45 CT / 14:45 ET，待核对）
}


def _commodity_trade_date(dt: datetime) -> date:
    """CME 交易日归属：美东 18:00 以后算下一天。"""
    return dt.date() + timedelta(days=1) if dt.hour * 60 + dt.minute >= CM_BREAK_END else dt.date()


def commodity_session(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, ET)
    wd, m = dt.weekday(), dt.hour * 60 + dt.minute  # 周一 = 0
    if wd == 5 or (wd == 4 and m >= CM_BREAK_START) or (wd == 6 and m < CM_BREAK_END):
        return "CMC"
    if CM_BREAK_START <= m < CM_BREAK_END:
        return "CMC"
    if _commodity_trade_date(dt) in CME_CLOSED:
        return "CMC"
    halt = CME_EARLY_HALT.get(dt.date())
    if halt is not None and halt <= m < CM_BREAK_END:
        return "CMC"
    return "CMO"


def commodity_instance(ts: float) -> str:
    """交易日按 CME 习惯：美东 18:00 以后算下一个交易日。"""
    dt = datetime.fromtimestamp(ts, ET)
    return f"{commodity_session(ts)}:{_commodity_trade_date(dt).isoformat()}"


def utc_market_session(symbol: str, ts: float) -> str:
    """加密货币和大宗商品（不需要美股日历的市场）的时段。"""
    from .models import market_of

    return commodity_session(ts) if market_of(symbol) == "CMDTY" else crypto_session(ts)


def utc_market_instance(symbol: str, ts: float) -> str:
    from .models import market_of

    return commodity_instance(ts) if market_of(symbol) == "CMDTY" else crypto_instance(ts)


class UsCalendar:
    def __init__(
        self,
        extra_holidays: list[date] | tuple[date, ...] = (),
        extra_early_closes: list[date] | tuple[date, ...] = (),
        overnight: bool = True,
        thin_pre_until_min: int = 7 * 60,
        thin_all_extended: bool = False,
    ):
        self.holidays: set[date] = set(NYSE_HOLIDAYS) | set(extra_holidays)
        self.early_closes: set[date] = set(NYSE_EARLY_CLOSES) | set(extra_early_closes)
        self.overnight = overnight
        self.thin_pre_until_min = thin_pre_until_min
        self.thin_all_extended = thin_all_extended
        self._cache: dict[int, tuple[str, date]] = {}

    # ---- 交易日 ----
    def is_trading_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def update_from_exchange(self, begin: date, end: date, trading_days: set[date], half_days: set[date]) -> int:
        """用交易所给出的交易日覆盖 [begin, end] 区间内的日历，返回改动的天数。"""
        changed = 0
        d = begin
        while d <= end:
            if d.weekday() < 5:
                is_trading = d in trading_days or d in half_days
                if is_trading and d in self.holidays:
                    self.holidays.discard(d)
                    changed += 1
                elif not is_trading and d not in self.holidays:
                    self.holidays.add(d)
                    changed += 1
                if d in half_days and d not in self.early_closes:
                    self.early_closes.add(d)
                    changed += 1
                elif is_trading and d not in half_days and d in self.early_closes:
                    self.early_closes.discard(d)
                    changed += 1
            d += timedelta(days=1)
        if changed:
            self._cache.clear()
        return changed

    # ---- 时段 ----
    def session_at(self, ts: float) -> str:
        return self._classify(int(ts) // 60 * 60)[0]

    def instance_of(self, ts: float) -> str:
        """时段实例：时段类型 + 所属交易日。基线按最近 N 个同类实例统计。"""
        s, d = self._classify(int(ts) // 60 * 60)
        return f"{s}:{d.isoformat()}"

    def is_thin(self, ts: float, session: str) -> bool:
        if session == "ON":
            return True
        if self.thin_all_extended and session in ("PRE", "POST"):
            return True
        if session == "PRE":
            dt = datetime.fromtimestamp(ts, ET)
            return dt.hour * 60 + dt.minute < self.thin_pre_until_min
        return False

    def is_open(self, ts: float) -> bool:
        return self.session_at(ts) != "CLOSED"

    def _classify(self, ts: int) -> tuple[str, date]:
        hit = self._cache.get(ts)
        if hit is not None:
            return hit
        dt = datetime.fromtimestamp(ts, ET)
        d = dt.date()
        m = dt.hour * 60 + dt.minute
        res: tuple[str, date]
        if m < PRE_START:
            res = ("ON", d) if self.overnight and self.is_trading_day(d) else ("CLOSED", d)
        elif m >= POST_END:
            nd = d + timedelta(days=1)
            res = ("ON", nd) if self.overnight and self.is_trading_day(nd) else ("CLOSED", d)
        elif not self.is_trading_day(d):
            res = ("CLOSED", d)
        else:
            early = d in self.early_closes
            reg_end = REG_END_EARLY if early else REG_END
            post_end = POST_END_EARLY if early else POST_END
            if m < REG_START:
                res = ("PRE", d)
            elif m < reg_end:
                res = ("REG", d)
            elif m < post_end:
                res = ("POST", d)
            else:
                res = ("CLOSED", d)
        if len(self._cache) > 200_000:
            self._cache.clear()
        self._cache[ts] = res
        return res


@lru_cache(maxsize=4096)
def et_minute(ts: int) -> str:
    return datetime.fromtimestamp(ts, ET).strftime("%H:%M")
