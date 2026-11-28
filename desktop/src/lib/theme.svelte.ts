// 浅色 / 深色：设置里选「跟随系统」时跟着系统走，也可以固定一种。
// 结果写在 <html data-theme="light|dark">，app.css 按它切换配色；两个窗口（主窗口和屏幕顶部行情条）各自生效，
// 设置改了通过 localStorage 的 storage 事件同步到另一个窗口。Tauri 里顺便把窗口本身的外观也切过去
// （Windows 标题栏、Mac 红绿灯那一圈），这样不会出现深色界面配浅色标题栏。
import { SETTINGS_KEY, loadSettings, resolveTheme, type ThemePref } from "./config";
import { inTauri } from "./secrets";

export const theme = $state<{ pref: ThemePref; resolved: "light" | "dark" }>({ pref: "system", resolved: "light" });

const media = () => window.matchMedia("(prefers-color-scheme: dark)");
let inited = false;

function paint(): void {
  const t = resolveTheme(theme.pref, media().matches);
  const root = document.documentElement;
  root.dataset.theme = t;
  root.style.colorScheme = t;
  theme.resolved = t;
}

export function applyTheme(pref: ThemePref): void {
  const changed = pref !== theme.pref;
  theme.pref = pref;
  paint();
  if (changed || !inited) void nativeTheme(pref);
}

async function nativeTheme(pref: ThemePref): Promise<void> {
  if (!inTauri()) return;
  try {
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    await getCurrentWindow().setTheme(pref === "system" ? null : pref);
  } catch {
    /* 老系统不支持就算了，网页配色已经切好 */
  }
}

/** 启动时调用一次（main.ts）。 */
export function initTheme(): void {
  applyTheme(loadSettings().theme);
  inited = true;
  media().addEventListener("change", () => theme.pref === "system" && paint());
  window.addEventListener("storage", (e) => {
    if (e.key === SETTINGS_KEY) applyTheme(loadSettings().theme);
  });
}
