<script lang="ts">
  import { onDestroy, onMount } from "svelte";
  import { app } from "./lib/state.svelte";
  import { TICKER_SPEED } from "./lib/config";
  import { recentNews } from "./lib/format";
  import { cmdtyMarket, cryptoMarket, dateline, usMarket, zoneClock, type MarketState } from "./lib/markets";
  import { inTauri } from "./lib/secrets";
  import Ticker from "./views/Ticker.svelte";
  import TickerCrawl from "./views/TickerCrawl.svelte";
  import Icon from "./views/Icon.svelte";
  import ThemeSwitch from "./views/ThemeSwitch.svelte";
  import TickerToggle from "./views/TickerToggle.svelte";
  import { applyTheme } from "./lib/theme.svelte";
  import logo from "./assets/logo.svg";
  import Feed from "./views/Feed.svelte";
  import Symbols from "./views/Symbols.svelte";
  import Detail from "./views/Detail.svelte";
  import Stats from "./views/Stats.svelte";
  import Alerts from "./views/Alerts.svelte";
  import SettingsView from "./views/Settings.svelte";

  const isTicker = location.hash === "#ticker";

  const tabs = [
    ["feed", "信号", "feed"],
    ["symbols", "标的", "symbols"],
    ["stats", "统计", "stats"],
    ["alerts", "提醒", "alerts"],
    ["settings", "设置", "settings"],
  ] as const;

  const titles: Record<string, string> = { feed: "异动信号", symbols: "标的行情", detail: "标的详情", stats: "多空统计", alerts: "提醒", settings: "设置" };

  const connText: Record<string, string> = {
    idle: "未连接",
    connecting: "连接中",
    live: "实时",
    retrying: "重连中",
    stopped: "已断开",
    error: "连接失败",
  };

  // 侧栏底部的世界时钟
  const cities = [
    ["纽约", "America/New_York"],
    ["伦敦", "Europe/London"],
    ["北京", "Asia/Shanghai"],
  ] as const;

  let nowMs = $state(Date.now());
  const nowSec = $derived(Math.floor(nowMs / 1000));
  let clock: ReturnType<typeof setInterval> | undefined;

  // 行情条：设置里勾了标的就只显示这些，否则显示全部（按服务器的标的顺序）
  const tickerQuotes = $derived.by(() => {
    const pick = app.settings.ticker.symbols;
    const order = app.symbols.length ? app.symbols.map((s) => s.symbol) : Object.keys(app.quotes);
    return order
      .filter((s) => !pick.length || pick.includes(s))
      .map((s) => app.quotes[s])
      .filter((q) => q && q.price !== null);
  });
  const news = $derived(app.settings.ticker.news ? recentNews(app.signals, nowSec) : []);
  const tickerMsg = $derived(!app.client ? "未连接服务器" : "");

  const host = $derived(app.client ? app.client.server.replace(/^https?:\/\//, "") : "");

  const markets = $derived<[string, MarketState][]>([
    ["美股", usMarket(nowMs)],
    ["大宗商品", cmdtyMarket(nowMs)],
    ["加密", cryptoMarket()],
  ]);

  // 设置里的外观一变就切（主窗口自己改的不会收到 storage 事件）
  $effect(() => {
    if (!isTicker) applyTheme(app.settings.theme);
  });

  let unlisten: (() => void) | undefined;

  onMount(() => {
    if (isTicker) return;
    clock = setInterval(() => (nowMs = Date.now()), 10_000);
    void app.connect();
    // 屏幕顶部行情条上点了某个标的
    if (inTauri()) {
      void import("@tauri-apps/api/event").then(async ({ listen }) => {
        unlisten = await listen<string>("open-symbol", (e) => app.open(e.payload));
      });
    }
  });
  onDestroy(() => {
    clearInterval(clock);
    unlisten?.();
  });
</script>

{#if isTicker}
  <Ticker />
{:else}
  <div class="shell">
    <aside class="rail">
      <div class="lights" data-tauri-drag-region></div>
      <div class="brand" data-tauri-drag-region>
        <img class="logo" src={logo} alt="" />
        <div class="word">
          <b>TRAFAST</b>
          <span>MARKET MONITOR</span>
        </div>
      </div>
      <nav>
        {#each tabs as [id, label, icon]}
          <button class:active={app.view === id || (id === "symbols" && app.view === "detail")} onclick={() => (app.view = id)}>
            <Icon name={icon} size={15} />
            <span>{label}</span>
            {#if id === "feed" && app.signals.length}<span class="count">{app.signals.filter((s) => s.kind === "open" || s.kind === "upgrade").length}</span>{/if}
          </button>
        {/each}
      </nav>
      <div class="grow" data-tauri-drag-region></div>
      <div class="clocks" data-tauri-drag-region>
        {#each cities as [name, tz]}
          <div class="clk"><span>{name}</span><b>{zoneClock(nowMs, tz)}</b></div>
        {/each}
      </div>
    </aside>

    <section class="content">
      <header class="masthead" data-tauri-drag-region>
        <h1 data-tauri-drag-region>{titles[app.view]}</h1>
        <span class="dateline" data-tauri-drag-region>{dateline(nowMs)}</span>
        <TickerToggle />
        <ThemeSwitch />
      </header>
      <div class="band">
        <TickerCrawl quotes={tickerQuotes} {news} speed={TICKER_SPEED[app.settings.ticker.speed] ?? 52} message={tickerMsg} onpick={(s) => app.open(s)} />
      </div>

      {#if app.fatal}
        <div class="banner err">{app.fatal}。请到「设置」里换一个密钥。</div>
      {:else if app.conn === "error"}
        <div class="banner err">{app.connDetail} <button class="small" onclick={() => app.connect()}>重试</button></div>
      {:else if app.client && !app.monitorRunning}
        <div class="banner warn">服务器上的监控进程没有运行，暂时收不到新信号。</div>
      {/if}

      <main>
        {#if app.view === "feed"}<Feed />
        {:else if app.view === "symbols"}<Symbols />
        {:else if app.view === "detail"}<Detail />
        {:else if app.view === "stats"}<Stats />
        {:else if app.view === "alerts"}<Alerts />
        {:else}<SettingsView />
        {/if}
      </main>
    </section>

    <footer class="status">
      {#each markets as [name, m]}
        <span class="mk {m.phase}"><i></i>{name} <b>{m.label}</b>{#if m.next}<em>{m.next}</em>{/if}</span>
      {/each}
      <span class="grow"></span>
      <span class="conn" title={app.ping ? `密钥 ${app.ping.key.name} · 服务器 v${app.ping.version} · 规则 ${app.ping.rule_version ?? "—"}` : ""}>
        <i class="dot {app.conn}"></i>
        <b>{connText[app.conn] ?? app.conn}</b>
        {#if app.connDetail && app.conn === "retrying"}<em>{app.connDetail}</em>{/if}
        {#if host}<span>{host}</span>{/if}
        {#if app.ping}<span>{app.ping.key.scope === "write" ? "读写" : "只读"}密钥</span><span>服务器 v{app.ping.version}</span><span>规则 {app.ping.rule_version ?? "—"}</span>{/if}
      </span>
    </footer>
  </div>
{/if}

<style>
  .shell {
    display: grid;
    grid-template-columns: 192px minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) 24px;
    height: 100%;
  }

  /* ---- 侧栏：深海军蓝，黄铜点缀 ---- */
  .rail {
    display: flex;
    flex-direction: column;
    background: var(--rail);
    color: var(--rail-text);
    border-right: 1px solid var(--rail-line);
    user-select: none;
    min-height: 0;
  }
  /* Mac 上红绿灯按钮落在侧栏顶部 */
  .lights {
    height: 16px;
    flex: none;
  }
  :global(html[data-platform="mac"]) .lights {
    height: 44px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 0 16px 14px;
    padding-bottom: 14px;
    border-bottom: 1px solid color-mix(in srgb, var(--rail-brass) 45%, transparent);
  }
  .logo {
    width: 28px;
    height: 28px;
    border-radius: 6px;
    flex: none;
  }
  .word {
    display: flex;
    flex-direction: column;
    line-height: 1.1;
  }
  .word b {
    font-family: var(--serif);
    font-size: 16px;
    font-weight: 600;
    letter-spacing: 0.16em;
    color: #f4efe4;
  }
  .word span {
    margin-top: 3px;
    font-size: 8.5px;
    font-weight: 600;
    letter-spacing: 0.24em;
    color: var(--rail-brass);
  }
  nav {
    display: flex;
    flex-direction: column;
    padding: 0 8px;
    gap: 1px;
  }
  nav button {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    height: 32px;
    padding: 0 10px;
    border: none;
    border-radius: 2px;
    background: transparent;
    color: var(--rail-muted);
    font-size: 13px;
    font-weight: 500;
    text-align: left;
    box-shadow: inset 2px 0 0 transparent;
  }
  nav button :global(svg) {
    flex: none;
    opacity: 0.85;
  }
  nav button:hover:not(.active) {
    background: rgba(255, 255, 255, 0.04);
    color: var(--rail-text);
    border-color: transparent;
  }
  nav button.active {
    background: rgba(255, 255, 255, 0.07);
    color: #fff;
    font-weight: 600;
    box-shadow: inset 2px 0 0 var(--rail-brass);
  }
  nav button.active :global(svg) {
    color: var(--rail-brass);
    opacity: 1;
  }
  .count {
    margin-left: auto;
    font-family: var(--mono);
    font-size: 11px;
    font-weight: 500;
    color: var(--rail-muted);
  }
  .clocks {
    margin: 0 16px 12px;
    padding-top: 10px;
    border-top: 1px solid var(--rail-line);
  }
  .clk {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    padding: 3px 0;
    font-size: 11.5px;
    color: var(--rail-muted);
  }
  .clk b {
    font-family: var(--mono);
    font-weight: 500;
    font-size: 13px;
    color: var(--rail-text);
    letter-spacing: 0.02em;
  }

  /* ---- 报头 + 电视行情条 ---- */
  .content {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }
  .masthead {
    flex: none;
    height: 50px;
    display: flex;
    align-items: flex-end;
    gap: 14px;
    margin: 0 20px;
    padding-bottom: 8px;
    border-bottom: 3px double var(--head-rule);
    user-select: none;
  }
  h1 {
    margin: 0;
    font-size: 22px;
    line-height: 1;
    font-weight: 600;
    letter-spacing: 0.02em;
    white-space: nowrap;
  }
  .masthead :global(.theme),
  .masthead :global(.pop) {
    margin-bottom: -3px;
  }
  .dateline {
    margin-left: auto;
    font-family: var(--serif);
    font-size: 12.5px;
    color: var(--muted);
    white-space: nowrap;
  }
  .band {
    flex: none;
    height: 30px;
    margin: 10px 20px 0;
    background: var(--band);
    color: var(--band-text);
    box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.06);
    overflow: hidden;
  }

  .banner {
    margin: 10px 20px 0;
    padding: 7px 12px;
    border-left: 3px solid currentColor;
    background: color-mix(in srgb, currentColor 8%, transparent);
  }
  .banner.warn {
    color: var(--warn);
  }
  main {
    flex: 1;
    overflow: auto;
    padding: 14px 20px 18px;
    min-height: 0;
  }

  /* ---- 底部状态栏：各市场开收盘 + 连接 ---- */
  .status {
    grid-column: 1 / -1;
    display: flex;
    align-items: center;
    gap: 18px;
    padding: 0 14px;
    background: var(--rail);
    color: var(--rail-muted);
    border-top: 1px solid var(--rail-line);
    font-size: 11px;
    white-space: nowrap;
    overflow: hidden;
    user-select: none;
  }
  .status b {
    font-weight: 600;
    color: var(--rail-text);
  }
  .status em {
    font-style: normal;
    font-family: var(--mono);
    font-size: 10.5px;
    margin-left: 6px;
    color: var(--rail-brass);
  }
  .mk {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .mk i,
  .dot {
    width: 6px;
    height: 6px;
    flex: none;
    background: var(--rail-muted);
  }
  .mk.open i {
    background: var(--band-up);
  }
  .mk.ext i {
    background: var(--band-amber);
  }
  .mk.closed i {
    background: #4a5566;
  }
  .conn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
    overflow: hidden;
  }
  .conn span {
    padding-left: 6px;
    border-left: 1px solid var(--rail-line);
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .dot.live {
    background: var(--band-up);
    box-shadow: 0 0 6px var(--band-up);
  }
  .dot.retrying,
  .dot.connecting {
    background: var(--band-amber);
  }
  .dot.error,
  .dot.stopped {
    background: var(--band-down);
  }
</style>
