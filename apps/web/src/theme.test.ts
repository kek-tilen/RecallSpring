import { afterEach, describe, expect, it } from "vitest";
import { applyTheme, barColors, manifestHref, readTheme, saveTheme, THEMES } from "./theme";

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

describe("Themes", () => {
  it("offers ten named themes, the RecallSpring pair first", () => {
    expect(THEMES.map((t) => t.name)).toEqual([
      "RecallSpring White",
      "RecallSpring Dark",
      "Solarized Light",
      "Snow Storm",
      "Blossom",
      "Nord",
      "Dracula",
      "Gruvbox Dark",
      "Blossom Dark",
      "OLED Dark",
    ]);
  });

  it("remembers a choice on this device and applies it", () => {
    saveTheme("nord");
    expect(readTheme()).toBe("nord");
    expect(document.documentElement.getAttribute("data-theme")).toBe("nord");
    saveTheme("system");
    expect(readTheme()).toBe("system");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  it("ignores unknown stored values", () => {
    localStorage.setItem("rs-theme", "<script>");
    expect(readTheme()).toBe("system");
    applyTheme();
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  it("tells the phone the colour of the app's top bar, so its bars blend in (2026-11-30)", () => {
    const metas = () => [...document.head.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')].map((m) => [m.getAttribute("media") ?? "", m.content]);
    saveTheme("nord");
    expect(metas()).toEqual([["", "#353c4a"]]);
    saveTheme("blossom");
    expect(metas()).toEqual([["", "#ffffff"]]);
    // Match my computer: the browser picks the light or the dark one
    saveTheme("system");
    expect(metas()).toEqual([
      ["(prefers-color-scheme: light)", "#ffffff"],
      ["(prefers-color-scheme: dark)", "#1d2a25"],
    ]);
    expect(barColors("dark")).toEqual([{ color: "#1d2a25" }]);
  });

  it("offers the manifest of the theme in use, so an installed app's navigation bar matches (2026-11-30)", () => {
    const link = document.createElement("link");
    link.rel = "manifest";
    link.href = "/manifest.webmanifest";
    document.head.appendChild(link);
    try {
      saveTheme("nord");
      expect(link.getAttribute("href")).toBe("/manifests/nord.webmanifest");
      saveTheme("light");
      expect(link.getAttribute("href")).toBe("/manifest.webmanifest");
    } finally {
      link.remove();
    }
    expect(manifestHref("system", false)).toBe("/manifest.webmanifest");
    expect(manifestHref("system", true)).toBe("/manifests/dark.webmanifest");
  });
});
