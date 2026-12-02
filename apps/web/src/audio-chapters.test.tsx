import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { addAt, conceptsIn, stuckMessage } from "./components/AudioChapters";
import { SourcePage } from "./pages/Library";
import type { Source } from "./types";

beforeAll(() => {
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
  filename: "Lecture 5.mp3",
  kind: "audio",
  mime_type: "audio/mpeg",
  parse_notes: ["audio"],
  duration_seconds: 2490,
  transcript_source_id: transcript,
});

const SUGGESTED = [
  { start: 0, end: 402, title: "Why keys matter" },
  { start: 402, end: 1025, title: "Functional dependencies" },
  { start: 1025, end: 2490, title: "Second and third normal form" },
];
const CONCEPTS = [
  { id: "c1", term: "Candidate key", start: 0, end: 300 },
  { id: "c2", term: "3NF", start: 1500, end: 1800 },
];

interface Wave {
  chapters: typeof SUGGESTED;
  chapters_origin: string | null;
  own_chapters: string | null;
  suggested: typeof SUGGESTED | null;
  suggested_by: string | null;
}

function serve(transcript: string | null, wave: Wave) {
  const writes: { url: string; method: string; body: unknown }[] = [];
  let current = { state: "ready", peaks: Array(400).fill(50), duration: 2490, ...wave };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input instanceof Request ? input.url : input);
    const method = init?.method ?? "GET";
    if (method !== "GET") writes.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : null });
    if (url.endsWith("/sources/a1/chapters") && method === "PUT") {
      const body = JSON.parse(String(init?.body)) as { chapters: { start: number; title: string }[] };
      current = {
        ...current,
        chapters: body.chapters.map((c, i, all) => ({ ...c, end: all[i + 1]?.start ?? 2490 })),
        chapters_origin: "yours",
        suggested: null,
        suggested_by: null,
      };
      return json(current);
    }
    if (url.endsWith("/sources/a1/chapters/suggestion") && method === "DELETE") {
      current = { ...current, suggested: null, suggested_by: null };
      return json(current);
    }
    if (url.match(/\/sources\/a1$/)) return json(audio(transcript));
    if (url.endsWith("/sources/a1/playback"))
      return json({
        position_seconds: 754,
        furthest_seconds: 1390,
        speed: 1,
        updated_at: "2026-12-01T10:00:00Z",
        duration_seconds: 2490,
      });
    if (url.endsWith("/sources/a1/waveform")) return json(current);
    if (url.endsWith("/sources/a1/transcript"))
      return json({
        source_id: "t1",
        filename: "Lecture 5.vtt",
        timed: true,
        cues: [{ start: 0, end: 4, speaker: null, text: "Welcome." }],
        paragraphs: [],
        notes: [],
        concepts: CONCEPTS,
      });
    if (url.endsWith("/courses")) return json([{ id: "k1", title: "Databases", color: "violet" }]);
    if (url.includes("/sources?") || url.endsWith("/sources")) return json([audio(transcript)]);
    return json([]);
  });
  return { writes };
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

const none: Wave = { chapters: [], chapters_origin: null, own_chapters: null, suggested: null, suggested_by: null };

