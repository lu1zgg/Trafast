# 桌面版：WebSocket 连不上时直接说明原因

- 状态：**方案待确认**（确认后由 Antigravity 实现）
- 对应 handoff：未完成 §2「桌面版实时推送」
- 涉及：只改 `desktop/`，服务端不动，不改 `/api/v1` 契约

## 背景

不少部署者用 nginx / 宝塔 / 1Panel 做反向代理。没有转发 `Upgrade` / `Connection` 头时，`/api/v1/stream` 的握手失败，浏览器只给出 close code **1006**，看不到 HTTP 状态码。现在桌面版的表现是：

- `connect()` 里 REST `ping` 成功（密钥、版本都显示正常）；
- `SignalStream` 收到 1006，按 `BACKOFF_S` 无限重连，状态栏一直「重连中 · N 秒后重连」。

用户看不出是反向代理的问题，只会以为服务器不稳定。README 里有说明，但用户不会去翻。

## 做法

### 1. 判定规则（`desktop/src/lib/api.ts`，`SignalStream`）

在 `SignalStream` 里记一个“握手失败”计数：

- 这次连接**从没触发 `onopen`**，并且 `onclose` 的 code 是 1006 → 算一次握手失败；
- 收到 `hello` 时计数清零（和 `attempt` 一起清）；
- 连续 **3 次**握手失败后，回调 `onDiagnose?.("ws_blocked")`。**不停止重连**：维护者改好 nginx 后要能自动恢复。

不算握手失败的情况（不要误报）：

- `onopen` 触发过、后面才断（网络抖动、服务器重启、超时）；
- 4401 / 4403 / 4429（已有的处理逻辑不变）；
- 1000 / 1001 等正常关闭。

`StreamHandlers` 加可选字段 `onDiagnose?(kind: "ws_blocked" | null)`，恢复后（收到 `hello`）回调 `null`，让 UI 清掉提示。

### 2. 只有 REST 正常时才说“反向代理”

`state.svelte.ts` 收到 `ws_blocked` 后，再调一次 `client.ping()`：

- ping 成功 → `app.wsHint = "proxy"`：服务器在线，只是 WebSocket 进不来，几乎都是反向代理问题；
- ping 失败 → 不显示这个提示，走现有的「连接失败」逻辑（服务器整体连不上，跟代理没关系）。

### 3. 界面（`App.svelte` 状态栏 + 信号页顶部提示条）

- 状态栏：`重连中` 后面的 `<em>` 改成 `实时推送被反向代理挡住`（只在 `wsHint === "proxy"` 时）。
- 信号页顶部加一条可关闭的提示条（关闭只在本次运行有效，不写 localStorage）：

  > 服务器在线，但实时推送（WebSocket）连不上。多半是反向代理没有转发 WebSocket：nginx 需要给 `/api/v1/stream` 加上 `proxy_http_version 1.1`、`Upgrade`、`Connection` 三行。【复制 nginx 配置】【查看说明】

- 【复制 nginx 配置】复制下面这段到剪贴板（和 `deploy/nginx.conf.example` 保持一致）：

  ```nginx
  location = /api/v1/stream {
      proxy_pass http://127.0.0.1:8787;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection "upgrade";
      proxy_set_header Host $host;
      proxy_read_timeout 3600s;
  }
  ```

  内容（含端口 8787）以 `deploy/nginx.conf.example` 第 17 行起的 `location` 块为准，实现时逐字核对，两处以后要一起改。
- 【查看说明】用系统浏览器打开 README 的反向代理章节（GitHub 公开仓库链接，**不能**指向任何部署者自己的域名）。
- 这期间信号列表照常靠 REST 历史显示，不额外加轮询（见“取舍”）。

### 4. 测试（`desktop/src/lib/lib.test.ts`）

用现成的 `WsFactory` 假 WebSocket：

1. 连续 3 次「无 onopen + 1006」→ 触发 `onDiagnose("ws_blocked")`，且仍在重连；
2. 2 次后第 3 次成功收到 `hello` → 不触发，计数清零；
3. 有 `onopen` 再 1006 → 不计数；
4. 已提示后收到 `hello` → 回调 `onDiagnose(null)`；
5. 4401 行为不变（回归）。

## 取舍

- **不在客户端做 HTTP 探测**：浏览器 `fetch` 不能自己设置 `Upgrade` / `Connection` 头，探测不到；Tauri http 插件能做但要放宽 capabilities，安全审查成本不值得。
- **不加 REST 轮询兜底**：会让“看起来能用”掩盖配置问题，而且增加服务器负担。以后如有需要单独出方案。
- **阈值 3 次**：按 `BACKOFF_S = [1, 2, 5, …]`，大约 8 秒内出提示；服务器重启期间 REST 也会失败，所以不会误报成代理问题。

## 验收标准

- 用 nginx 不带 `Upgrade` 头的配置连接：10 秒内出现提示，文案和复制内容正确。
- 补好 nginx 配置并 reload 后：不用重启 app，下一次重连成功，提示自动消失。
- 正常部署、服务器重启、断网重连时都不出现这个提示。
- `npm run check`、`npm test` 通过，desktop CI 绿。

## 边界（Antigravity 实现时）

- 只改 `desktop/src/lib/api.ts`、`desktop/src/lib/state.svelte.ts`、`desktop/src/App.svelte`（或信号页组件）、`desktop/src/lib/lib.test.ts`，必要时 `desktop/README.md` 加一句。
- 不改服务端、不改 `/api/v1` 和 WS 消息格式、不改 Tauri capabilities、不碰版本号。
- 分支 `agy/desktop-ws-diagnosis`，PR 链接本方案。

## 需要维护者决定

1. 提示条的【查看说明】链接到 GitHub README 章节是否可以？（建议：可以，仓库已公开。）
