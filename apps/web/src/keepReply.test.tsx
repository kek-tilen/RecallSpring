import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { KeepReply, replyTitle } from "./pages/Chat";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Keep in Library (F3)", () => {
  it("names the document by its first heading, else its first line", () => {
    expect(replyTitle("Sure!\n\n## TCP vs UDP\n\n| a | b |")).toBe("TCP vs UDP");
    expect(replyTitle("**Summary** of week 3\nmore")).toBe("Summary of week 3");
    expect(replyTitle("   ")).toBe("Chat reply");
  });

  it("saves the reply as written by the assistant only when the learner presses Keep", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response(JSON.stringify({ id: "s9" }), { status: 201, headers: { "Content-Type": "application/json" } }));
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <KeepReply text={"## Ports\n\n| 22 | ssh |"} courseId="course-1" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Keep in Library" }));
    expect(fetch).not.toHaveBeenCalled();
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Ports");
    fireEvent.click(screen.getByRole("button", { name: "Keep" }));
    await screen.findByText(/Kept in your Library as written by your assistant/);
    const [url, init] = fetch.mock.calls[0]!;
    expect(String(url)).toContain("/sources/text");
    expect(JSON.parse(String(init?.body))).toEqual({
      course_id: "course-1",
      title: "Ports",
      text: "## Ports\n\n| 22 | ssh |",
      format: "markdown",
      written_by_assistant: true,
    });
    await waitFor(() => expect(screen.getByRole("link", { name: "Open it" }).getAttribute("href")).toBe("/library/s9"));
  });
});