describe("Audio step 3: chapters and Check what stuck (2026-12-02)", () => {
  it("adds a chapter where the player is, keeping the first at 0", () => {
    expect(addAt([], 125.37)).toEqual([
      { start: 0, title: "Chapter 1" },
      { start: 125.4, title: "Chapter 2" },
    ]);
    const two = addAt([], 125);
    expect(addAt(two, 125.4)).toBe(two); // the same second: nothing added
    expect(addAt(two, 60).map((d) => d.start)).toEqual([0, 60, 125]);
  });

  it("picks the concepts of a part and writes the message", () => {
    expect(conceptsIn(CONCEPTS, 0, 754, false).map((c) => c.term)).toEqual(["Candidate key"]);
    expect(conceptsIn(CONCEPTS, 0, 754, true)).toHaveLength(2);
    const untimed = [{ id: "c9", term: "Keys", start: null, end: null }];
    expect(conceptsIn(untimed, 0, 10, false)).toHaveLength(1); // no times at all: every concept counts
    const s = audio("t1") as unknown as Source;
    const msg = stuckMessage(s, 0, 754, false, ["Candidate key"]);
    expect(msg).toContain('"Lecture 5" (source_id a1, course_id k1), the part from 0:00 to 12:34');
    expect(msg).toContain("Ask me 3 open questions on these concepts");
    expect(msg).toContain("Candidate key");
    expect(stuckMessage(s, 0, 2490, true, [])).toContain("first propose the concepts");
  });

  it("shows a suggestion as a preview and saves it as the learner's on Accept", async () => {
    const { writes } = serve("t1", { ...none, suggested: SUGGESTED, suggested_by: "Codex · gpt-6-luna" });
    const { container } = show();
    const card = (await screen.findByText("Suggested")).closest("section") as HTMLElement;
    expect(within(card).getByText("by Codex · gpt-6-luna · from the transcript")).toBeTruthy();
    expect(within(card).getByText("Functional dependencies")).toBeTruthy();
    // The preview is on the waveform too: the chapter line above it.
    await waitFor(() =>
      expect(container.querySelector(".audio-now-name")?.textContent).toBe("Chapter 1 of 3 · Why keys matter"),
    );
    fireEvent.click(within(card).getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).toMatchObject({
      method: "PUT",
      body: { accept_suggestion: true, chapters: [{ start: 0, title: "Why keys matter" }, {}, {}] },
    });
    expect(await screen.findByText("yours")).toBeTruthy();
  });

  it("edits a suggestion before accepting it, and dismisses another", async () => {
    const { writes } = serve("t1", { ...none, suggested: SUGGESTED, suggested_by: null });
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const title = screen.getByRole("textbox", { name: "Title of chapter 3, from 17:05" });
    fireEvent.change(title, { target: { value: "2NF and 3NF" } });
    fireEvent.click(screen.getByRole("button", { name: "Remove chapter 2" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]?.body).toEqual({
      accept_suggestion: true,
      chapters: [
        { start: 0, title: "Why keys matter" },
        { start: 1025, title: "2NF and 3NF" },
      ],
    });
  });

  it("dismisses a suggestion", async () => {
    const { writes } = serve("t1", { ...none, suggested: SUGGESTED, suggested_by: null });
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(writes[0]).toMatchObject({ method: "DELETE" }));
    expect(writes[0]?.url).toMatch(/\/sources\/a1\/chapters\/suggestion$/);
    expect(await screen.findByText("This recording has no chapters.", { exact: false })).toBeTruthy();
  });

  it("offers Check what stuck with what was heard and the concepts of that part", async () => {
    serve("t1", { ...none, chapters: SUGGESTED, chapters_origin: "transcript", own_chapters: "transcript" });
    show();
    const card = (await screen.findByText("After listening")).closest("section") as HTMLElement;
    expect(await within(card).findByText(/0:00–23:10 · chapters 1–3/)).toBeTruthy();
    expect(within(card).getByRole("radio", { name: /What you heard/ })).toHaveProperty("checked", true);
    expect(await within(card).findByText("Candidate key")).toBeTruthy();
    expect(within(card).queryByText("3NF")).toBeNull(); // heard up to 23:10; 3NF comes at 25:00
    fireEvent.click(within(card).getByRole("radio", { name: /The whole recording/ }));
    expect(within(card).getByText("3NF")).toBeTruthy();
    expect(within(card).getByRole("button", { name: /Check what stuck \(3 questions\)/ })).toBeTruthy();
    expect(screen.getByText("from the transcript")).toBeTruthy();
  });

  it("says the assistant cannot listen without a transcript", async () => {
    serve(null, none);
    show();
    const card = (await screen.findByText("After listening")).closest("section") as HTMLElement;
    expect(within(card).getByRole("button", { name: "Check what stuck (3 questions)" })).toHaveProperty(
      "disabled",
      true,
    );
    expect(within(card).getByText(/Your assistant cannot listen/)).toBeTruthy();
  });
});
