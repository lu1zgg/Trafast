// 各市场现在开没开：底部状态栏和世界时钟用。全部按美东时间算（自动处理夏令时），不考虑节假日。
//   美股：盘前 04:00–09:30，盘中 09:30–16:00，盘后 16:00–20:00，夜盘 20:00–次日 04:00（周日晚到周四晚）
//   大宗商品：周日 18:00 到周五 17:00，每天 17:00–18:00 休市（和服务器的检测时段一致）
//   加密：全天

export type Phase = "open" | "ext" | "closed";

export interface MarketState {
  phase: Phase;
  label: string; // 盘中 / 盘前 / 交易中 / 休市 …
  next?: string; // 距收盘 2:14 之类，可能没有
}

interface NyTime {
  wd: number; // 0 = 周日
  min: number; // 当天第几分钟
}

const WD: Record<string, number> = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };

const nyFmt = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

export function nyTime(ms: number): NyTime {
  const p: Record<string, string> = {};
  for (const x of nyFmt.formatToParts(new Date(ms))) p[x.type] = x.value;
  return { wd: WD[p.weekday] ?? 0, min: Number(p.hour) * 60 + Number(p.minute) };
}

const H = (h: number, m = 0) => h * 60 + m;

/** 剩余分钟数 → "2:14" / "45 分钟"。 */
export function fmtLeft(min: number): string {
  if (min < 60) return `${min} 分钟`;
  return `${Math.floor(min / 60)}:${String(min % 60).padStart(2, "0")}`;
}

export function usMarket(ms: number): MarketState {
  const { wd, min } = nyTime(ms);
  const weekday = wd >= 1 && wd <= 5;
  if (weekday && min >= H(9, 30) && min < H(16)) return { phase: "open", label: "盘中", next: `距收盘 ${fmtLeft(H(16) - min)}` };
  if (weekday && min >= H(4) && min < H(9, 30)) return { phase: "ext", label: "盘前", next: `距开盘 ${fmtLeft(H(9, 30) - min)}` };
  if (weekday && min >= H(16) && min < H(20)) return { phase: "ext", label: "盘后" };
  // 夜盘：周日到周四 20:00 开始，到次日 04:00
  const nightStart = wd >= 0 && wd <= 4 && min >= H(20);
  const nightEnd = wd >= 1 && wd <= 5 && min < H(4);
  if (nightStart || nightEnd) return { phase: "ext", label: "夜盘" };
  return { phase: "closed", label: "休市" };
}

export function cmdtyMarket(ms: number): MarketState {
  const { wd, min } = nyTime(ms);
  if (wd === 6) return { phase: "closed", label: "休市" };
  if (wd === 0) return min >= H(18) ? { phase: "open", label: "交易中" } : { phase: "closed", label: "休市", next: `距开市 ${fmtLeft(H(18) - min)}` };
  if (wd === 5 && min >= H(17)) return { phase: "closed", label: "休市" };
  if (min >= H(17) && min < H(18)) return { phase: "closed", label: "日间休市", next: `距开市 ${fmtLeft(H(18) - min)}` };
  return { phase: "open", label: "交易中" };
}

export function cryptoMarket(): MarketState {
  return { phase: "open", label: "全天" };
}

/** 某个时区的 HH:MM。 */
export function zoneClock(ms: number, timeZone: string): string {
  return new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(ms));
}

/** 报头日期：2026年11月28日 星期六 */
export function dateline(ms: number): string {
  return new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "long", day: "numeric", weekday: "long" }).format(new Date(ms));
}
