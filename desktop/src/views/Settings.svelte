<script lang="ts">
  import { app } from "../lib/state.svelte";
  import { ApiClient } from "../lib/api";
  import { ConfigError, TICKER_HEIGHT, TICKER_WIDTH, clampTickerHeight, clampTickerWidth, looksLikeKey, normalizeServer, type Level, type ThemePref, type TickerSpeed } from "../lib/config";
  import { deleteKey, getKey, inTauri, setKey } from "../lib/secrets";
  import { invoke } from "@tauri-apps/api/core";
  import { ensurePermission, notify } from "../lib/notify";
  import type { Ping } from "../lib/types";
  import { displayName } from "../lib/format";

  let server = $state(app.settings.server);
  let key = $state("");
  let hasKey = $state(false);
  let busy = $state(false);
  let msg = $state("");
  let msgOk = $state(false);
  let tested = $state<Ping | null>(null);

  $effect(() => {
    const s = app.settings.server;
    if (s) void getKey(s).then((k) => (hasKey = !!k));
  });

  function fail(e: unknown) {
    msgOk = false;
    msg = e instanceof Error ? e.message : String(e);
  }

  /** 先 ping 一下：地址、密钥、版本都对了才保存。 */
  async function test(): Promise<{ url: string; k: string } | null> {
    msg = "";
    tested = null;
    let url: string;
    try {
      url = normalizeServer(server);
    } catch (e) {
      fail(e);
      return null;
    }
    const k = key.trim() || (url === app.settings.server ? ((await getKey(url)) ?? "") : "");
    if (!k) {
      fail(new ConfigError("请填写 API 密钥（在服务器网页后台「API 密钥」页生成）"));
      return null;
    }
    if (!looksLikeKey(k)) {
      fail(new ConfigError("密钥格式不对，应以 tfk_ 开头"));
      return null;
    }
    busy = true;
    try {
      tested = await new ApiClient(url, k).ping();
      msgOk = true;
      msg = `连接成功：服务器 v${tested.version}，密钥「${tested.key.name}」${tested.key.scope === "write" ? "读写" : "只读"}` + (tested.monitor ? "" : "（监控进程没在运行）");
      return { url, k };
    } catch (e) {
      fail(e);
      return null;
    } finally {
      busy = false;
    }
  }

  async function save() {
    const r = await test();
    if (!r) return;
    const old = app.settings.server;
    await setKey(r.url, r.k);
    if (old && old !== r.url) await deleteKey(old);
    server = r.url;
    key = "";
    hasKey = true;
    app.saveSettings({ ...app.settings, server: r.url });
    await app.connect();
    app.view = "feed";
  }

  async function forget() {
    await deleteKey(app.settings.server);
    app.disconnect();
    app.saveSettings({ ...app.settings, server: "" });
    server = "";
    hasKey = false;
    msg = "已删除这台电脑上保存的密钥";
    msgOk = true;
  }

  function setNotify<K extends keyof typeof app.settings.notify>(k: K, v: (typeof app.settings.notify)[K]) {
    app.saveSettings({ ...app.settings, notify: { ...app.settings.notify, [k]: v } });
  }

  function setTicker<K extends keyof typeof app.settings.ticker>(k: K, v: (typeof app.settings.ticker)[K]) {
    app.saveSettings({ ...app.settings, ticker: { ...app.settings.ticker, [k]: v } });
  }

  function toggleTickerSym(sym: string, on: boolean) {
    const cur = new Set(app.settings.ticker.symbols);
    if (on) cur.add(sym);
    else cur.delete(sym);
    app.saveSettings({ ...app.settings, ticker: { ...app.settings.ticker, symbols: [...cur] } });
  }

  async function testNotify() {
    if (!(await ensurePermission())) {
      fail(new Error("系统没有允许通知：请到系统设置里给 Trafast 打开通知"));
      return;
    }
    await notify("🟢 测试通知", "Trafast 桌面版通知正常", app.settings.notify.sound);
  }
