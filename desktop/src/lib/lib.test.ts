import { describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError, SignalStream, type StreamDiagnose } from "./api";
import { DEFAULT_SETTINGS, looksLikeKey, loadSettings, normalizeServer, resolveTheme, wsUrl } from "./config";
import { PATTERN_LABELS, PATTERN_NAMES, daySummary, displayName, fmtPct, movePct, notifyText, patternName, recentNews, shouldNotify, trendContextLine } from "./format";
import { cmdtyMarket, usMarket, zoneClock } from "./markets";
import type { Signal } from "./types";

describe("normalizeServer", () => {
  it("adds https and strips trailing slash and /api/v1", () => {
    expect(normalizeServer("mm.example.com/")).toBe("https://mm.example.com");
    expect(normalizeServer(" https://mm.example.com/api/v1/ ")).toBe("https://mm.example.com");
    expect(normalizeServer("https://example.com:8443/mm")).toBe("https://example.com:8443/mm");
  });
  it("allows http only for local addresses", () => {
    expect(normalizeServer("http://127.0.0.1:8787")).toBe("http://127.0.0.1:8787");
    expect(normalizeServer("http://localhost:8787")).toBe("http://localhost:8787");
    expect(() => normalizeServer("http://mm.example.com")).toThrow(/HTTPS/);
    expect(() => normalizeServer("ftp://x")).toThrow();
    expect(() => normalizeServer("")).toThrow();
    expect(() => normalizeServer("https://u:p@x.com")).toThrow();
  });
  it("builds the ws url", () => {
    expect(wsUrl("https://a.com")).toBe("wss://a.com/api/v1/stream");
    expect(wsUrl("http://127.0.0.1:8787")).toBe("ws://127.0.0.1:8787/api/v1/stream");
  });
  it("checks key shape and has no default server", () => {
    expect(looksLikeKey("tfk_" + "a".repeat(43))).toBe(true);
    expect(looksLikeKey("abc")).toBe(false);
    expect(DEFAULT_SETTINGS.server).toBe("");
    expect(loadSettings({ getItem: () => "{bad json" }).server).toBe("");
    expect(loadSettings({ getItem: () => JSON.stringify({ server: "https://x", notify: { minLevel: "L2" } }) }).notify).toMatchObject({
      minLevel: "L2",
      enabled: true,
    });
  });
});

const sig = (o: Partial<Signal> = {}): Signal => ({
  seq: 1, id: "e:1", ts: 1_700_000_000, kind: "open", symbol: "NVDA.US", market: "US", session: "REG", direction: 1,
  level: "L2", pattern: "breakout", tags: ["big_buy"], price: 140, anchor: 137, move: Math.log(140 / 137), k: 5,
  score: null, episode_id: "e", rule_version: "v4.2", ...o,
});

