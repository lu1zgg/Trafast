// 显示用的格式化：和服务器推送卡片的叫法保持一致。
import type { Signal } from "./types";

export const PATTERN_NAMES: Record<string, [string, string]> = {
  v_reversal: ["低位反弹", "高位回落"],
  breakout: ["盘整突破", "平台跳水"],
  spike: ["急拉", "急跌"],
  trend: ["持续上涨", "持续下跌"],
  wick: ["向上插针", "向下插针"],
};

export const PATTERN_LABELS: Record<string, string> = {
  v_reversal: "V 反转",
  breakout: "盘整突破",
  spike: "急拉急跌",
  trend: "持续推进",
  wick: "插针",
};

export const KIND_LABELS: Record<string, string> = { open: "首发", extend: "延伸", upgrade: "升级", end: "结束" };

export const TAG_LABELS: Record<string, string> = {
  vol: "放量",
  big_buy: "大单买入",
  big_sell: "大单卖出",
  level: "关键位",
  with_trend: "顺势",
  counter_trend: "逆势",
};

export const MARKET_LABELS: Record<string, string> = { US: "美股", CRYPTO: "加密", CMDTY: "大宗商品" };

export const LEVEL_RANK: Record<string, number> = { L1: 1, L2: 2, L3: 3 };

const BJ = "Asia/Shanghai";

export function patternName(s: Pick<Signal, "pattern" | "direction">): string {
  const pair = PATTERN_NAMES[s.pattern];
  if (!pair) return s.direction > 0 ? "上涨" : "下跌";
  return s.direction > 0 ? pair[0] : pair[1];
}

/** 相对起点的涨跌幅（move 是与方向同号为正的对数位移）。 */
export function movePct(s: Pick<Signal, "move" | "direction">): number {
  return (Math.exp(s.move * (s.direction >= 0 ? 1 : -1)) - 1) * 100;
}

export function fmtPrice(p: number | null | undefined): string {
  if (p === null || p === undefined || !isFinite(p)) return "—";
  const a = Math.abs(p);
  const d = a >= 1 ? 2 : a >= 0.01 ? 4 : 6;
  return p.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}

export function fmtPct(x: number | null | undefined, digits = 2, ratio = false): string {
  if (x === null || x === undefined || !isFinite(x)) return "—";
  const v = ratio ? x * 100 : x;
  return (v > 0 ? "+" : "") + v.toFixed(digits) + "%";
}

export function fmtMoney(x: number): string {
  const a = Math.abs(x);
  if (a >= 1e9) return `$${(x / 1e9).toFixed(2)}B`;
  if (a >= 1e6) return `$${(x / 1e6).toFixed(2)}M`;
  if (a >= 1e3) return `$${(x / 1e3).toFixed(1)}K`;
  return `$${x.toFixed(0)}`;
}

/** 月-日 时:分，本机时区；beijing = true 时用北京时间（和服务器卡片一致）。 */
export function fmtTime(ts: number, beijing = false): string {
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: beijing ? BJ : undefined,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(ts * 1000));
}

