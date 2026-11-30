import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { PagesInfo } from "./components/SourceViews";
import { SourcePage } from "./pages/Library";

beforeAll(() => {
  Object.assign(HTMLDialogElement.prototype, {
    showModal(this: HTMLDialogElement) {
      this.setAttribute("open", "");
    },
    close(this: HTMLDialogElement) {
      this.removeAttribute("open");
    },
  });
  Element.prototype.scrollIntoView = () => {};
});

beforeEach(() => localStorage.clear());

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const source = (kind: string, filename: string) => ({
  id: "s1",
  course_id: "k1",
  folder_id: null,
  folder: null,
  filename,
  kind,
  category: "material",
  byte_size: 1000,
  sha256: "a".repeat(64),
  parse_state: "ready",
  parse_message: null,
  parse_notes: [],
  page_count: 3,
  uploaded_at: "2026-11-30T10:00:00Z",
  archived: false,
  hidden: false,
  version: 1,
  origin: "upload",
});

const section = (n: number) => ({
  id: `sec${n}`,
  position: n,
  page: n,
  heading: null,
  citation_label: `slide ${n}`,
  text: `Text on slide ${n}`,
});

function serve(kind: string, filename: string, info: Partial<PagesInfo>) {
  const calls: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input instanceof Request ? input.url : input);
    calls.push(url);
    if (url.match(/\/sources\/s1$/)) return json(source(kind, filename));
    if (url.includes("/sources/s1/pages")) return json({ state: "ready", label: "page", count: 3, reason: null, version: "p1", ...info });
    if (url.includes("/sources/s1/sections")) {
      const at = new URL(url, "http://x").searchParams;
      const offset = at.get("section") === "sec2" || at.get("page") === "2" ? 1 : 0;
      return json({ sections: [section(1), section(2), section(3)].slice(offset), total: 3, offset, limit: 25 });
    }
    if (url.includes("/sections/sec2")) return json(section(2));
    return json([]);
  });
  return calls;
}

function Where() {
  const at = useLocation();
  return <span data-testid="at">{at.pathname + at.search}</span>;
}

function show(path = "/library/s1") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/library/:sourceId"
            element={
              <>
                <SourcePage />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("A file's Pages and Text (2026-11-30)", () => {
  it("shows a PDF's pages first, drawn by the server, and opens one large", async () => {
    serve("pdf", "Lecture.pdf", {});
    show();
    const pages = await screen.findByRole("tab", { name: /Pages/ });
    expect(pages.getAttribute("aria-selected")).toBe("true");
    expect(pages.textContent).toContain("3 pages");
    const open = await screen.findByRole("button", { name: "Open Page 2 large" });
    expect(open.querySelector("img")!.getAttribute("src")).toBe("/api/v1/sources/s1/pages/2?size=screen&v=p1");
    fireEvent.click(open);
    const viewer = screen.getByRole("dialog", { name: "Page viewer" });
    expect(viewer.textContent).toContain("Page 2 of 3");
    expect(within(viewer).getByRole("img").getAttribute("src")).toBe("/api/v1/sources/s1/pages/2?size=large&v=p1");
    fireEvent.keyDown(viewer, { key: "ArrowRight" });
    expect(viewer.textContent).toContain("Page 3 of 3");
  });

  it("goes to a page from the page bar and with the arrow keys", async () => {
    serve("pptx", "Deck.pptx", { label: "slide" });
    show();
    const box = (await screen.findByRole("textbox", { name: "Go to slide" })) as HTMLInputElement;
    expect(box.value).toBe("1");
    fireEvent.change(box, { target: { value: "3" } });
    fireEvent.submit(box.closest("form")!);
    expect(box.value).toBe("3");
    expect((screen.getByRole("button", { name: "Next slide" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(document.body, { key: "ArrowLeft" });
    expect(box.value).toBe("2");
  });

  it("remembers Text in this browser and links each section back to its slide", async () => {
    serve("pptx", "Deck.pptx", { label: "slide" });
    const first = show();
    fireEvent.click(await screen.findByRole("tab", { name: /Text/ }));
    expect(await screen.findByText("Text on slide 2")).toBeTruthy();
    expect(localStorage.getItem("rs-source-view")).toBe("text");
    first.unmount();

    show();
    expect(await screen.findByText("Text on slide 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "See slide 2" }));
    expect(await screen.findByRole("textbox", { name: "Go to slide" })).toBeTruthy();
    expect(localStorage.getItem("rs-source-view")).toBe("text"); // a link is not a new choice
  });

  it("opens a citation at its slide, with Show from the start", async () => {
    serve("pptx", "Deck.pptx", { label: "slide" });
    show("/library/s1?section=sec2");
    expect(await screen.findByText(/Opened at/)).toBeTruthy();
    expect(screen.getByText("slide 2", { selector: "b" })).toBeTruthy();
    expect(((await screen.findByRole("textbox", { name: "Go to slide" })) as HTMLInputElement).value).toBe("2");
    fireEvent.click(screen.getByRole("button", { name: "Show from the start" }));
    await waitFor(() => expect(screen.getByTestId("at").textContent).toBe("/library/s1"));
    expect(screen.queryByText(/Opened at/)).toBeNull();
  });

  it("without pages, a citation opens the text at the cited section", async () => {
    const calls = serve("docx", "Report.docx", { state: "unavailable", reason: "renderer_unavailable", count: null });
    show("/library/s1?section=sec2");
    expect(await screen.findByText(/Opened at/)).toBeTruthy();
    expect(calls.some((u) => u.includes("/sources/s1/sections?section=sec2"))).toBe(true);
  });

  it("says plainly when Word and PowerPoint pages need LibreOffice, and keeps the text", async () => {
    serve("docx", "Report.docx", { state: "unavailable", reason: "renderer_unavailable", count: null });
    show();
    expect(await screen.findByText(/Pages of Word and PowerPoint files are not shown on this server/)).toBeTruthy();
    const pages = screen.getByRole("tab", { name: /Pages/ });
    expect(pages.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByRole("tab", { name: /Text/ }).getAttribute("aria-selected")).toBe("true");
    expect(await screen.findByText("Text on slide 1")).toBeTruthy();
    fireEvent.click(pages);
    expect(screen.getByRole("tab", { name: /Text/ }).getAttribute("aria-selected")).toBe("true");
  });

  it("while LibreOffice prepares the slides, says so", async () => {
    serve("pptx", "Deck.pptx", { state: "preparing", label: "slide", count: null });
    show();
    expect(await screen.findByText("Preparing the slides…")).toBeTruthy();
  });

  it("text files keep the one Extracted text card", async () => {
    serve("markdown", "notes.md", { state: "none" });
    show();
    expect(await screen.findByRole("heading", { name: "Extracted text" })).toBeTruthy();
    expect(screen.queryByRole("tab")).toBeNull();
  });
});
