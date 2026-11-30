<script lang="ts">
  import { app } from "../lib/state.svelte";
  import { onDestroy, onMount } from "svelte";
  import { KIND_LABELS, MARKET_LABELS, TAG_LABELS, daySummary, displayName, fmtPct, fmtPrice, fmtTime, movePct, patternName, trendContextLine } from "../lib/format";
  import type { Signal } from "../lib/types";
  import Icon from "./Icon.svelte";

  const EXT: Record<string, string> = { PRE: "盘前", POST: "盘后", ON: "夜盘" };
  let market = $state("");
  let dir = $state(0);
  let onlyOpen = $state(true);
  let q = $state("");
  let voted = $state<Record<string, 0 | 1>>({});
  let err = $state("");

  const rows = $derived(
    app.signals.filter(
      (s) =>
        (!market || s.market === market) &&
        (!dir || s.direction === dir) &&
        (!onlyOpen || s.kind === "open" || s.kind === "upgrade") &&
        (!q || displayName(s.symbol).includes(q.trim().toUpperCase())),
    ),
  );

  // 当日概览：本机时间今天 0 点以来
  let dayStart = $state(midnight());
  let dayTimer: ReturnType<typeof setInterval> | undefined;
  function midnight(): number {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    return Math.floor(d.getTime() / 1000);
  }
  onMount(() => (dayTimer = setInterval(() => (dayStart = midnight()), 60_000)));
  onDestroy(() => clearInterval(dayTimer));
  const day = $derived(daySummary(app.signals, dayStart));
  const bull = $derived(day.opens ? day.up / day.opens : null);

  async function vote(s: Signal, v: 0 | 1) {
    if (!app.client) return;
    err = "";
    try {
      await app.client.feedback(s.episode_id, v);
      voted = { ...voted, [s.episode_id]: v };
    } catch (e) {
      err = (e as Error).message;
    }
  }
</script>

