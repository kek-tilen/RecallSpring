import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import {
  dailyLimitText,
  runCommand,
  Transcribe,
  TranscriberSettings,
  type TranscriberNodes,
  type TranscriptionState,
  type TranscriptionView,
} from "./components/Transcription";
import type { Source } from "./types";

beforeAll(() => {
  // jsdom has no <dialog> methods.
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const source = { id: "s1", course_id: "c1", duration_seconds: 72 * 60, transcript_source_id: null } as unknown as Source;

const state = (over: Partial<TranscriptionState>): TranscriptionState => ({
  id: "t1",
  status: "running",
  language: "sl",
  seconds: 72 * 60,
  seconds_done: 24 * 60,
  seconds_counted: 72 * 60,
  pieces: 24,
  pieces_done: 8,
  failed: [],
  recordings_ahead: 0,
  continues_on: null,
  lines: [{ start: 1308, end: 1315, text: "XML Schema opiše elemente." }],
  transcript_source_id: null,
  models: null,
  error: null,
  created_at: "2026-12-04T09:00:00+00:00",
  finished_at: null,
  ...over,
});

const view = (t: TranscriptionState | null, available = true): TranscriptionView => ({
  available,
  minutes_left_today: 60,
  daily_minutes: 60,
  transcription: t,
});

type Route = { status?: number; body: unknown };

function serve(routes: Record<string, Route | ((body: unknown) => Route)>, ui: ReactNode) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, url, body });
    const hit = Object.entries(routes).find(([p]) => `${method} ${url}`.endsWith(p));
    if (!hit) return new Response("{}", { status: 404 });
    const r = typeof hit[1] === "function" ? hit[1](body) : hit[1];
    return new Response(JSON.stringify(r.body), { status: r.status ?? 200, headers: { "Content-Type": "application/json" } });
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
  return calls;
}

describe("Transcribe on a recording", () => {
  it("starts with the chosen language and then shows the progress and lines so far", async () => {
    const calls = serve(
      {
        "GET /api/v1/sources/s1/transcription": { body: view(null) },
        "POST /api/v1/sources/s1/transcription": { status: 201, body: view(state({})) },
      },
      <Transcribe s={source} />,
    );
    expect(await screen.findByText(/the first 60 minutes today, the rest on the next day/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Language"), { target: { value: "sl" } });
    fireEvent.click(screen.getByRole("button", { name: "Transcribe" }));
    expect(await screen.findByText("Transcribing… 24 of 72 min")).toBeTruthy();
    expect(screen.getByText("XML Schema opiše elemente.")).toBeTruthy();
    expect(screen.getByText("21:48")).toBeTruthy();
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ language: "sl" });
  });

  it("says when no transcriber is running and offers no button", async () => {
    serve({ "GET /api/v1/sources/s1/transcription": { body: view(null, false) } }, <Transcribe s={source} />);
    expect(await screen.findByText(/No transcriber is running on this server right now/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Transcribe" })).toBeNull();
  });

  it("shows its place in the queue and stops after a confirmation", async () => {
    const waiting = state({ status: "queued", pieces_done: 0, seconds_done: 0, recordings_ahead: 2, lines: [] });
    const calls = serve(
      {
        "GET /api/v1/sources/s1/transcription": { body: view(waiting) },
        "POST /api/v1/transcriptions/t1/stop": { body: view(state({ status: "stopped" })) },
      },
      <Transcribe s={source} />,
    );
    expect(await screen.findByText("Waiting for its turn")).toBeTruthy();
    expect(screen.getByText("2 recordings before it")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    const dialog = await screen.findByRole("dialog");
    const confirm = [...dialog.querySelectorAll("button")].find((b) => b.textContent === "Stop")!;
    fireEvent.click(confirm);
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/transcriptions/t1/stop"))).toBe(true));
    expect(await screen.findByText("You stopped the last transcription.")).toBeTruthy();
  });

  it("names the parts that failed", async () => {
    serve(
      {
        "GET /api/v1/sources/s1/transcription": {
          body: view(state({ failed: [{ start: 600, end: 780, reason: "decode" }] })),
        },
      },
      <Transcribe s={source} />,
    );
    expect(await screen.findByText(/1 part could not be transcribed \(10:00–13:00\)/)).toBeTruthy();
  });

  it("describes the daily limit", () => {
    expect(dailyLimitText(30 * 60, 60, 60)).toBe("Uses 30 of the 60 minutes you have left today.");
    expect(dailyLimitText(30 * 60, 0, 60)).toMatch(/used up: it starts tomorrow/);
    expect(dailyLimitText(200 * 60, 60, 60)).toMatch(/the rest on the next days/);
  });
});

const nodes: TranscriberNodes = {
  enabled: true,
  nodes: [
    {
      id: "n1",
      name: "desktop",
      token_hint: "ab12",
      model: "small",
      device: "cpu",
      speed: 2.4,
      last_seen_at: "2026-12-04T09:00:00+00:00",
      online: true,
      seconds_today: 3600,
      created_at: "2026-12-01T09:00:00+00:00",
    },
  ],
  learner_daily_minutes: 60,
  server_daily_minutes: 480,
  queue_seconds: 0,
  queue_learners: 0,
};

describe("Settings › Transcription", () => {
  it("is not drawn for anyone but the server's owner", async () => {
    const calls = serve(
      { "GET /api/v1/transcriber/nodes": { status: 403, body: { error: { code: "forbidden", message: "Only the owner." } } } },
      <TranscriberSettings />,
    );
    await waitFor(() => expect(calls.length).toBe(1));
    await waitFor(() => expect(screen.queryByText("Transcription")).toBeNull());
  });

  it("lists transcribers, adds one and shows its token once in the run command", async () => {
    const calls = serve(
      {
        "GET /api/v1/transcriber/nodes": { body: nodes },
        "POST /api/v1/transcriber/nodes": { status: 201, body: { node: { ...nodes.nodes[0], id: "n2", name: "gpu-box" }, token: "rsn_secret" } },
      },
      <TranscriberSettings />,
    );
    expect(await screen.findByText("desktop")).toBeTruthy();
    expect(screen.getByText("CPU · 2.4× real time")).toBeTruthy();
    expect(screen.getByText("now")).toBeTruthy();
    expect(screen.getByText(/The whole server:/).textContent).toContain("8 h");
    fireEvent.click(screen.getByRole("button", { name: "Add a transcriber" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "gpu-box" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("Run gpu-box")).toBeTruthy();
    expect(document.querySelector("pre")?.textContent).toContain("RS_NODE_TOKEN=rsn_secret");
    fireEvent.click(screen.getByLabelText("The machine has an NVIDIA GPU"));
    expect(document.querySelector("pre")?.textContent).toContain("--device nvidia.com/gpu=all");
    expect(document.querySelector("pre")?.textContent).toContain("recallspring-transcriber:cuda");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ name: "gpu-box" });
  });

  it("builds the run command", () => {
    const cmd = runCommand("https://rs.example", "rsn_x");
    expect(cmd).toContain("-e RS_URL=https://rs.example \\\n");
    expect(cmd).toContain("RS_MODEL=small");
    expect(cmd.endsWith("recallspring-transcriber")).toBe(true);
    expect(runCommand("https://rs.example", "rsn_x", true)).toContain("RS_MODEL=large-v3");
  });
});