</script>

<div class="wrap">
  <div class="card">
    <h2>服务器</h2>
    <p class="muted small">
      填你自己部署的 Trafast 服务器地址，以及在它的网页后台「API 密钥」页（或命令行 <code>sudo mm api-key create --name 我的电脑</code>）生成的密钥。
      只能用 HTTPS 连接（127.0.0.1 / localhost 除外）。密钥保存在系统钥匙串里。
    </p>
    <div class="field">
      <label for="srv">服务器地址</label>
      <input id="srv" placeholder="https://你的域名" bind:value={server} autocomplete="off" spellcheck="false" />
    </div>
    <div class="field">
      <label for="key">API 密钥 {#if hasKey}<span class="ok">（已保存，留空则不改）</span>{/if}</label>
      <input id="key" type="password" placeholder="tfk_…" bind:value={key} autocomplete="off" spellcheck="false" />
    </div>
    <div class="row">
      <button onclick={test} disabled={busy}>测试连接</button>
      <button class="primary" onclick={save} disabled={busy}>保存并连接</button>
      {#if app.settings.server}<button onclick={forget} disabled={busy}>断开并删除密钥</button>{/if}
    </div>
    {#if msg}<p class:ok={msgOk} class:err={!msgOk}>{msg}</p>{/if}
  </div>

  <div class="card">
    <h2>系统通知</h2>
    <div class="opts">
      <label class="opt"><span>新异动弹系统通知</span><input type="checkbox" class="switch" checked={app.settings.notify.enabled} onchange={(e) => setNotify("enabled", e.currentTarget.checked)} /></label>
      <label class="opt"><span>升级（L1 → L2 → L3）也通知</span><input type="checkbox" class="switch" checked={app.settings.notify.upgrades} onchange={(e) => setNotify("upgrades", e.currentTarget.checked)} /></label>
      <label class="opt"><span>声音</span><input type="checkbox" class="switch" checked={app.settings.notify.sound} onchange={(e) => setNotify("sound", e.currentTarget.checked)} /></label>
      <div class="opt">
        <span>最低级别</span>
        <select value={app.settings.notify.minLevel} onchange={(e) => setNotify("minLevel", e.currentTarget.value as Level)}>
          <option value="L1">L1 及以上（全部）</option>
          <option value="L2">L2 及以上</option>
          <option value="L3">只要 L3</option>
        </select>
      </div>
    </div>
    <div class="row" style="margin-top: 10px"><button class="small" onclick={testNotify}>发一条测试通知</button></div>
    <p class="muted small">关掉主窗口后程序留在菜单栏 / 系统托盘里，照样弹通知；要彻底退出请用托盘菜单的「退出」。</p>
  </div>

  <div class="card">
    <h2>外观</h2>
    <div class="opts">
      <div class="opt">
        <span>浅色 / 深色</span>
        <div class="seg" role="group" aria-label="外观">
          {#each [["light", "浅色"], ["system", "跟随系统"], ["dark", "深色"]] as [v, l]}
            <button class:sel={app.settings.theme === v} onclick={() => app.saveSettings({ ...app.settings, theme: v as ThemePref })}>{l}</button>
          {/each}
        </div>
      </div>
    </div>
    <p class="muted small">浅色像财经报纸，深色像交易终端。顶部报头右边的三个小图标也能切换。滚动行情条和侧栏两种模式下都是深色。</p>
  </div>

  <div class="card">
    <h2>滚动行情条</h2>
    <p class="muted small">主窗口顶部正中一直有一条滚动行情（鼠标放上去暂停，点标的打开详情）。也可以在屏幕顶部正中再放一条，关掉主窗口也能看：点报头右边的「屏幕行情条」按钮，或者菜单栏 / 托盘图标的菜单。</p>
    <div class="opts">
      <div class="opt">
        <span>滚动速度</span>
        <div class="seg" role="group" aria-label="滚动速度">
          {#each [["slow", "慢"], ["normal", "中"], ["fast", "快"]] as [v, l]}
            <button class:sel={app.settings.ticker.speed === v} onclick={() => setTicker("speed", v as TickerSpeed)}>{l}</button>
          {/each}
        </div>
      </div>
      <label class="opt"><span>插播最近 1 小时的异动快讯</span><input type="checkbox" class="switch" checked={app.settings.ticker.news} onchange={(e) => setTicker("news", e.currentTarget.checked)} /></label>
      {#if inTauri()}
        <div class="opt">
          <span>屏幕顶部行情条</span>
          <button class="small" onclick={() => invoke("toggle_ticker")}>显示 / 隐藏</button>
        </div>
        <div class="opt">
          <span>屏幕顶部行情条长度<span class="muted small">（左右）</span></span>
          <span class="size">
            <input type="range" min={TICKER_WIDTH.min} max={TICKER_WIDTH.max} step="20" value={app.settings.ticker.width} oninput={(e) => setTicker("width", clampTickerWidth(Number(e.currentTarget.value)))} aria-label="屏幕顶部行情条长度" />
            <span class="mono">{app.settings.ticker.width} px</span>
          </span>
        </div>
        <div class="opt">
          <span>屏幕顶部行情条宽度<span class="muted small">（上下，字号跟着变）</span></span>
          <span class="size">
            <input type="range" min={TICKER_HEIGHT.min} max={TICKER_HEIGHT.max} step="2" value={app.settings.ticker.height} oninput={(e) => setTicker("height", clampTickerHeight(Number(e.currentTarget.value)))} aria-label="屏幕顶部行情条宽度" />
            <span class="mono">{app.settings.ticker.height} px</span>
          </span>
        </div>
        {#if app.settings.ticker.width !== TICKER_WIDTH.def || app.settings.ticker.height !== TICKER_HEIGHT.def}
          <div class="opt">
            <span class="muted small">默认 {TICKER_WIDTH.def} × {TICKER_HEIGHT.def}</span>
            <button class="small" onclick={() => app.saveSettings({ ...app.settings, ticker: { ...app.settings.ticker, width: TICKER_WIDTH.def, height: TICKER_HEIGHT.def } })}>恢复默认尺寸</button>
          </div>
        {/if}
        <label class="opt"><span>屏幕顶部行情条总在最前面</span><input type="checkbox" class="switch" checked={app.settings.ticker.onTop} onchange={(e) => setTicker("onTop", e.currentTarget.checked)} /></label>
      {/if}
    </div>
    <p class="muted small">显示哪些标的：勾选要显示的；都不勾就显示全部。</p>
    <div class="syms">
      {#each app.symbols as s (s.symbol)}
        <label class="sym" class:on={app.settings.ticker.symbols.includes(s.symbol)}><input type="checkbox" checked={app.settings.ticker.symbols.includes(s.symbol)} onchange={(e) => toggleTickerSym(s.symbol, e.currentTarget.checked)} /> {displayName(s.symbol)}</label>
      {:else}
        <span class="muted">连上服务器后这里会列出标的。</span>
      {/each}
    </div>
  </div>
</div>

<style>
  .wrap {
    max-width: 720px;
  }
  .opts {
    border: 1px solid var(--line);
    background: var(--bg);
  }
  .opt {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    min-height: 40px;
    padding: 6px 12px;
  }
  .opt + .opt {
    border-top: 0.5px solid var(--line);
  }
  .size {
    display: inline-flex;
    align-items: center;
    gap: 10px;
  }
  .size input {
    width: 220px;
  }
  .size .mono {
    min-width: 62px;
    text-align: right;
    color: var(--text-2);
  }
  .syms {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .sym {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 9px;
    border: 1px solid var(--line-strong);
    border-radius: 2px;
    font-size: 12px;
    font-weight: 500;
    letter-spacing: 0.02em;
  }
  .sym.on {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 10%, transparent);
  }
</style>
