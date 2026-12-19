import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { failureDetails } from "./pages/Failed";
import { routes } from "./routes";

const broken = vi.hoisted(() => ({ guide: true, login: true, layout: false }));

vi.mock("./pages/Guide", () => ({
  GuidePage: () => {
    if (broken.guide) throw new TypeError("l is not a function");
    return <h1>Guide</h1>;
  },
}));
vi.mock("./pages/Login", () => ({
  LoginPage: () => {
    if (broken.login) throw new Error("sign-in broke");
    return <h1>Sign in</h1>;
  },
}));
vi.mock("./pages/Home", () => ({ HomePage: () => <h1>Today</h1> }));
vi.mock("./components/BrandMark", () => ({ BrandMark: () => <svg /> }));
vi.mock("./components/AudioPlayer", async (original) => ({
  ...(await original<object>()),
  MiniPlayer: () => {
    if (broken.layout) throw new Error("the shell broke");
    return null;
  },
}));

const user = { id: "u1", username: "ana", timezone: "UTC", onboarded_at: "2026-12-01T00:00:00Z" };

function open(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  Object.assign(broken, { guide: true, login: true, layout: false });
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => new Response(JSON.stringify(String(url).includes("/auth/") ? { user } : { items: [] }), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("A page that cannot be drawn", () => {
  it("says so inside the app, keeps the menu and goes on from there", async () => {
    open("/guide");
    const title = await screen.findByRole("heading", { level: 1, name: "This page stopped working" });
    expect(document.activeElement).toBe(title);
    expect(screen.queryByText(/Unexpected Application Error/)).toBeNull();
    expect(screen.getAllByRole("navigation", { name: "Main" }).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Reload the page" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Go to Today" }));
    expect(await screen.findByRole("heading", { name: "Today" })).toBeTruthy();
    expect(screen.queryByText("This page stopped working")).toBeNull();
  });

  it("opens the page again from the menu once it works", async () => {
    open("/guide");
    await screen.findByText("This page stopped working");
    broken.guide = false;
    fireEvent.click(screen.getByRole("link", { name: "Help: the Guide" }));
    expect(await screen.findByRole("heading", { name: "Guide" })).toBeTruthy();
  });

  it("takes the whole screen outside the app, without the code in the link", async () => {
    open("/login?next=%2Fsettings#code=secret-code");
    expect(await screen.findByText("This page stopped working")).toBeTruthy();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.getByRole("link", { name: "Go to Today" }).getAttribute("href")).toBe("/");
    const details = screen.getByLabelText("Details of the error").textContent ?? "";
    expect(details).toContain("Error: sign-in broke");
    expect(details).toContain("Page: /login\n");
    expect(details).not.toContain("secret-code");
  });

  it("takes the whole screen when the menu itself fails", async () => {
    broken.layout = true;
    open("/");
    expect(await screen.findByText("This page stopped working")).toBeTruthy();
    expect(screen.queryByRole("navigation")).toBeNull();
  });
});

describe("The details", () => {
  const at = new Date("2026-12-19T08:00:00Z");
  it("hold the error, a few places, the page, the time and the browser", () => {
    const e = new TypeError("l is not a function");
    e.stack = ["TypeError: l is not a function", ...Array.from({ length: 40 }, (_, i) => `    at f${i} (index.js:1:${i})`)].join("\n");
    const text = failureDetails(e, "/settings", at, "Test browser");
    expect(text.split("\n")[0]).toBe("TypeError: l is not a function");
    expect(text.match(/ at f/g)?.length).toBe(12);
    expect(text).toContain("Page: /settings\nTime: 2026-12-19T08:00:00.000Z\nBrowser: Test browser");
  });
  it("stand for something that is not an error as well", () => {
    expect(failureDetails("words from a page", "/", at, "b").split("\n")[0]).toBe("Unknown error");
  });
});
