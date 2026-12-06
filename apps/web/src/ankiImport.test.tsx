import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnkiReview, makeConceptsMessage } from "./components/AnkiImport";
import type { AnkiImportResult, AnkiImportView } from "./types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const VIEW: AnkiImportView = {
  id: "imp1",
  filename: "Spanish A2.apkg",
  deck: "Spanish A2",
  notes: 6,
  images: 1,
  sounds: 0,
  has_history: true,
  subdecks: [
    { name: "Spanish A2::Food", notes: 4, suggested_course_id: null },
    { name: "Spanish A2::Verbs", notes: 2, suggested_course_id: null },
  ],
  suggested_course_id: "c-es",
  counts: { short: 2, cloze_notes: 1, cloze: 2, long: 1, skipped: 2, reversed: 1 },
  facts: 4,
  skipped_reasons: [{ reason: "Image Occlusion", notes: 1 }],
  examples: {
    short: [{ prompt: "la cuchara", answer: "the spoon" }],
    cloze: [{ prompt: "Yo […] café por la mañana.", answer: "tomo" }],
    long: [],
    skipped: [],
  },
  previous: null,
  expires_at: "2026-12-12T00:00:00Z",
};

const RESULT: AnkiImportResult = {
  created: 4,
  updated: 0,
  duplicates: 0,
  with_history: 1,
  sources: [],
  skipped: 2,
  courses: [{ id: "c-es", title: "Spanish A2", kind: "interest" }],
  update: false,
};

type Call = { method: string; path: string; body: unknown };

function serve(reply: (c: Call) => Response | undefined) {
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const path = new URL(String(url), "http://x").pathname.replace(/^\/api\/v1/, "");
    const call = { method: init?.method ?? "GET", path, body: init?.body ? JSON.parse(String(init.body)) : undefined };
    calls.push(call);
    if (call.path === "/courses" && call.method === "GET")
      return json([
        { id: "c-net", title: "Networks", kind: "course" },
        { id: "c-es", title: "Spanish A2", kind: "interest" },
      ]);
    return reply(call) ?? json({});
  });
  return calls;
}

