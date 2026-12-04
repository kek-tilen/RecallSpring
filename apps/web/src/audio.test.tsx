import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { AudioProvider, useAudio } from "./components/AudioEngine";
import { MiniPlayer, bars, chapterAt, chapterTarget, cueAt, nextSpeed } from "./components/AudioPlayer";
import { lengthLabel, mediaTime } from "./format";
import { SourcePage } from "./pages/Library";

beforeAll(() => {
  // jsdom has no media playback.
  Object.assign(HTMLMediaElement.prototype, {
    load() {},
    play() {
      return Promise.resolve();
    },
    pause() {},
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const base = {
  course_id: "k1",
  folder_id: null,
  folder: null,
  category: "material",
  byte_size: 1000,
  sha256: "a".repeat(64),
  parse_state: "ready",
  parse_message: null,
  page_count: null,
  uploaded_at: "2026-12-01T10:00:00Z",
  archived: false,
  hidden: false,
  version: 1,
  origin: "upload",
};
const audio = (transcript: string | null) => ({
  ...base,
  id: "a1",
  filename: "Lecture 3.mp3",
  kind: "audio",
  mime_type: "audio/mpeg",
  parse_notes: ["audio"],
  duration_seconds: 2723,
  transcript_source_id: transcript,
});
const vtt = { ...base, id: "t1", filename: "Lecture 3.vtt", kind: "subtitles", parse_notes: [] };

const CUES = [
  { start: 0, end: 4, speaker: "Lecturer", text: "Welcome." },
  { start: 4, end: 9, speaker: null, text: "Today: normal forms." },
];

const CHAPTERS = [
  { start: 0, end: 600, title: "Keys" },
  { start: 600, end: 1500, title: "Normal forms" },
  { start: 1500, end: 2723, title: "Exercises" },
];

function serve(linked: string | null, chapters: typeof CHAPTERS = []) {
  const writes: { url: string; body: unknown }[] = [];
  const calls: string[] = [];
  let current = linked;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input instanceof Request ? input.url : input);
    calls.push(url);
    if (init?.method === "PUT") writes.push({ url, body: JSON.parse(String(init.body)) });
    if (url.endsWith("/sources/a1/transcript") && init?.method === "PUT") {
      current = (JSON.parse(String(init.body)) as { transcript_source_id: string | null }).transcript_source_id;
      return json(audio(current));
    }
    if (url.match(/\/sources\/a1$/)) return json(audio(current));
    if (url.endsWith("/sources/a1/playback"))
      return json({ position_seconds: 754, speed: 1.5, updated_at: "2026-12-01T10:00:00Z", duration_seconds: 2723 });
    if (url.endsWith("/sources/a1/waveform")) return json({ state: "ready", peaks: Array(400).fill(50), duration: 2723, chapters });
    if (url.endsWith("/sources/a1/transcript"))
      return json({ source_id: "t1", filename: "Lecture 3.vtt", timed: true, cues: CUES, paragraphs: [], notes: [] });
    if (url.endsWith("/courses")) return json([{ id: "k1", title: "Databases", color: "violet" }]);
    if (url.includes("/sources?") || url.endsWith("/sources")) return json([audio(current), vtt]);
    return json([]);
  });
  return { writes, calls };
}

function show() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/library/a1"]}>
        <Routes>
          <Route path="/library/:sourceId" element={<SourcePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Audio as material (2026-12-01)", () => {
  it("formats times and lengths", () => {
    expect(mediaTime(65)).toBe("1:05");
    expect(mediaTime(3723)).toBe("1:02:03");
    expect(lengthLabel(40)).toBe("40 s");
    expect(lengthLabel(2723)).toBe("45 min");
    expect(lengthLabel(3900)).toBe("1 h 05 min");
  });

  it("cycles the speed, finds the cue being spoken and draws the bars", () => {
    expect(nextSpeed(1)).toBe(1.25);
    expect(nextSpeed(2)).toBe(0.75);
    expect(nextSpeed(0.75)).toBe(1);
    expect(nextSpeed(1.75)).toBe(1);
    expect(cueAt(CUES, 0)).toBe(0);
    expect(cueAt(CUES, 5)).toBe(1);
    expect(cueAt(CUES, -1)).toBe(-1);
    expect(bars([], 3)).toEqual([34, 34, 34]); // no waveform: an even bar
    expect(bars([10, 90, 20, 40], 2)).toEqual([90, 40]);
  });

  it("finds the chapter and where next and previous go", () => {
    expect(chapterAt([], 10)).toBe(-1);
    expect(chapterAt(CHAPTERS, 0)).toBe(0);
    expect(chapterAt(CHAPTERS, 754)).toBe(1);
    expect(chapterTarget(CHAPTERS, 754, 1)).toBe(1500);
    expect(chapterTarget(CHAPTERS, 754, -1)).toBe(600); // back to the start of this chapter
    expect(chapterTarget(CHAPTERS, 601, -1)).toBe(0); // just started: the one before
    expect(chapterTarget(CHAPTERS, 2000, 1)).toBeNull();
  });

  it("shows the file's chapters: the line, gaps, Next chapter, the list and headings in the transcript", async () => {
    serve("t1", CHAPTERS);
    const { container } = show();
    expect(await screen.findByText("Keys", { selector: ".audio-now b" })).toBeTruthy();
    expect(screen.getByText(/Chapter 1 of 3/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Next chapter" })).toBeTruthy();
    await waitFor(() => expect(container.querySelectorAll(".audio-wave i.gap").length).toBe(4));
    expect(screen.getByRole("button", { name: /Play chapter 3, Exercises, from 25:00/ })).toBeTruthy();
    expect(await screen.findByText("1 · Keys", { selector: ".transcript-chapter" })).toBeTruthy();
  });

  it("opens the full screen on a computer with chapters and transcript as tabs", async () => {
    serve("t1", CHAPTERS);
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Full screen player" }));
    const sheet = await screen.findByRole("dialog", { name: "Player: Lecture 3" });
    const tabs = await screen.findAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(["Chapters", "Transcript"]);
    expect(sheet.classList.contains("with-panel")).toBe(true);
    expect(await screen.findByText("Today: normal forms.", { selector: ".audio-full span" })).toBeTruthy();
    fireEvent.click(tabs[0] as HTMLElement);
    expect(sheet.querySelector(".audio-chapters li.cur")?.textContent).toContain("Keys");
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("shows the player in the course colour with the waveform as the bar, and a transcript that can seek", async () => {
    const { calls } = serve("t1");
    const { container } = show();
    const slider = await screen.findByRole("slider", { name: "Position in Lecture 3" });
    expect(slider.getAttribute("aria-valuemax")).toBe("2723");
    expect(container.querySelector(".audio-card")).toBeTruthy();
    await waitFor(() => expect(container.querySelectorAll(".audio-wave i").length).toBeGreaterThan(30));
    expect(await screen.findByText("Databases · 45:23")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Play" })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Speed .*×, change/ })).toBeTruthy();
    expect(await screen.findByText("Today: normal forms.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "0:04 Today: normal forms." })).toBeTruthy(); // the whole line plays from its time
    expect(screen.getByText(/Listening does not change grades or review dates/)).toBeTruthy();
    await waitFor(() => expect(container.querySelector("audio")?.getAttribute("src")).toBe("/api/v1/sources/a1/audio"));
    expect(calls.some((u) => u.endsWith("/sources/a1/waveform"))).toBe(true);
  });

  it("explains how to add a transcript and links one from the course", async () => {
    const { writes } = serve(null);
    show();
    expect(await screen.findByText(/Transcribe it here, or choose its subtitles or text file above/)).toBeTruthy();
    const select = await screen.findByRole("combobox", { name: "Transcript file" });
    await waitFor(() => expect(select.querySelectorAll("option").length).toBe(2));
    fireEvent.change(select, { target: { value: "t1" } });
    await waitFor(() => expect(writes.some((w) => w.url.endsWith("/sources/a1/transcript"))).toBe(true));
    expect(writes.find((w) => w.url.endsWith("/transcript"))?.body).toEqual({ transcript_source_id: "t1" });
    expect(await screen.findByText("Today: normal forms.")).toBeTruthy();
  });

  it("keeps a small player on other pages, with play, +30 s and close", async () => {
    serve("t1");
    function Start() {
      const p = useAudio();
      useEffect(() => {
        p?.load({ id: "a1", title: "Lecture 3", course: "Databases", color: "violet", duration: 2723 });
      }, []); // eslint-disable-line react-hooks/exhaustive-deps
      return null;
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/review"]}>
          <AudioProvider>
            <Start />
            <MiniPlayer />
          </AudioProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const region = await screen.findByRole("region", { name: "Now playing" });
    expect(region.textContent).toContain("Lecture 3");
    expect(screen.getByRole("link", { name: /Lecture 3/ }).getAttribute("href")).toBe("/library/a1");
    expect(screen.getByRole("button", { name: "Play Lecture 3" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Close the player" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Now playing" })).toBeNull());
  });

  it("opens the full-screen player from the small player on a phone, and closes it", async () => {
    serve("t1");
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("max-width"), media: q }));
    function Start() {
      const p = useAudio();
      useEffect(() => {
        p?.load({ id: "a1", title: "Lecture 3", course: "Databases", color: null, duration: 2723 });
      }, []); // eslint-disable-line react-hooks/exhaustive-deps
      return null;
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/review"]}>
          <AudioProvider>
            <Start />
            <MiniPlayer />
          </AudioProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole("link", { name: /Lecture 3/ }));
    const sheet = await screen.findByRole("dialog", { name: "Player: Lecture 3" });
    expect(sheet.textContent).toContain("Databases · 45:23");
    expect(screen.getByRole("slider", { name: "Position in Lecture 3" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Transcript" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Now playing" })).toBeNull();
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("region", { name: "Now playing" })).toBeTruthy();
    vi.unstubAllGlobals();
  });
});
