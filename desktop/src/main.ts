import { mount } from "svelte";
// 字体打包进安装包（不联网）：IBM Plex Sans 做界面文字，Plex Mono 做所有数字，Newsreader 做标题。中文用系统的苹方 / 宋体 / 雅黑。
import "@fontsource/ibm-plex-sans/latin-400.css";
import "@fontsource/ibm-plex-sans/latin-500.css";
import "@fontsource/ibm-plex-sans/latin-600.css";
import "@fontsource/ibm-plex-mono/latin-400.css";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "@fontsource/ibm-plex-mono/latin-600.css";
import "@fontsource/newsreader/latin-500.css";
import "@fontsource/newsreader/latin-600.css";
import "./app.css";
import App from "./App.svelte";
import { inTauri } from "./lib/secrets";
import { initTheme } from "./lib/theme.svelte";

// Mac：标题栏是透明叠加的，红绿灯落在深色侧栏顶上；其他系统 / 浏览器调试用自带标题栏。
const root = document.documentElement;
const mac = /Mac/i.test(navigator.platform || navigator.userAgent);
root.dataset.platform = mac && inTauri() ? "mac" : "other";
initTheme();

const app = mount(App, { target: document.getElementById("app")! });

export default app;
