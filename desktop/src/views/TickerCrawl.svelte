<script lang="ts">
  // 滚动行情条：像电视财经频道的跑马灯一样匀速向左滚动，首尾相接不断开。深色电视条，浅色 / 深色模式都一样。
  // 内容 = 最近的异动快讯 + 各标的现价和当日涨跌。鼠标放上去暂停，点一下打开该标的。
  import { onDestroy, onMount } from "svelte";
  import { displayName, fmtPct, fmtPrice, movePct, patternName } from "../lib/format";
  import type { Quote, Signal } from "../lib/types";

  let {
    quotes,
    news = [],
    speed = 50,
    message = "",
    onpick,
  }: {
    quotes: Quote[];
    news?: Signal[];
    speed?: number; // 像素 / 秒
    message?: string; // 有内容时不滚动，只显示这句话
    onpick?: (symbol: string) => void;
  } = $props();

  let viewW = $state(0);
  let copyW = $state(0);
  let now = $state(Date.now());
  let clock: ReturnType<typeof setInterval> | undefined;

  // 一份内容不够铺满时多复制几份，保证滚动时右边不会空出来
  const reps = $derived(copyW > 0 ? Math.max(1, Math.ceil(viewW / copyW)) + 1 : 2);
  const dur = $derived(copyW > 0 ? Math.max(8, copyW / Math.max(10, speed)) : 60);

  let prev: Record<string, number> = {};
  let dirs = $state<Record<string, number>>({});
  $effect(() => {
    const d: Record<string, number> = {};
    for (const q of quotes) {
      const p = prev[q.symbol];
      if (q.price !== null && p !== undefined && q.price !== p) d[q.symbol] = q.price > p ? 1 : -1;
      if (q.price !== null) prev[q.symbol] = q.price;
    }
    dirs = d;
  });

  const hhmm = $derived(new Date(now).toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" }));

  onMount(() => {
    clock = setInterval(() => (now = Date.now()), 1000);
  });
  onDestroy(() => clearInterval(clock));
</script>

{#snippet content()}
  {#each news as s (s.seq)}
    <button class="it news" onclick={() => onpick?.(s.symbol)}>
      <span class="flag">快讯</span>
      <b>{displayName(s.symbol)}</b>
      <span class="what">{patternName(s)}</span>
      <span class="mono" class:u={s.direction > 0} class:d={s.direction < 0}>{fmtPct(movePct(s))}</span>
      <span class="lv {s.level}">{s.level}</span>
    </button>
  {/each}
  {#each quotes as q (q.symbol)}
    {@const chg = q.day_chg ?? 0}
    <button class="it" onclick={() => onpick?.(q.symbol)}>
      <b>{displayName(q.symbol)}</b>
      {#key q.price}
        <span class="mono px" class:fu={dirs[q.symbol] === 1} class:fd={dirs[q.symbol] === -1}>{fmtPrice(q.price)}</span>
      {/key}
      <span class="mono chg" class:u={chg > 0} class:d={chg < 0}>{chg > 0 ? "▲" : chg < 0 ? "▼" : ""}{fmtPct(q.day_chg, 2, true)}</span>
    </button>
  {/each}
{/snippet}

<div class="ticker">
  <span class="live"><i></i>实时</span>
  <div class="crawl" bind:clientWidth={viewW}>
    {#if message}
      <span class="msg">{message}</span>
    {:else if quotes.length + news.length === 0}
      <span class="msg">等待行情…</span>
    {:else}
      <div class="track" style="--shift: {copyW}px; animation-duration: {dur}s">
        <div class="copy" bind:clientWidth={copyW}>{@render content()}</div>
        {#each Array(reps - 1) as _, i (i)}
          <div class="copy" aria-hidden="true">{@render content()}</div>
        {/each}
      </div>
    {/if}
  </div>
  <span class="clock mono">{hhmm}</span>
</div>

<style>
  .ticker {
    display: flex;
    align-items: stretch;
    height: 100%;
    min-width: 0;
    background: var(--band);
    color: var(--band-text);
    font-family: var(--sans);
    font-size: var(--tk-size, 12.5px); /* 屏幕顶部那条调粗时整体放大 */
  }
  .live {
    flex: none;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 0 0.88em 0 0.8em;
    font-size: 0.92em;
    font-weight: 700;
    letter-spacing: 0.14em;
    color: #fff;
    background: var(--band-red);
  }
  .live i {
    width: 0.5em;
    height: 0.5em;
    border-radius: 50%;
    background: #fff;
    animation: pulse 1.6s ease-in-out infinite;
  }
  @keyframes pulse {
    50% {
      opacity: 0.25;
    }
  }
  .crawl {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    display: flex;
    align-items: center;
    -webkit-mask-image: linear-gradient(90deg, transparent 0, #000 14px, #000 calc(100% - 24px), transparent 100%);
    mask-image: linear-gradient(90deg, transparent 0, #000 14px, #000 calc(100% - 24px), transparent 100%);
  }
  .track {
    display: flex;
    width: max-content;
    animation: crawl linear infinite;
    will-change: transform;
  }
  .crawl:hover .track {
    animation-play-state: paused;
  }
  @keyframes crawl {
    to {
      transform: translateX(calc(-1 * var(--shift)));
    }
  }
  .copy {
    display: flex;
    align-items: center;
    flex: none;
  }
  .it {
    all: unset;
    display: inline-flex;
    align-items: baseline;
    gap: 7px;
    padding: 0.24em 1.44em 0.24em 1.12em;
    white-space: nowrap;
    font-size: 1em;
    position: relative;
    cursor: default;
  }
  /* 条目之间的黄铜小菱形 */
  .it::after {
    content: "";
    position: absolute;
    right: -2px;
    top: 50%;
    width: 4px;
    height: 4px;
    margin-top: -2px;
    transform: rotate(45deg);
    background: var(--band-amber);
    opacity: 0.8;
  }
  .it:hover {
    background: rgba(255, 255, 255, 0.07);
  }
  .it b {
    font-weight: 600;
    letter-spacing: 0.03em;
    color: #fff;
  }
  .mono {
    font-family: var(--mono);
    font-variant-numeric: tabular-nums;
    font-size: inherit; /* 不用全局 .mono 的固定字号，跟着行情条粗细缩放 */
  }
  .px {
    color: color-mix(in srgb, var(--band-text) 82%, transparent);
    padding: 0 2px;
  }
  .chg {
    font-size: 0.96em;
  }
  .u {
    color: var(--band-up);
  }
  .d {
    color: var(--band-down);
  }
  .news .flag {
    align-self: center;
    font-size: 0.84em;
    font-weight: 700;
    letter-spacing: 0.06em;
    line-height: 1.5;
    padding: 0 0.45em;
    color: #111;
    background: var(--band-amber);
  }
  .news .what {
    color: var(--band-text);
  }
  .lv {
    font-family: var(--mono);
    font-size: 0.84em;
    font-weight: 600;
    color: var(--band-muted);
  }
  .lv.L3 {
    color: var(--band-down);
  }
  .lv.L2 {
    color: var(--band-amber);
  }
  .fu {
    animation: fu 1.2s ease-out;
  }
  .fd {
    animation: fd 1.2s ease-out;
  }
  @keyframes fu {
    from {
      background: color-mix(in srgb, var(--band-up) 45%, transparent);
      color: #fff;
    }
  }
  @keyframes fd {
    from {
      background: color-mix(in srgb, var(--band-down) 45%, transparent);
      color: #fff;
    }
  }
  .msg {
    color: var(--band-muted);
    font-size: 0.96em;
    padding-left: 12px;
  }
  .clock {
    flex: none;
    display: inline-flex;
    align-items: center;
    padding: 0 0.9em;
    font-size: 0.96em;
    font-weight: 500;
    letter-spacing: 0.04em;
    color: var(--band-amber);
    background: var(--band-2);
    border-left: 1px solid rgba(255, 255, 255, 0.06);
  }
  @media (prefers-reduced-motion: reduce) {
    .track {
      animation-duration: 0s !important;
    }
  }
</style>
