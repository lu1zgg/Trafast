<script lang="ts">
  // 屏幕顶部的行情条：单独的小窗，固定在当前屏幕顶部正中（位置由 Rust 端在显示时摆好），
  // 内容和主窗口工具栏里的行情条一样匀速滚动。每 5 秒拉一次 /quotes，每 30 秒拉一次最近信号做快讯。
  import { onDestroy, onMount } from "svelte";
  import { ApiClient } from "../lib/api";
  import { SETTINGS_KEY, TICKER_SPEED, loadSettings, type Settings } from "../lib/config";
  import { recentNews } from "../lib/format";
  import { getKey, inTauri } from "../lib/secrets";
  import type { Quote, Signal } from "../lib/types";
  import TickerCrawl from "./TickerCrawl.svelte";

  let settings = $state<Settings>(loadSettings());
  let quotes = $state<Quote[]>([]);
  let signals = $state<Signal[]>([]);
  let err = $state("");
  let client: ApiClient | null = null;
  let timer: ReturnType<typeof setInterval> | undefined;
  let n = 0;

  const shown = $derived(
    (settings.ticker.symbols.length ? quotes.filter((q) => settings.ticker.symbols.includes(q.symbol)) : quotes).filter((q) => q.price !== null),
  );
  const news = $derived(settings.ticker.news ? recentNews(signals, Math.floor(Date.now() / 1000)) : []);

  async function setup() {
    client = null;
    err = "";
    const key = settings.server ? await getKey(settings.server) : null;
    if (!settings.server || !key) {
      err = "先在主窗口「设置」里连接服务器";
      return;
    }
    client = new ApiClient(settings.server, key);
    n = 0;
    await tick();
  }

  async function tick() {
    if (!client) return;
    try {
      const wantNews = settings.ticker.news && n++ % 6 === 0;
      const [r, s] = await Promise.all([
        client.quotes(),
        wantNews ? client.signals({ since: Math.floor(Date.now() / 1000) - 3600, limit: 200 }) : Promise.resolve(null),
      ]);
      quotes = r.items;
      if (s) signals = s.items;
      err = "";
    } catch (e) {
      err = (e as Error).message;
    }
  }

  async function applyOnTop() {
    if (!inTauri()) return;
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    await getCurrentWindow().setAlwaysOnTop(settings.ticker.onTop);
  }

  // 长度和宽度由设置决定（Rust 端改窗口尺寸并重新居中）；字号按宽度（上下）等比放大
  let lastSize = "";
  async function applyWidth() {
    const { width, height } = settings.ticker;
    if (!inTauri() || `${width}x${height}` === lastSize) return;
    lastSize = `${width}x${height}`;
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("resize_ticker", { width, height });
  }
  const fontPx = $derived(Math.round(12.5 * (settings.ticker.height / 34) * 10) / 10);

  function onStorage(e: StorageEvent) {
    if (e.key !== SETTINGS_KEY) return;
    const before = settings.server;
    settings = loadSettings();
    void applyOnTop();
    void applyWidth();
    if (settings.server !== before) void setup();
  }

  async function hide() {
    if (!inTauri()) return;
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("hide_ticker"); // 经过 Rust，主窗口报头上的开关才会跟着变
  }

  async function openMain(symbol: string) {
    if (!inTauri()) return;
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("show_main_symbol", { symbol });
  }

  onMount(() => {
    document.documentElement.classList.add("ticker-mode");
    window.addEventListener("storage", onStorage);
    void setup();
    void applyOnTop();
    void applyWidth();
    timer = setInterval(tick, 5000);
  });

  onDestroy(() => {
    clearInterval(timer);
    window.removeEventListener("storage", onStorage);
  });
</script>

<div class="bar" style="--tk-size: {fontPx}px">
  <TickerCrawl quotes={shown} {news} speed={TICKER_SPEED[settings.ticker.speed] ?? 52} message={err} onpick={openMain} />
  <button class="x" onclick={hide} title="隐藏行情条" aria-label="隐藏行情条">
    <svg width="10" height="10" viewBox="0 0 10 10" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M2 2l6 6M8 2 2 8" /></svg>
  </button>
</div>

<style>
  :global(html.ticker-mode),
  :global(html.ticker-mode body) {
    background: transparent;
    overflow: hidden;
  }
  /* 和主窗口一样的深色电视条；窗口本身透明，圆角和细边在这里画 */
  .bar {
    position: relative;
    display: flex;
    align-items: stretch;
    height: 100vh;
    border-radius: 4px;
    background: var(--band);
    border: 1px solid rgba(255, 255, 255, 0.1);
    overflow: hidden;
    user-select: none;
  }
  .bar > :global(.ticker) {
    flex: 1;
    min-width: 0;
  }
  /* 悬停时盖在时钟上 */
  .x {
    position: absolute;
    right: 0;
    top: 0;
    bottom: 0;
    width: 30px;
    padding: 0;
    display: grid;
    place-items: center;
    border: none;
    border-radius: 0;
    background: var(--band-2);
    color: var(--band-muted);
    opacity: 0;
    transition: opacity 0.15s;
  }
  .x:hover:not(:disabled) {
    background: var(--band-red);
    color: #fff;
  }
  .bar:hover .x {
    opacity: 1;
  }
</style>
