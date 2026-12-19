import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MessageToLearners, ServerMessageNotice } from "./components/ServerMessage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const wrap = (node: React.ReactNode) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);
const shown = { id: "m1", title: "RecallSpring was not available", text: "From 14:20.\n<b>Sorry</b>", created_at: "2026-12-19T15:20:00Z" };

function server(first: object | null) {
  let message: object | null = first;
  const calls: { url: string; body: Record<string, unknown> }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    if (init?.method === "POST") {
      const body = init.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      calls.push({ url, body });
      message = url.endsWith("/take-back") ? null : { ...shown, ...body, until: "2026-12-26T15:20:00Z", ended: false, closed_by: 0 };
    }
    return json({ message, learners: 2 });
  });
  return calls;
}
const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;

describe("Settings › Server › Message to learners", () => {
  it("starts from a template and waits until its blanks are filled in", async () => {
    const calls = server(null);
    wrap(<MessageToLearners />);
    fireEvent.click(await screen.findByRole("button", { name: "After an outage" }));
    expect(button("Show to learners").disabled).toBe(true);
    expect(screen.getByRole("status").textContent).toContain("[brackets]");
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "It did not answer from 14:20 to 15:07. We are sorry." } });
    fireEvent.change(screen.getByLabelText("Show it for"), { target: { value: "3" } });
    fireEvent.click(button("Show to learners"));
    expect(await screen.findByText(/0 of 2 learners closed it/)).toBeTruthy();
    expect(calls).toEqual([
      { url: "/api/v1/server/message", body: { title: "RecallSpring was not available", text: "It did not answer from 14:20 to 15:07. We are sorry.", days: 3 } },
    ]);
  });

  it("shows the one that is out, and takes it back", async () => {
    const calls = server({ ...shown, until: "2026-12-26T15:20:00Z", ended: false, closed_by: 1 });
    wrap(<MessageToLearners />);
    expect(await screen.findByText(/1 of 2 learners closed it/)).toBeTruthy();
    fireEvent.click(button("Take it back"));
    expect(await screen.findByRole("button", { name: "Show to learners" })).toBeTruthy();
    expect(calls[0]!.url).toBe("/api/v1/server/message/take-back");
  });

  it("offers the form again when its days are over", async () => {
    server({ ...shown, until: "2026-12-18T15:20:00Z", ended: true, closed_by: 1 });
    wrap(<MessageToLearners />);
    expect(await screen.findByRole("button", { name: "Show to learners" })).toBeTruthy();
    expect(screen.queryByText(/closed it/)).toBeNull();
  });
});

describe("Today", () => {
  it("shows the message as plain text and closes it", async () => {
    const calls = server(null);
    const { container } = wrap(<ServerMessageNotice m={shown} />);
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain("<b>Sorry</b>");
    fireEvent.click(button("Close"));
    await waitFor(() => expect(calls).toEqual([{ url: "/api/v1/server-message/close", body: { id: "m1" } }]));
  });
});
