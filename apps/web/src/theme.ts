/**
 * Themes (docs/06 → Visual identity). The choice is kept on this device only. "system" follows the computer's
 * light or dark setting with RecallSpring White or RecallSpring Dark. Colours live in styles.css as tokens per
 * `data-theme`; the swatches here only preview them in Settings.
 */

export type ThemeId = "system" | "light" | "dark" | "solarized-light" | "snow-storm" | "nord" | "dracula" | "gruvbox" | "oled" | "blossom" | "blossom-dark";

export interface ThemeInfo {
  id: Exclude<ThemeId, "system">;
  name: string;
  note: string;
  dark: boolean;
  /** Background, surface, text, accent and the progress ramp's strongest step, for the preview. */
  swatch: [string, string, string, string, string];
  /** The phone's top and bottom bars (its `--surface-elevated`), told to the browser as theme-color (2026-11-30). */
  bar: string;
}

export const THEMES: ThemeInfo[] = [
  { id: "light", name: "RecallSpring White", note: "Quiet cool paper with sage, the default", dark: false, swatch: ["#f6f8f9", "#ffffff", "#1f2d29", "#0f766e", "#0b4a44"], bar: "#ffffff" },
  { id: "dark", name: "RecallSpring Dark", note: "Dark sage", dark: true, swatch: ["#111916", "#18231f", "#e4eeea", "#5fc4b4", "#c3ede4"], bar: "#1d2a25" },
  { id: "solarized-light", name: "Solarized Light", note: "Warm cream, low glare", dark: false, swatch: ["#fdf6e3", "#eee8d5", "#073642", "#1f6a9e", "#0d4f4a"], bar: "#fffbf0" },
  { id: "snow-storm", name: "Snow Storm", note: "Nord light: cool arctic white and blue", dark: false, swatch: ["#eceff4", "#e5e9f0", "#2e3440", "#4a6a93", "#3b4f6b"], bar: "#ffffff" },
  { id: "blossom", name: "Blossom", note: "Soft pink with berry accents", dark: false, swatch: ["#fdf7f8", "#f7e9ee", "#3a2630", "#9c3d68", "#6e2442"], bar: "#ffffff" },
  { id: "nord", name: "Nord", note: "Cool arctic blue-grey, calm", dark: true, swatch: ["#2e3440", "#3b4252", "#eceff4", "#88c0d0", "#d2e6f3"], bar: "#353c4a" },
  { id: "dracula", name: "Dracula", note: "Vivid purple and pink, high contrast", dark: true, swatch: ["#282a36", "#383a4c", "#f8f8f2", "#bd93f9", "#ece0ff"], bar: "#2f3141" },
  { id: "gruvbox", name: "Gruvbox Dark", note: "Warm retro browns and greens", dark: true, swatch: ["#282828", "#3c3836", "#ebdbb2", "#8ec07c", "#d5ebc7"], bar: "#32302f" },
  { id: "blossom-dark", name: "Blossom Dark", note: "Soft pink on deep plum", dark: true, swatch: ["#1e1519", "#2a1e24", "#f6e9ee", "#f0a6c2", "#f8d6e3"], bar: "#251a20" },
  { id: "oled", name: "OLED Dark", note: "True black for OLED screens, sage accents", dark: true, swatch: ["#000000", "#0d0d0d", "#e6ecea", "#5fc4b4", "#c3ede4"], bar: "#141414" },
];

const KEY = "rs-theme";
const IDS = new Set<string>(THEMES.map((t) => t.id));

export function readTheme(): ThemeId {
  try {
    const t = localStorage.getItem(KEY);
    return t && IDS.has(t) ? (t as ThemeId) : "system";
  } catch {
    return "system";
  }
}

/*
 * The phone's bars (2026-11-30): the browser and an installed app colour the status bar (and on some phones the
 * navigation bar) with theme-color. It is the colour of the app's own top bar in the chosen theme, so the bars blend
 * in; with "Match my computer" the browser picks the light or dark one itself.
 */
const SYSTEM_BARS = [
  ["(prefers-color-scheme: light)", "#ffffff"],
  ["(prefers-color-scheme: dark)", "#1d2a25"],
] as const;

export function barColors(theme: ThemeId): { media?: string; color: string }[] {
  const t = THEMES.find((x) => x.id === theme);
  return t ? [{ color: t.bar }] : SYSTEM_BARS.map(([media, color]) => ({ media, color }));
}

function applyBars(theme: ThemeId): void {
  document.head.querySelectorAll('meta[name="theme-color"]').forEach((m) => m.remove());
  for (const { media, color } of barColors(theme)) {
    const m = document.createElement("meta");
    m.name = "theme-color";
    m.content = color;
    if (media) m.setAttribute("media", media);
    document.head.appendChild(m);
  }
}

/*
 * An installed app's navigation bar (2026-11-30): Chrome colours it from the manifest, read when the app is installed
 * or updated, not from theme-color. So the page offers the manifest of the theme in use (public/manifests/, the same
 * app with that theme's colours); "Match my computer" offers White's or Dark's by the system setting. After a theme
 * change, the installed app takes the new colours when the browser next updates it.
 */
const systemDark = () => typeof window.matchMedia === "function" && window.matchMedia("(prefers-color-scheme: dark)").matches;

export function manifestHref(theme: ThemeId, dark = systemDark()): string {
  const id = theme === "system" ? (dark ? "dark" : "light") : theme;
  return id === "light" ? "/manifest.webmanifest" : `/manifests/${id}.webmanifest`;
}

function applyManifest(theme: ThemeId): void {
  const link = document.head.querySelector<HTMLLinkElement>('link[rel="manifest"]');
  const href = manifestHref(theme);
  if (link && link.getAttribute("href") !== href) link.setAttribute("href", href);
}

let watching = false;

export function applyTheme(theme: ThemeId = readTheme()): void {
  if (theme === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", theme);
  applyBars(theme);
  applyManifest(theme);
  if (!watching && typeof window.matchMedia === "function") {
    watching = true;
    // With "Match my computer", a switch between light and dark changes the manifest offered too.
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", () => {
      if (readTheme() === "system") applyManifest("system");
    });
  }
}

export function saveTheme(theme: ThemeId): void {
  try {
    if (theme === "system") localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, theme);
  } catch {
    /* storage unavailable: the choice lasts for this page only */
  }
  applyTheme(theme);
}
