import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WeekMinutes, minutesWords } from "./components/WeekMinutes";
import { SettingsPage } from "./pages/Settings";

// Minutes a day as a week of bars with one day stepper, saved by itself (2026-12-05).

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function Week({ start }: { start: number[] }) {
  const [v, setV] = useState(start);
  return <WeekMinutes value={v} onChange={setV} />;
}

describe("Week of minutes", () => {
  it("moves a day in steps of 15 with the keyboard and the stepper, from 0 to 6 hours", () => {
    render(<Week start={[60, 60, 60, 60, 60, 90, 90]} />);
    const monday = screen.getByRole("slider", { name: "Monday" });
    expect(monday.getAttribute("aria-valuetext")).toBe("1 h");
    fireEvent.keyDown(monday, { key: "ArrowUp" });
    expect(monday.getAttribute("aria-valuenow")).toBe("75");
    fireEvent.keyDown(monday, { key: "End" });
    expect(monday.getAttribute("aria-valuenow")).toBe("360");
    expect(screen.getByRole("button", { name: "More minutes on Monday" })).toHaveProperty("disabled", true);
    fireEvent.keyDown(monday, { key: "Home" });
    expect(monday.getAttribute("aria-valuenow")).toBe("0");
    // the stepper follows the chosen day
    fireEvent.focus(screen.getByRole("slider", { name: "Saturday" }));
    fireEvent.click(screen.getByRole("button", { name: "Fewer minutes on Saturday" }));
    expect(screen.getByRole("slider", { name: "Saturday" }).getAttribute("aria-valuenow")).toBe("75");
    expect(screen.getByText(/This week: 6 h 45\./)).toBeTruthy();
  });

  it("keeps a day set above 6 hours before the chart", () => {
    render(<Week start={[480, 0, 0, 0, 0, 0, 0]} />);
    expect(screen.getByRole("slider", { name: "Monday" }).getAttribute("aria-valuemax")).toBe("480");
    expect(minutesWords(480)).toBe("8 h");
    expect(minutesWords(45)).toBe("45 min");
  });
});

describe("Study settings save by themselves", () => {
  it("saves a change after a moment and says Saved, without a Save button", async () => {
    const puts: unknown[] = [];
    const study = { weekly_minutes: [60, 60, 60, 60, 60, 90, 90], maintenance_percent: 15, style_percent: 75, interest_percent: 0, learn_first: true, focus: null };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
      if (path === "/settings/study" && init?.method === "PUT") {
        puts.push(JSON.parse(String(init.body)));
        return new Response(JSON.stringify({ ...study, ...(puts.at(-1) as object) }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      if (path === "/settings/study") return new Response(JSON.stringify(study), { status: 200, headers: { "Content-Type": "application/json" } });
      return new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/settings"]}>
          <SettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const monday = await screen.findByRole("slider", { name: "Monday" });
    expect(screen.queryByRole("button", { name: "Save study settings" })).toBeNull();
    fireEvent.keyDown(monday, { key: "ArrowUp" });
    fireEvent.keyDown(monday, { key: "ArrowUp" });
    await waitFor(() => expect(puts).toHaveLength(1), { timeout: 3000 });
    expect((puts[0] as { weekly_minutes: number[] }).weekly_minutes).toEqual([90, 60, 60, 60, 60, 90, 90]);
    await waitFor(() => expect(document.querySelector(".saved.on")?.textContent).toBe("Saved"));
  });
});
