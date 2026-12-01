import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cueAt, nextSpeed } from "./components/AudioPlayer";
import { lengthLabel, mediaTime } from "./format";
import { SourcePage } from "./pages/Library";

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

function serve(linked: string | null) {
  const writes: { url: string; body: unknown }[] = [];
  let current = linked;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input instanceof Request ? input.url : input);
    if (init?.method === "PUT") writes.push({ url, body: JSON.parse(String(init.body)) });
    if (url.endsWith("/sources/a1/transcript") && init?.method === "PUT") {
      current = (JSON.parse(String(init.body)) as { transcript_source_id: string | null }).transcript_source_id;
      return json(audio(current));
    }
    if (url.match(/\/sources\/a1$/)) return json(audio(current));
    if (url.endsWith("/sources/a1/playback"))
      return json({ position_seconds: 754, speed: 1.5, updated_at: "2026-12-01T10:00:00Z", duration_seconds: 2723 });
    if (url.endsWith("/sources/a1/transcript"))
      return json({ source_id: "t1", filename: "Lecture 3.vtt", timed: true, cues: CUES, paragraphs: [], notes: [] });
    if (url.includes("/sources?") || url.endsWith("/sources")) return json([audio(current), vtt]);
    return json([]);
  });
  return writes;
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

  it("cycles the speed and finds the cue being spoken", () => {
    expect(nextSpeed(1)).toBe(1.25);
    expect(nextSpeed(2)).toBe(0.75);
    expect(cueAt(CUES, 0)).toBe(0);
    expect(cueAt(CUES, 5)).toBe(1);
    expect(cueAt(CUES, -1)).toBe(-1);
  });

  it("plays the file inline with the speed button and a transcript that can seek", async () => {
    serve("t1");
    const { container } = show();
    await screen.findByText("Listen");
    const el = container.querySelector("audio");
    expect(el?.getAttribute("src")).toBe("/api/v1/sources/a1/audio");
    expect(el?.hasAttribute("controls")).toBe(true);
    expect(screen.getByRole("button", { name: /Playback speed 1×/ })).toBeTruthy();
    expect(await screen.findByText("Today: normal forms.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Play from 0:04" })).toBeTruthy();
    expect(screen.getAllByText("45 min").length).toBeGreaterThan(0); // Details: Length
    expect(screen.getByText(/Listening does not change grades or review dates/)).toBeTruthy();
  });

  it("explains how to add a transcript and links one from the course", async () => {
    const writes = serve(null);
    show();
    expect(await screen.findByText(/Choose the subtitles or text file of this recording/)).toBeTruthy();
    const select = await screen.findByRole("combobox", { name: "Transcript file" });
    await waitFor(() => expect(select.querySelectorAll("option").length).toBe(2));
    fireEvent.change(select, { target: { value: "t1" } });
    await waitFor(() => expect(writes.some((w) => w.url.endsWith("/sources/a1/transcript"))).toBe(true));
    expect(writes.find((w) => w.url.endsWith("/transcript"))?.body).toEqual({ transcript_source_id: "t1" });
    expect(await screen.findByText("Today: normal forms.")).toBeTruthy();
  });
});
