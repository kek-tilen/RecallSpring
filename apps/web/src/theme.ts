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
}

export const THEMES: ThemeInfo[] = [
  { id: "light", name: "RecallSpring White", note: "Quiet cool paper with sage, the default", dark: false, swatch: ["#f6f8f9", "#ffffff", "#1f2d29", "#0f766e", "#0b4a44"] },
  { id: "dark", name: "RecallSpring Dark", note: "Dark sage", dark: true, swatch: ["#111916", "#18231f", "#e4eeea", "#5fc4b4", "#c3ede4"] },
  { id: "solarized-light", name: "Solarized Light", note: "Warm cream, low glare", dark: false, swatch: ["#fdf6e3", "#eee8d5", "#073642", "#1f6a9e", "#0d4f4a"] },
  { id: "snow-storm", name: "Snow Storm", note: "Nord light: cool arctic white and blue", dark: false, swatch: ["#eceff4", "#e5e9f0", "#2e3440", "#4a6a93", "#3b4f6b"] },
  { id: "blossom", name: "Blossom", note: "Soft pink with berry accents", dark: false, swatch: ["#fdf7f8", "#f7e9ee", "#3a2630", "#9c3d68", "#6e2442"] },
  { id: "nord", name: "Nord", note: "Cool arctic blue-grey, calm", dark: true, swatch: ["#2e3440", "#3b4252", "#eceff4", "#88c0d0", "#d2e6f3"] },
  { id: "dracula", name: "Dracula", note: "Vivid purple and pink, high contrast", dark: true, swatch: ["#282a36", "#383a4c", "#f8f8f2", "#bd93f9", "#ece0ff"] },
  { id: "gruvbox", name: "Gruvbox Dark", note: "Warm retro browns and greens", dark: true, swatch: ["#282828", "#3c3836", "#ebdbb2", "#8ec07c", "#d5ebc7"] },
  { id: "blossom-dark", name: "Blossom Dark", note: "Soft pink on deep plum", dark: true, swatch: ["#1e1519", "#2a1e24", "#f6e9ee", "#f0a6c2", "#f8d6e3"] },
  { id: "oled", name: "OLED Dark", note: "True black for OLED screens, sage accents", dark: true, swatch: ["#000000", "#0d0d0d", "#e6ecea", "#5fc4b4", "#c3ede4"] },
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

export function applyTheme(theme: ThemeId = readTheme()): void {
  if (theme === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", theme);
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