export function fmtClock(ts: number): string {
  return new Date(ts * 1000).toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

/** 和后端 display_name 一样：NVDA.US → NVDA，BTCUSDT → BTC。 */
export function displayName(sym: string): string {
  const s = sym.toUpperCase();
  if (s.endsWith(".US")) return s.slice(0, -3);
  for (const q of ["USDT", "USDC", "FDUSD"]) {
    if (s.endsWith(q) && s.length > q.length) return s.slice(0, -q.length);
  }
  return s;
}

/** 与服务器 render.py 的 trend_context_line 同口径：顺/逆 1h 趋势 + 沿异动方向最近的关键位。 */
export function trendContextLine(s: Pick<Signal, "direction" | "market" | "session" | "reason">): string {
  const r = s.reason;
  if (!r || r.trend_1h === null || r.trend_1h === undefined || !isFinite(r.trend_1h)) return "";
  const t1 = Math.trunc(r.trend_1h);
  const rawT4 = r.trend_4h;
  const t4 = rawT4 !== null && rawT4 !== undefined && isFinite(rawT4) ? Math.trunc(rawT4) : 0;
  const parts: string[] = [];
  if (t1 !== 0) {
    const ico = t1 > 0 ? "📈" : "📉";
    const word = t1 > 0 ? "上涨" : "下跌";
    let seg =
      t1 * s.direction > 0
        ? `${ico} 顺 1h ${word}趋势`
        : `${ico} 1h ${word}趋势中的${s.direction > 0 ? "反抽" : "回落"}`;
    if (t4 !== 0 && t4 * t1 < 0) {
      seg += `（4h ${t4 > 0 ? "向上" : "向下"}）`;
    }
    parts.push(seg);
  }
  const lo = r.ctx_lvl_lo;
  const hi = r.ctx_lvl_hi;
  const dist = r.ctx_lvl_dist;
  if (lo !== null && lo !== undefined && isFinite(lo) && hi !== null && hi !== undefined && isFinite(hi)) {
    const side = s.direction > 0 ? "上方压力" : "下方支撑";
    let lvl = `${side} $${fmtPrice(lo)}–${fmtPrice(hi)}`;
    if (dist !== null && dist !== undefined && isFinite(dist)) {
      lvl += `（距 ${dist.toFixed(1)}%）`;
    }
    parts.push(lvl);
  }
  if (parts.length === 0) return "";
  let line = parts.join("｜");
  if (s.market === "US" && (s.session === "PRE" || s.session === "POST" || s.session === "ON")) {
    line += "（按昨日正常盘）";
  }
  return line;
}

/** 通知标题和正文。 */
export function notifyText(s: Signal): { title: string; body: string } {
  const icon = s.pattern === "wick" ? "⚡" : s.direction > 0 ? "🟢" : "🔴";
  const kind = s.kind === "upgrade" ? `升级 ${s.level}` : s.level;
  const title = `${icon} ${displayName(s.symbol)} ${patternName(s)}｜${kind}`;
  const tags = (s.tags ?? []).map((t) => TAG_LABELS[t]).filter(Boolean);
  const body = `${fmtPct(movePct(s))}  现价 ${fmtPrice(s.price)}` + (tags.length ? `  ${tags.join(" · ")}` : "");
  return { title, body };
}

export function shouldNotify(s: Signal, n: { enabled: boolean; minLevel: string; upgrades: boolean }): boolean {
  if (!n.enabled) return false;
  if (s.kind !== "open" && !(s.kind === "upgrade" && n.upgrades)) return false;
  return (LEVEL_RANK[s.level] ?? 1) >= (LEVEL_RANK[n.minLevel] ?? 1);
}

/** 行情条插播的快讯：最近 minutes 分钟内的首发和升级，最新的在前，最多 n 条。 */
export function recentNews<T extends Pick<Signal, "ts" | "kind" | "seq">>(signals: T[], nowSec: number, minutes = 60, n = 4): T[] {
  return signals
    .filter((s) => (s.kind === "open" || s.kind === "upgrade") && nowSec - s.ts <= minutes * 60)
    .sort((a, b) => b.ts - a.ts || b.seq - a.seq)
    .slice(0, n);
}

export interface DaySummary {
  opens: number; // 首发次数（每段行情算一次）
  up: number;
  down: number;
  l3: number; // 到过 L3 的行情段数
  top: { symbol: string; n: number } | null; // 首发最多的标的
}

/** 信号页顶部的当日概览：startSec 之后的首发和升级。 */
export function daySummary<T extends Pick<Signal, "ts" | "kind" | "symbol" | "direction" | "level" | "episode_id">>(signals: T[], startSec: number): DaySummary {
  let up = 0;
  let down = 0;
  const hot = new Set<string>();
  const per: Record<string, number> = {};
  for (const s of signals) {
    if (s.ts < startSec) continue;
    if (s.kind === "open") {
      if (s.direction > 0) up++;
      else down++;
      per[s.symbol] = (per[s.symbol] ?? 0) + 1;
    }
    if ((s.kind === "open" || s.kind === "upgrade") && s.level === "L3") hot.add(s.episode_id);
  }
  let top: DaySummary["top"] = null;
  for (const [symbol, n] of Object.entries(per)) if (!top || n > top.n) top = { symbol, n };
  return { opens: up + down, up, down, l3: hot.size, top };
}
