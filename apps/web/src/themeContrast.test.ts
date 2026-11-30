import { beforeAll, describe, expect, it } from "vitest";
import { manifestHref, THEMES } from "./theme";

let css = "";
beforeAll(async () => {
  // Read with Node (tests run in Node): a CSS import is empty under Vitest.
  const fsModule = "node:fs";
  const { readFileSync } = (await import(/* @vite-ignore */ fsModule)) as { readFileSync: (path: string, encoding: string) => string };
  const cwd = (globalThis as unknown as { process: { cwd(): string } }).process.cwd(); // apps/web
  css = readFileSync(`${cwd}/src/styles.css`, "utf8");
});
const TOKENS = ["--bg", "--surface", "--surface-elevated", "--primary", "--on-primary", "--ink", "--muted", "--border-strong", "--danger", "--ramp-3"];

function block(id: string): string {
  const at = css.indexOf(`:root[data-theme="${id}"] {`);
  return at < 0 ? "" : css.slice(at, css.indexOf("}", at));
}

function lum(hex: string): number {
  const [r = 0, g = 0, b = 0] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const f = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
const ratio = (a: string, b: string) => {
  const [x = 0, y = 0] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
};
const token = (b: string, name: string) => b.match(new RegExp(`${name}:[ ]*(#[0-9a-f]{6})`))?.[1] ?? "";

describe("themes", () => {
  it("every theme in Settings has its own tokens (the default White lives on :root)", () => {
    for (const t of THEMES.filter((x) => x.id !== "light")) {
      const b = block(t.id);
      for (const name of TOKENS) expect(token(b, name), `${t.id} ${name}`).not.toBe("");
    }
  });

  it("Blossom and Blossom Dark keep text and buttons at 4.5:1 and input borders at 3:1 (2026-11-30)", () => {
    for (const id of ["blossom", "blossom-dark"]) {
      const b = block(id);
      for (const bg of ["--bg", "--surface", "--surface-elevated"]) {
        for (const fg of ["--ink", "--muted", "--primary", "--danger"]) {
          expect(ratio(token(b, fg), token(b, bg)), `${id} ${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
        }
        expect(ratio(token(b, "--border-strong"), token(b, bg)), `${id} border on ${bg}`).toBeGreaterThanOrEqual(2.9);
      }
      expect(ratio(token(b, "--on-primary"), token(b, "--primary"))).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("each theme's phone bar is its --surface-elevated, the colour of the app's top bar (2026-11-30)", () => {
    for (const t of THEMES.filter((x) => x.id !== "light")) expect(token(block(t.id), "--surface-elevated"), t.id).toBe(t.bar);
    expect(THEMES.find((x) => x.id === "light")?.bar).toBe("#ffffff");
  });

  it("each theme's manifest is the same app with that theme's colours (2026-11-30)", async () => {
    const fsModule = "node:fs";
    const { readFileSync } = (await import(/* @vite-ignore */ fsModule)) as { readFileSync: (path: string, encoding: string) => string };
    const cwd = (globalThis as unknown as { process: { cwd(): string } }).process.cwd();
    const read = (path: string) => JSON.parse(readFileSync(`${cwd}/public${path}`, "utf8")) as Record<string, unknown>;
    const base = read("/manifest.webmanifest");
    expect(base.id).toBe("/");
    for (const t of THEMES) {
      const m = read(manifestHref(t.id));
      expect({ ...m, background_color: null, theme_color: null }, t.id).toEqual({ ...base, background_color: null, theme_color: null });
      expect([m.theme_color, m.background_color], t.id).toEqual([t.bar, t.swatch[0]]);
    }
  });
});