function show(v: AnkiImportView, presetCourse?: string) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <AnkiReview v={v} presetCourse={presetCourse} onCancel={() => undefined} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Import from Anki (F1)", () => {
  it("preselects the matching interest and imports with the switches the learner chose", async () => {
    const calls = serve((c) => (c.path === "/imports/anki/imp1/import" ? json(RESULT) : undefined));
    show(VIEW);
    const select = (await screen.findByRole("combobox", { name: "Belongs to" })) as HTMLSelectElement;
    await screen.findByRole("option", { name: "Spanish A2" });
    expect(select.value).toBe("c-es");
    expect(screen.getByRole("button", { name: "All into one" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getAllByRole("button", { name: "Examples" })[1]!);
    expect(screen.getByText("Yo […] café por la mañana.")).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: /Keep my Anki review history/ }));
    fireEvent.click(screen.getByRole("button", { name: "Import 4 facts" }));
    await screen.findByText(/Imported into Spanish A2/);
    expect(calls.find((c) => c.path === "/imports/anki/imp1/import")!.body).toEqual({
      reverse: false,
      history: true,
      update: false,
      course_id: "c-es",
    });
    expect(screen.getByText(/4 facts, 1 with your Anki history/)).toBeTruthy();
  });

  it("each sub-deck can go into its own new course, created before the import", async () => {
    let n = 0;
    const calls = serve((c) => {
      if (c.method === "POST" && c.path === "/courses") return json({ id: `new-${++n}`, title: (c.body as { title: string }).title }, 201);
      if (c.path === "/imports/anki/imp1/import") return json({ ...RESULT, courses: [] });
      return undefined;
    });
    show({ ...VIEW, suggested_course_id: null });
    fireEvent.click(await screen.findByRole("button", { name: "Each sub-deck separately" }));
    const names = screen.getAllByRole("textbox") as HTMLInputElement[];
    expect(names.map((i) => i.value)).toEqual(["Food", "Verbs"]);
    fireEvent.click(screen.getByRole("button", { name: "Import 4 facts" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/imports/anki/imp1/import")).toBe(true));
    expect(calls.filter((c) => c.method === "POST" && c.path === "/courses").map((c) => c.body)).toEqual([
      { title: "Food", kind: "course" },
      { title: "Verbs", kind: "course" },
    ]);
    expect((calls.find((c) => c.path === "/imports/anki/imp1/import")!.body as { decks: unknown }).decks).toEqual({
      "Spanish A2::Food": "new-1",
      "Spanish A2::Verbs": "new-2",
    });
  });

  it("a sub-deck can be left out; leaving out all of them waits", async () => {
    const calls = serve((c) => {
      if (c.method === "POST" && c.path === "/courses") return json({ id: "new-1", title: "Verbs" }, 201);
      if (c.path === "/imports/anki/imp1/import") return json({ ...RESULT, courses: [], left_out: ["Spanish A2::Food"] });
      return undefined;
    });
    show({ ...VIEW, suggested_course_id: null });
    fireEvent.click(await screen.findByRole("button", { name: "Each sub-deck separately" }));
    const food = screen.getByRole("combobox", { name: "Spanish A2::Food belongs to" });
    const verbs = screen.getByRole("combobox", { name: "Spanish A2::Verbs belongs to" });
    fireEvent.change(food, { target: { value: "leave-out" } });
    fireEvent.change(verbs, { target: { value: "leave-out" } });
    const importButton = screen.getByRole("button", { name: /^Import/ });
    expect((importButton as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(verbs, { target: { value: "new:course" } });
    expect(screen.getAllByRole("textbox")).toHaveLength(1); // no name field for the left-out one
    fireEvent.click(screen.getByRole("button", { name: /^Import/ }));
    await waitFor(() => expect(calls.some((c) => c.path === "/imports/anki/imp1/import")).toBe(true));
    expect(calls.filter((c) => c.method === "POST" && c.path === "/courses").map((c) => c.body)).toEqual([
      { title: "Verbs", kind: "course" },
    ]);
    expect(calls.find((c) => c.path === "/imports/anki/imp1/import")!.body).toMatchObject({
      decks: { "Spanish A2::Verbs": "new-1" },
      leave_out: ["Spanish A2::Food"],
    });
    expect(await screen.findByText("Left out: Spanish A2::Food.")).toBeTruthy();
  });

  it("nothing is chosen: the import waits for a course", async () => {
    serve(() => undefined);
    show({ ...VIEW, suggested_course_id: null, subdecks: [] });
    await screen.findByRole("combobox", { name: "Belongs to" });
    expect((screen.getByRole("button", { name: "Import 4 facts" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByRole("combobox", { name: "Belongs to" }), { target: { value: "new:interest" } });
    expect((screen.getByRole("textbox", { name: "Name of the new interest" }) as HTMLInputElement).value).toBe("Spanish A2");
    expect((screen.getByRole("button", { name: "Import 4 facts" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("the same deck again offers an update in one click", async () => {
    const calls = serve((c) =>
      c.path === "/imports/anki/imp1/import" ? json({ ...RESULT, created: 0, updated: 1, with_history: 0, update: true }) : undefined,
    );
    show({
      ...VIEW,
      previous: { imported_on: "2026-12-01", course_id: "c-es", course_title: "Spanish A2", changed: 1, new: 0, removed: 0 },
    });
    expect(screen.getByText(/You imported this deck on 2026-12-01 into Spanish A2/)).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Update" }));
    await screen.findByText(/1 fact updated/);
    expect(calls.find((c) => c.path === "/imports/anki/imp1/import")!.body).toEqual({ reverse: false, history: false, update: true });
  });

  it("asks the assistant for concepts with the source id", () => {
    expect(makeConceptsMessage("Spanish A2", { id: "s1", filename: "Spanish A2 (Anki).md" })).toContain("source_id s1");
  });
});
