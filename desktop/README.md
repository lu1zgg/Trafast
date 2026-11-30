# Trafast 桌面版（Mac + Windows）

连**你自己部署的** Trafast 服务器，在电脑上看实时异动、弹系统通知。没有内置服务器地址：第一次打开时填自己的地址和 API 密钥。

## 功能

- **信号**：最近 36 小时的异动（首发、升级、延伸、结束），按市场、涨跌、代码筛选；新信号经 WebSocket 实时推过来，断线自动重连、按序号补齐。读写密钥可以点 👍 / 👎。
- **系统通知**：macOS 通知中心 / Windows 操作中心。可以选最低级别（L1 / L2 / L3）、升级要不要通知、声音。
- **滚动行情条**：主窗口顶部正中一条像电视财经节目一样匀速滚动的行情（现价、当日涨跌，插播最近 1 小时的异动快讯），鼠标放上去暂停、点标的打开详情；还可以在屏幕顶部正中再放一条置顶小窗：点报头右边的「屏幕行情条」按钮，或用托盘菜单；长度和宽度（粗细）在「设置」里用滑块调，字号跟着粗细缩放。
- **界面**：华尔街风格。浅色像财经报纸（米白纸面、宋体标题、细线行情表），深色像交易终端（墨蓝底、琥珀和黄铜点缀）；报头右边可以切换浅色 / 跟随系统 / 深色。所有数字用等宽字体（IBM Plex Mono，随安装包打包）。信号页顶部有当日概览（异动数、涨跌比、L3、最活跃标的），侧栏底部是纽约 / 伦敦 / 北京时钟，底部状态栏显示美股（盘前 / 盘中 / 盘后 / 夜盘）、大宗商品、加密的开收盘状态和连接状态。
- **标的详情**：1 分钟 / 15 分钟 K 线，画出支撑压力区（实线是强位）和信号箭头；15m / 1h / 4h 趋势状态。
- **统计**：今天和最近 30 分钟按市场、分组、标的、类型的涨跌异动数和多空占比（按级别加权）。
- **提醒**：自定义提醒（写法和 `/alert` 一样，含指标提醒）、异动类型开关。只读密钥只能看。
- **托盘**：关掉主窗口后留在菜单栏 / 系统托盘，照样收通知；托盘菜单里打开主窗口、开关屏幕顶部行情条、退出。

## 安装

1. 服务器先升级到 V4（有 `/api/v1`），在网页后台「API 密钥」页生成一个**读写**密钥（或 `sudo mm api-key create --name 我的Mac`）。
2. 下载安装包：GitHub 仓库的 **Releases** 页（最新版本）：
   - `Trafast_<版本>_universal.dmg`：Mac（Intel 和 Apple 芯片通用，macOS 11 及以上）
   - `Trafast_<版本>_x64-setup.exe`（安装程序）或 `Trafast_<版本>_x64_<语言>.msi`：Windows
   - 同一个 Release 里还有服务器后端源码包 `trafast-server-<版本>.tar.gz` / `.zip` 和 `SHA256SUMS.txt`。
   没发版的最新代码，安装包在 Actions → `desktop` → 最新一次成功的运行 → Artifacts。
   发版：在 main 上推 `v4.0.0` 这样的标签（或手动运行 `desktop` 工作流并填 `release_tag`），发版说明写在 `.github/release-notes/<标签>.md`。
3. 安装包**没有签名**，第一次打开会被系统拦一下：
   - macOS 14 及更早：在「访达」里右键 Trafast → 打开 → 打开。
   - macOS 15 及以后（右键打开不再能放行）：先双击一次，看到拦截提示后关掉，到「系统设置 → 隐私与安全性」页面底部点「仍要打开」，再输入密码确认。
   - 还不行：在终端执行 `xattr -cr /Applications/Trafast.app`。
   - Windows：SmartScreen 提示时点「更多信息」→「仍要运行」。
4. 打开后在「设置」里填服务器地址（`https://你的域名`）和密钥，点「保存并连接」。如果服务器前用了 nginx / 面板且未转发 WebSocket，桌面版会在状态栏和信号页顶部提示，并提供可直接复制的 nginx 配置段。

## 安全

- 只能用 HTTPS 连接（地址是 `127.0.0.1` / `localhost` 时除外）。
- 密钥存在系统钥匙串里（macOS 钥匙串 / Windows 凭据管理器，服务名 `Trafast`），不写进普通文件。
- REST 用 `Authorization: Bearer` 头；WebSocket 连上后第一条消息才发密钥，不放进 URL。
- 服务器上吊销密钥后，桌面版几秒内断开并提示换密钥。

## 开发

需要 Node 22、Rust（stable）和 Tauri 的系统依赖（Linux 上是 `libwebkit2gtk-4.1-dev` 等）。

```bash
cd desktop
npm ci
npm run tauri dev          # 开发模式（界面热更新）
npm run check              # 类型检查
npm test                   # 单元测试（地址校验、API 客户端、WebSocket 重连、通知过滤）
npm run tauri build        # 打当前系统的安装包
```

只调界面时也可以 `npm run dev` 后用浏览器打开 http://localhost:1420 ：没有 Tauri 时密钥存在 sessionStorage，通知用浏览器通知。

```
src/
  App.svelte          主窗口框架（导航、连接状态）；地址带 #ticker 时渲染行情条
  lib/config.ts       设置、服务器地址校验（只允许 HTTPS）
  lib/secrets.ts      密钥读写（Tauri 命令 → 系统钥匙串）
  lib/api.ts          /api/v1 客户端和 WebSocket 实时流（重连、续传、吊销处理）
  lib/state.svelte.ts 全局状态、新信号弹通知
  lib/format.ts       叫法和格式（和服务器推送卡片一致）
  views/              信号、标的、详情（K 线）、统计、提醒、设置、行情条
src-tauri/
  src/lib.rs          钥匙串命令、托盘、关窗口改为隐藏、单实例
  tauri.conf.json     窗口（主窗口 + 行情条）、CSP、打包
```

以后（D3）：本机自带引擎（sidecar，不用服务器也能跑）、签名和自动更新。