{#if app.client}
  <section class="kpis" aria-label="今日概览">
    <div class="kpi">
      <span class="label">今日异动</span>
      <b class="fig">{day.opens}</b>
      <span class="note">次首发</span>
    </div>
    <div class="kpi wide">
      <span class="label">涨 / 跌</span>
      <b class="fig"><span class="up">{day.up}</span><span class="sep">/</span><span class="down">{day.down}</span></b>
      <div class="breadth" title="首发里上涨的占比">
        {#if bull !== null}<div class="bull" style="width: {bull * 100}%"></div>{/if}
      </div>
      <span class="note">{bull === null ? "—" : `看多 ${Math.round(bull * 100)}%`}</span>
    </div>
    <div class="kpi">
      <span class="label">L3 强信号</span>
      <b class="fig" class:hot={day.l3 > 0}>{day.l3}</b>
      <span class="note">段行情</span>
    </div>
    <div class="kpi">
      <span class="label">最活跃</span>
      {#if day.top}
        <button class="fig sym" onclick={() => app.open(day.top!.symbol)}>{displayName(day.top.symbol)}</button>
        <span class="note">{day.top.n} 次首发</span>
      {:else}
        <b class="fig muted">—</b>
        <span class="note">今天还没有异动</span>
      {/if}
    </div>
  </section>
{/if}

<div class="toolbar-row">
  <div class="seg" role="group" aria-label="市场">
    {#each [["", "全部"], ["US", "美股"], ["CRYPTO", "加密"], ["CMDTY", "大宗"]] as [v, l]}
      <button class:sel={market === v} onclick={() => (market = v)}>{l}</button>
    {/each}
  </div>
  <div class="seg" role="group" aria-label="方向">
    {#each [[0, "涨跌"], [1, "上涨"], [-1, "下跌"]] as [v, l]}
      <button class:sel={dir === v} onclick={() => (dir = v as number)}>{l}</button>
    {/each}
  </div>
  <label class="row toggle"><input type="checkbox" class="switch" bind:checked={onlyOpen} /> 只看首发和升级</label>
  <div class="grow"></div>
  {#if err}<span class="err small">{err}</span>{/if}
  <span class="muted small">最近 36 小时 · {rows.length} 条</span>
  <label class="search"><Icon name="search" size={13} /><input placeholder="搜索代码" bind:value={q} style="width: 140px" /></label>
</div>

{#if !app.client}
  <div class="sheet empty">还没连接服务器。请先到「设置」里填服务器地址和 API 密钥。</div>
{:else if rows.length === 0}
  <div class="sheet empty">暂时没有信号。</div>
{:else}
  <div class="sheet">
    <table>
      <thead>
        <tr><th>时间</th><th>标的</th><th>类型</th><th>级别</th><th class="num">幅度</th><th class="num">价格</th><th>标签</th><th>市场</th>{#if app.canWrite}<th>反馈</th>{/if}</tr>
      </thead>
      {#each rows as s (s.seq)}
        {@const ctx = trendContextLine(s)}
        <tbody class="sig" class:hot={s.level === "L3"}>
          <tr class="click" onclick={() => app.open(s.symbol)}>
            <td class="mono muted">{fmtTime(s.ts)}</td>
            <td class="sym-cell">{displayName(s.symbol)}</td>
            <td><span class="kind" class:up={s.direction > 0} class:down={s.direction < 0}><span class="arrow">{s.direction > 0 ? "▲" : "▼"}</span>{patternName(s)}</span> <span class="muted small">{KIND_LABELS[s.kind] ?? s.kind}</span></td>
            <td><span class="badge {s.level}">{s.level}</span></td>
            <td class="num mono strong" class:up={s.direction > 0} class:down={s.direction < 0}>{fmtPct(movePct(s))}</td>
            <td class="num mono">{fmtPrice(s.price)}</td>
            <td><span class="tags">{#each s.tags ?? [] as t}{#if TAG_LABELS[t]}<span class="badge tag-{t}">{TAG_LABELS[t]}</span>{/if}{/each}</span></td>
            <td class="muted small">{MARKET_LABELS[s.market] ?? s.market}{EXT[s.session] ? ` · ${EXT[s.session]}` : ""}</td>
            {#if app.canWrite}
              <td onclick={(e) => e.stopPropagation()}>
                {#if s.kind === "open"}
                  <span class="votes">
                    <button class="small plain" class:on={voted[s.episode_id] === 1} onclick={() => vote(s, 1)} title="有用" aria-label="有用"><Icon name="thumbup" size={13} /></button>
                    <button class="small plain" class:on={voted[s.episode_id] === 0} onclick={() => vote(s, 0)} title="没用" aria-label="没用"><Icon name="thumbdown" size={13} /></button>
                  </span>
                {/if}
              </td>
            {/if}
          </tr>
          {#if ctx}
            <tr class="click ctx-row" onclick={() => app.open(s.symbol)}>
              <td class="ctx-spacer"></td>
              <td colspan={app.canWrite ? 8 : 7} class="ctx-cell"><span class="ctx-line">{ctx}</span></td>
            </tr>
          {/if}
        </tbody>
      {/each}
    </table>
  </div>
{/if}

<style>
  /* 当日概览：报纸行情版式的数据框 */
  .kpis {
    display: grid;
    grid-template-columns: 1fr 1.5fr 1fr 1fr;
    margin-bottom: 14px;
    border-bottom: 1px solid var(--line-strong);
  }
  .kpi {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 2px 18px 10px;
    min-width: 0;
  }
  .kpi:first-child {
    padding-left: 2px;
  }
  .kpi + .kpi {
    border-left: 1px solid var(--line);
  }
  .fig {
    font-family: var(--serif);
    font-feature-settings: "lnum" 1, "tnum" 1;
    font-size: 30px;
    line-height: 1.1;
    font-weight: 500;
    letter-spacing: -0.01em;
  }
  .fig.hot {
    color: var(--l3);
  }
  .fig.sym {
    all: unset;
    font-family: var(--serif);
    font-size: 30px;
    line-height: 1.1;
    font-weight: 600;
    letter-spacing: 0.02em;
    cursor: default;
    align-self: flex-start;
  }
  .fig.sym:hover {
    color: var(--accent);
  }
  .sep {
    color: var(--line-strong);
    margin: 0 6px;
    font-weight: 400;
  }
  .note {
    font-size: 11.5px;
    color: var(--muted);
  }
  .breadth {
    height: 4px;
    margin: 3px 0 2px;
    background: var(--down);
    display: flex;
    max-width: 240px;
  }
  .bull {
    background: var(--up);
    border-right: 2px solid var(--bg);
  }

  .toggle {
    gap: 7px;
    font-size: 12px;
    color: var(--text-2);
  }
  .sym-cell {
    font-weight: 600;
    letter-spacing: 0.03em;
  }
  .kind {
    font-weight: 500;
  }
  .arrow {
    font-size: 9px;
    margin-right: 5px;
    vertical-align: 1px;
  }
  .strong {
    font-weight: 600;
  }
  .tags {
    display: inline-flex;
    gap: 4px;
  }
  tbody.sig + tbody.sig tr:first-child td {
    border-top: 1px solid var(--line);
  }
  tbody.sig:hover tr td {
    background: var(--hover);
  }
  tbody.sig.hot td {
    background: color-mix(in srgb, var(--l3) 4%, transparent);
  }
  tbody.sig.hot:hover tr td {
    background: color-mix(in srgb, var(--l3) 8%, transparent);
  }
  tbody.sig.hot tr td:first-child {
    box-shadow: inset 3px 0 0 var(--l3);
  }
  tr.ctx-row td {
    border-top: none;
    height: auto;
    padding-top: 0;
    padding-bottom: 7px;
    white-space: normal;
  }
  .ctx-line {
    font-size: 12px;
    color: var(--text-2);
    line-height: 1.35;
  }
  .votes {
    display: inline-flex;
    gap: 2px;
  }
  .votes button {
    padding: 3px 6px;
    color: var(--muted);
  }
  .votes button.on {
    color: var(--on-accent);
    background: var(--accent);
  }
</style>
