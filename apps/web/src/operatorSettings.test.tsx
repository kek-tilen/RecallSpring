import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingsPage } from "./pages/Settings";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Settings for a learner who is not the operator (ADR-016)", () => {
  it("names the operator for backups and never asks for the server's backups", async () => {
    const urls: string[] = [];
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      urls.push(url);
      if (url.includes("/auth/session"))
        return json({ user: { id: "u2", username: "ana", timezone: "Europe/Ljubljana", assistant: null, operator: false }, expires_at: "2027-01-01T00:00:00Z" });
      if (url.includes("/deleted")) return json({ restorable_days: 30, items: [] });
      return new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/settings#data"]}>
          <SettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/The operator of this RecallSpring backs up the whole server/)).toBeTruthy();
    await waitFor(() => expect(urls.some((u) => u.includes("/auth/session"))).toBe(true));
    expect(urls.some((u) => u.includes("/settings/backup"))).toBe(false);
    expect(screen.queryByRole("heading", { level: 3, name: "Cloud copy" })).toBeNull();
  });
});
