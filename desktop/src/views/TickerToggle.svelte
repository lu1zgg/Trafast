<script lang="ts">
  // 报头上的「屏幕行情条」开关：一点就在屏幕顶部正中弹出 / 收起那条置顶行情条。
  // 状态以 Rust 端为准：托盘菜单、行情条自己的 × 按钮切换时都会发 ticker-visible 事件过来。
  import { onDestroy, onMount } from "svelte";
  import { inTauri } from "../lib/secrets";

  let on = $state(false);
  let unlisten: (() => void) | undefined;

  async function toggle() {
    const { invoke } = await import("@tauri-apps/api/core");
    on = await invoke<boolean>("toggle_ticker");
  }

  onMount(async () => {
    if (!inTauri()) return;
    const [{ invoke }, { listen }] = await Promise.all([import("@tauri-apps/api/core"), import("@tauri-apps/api/event")]);
    on = await invoke<boolean>("ticker_visible");
    unlisten = await listen<boolean>("ticker-visible", (e) => (on = e.payload));
  });
  onDestroy(() => unlisten?.());
</script>

{#if inTauri()}
  <button class="pop" class:on onclick={toggle} aria-pressed={on} title={on ? "收起屏幕顶部的行情条" : "在屏幕顶部正中弹出一条置顶行情条，关掉主窗口也能看"}>
    <svg width="14" height="12" viewBox="0 0 14 12" fill="none" stroke="currentColor" stroke-width="1.3" aria-hidden="true">
      <rect x="0.65" y="0.65" width="12.7" height="10.7" rx="1" /><rect x="3" y="2.4" width="8" height="2.2" fill="currentColor" stroke="none" />
    </svg>
    屏幕行情条
  </button>
{/if}

<style>
  .pop {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 24px;
    padding: 0 9px;
    font-size: 12px;
    color: var(--text-2);
    flex: none;
  }
  .pop.on {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
  }
  .pop.on:hover:not(:disabled) {
    background: var(--accent);
  }
</style>