describe("format", () => {
  it("names and percentages", () => {
    expect(displayName("NVDA.US")).toBe("NVDA");
    expect(displayName("BTCUSDT")).toBe("BTC");
    expect(movePct(sig())).toBeCloseTo((140 / 137 - 1) * 100, 6);
    expect(movePct(sig({ direction: -1, price: 130, anchor: 137, move: Math.log(137 / 130) }))).toBeCloseTo((130 / 137 - 1) * 100, 6);
    expect(fmtPct(0.0123, 2, true)).toBe("+1.23%");
    const t = notifyText(sig());
    expect(t.title).toContain("NVDA 盘整突破");
    expect(t.body).toContain("大单买入");
  });
  it("notification filter", () => {
    const n = { enabled: true, minLevel: "L2", upgrades: false };
    expect(shouldNotify(sig(), n)).toBe(true);
    expect(shouldNotify(sig({ level: "L1" }), n)).toBe(false);
    expect(shouldNotify(sig({ kind: "upgrade" }), n)).toBe(false);
    expect(shouldNotify(sig({ kind: "upgrade" }), { ...n, upgrades: true })).toBe(true);
    expect(shouldNotify(sig({ kind: "extend" }), { ...n, upgrades: true })).toBe(false);
    expect(shouldNotify(sig(), { ...n, enabled: false })).toBe(false);
  });
  it("renders trading trend context line matching server render.py", () => {
    // 无 trend_1h（预热中 / 旧信号）：不显示
    expect(trendContextLine(sig())).toBe("");
    // 逆势反抽 + 压力区
    expect(
      trendContextLine(
        sig({
          market: "CRYPTO",
          session: "CWD",
          direction: 1,
          reason: { trend_1h: -1, trend_4h: -1, trend_active: -1, ctx_lvl_lo: 12.3, ctx_lvl_hi: 12.45, ctx_lvl_dist: 0.57 },
        }),
      ),
    ).toBe("📉 1h 下跌趋势中的反抽｜上方压力 $12.30–12.45（距 0.6%）");
    // 逆势回落 + 支撑区 + 4h 反向
    expect(
      trendContextLine(
        sig({
          market: "CRYPTO",
          session: "CWD",
          direction: -1,
          reason: { trend_1h: 1, trend_4h: -1, trend_active: 0, ctx_lvl_lo: 59000, ctx_lvl_hi: 59200, ctx_lvl_dist: 1.3 },
        }),
      ),
    ).toBe("📈 1h 上涨趋势中的回落（4h 向下）｜下方支撑 $59,000.00–59,200.00（距 1.3%）");
    // 顺势上涨
    expect(
      trendContextLine(
        sig({
          market: "US",
          session: "REG",
          direction: 1,
          reason: { trend_1h: 1, trend_4h: 1, ctx_lvl_lo: 145, ctx_lvl_hi: 146, ctx_lvl_dist: 0.9 },
        }),
      ),
    ).toBe("📈 顺 1h 上涨趋势｜上方压力 $145.00–146.00（距 0.9%）");
    // 1h 趋势不明：有关键位只写关键位，无关键位不加行
    expect(
      trendContextLine(
        sig({
          market: "CRYPTO",
          session: "CWD",
          direction: 1,
          reason: { trend_1h: 0, trend_4h: 1, ctx_lvl_lo: 12.3, ctx_lvl_hi: 12.45, ctx_lvl_dist: 0.6 },
        }),
      ),
    ).toBe("上方压力 $12.30–12.45（距 0.6%）");
    expect(trendContextLine(sig({ market: "CRYPTO", session: "CWD", direction: 1, reason: { trend_1h: 0, trend_4h: 1 } }))).toBe("");
    // 美股盘前 / 盘后 / 夜盘加（按昨日正常盘）
    for (const session of ["PRE", "POST", "ON"]) {
      expect(
        trendContextLine(
          sig({
            market: "US",
            session,
            direction: -1,
            reason: { trend_1h: 1, trend_4h: 1, ctx_lvl_lo: 130, ctx_lvl_hi: 131, ctx_lvl_dist: 1.2 },
          }),
        ),
      ).toBe("📈 1h 上涨趋势中的回落｜下方支撑 $130.00–131.00（距 1.2%）（按昨日正常盘）");
    }
    // 顺/逆势标签进通知正文
    expect(notifyText(sig({ tags: ["counter_trend", "vol"] })).body).toContain("逆势 · 放量");
    expect(notifyText(sig({ tags: ["with_trend"] })).body).toContain("顺势");
  });
  it("supports wick pattern labels, directional names, and notifications", () => {
    expect(PATTERN_LABELS.wick).toBe("插针");
    expect(PATTERN_NAMES.wick).toEqual(["向上插针", "向下插针"]);
    const downWick = sig({
      symbol: "BTCUSDT",
      market: "CRYPTO",
      session: "CWD",
      direction: -1,
      level: "L2",
      pattern: "wick",
      tags: ["with_trend"],
      price: 59880,
      anchor: 60000,
      move: Math.abs(Math.log(59148 / 60000)),
      k: 3,
      reason: { wick_extreme: 59148, wick_retrace: 0.8592, trend_1h: -1, trend_4h: -1, ctx_lvl_lo: 59000, ctx_lvl_hi: 59200, ctx_lvl_dist: 1.1 },
    });
    expect(patternName(downWick)).toBe("向下插针");
    expect(patternName({ pattern: "wick", direction: 1 })).toBe("向上插针");
    expect(movePct(downWick)).toBeCloseTo(-1.42, 2);
    const nt = notifyText(downWick);
    expect(nt.title).toBe("⚡ BTC 向下插针｜L2");
    expect(nt.body).toContain("-1.42%");
    expect(nt.body).toContain("顺势");
    expect(trendContextLine(downWick)).toBe("📉 顺 1h 下跌趋势｜下方支撑 $59,000.00–59,200.00（距 1.1%）");
  });
});

