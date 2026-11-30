import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PomodoroProvider } from "./components/Pomodoro";
import { describeChange, fromWire, isView, toWire, type WireState } from "./focusSync";
import { FocusPage } from "./pages/Focus";
import { DEFAULT_SETTINGS, initialRun, pause, start, type RunState } from "./pomodoro";

// The Focus timer in sync across devices (2026-11-30).

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const SKEW = 5_000; // the server's clock is 5 s ahead of this device's

describe("the shared timer state", () => {
  it("goes to the server's clock and back", () => {
    const run = start(initialRun(DEFAULT_SETTINGS, "k1"), 1_000_000, () => "b1");
    const wire = toWire(run, DEFAULT_SETTINGS, SKEW);
    expect(wire.ends_at).toBe(1_000_000 + 45 * 60_000 + SKEW);
    expect(wire.lengths).toEqual({ focus: 45, short: 10, long: 15, rounds: 4, auto_start: false });
    const back = fromWire(wire, SKEW);
    expect(back.run).toEqual(run);
    expect(back.shared.autoStart).toBe(false);
    expect(isView({ revision: 1, server_time: 1, state: wire })).toBe(true);
    expect(isView({ revision: 1, server_time: 1, state: { ...wire, status: "running", ends_at: null } })).toBe(false);
    expect(isView([])).toBe(false);
  });

  it("says what another device did, but not when a phase simply ran out", () => {
    const idle = initialRun(DEFAULT_SETTINGS);
    const running = start(idle, 0, () => "b1");
    const paused = pause(running, 60_000);
    const brk: RunState = { ...idle, phase: "short", totalMs: 600_000, remainingMs: 600_000 };
    expect(describeChange(idle, running, 0)).toBe("started");
    expect(describeChange(running, paused, 60_000)).toBe("paused");
    expect(describeChange(paused, start(paused, 70_000, () => "x"), 70_000)).toBe("resumed");
    expect(describeChange(running, brk, 60_000)).toBe("skipped_break");
    expect(describeChange(running, brk, running.endsAt!)).toBeNull(); // it ended by itself
    expect(describeChange(paused, idle, 60_000)).toBe("reset");
    expect(describeChange(running, { ...running, courseId: "k2" }, 1)).toBe("course");
    expect(describeChange(running, running, 1)).toBeNull();
  });
});

interface Server {
  revision: number;
  state: WireState | null;
  puts: { base: number; state: WireState }[];
  down: boolean;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function show(server: Server) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
    if (path === "/focus-timer") {
      if (server.down) throw new TypeError("Failed to fetch");
      const view = () => ({ revision: server.revision, state: server.state, server_time: Date.now() + SKEW });
      if (init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as { base_revision: number; state: WireState };
        server.puts.push({ base: body.base_revision, state: body.state });
        if (body.base_revision !== server.revision)
          return json({ code: "timer_changed", message: "Changed elsewhere.", details: { timer: view() } }, 409);
        server.revision += 1;
        server.state = body.state;
      }
      return json(view());
    }
    if (path === "/focus/summary") return json({ today: { date: "2026-11-30", minutes: 0, sessions: 0 }, week_minutes: 0, days: [], by_course: [], recent: [], removed: [], restore_days: 30 });
    return json([]);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <PomodoroProvider>
          <FocusPage />
        </PomodoroProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const comeBack = () => act(() => void window.dispatchEvent(new Event("focus")));

describe("Focus timer in sync across devices (2026-11-30)", () => {
  it("shares a block started here, in the server's time", async () => {
    const server: Server = { revision: 0, state: null, puts: [], down: false };
    show(server);
    await waitFor(() => expect(server.revision).toBe(1)); // joined: this device's timer is the first one
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    await waitFor(() => expect(server.revision).toBe(2));
    expect(server.puts.at(-1)!.base).toBe(1);
    const ends = server.state!.ends_at!;
    expect(Math.abs(ends - (Date.now() + SKEW + 45 * 60_000))).toBeLessThan(2_000);
  });

  it("follows a pause made on the phone and says so", async () => {
    const server: Server = { revision: 0, state: null, puts: [], down: false };
    show(server);
    await waitFor(() => expect(server.revision).toBe(1));
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    await waitFor(() => expect(server.revision).toBe(2));

    const at = Date.now() + SKEW;
    server.state = { ...server.state!, status: "paused", ends_at: null, running_since: null, paused_at: at, remaining_ms: 30 * 60_000 };
    server.revision = 3;
    comeBack();
    expect(await screen.findByText("Paused on another device.", { selector: ".focus-sync-note span" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Resume" })[0]).toBeTruthy();
    expect(screen.getAllByText("30:00").length).toBeGreaterThan(0);
  });

  it("a button pressed before seeing the other device's change is not applied", async () => {
    const server: Server = { revision: 0, state: null, puts: [], down: false };
    show(server);
    await waitFor(() => expect(server.revision).toBe(1));
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    await waitFor(() => expect(server.revision).toBe(2));

    // The phone skipped to the break; this device has not looked yet and presses Pause.
    server.state = { ...server.state!, phase: "short", status: "idle", ends_at: null, running_since: null, block_id: null, block_started_at: null, total_ms: 600_000, remaining_ms: 600_000, focused_ms: 0 };
    server.revision = 3;
    fireEvent.click(screen.getAllByRole("button", { name: "Pause" })[0]!);
    expect(await screen.findByText("Skipped to the break on another device. Press again if you still want to pause.", { selector: ".focus-sync-note span" })).toBeTruthy();
    expect(server.revision).toBe(3);
    expect(screen.getByText(/short break/)).toBeTruthy();
  });

  it("keeps running here when RecallSpring cannot be reached", async () => {
    const server: Server = { revision: 0, state: null, puts: [], down: true };
    show(server);
    expect(await screen.findByText(/Not in sync right now: RecallSpring cannot be reached/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(screen.getAllByRole("button", { name: "Pause" }).length).toBeGreaterThan(0);

    // Back online: this device joins with the block it ran meanwhile.
    server.down = false;
    comeBack();
    await waitFor(() => expect(server.state?.status).toBe("running"));
    await waitFor(() => expect(screen.queryByText(/Not in sync right now/)).toBeNull());
  });

  it("can keep a separate timer on this device", async () => {
    const server: Server = { revision: 0, state: null, puts: [], down: false };
    show(server);
    await waitFor(() => expect(server.revision).toBe(1));
    const sw = screen.getByRole("switch", { name: /Keep the timer in sync/ }) as HTMLInputElement;
    expect(sw.checked).toBe(true);
    expect(screen.getByText("On all your devices")).toBeTruthy();
    fireEvent.click(sw);
    expect(localStorage.getItem("rs-pomodoro-sync")).toBe("off");
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    comeBack();
    await new Promise((r) => setTimeout(r, 20));
    expect(server.revision).toBe(1);
    expect(screen.queryByText("On all your devices")).toBeNull();
  });
});
