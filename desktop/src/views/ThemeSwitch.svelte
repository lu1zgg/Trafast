<script lang="ts">
  // 浅色 / 跟随系统 / 深色，三个小图标按钮。存进设置，lib/theme.svelte.ts 负责真正切换。
  import { app } from "../lib/state.svelte";
  import type { ThemePref } from "../lib/config";
  import Icon from "./Icon.svelte";

  const opts: [ThemePref, string, string][] = [
    ["light", "sun", "浅色"],
    ["system", "auto", "跟随系统"],
    ["dark", "moon", "深色"],
  ];

  function set(t: ThemePref) {
    app.saveSettings({ ...app.settings, theme: t });
  }
</script>

<div class="theme" role="radiogroup" aria-label="外观">
  {#each opts as [v, icon, label]}
    <button role="radio" aria-checked={app.settings.theme === v} class:sel={app.settings.theme === v} title={label} aria-label={label} onclick={() => set(v)}>
      <Icon name={icon} size={13} />
    </button>
  {/each}
</div>

<style>
  .theme {
    display: inline-flex;
    border: 1px solid var(--line-strong);
    border-radius: var(--radius);
    overflow: hidden;
    flex: none;
  }
  button {
    display: grid;
    place-items: center;
    width: 26px;
    height: 22px;
    padding: 0;
    border: none;
    border-radius: 0;
    color: var(--muted);
  }
  button + button {
    border-left: 1px solid var(--line);
  }
  button:hover:not(:disabled) {
    color: var(--text);
  }
  button.sel {
    background: var(--accent);
    color: var(--on-accent);
  }
  button.sel:hover:not(:disabled) {
    background: var(--accent);
    color: var(--on-accent);
  }
</style>