describe("ApiClient", () => {
  it("sends bearer key and maps errors", async () => {
    const calls: [string, RequestInit][] = [];
    const f = vi.fn(async (url: string, init: RequestInit) => {
      calls.push([url, init]);
      if (url.includes("/ping")) return new Response(JSON.stringify({ api: 1 }), { status: 200 });
      return new Response(JSON.stringify({ error: "API 密钥无效或已吊销" }), { status: 401 });
    });
    const c = new ApiClient("https://a.com", "tfk_x", f as unknown as typeof fetch);
    await c.ping();
    expect(calls[0][0]).toBe("https://a.com/api/v1/ping");
    expect((calls[0][1].headers as Record<string, string>).Authorization).toBe("Bearer tfk_x");
    await expect(c.signals({ after: 5, symbol: "NVDA" })).rejects.toMatchObject({ status: 401 });
    expect(calls[1][0]).toBe("https://a.com/api/v1/signals?after=5&symbol=NVDA");
  });
  it("reports network failures as status 0", async () => {
    const c = new ApiClient("https://a.com", "k", (async () => {
      throw new TypeError("failed");
    }) as unknown as typeof fetch);
    const e = await c.ping().catch((x) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect(e.status).toBe(0);
  });
  it("pages through history", async () => {
    const pages = [
      { items: [{ seq: 1 }, { seq: 2 }], next: 2 },
      { items: [{ seq: 3 }], next: 3 },
    ];
    let i = 0;
    const f = async () => new Response(JSON.stringify(pages[i++]), { status: 200 });
    const c = new ApiClient("https://a.com", "k", f as unknown as typeof fetch);
    const r = await c.history(0, 10, 2);
    expect(r.items.map((x) => x.seq)).toEqual([1, 2, 3]);
    expect(r.next).toBe(3);
  });
});

class FakeWs {
  static all: FakeWs[] = [];
  readyState = 1;
  sent: string[] = [];
  onopen: ((ev: any) => void) | null = null;
  onmessage: ((ev: { data: any }) => void) | null = null;
  onclose: ((ev: { code: number; reason: string }) => void) | null = null;
  onerror: ((ev: any) => void) | null = null;
  constructor(public url: string) {
    FakeWs.all.push(this);
  }
  send(d: string) {
    this.sent.push(d);
  }
  close() {}
  emit(m: unknown) {
    this.onmessage?.({ data: JSON.stringify(m) });
  }
}

describe("SignalStream", () => {
  it("auths with the key, resumes after a drop and stops on revoked key", () => {
    FakeWs.all = [];
    const got: number[] = [];
    const states: string[] = [];
    let fatal = "";
    const timeouts: (() => void)[] = [];
    const timers = {
      setTimeout: ((fn: () => void) => (timeouts.push(fn), 1)) as unknown as typeof setTimeout,
      clearTimeout: (() => {}) as unknown as typeof clearTimeout,
      setInterval: (() => 1) as unknown as typeof setInterval,
      clearInterval: (() => {}) as unknown as typeof clearInterval,
    };
    const s = new SignalStream(
      "https://a.com",
      "tfk_k",
      { onSignal: (x) => got.push(x.seq), onState: (st) => states.push(st), onFatal: (m) => (fatal = m) },
      null,
      (u) => new FakeWs(u),
      timers,
    );
    s.start();
    const w1 = FakeWs.all[0];
    expect(w1.url).toBe("wss://a.com/api/v1/stream");
    w1.onopen?.({});
    expect(JSON.parse(w1.sent[0])).toEqual({ type: "auth", key: "tfk_k" });
    w1.emit({ type: "hello", after: 10 });
    w1.emit({ type: "signal", seq: 11, data: sig({ seq: 0 }) });
    w1.emit({ type: "signal", seq: 11, data: sig() }); // 重复的不算
    expect(got).toEqual([11]);
    w1.onclose?.({ code: 1006, reason: "" });
    expect(states[states.length - 1]).toBe("retrying");
    timeouts.shift()!();
    const w2 = FakeWs.all[1];
    w2.onopen?.({});
    expect(JSON.parse(w2.sent[0])).toEqual({ type: "auth", key: "tfk_k", after: 11 });
    w2.onclose?.({ code: 4403, reason: "key revoked" });
    expect(fatal).toContain("吊销");
    expect(timeouts.length).toBe(0);
    expect(states[states.length - 1]).toBe("stopped");
  });

  function mkStream() {
    FakeWs.all = [];
    const states: string[] = [];
    const diagnoses: StreamDiagnose[] = [];
    let fatal = "";
    const timeouts: (() => void)[] = [];
    const timers = {
      setTimeout: ((fn: () => void) => (timeouts.push(fn), 1)) as unknown as typeof setTimeout,
      clearTimeout: (() => {}) as unknown as typeof clearTimeout,
      setInterval: (() => 1) as unknown as typeof setInterval,
      clearInterval: (() => {}) as unknown as typeof clearInterval,
    };
    const stream = new SignalStream(
      "https://a.com",
      "tfk_k",
      {
        onSignal: () => {},
        onState: (st) => states.push(st),
        onFatal: (m) => (fatal = m),
        onDiagnose: (k) => diagnoses.push(k),
      },
      null,
      (u) => new FakeWs(u),
      timers,
    );
    stream.start();
    return { stream, states, diagnoses, getFatal: () => fatal, timeouts };
  }

  it("diagnoses ws_blocked after 3 consecutive 1006 closes without onopen and keeps retrying", () => {
    const { states, diagnoses, timeouts } = mkStream();
    for (let i = 0; i < 2; i++) {
      FakeWs.all[i].onclose?.({ code: 1006, reason: "" });
      expect(diagnoses).toEqual([]);
      expect(states[states.length - 1]).toBe("retrying");
      timeouts.shift()!();
    }
    FakeWs.all[2].onclose?.({ code: 1006, reason: "" });
    expect(diagnoses).toEqual(["ws_blocked"]);
    expect(states[states.length - 1]).toBe("retrying");
    expect(timeouts.length).toBe(1);
  });

  it("resets handshake failure count on hello after 2 failures without triggering diagnosis", () => {
    const { diagnoses, timeouts } = mkStream();
    for (let i = 0; i < 2; i++) {
      FakeWs.all[i].onclose?.({ code: 1006, reason: "" });
      timeouts.shift()!();
    }
    const w3 = FakeWs.all[2];
    w3.onopen?.({});
    w3.emit({ type: "hello", after: 1 });
    expect(diagnoses).toEqual([]);
    // 之后断线再连续 2 次无 onopen + 1006 也不应触发（说明计数已清零）
    w3.onclose?.({ code: 1006, reason: "" });
    timeouts.shift()!();
    FakeWs.all[3].onclose?.({ code: 1006, reason: "" });
    timeouts.shift()!();
    FakeWs.all[4].onclose?.({ code: 1006, reason: "" });
    expect(diagnoses).toEqual([]);
  });

  it("does not count 1006 after onopen or normal close codes as handshake failures", () => {
    const { diagnoses, timeouts } = mkStream();
    for (let i = 0; i < 4; i++) {
      const w = FakeWs.all[i];
      w.onopen?.({});
      w.onclose?.({ code: 1006, reason: "" });
      timeouts.shift()!();
    }
    expect(diagnoses).toEqual([]);
    // 1000 / 1001 正常关闭也不计入握手失败
    FakeWs.all[4].onclose?.({ code: 1000, reason: "" });
    timeouts.shift()!();
    FakeWs.all[5].onclose?.({ code: 1001, reason: "" });
    expect(diagnoses).toEqual([]);
  });

  it("clears diagnosis with null once hello is received after ws_blocked", () => {
    const { states, diagnoses, timeouts } = mkStream();
    for (let i = 0; i < 3; i++) {
      FakeWs.all[i].onclose?.({ code: 1006, reason: "" });
      timeouts.shift()!();
    }
    expect(diagnoses).toEqual(["ws_blocked"]);
    const w4 = FakeWs.all[3];
    w4.onopen?.({});
    w4.emit({ type: "hello", after: 5 });
    expect(diagnoses).toEqual(["ws_blocked", null]);
    expect(states[states.length - 1]).toBe("live");
  });

  it("keeps 4401 fatal behavior unchanged", () => {
    const { states, diagnoses, getFatal, timeouts } = mkStream();
    const w1 = FakeWs.all[0];
    w1.onopen?.({});
    w1.onclose?.({ code: 4401, reason: "bad key" });
    expect(getFatal()).toContain("无效");
    expect(diagnoses).toEqual([]);
    expect(timeouts.length).toBe(0);
    expect(states[states.length - 1]).toBe("stopped");
  });
});

describe("ticker", () => {
  it("picks recent opens and upgrades, newest first", () => {
    const now = 100_000;
    const mk = (seq: number, ts: number, kind: Signal["kind"]) => ({ seq, ts, kind });
    const r = recentNews([mk(1, now - 4000, "open"), mk(2, now - 100, "extend"), mk(3, now - 200, "open"), mk(4, now - 50, "upgrade")], now);
    expect(r.map((s) => s.seq)).toEqual([4, 3]);
    expect(recentNews([mk(1, now, "open"), mk(2, now, "open"), mk(3, now, "open")], now, 60, 2)).toHaveLength(2);
  });
  it("old settings get the new ticker defaults", () => {
    const s = loadSettings({ getItem: () => JSON.stringify({ server: "https://x", ticker: { symbols: ["NVDA.US"], onTop: false } }) });
    expect(s.ticker).toEqual({ symbols: ["NVDA.US"], onTop: false, speed: "normal", news: true, width: 780, height: 34 });
  });
});

describe("markets", () => {
  // 2026-11-24 是周二（美东冬令时 UTC-5），2026-07-07 是周二（夏令时 UTC-4）
  const et = (iso: string) => Date.parse(iso);
  it("US sessions follow New York time incl. DST", () => {
    expect(usMarket(et("2026-11-24T15:42:00Z"))).toEqual({ phase: "open", label: "盘中", next: "距收盘 5:18" });
    expect(usMarket(et("2026-07-07T13:00:00Z")).label).toBe("盘前"); // 09:00 EDT
    expect(usMarket(et("2026-07-07T13:00:00Z")).next).toBe("距开盘 30 分钟");
    expect(usMarket(et("2026-11-24T21:30:00Z")).label).toBe("盘后"); // 16:30 EST
    expect(usMarket(et("2026-11-25T02:00:00Z")).label).toBe("夜盘"); // 周二 21:00 EST
    expect(usMarket(et("2026-11-28T15:00:00Z")).phase).toBe("closed"); // 周六
    expect(usMarket(et("2026-11-29T23:30:00Z")).label).toBe("休市"); // 周日 18:30 EST，夜盘 20:00 才开
    expect(usMarket(et("2026-11-30T01:30:00Z")).label).toBe("夜盘"); // 周日 20:30 EST
  });
  it("commodities: Sun 18:00 to Fri 17:00 ET with a daily break", () => {
    expect(cmdtyMarket(et("2026-11-24T15:00:00Z")).phase).toBe("open");
    expect(cmdtyMarket(et("2026-11-24T22:30:00Z")).label).toBe("日间休市"); // 17:30 EST
    expect(cmdtyMarket(et("2026-11-27T22:30:00Z")).label).toBe("休市"); // 周五 17:30
    expect(cmdtyMarket(et("2026-11-28T15:00:00Z")).phase).toBe("closed"); // 周六
    expect(cmdtyMarket(et("2026-11-29T22:00:00Z")).next).toBe("距开市 1:00"); // 周日 17:00
    expect(cmdtyMarket(et("2026-11-29T23:30:00Z")).phase).toBe("open"); // 周日 18:30
  });
  it("clocks", () => {
    expect(zoneClock(et("2026-11-24T15:42:00Z"), "America/New_York")).toBe("10:42");
    expect(zoneClock(et("2026-11-24T15:42:00Z"), "Asia/Shanghai")).toBe("23:42");
  });
});

describe("daySummary", () => {
  it("counts opens by direction, L3 episodes and the most active symbol", () => {
    const mk = (ts: number, kind: Signal["kind"], symbol: string, direction: number, level: Signal["level"], episode_id: string) => ({ ts, kind, symbol, direction, level, episode_id });
    const r = daySummary(
      [
        mk(50, "open", "A", 1, "L1", "e0"), // 太早
        mk(110, "open", "A", 1, "L1", "e1"),
        mk(120, "upgrade", "A", 1, "L3", "e1"),
        mk(130, "open", "B", -1, "L3", "e2"),
        mk(140, "open", "A", -1, "L2", "e3"),
        mk(150, "extend", "A", -1, "L3", "e3"),
      ],
      100,
    );
    expect(r).toEqual({ opens: 3, up: 1, down: 2, l3: 2, top: { symbol: "A", n: 2 } });
  });
});

describe("theme", () => {
  it("resolves system / fixed preferences", () => {
    expect(resolveTheme("system", true)).toBe("dark");
    expect(resolveTheme("system", false)).toBe("light");
    expect(resolveTheme("light", true)).toBe("light");
    expect(resolveTheme("dark", false)).toBe("dark");
  });
  it("old settings default to following the system; junk falls back", () => {
    expect(loadSettings({ getItem: () => JSON.stringify({ server: "https://x" }) }).theme).toBe("system");
    expect(loadSettings({ getItem: () => JSON.stringify({ theme: "dark" }) }).theme).toBe("dark");
    expect(loadSettings({ getItem: () => JSON.stringify({ theme: "purple" }) }).theme).toBe("system");
    expect(DEFAULT_SETTINGS.theme).toBe("system");
  });
});

describe("ticker size", () => {
  it("height is clamped", () => {
    const h = (height: unknown) => loadSettings({ getItem: () => JSON.stringify({ ticker: { height } }) }).ticker.height;
    expect(h(48)).toBe(48);
    expect(h(5)).toBe(24);
    expect(h(500)).toBe(64);
    expect(h(null)).toBe(34);
  });
  it("width is clamped and survives junk", () => {
    const w = (width: unknown) => loadSettings({ getItem: () => JSON.stringify({ ticker: { width } }) }).ticker.width;
    expect(w(1000)).toBe(1000);
    expect(w(100)).toBe(480);
    expect(w(99999)).toBe(1800);
    expect(w("wide")).toBe(780);
    expect(w(1000.4)).toBe(1000);
  });
});
