import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ServiceStatus } from "./components/ServiceStatus";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function show(status: number, body: object, install?: string) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input instanceof Request ? input.url : input);
    if (url.includes("/health/ready")) return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    return new Response(JSON.stringify({ deployment: "self_hosted", install }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ServiceStatus />
    </QueryClientProvider>,
  );
}

const RUNNING = { status: "ready", checks: { database: true, contracts: true }, worker: { state: "running", last_seen: "2026-11-22T20:10:51Z" } };
const STOPPED = { status: "not_ready", checks: { database: false, contracts: true }, worker: { state: "stopped", last_seen: "2026-11-22T18:00:00Z" } };

describe("running in the background", () => {
  it("shows that the API and the worker run and where the logs are on Windows", async () => {
    show(200, RUNNING, "windows");
    expect(await screen.findByText("API ok")).toBeTruthy();
    expect(screen.getByText("Worker running")).toBeTruthy();
    expect(await screen.findByText("scripts\\logs.ps1")).toBeTruthy();
  });

  it("says what waits when the worker stopped, also when the database is down", async () => {
    show(503, STOPPED, "windows");
    expect(await screen.findByText("API database unavailable")).toBeTruthy();
    expect(screen.getByText("Worker stopped")).toBeTruthy();
    expect(document.body.textContent).toContain("Imports and automatic backups wait");
    expect(await screen.findByText("scripts\\start-local.ps1 -Restart")).toBeTruthy();
  });

  it("names the Docker commands on a Docker server and never the Windows scripts", async () => {
    show(503, STOPPED, "docker");
    expect(await screen.findByText("recallspring start")).toBeTruthy();
    expect(screen.getByText("recallspring status")).toBeTruthy();
    expect(screen.getByText("recallspring logs")).toBeTruthy();
    expect(screen.getByText("--worker")).toBeTruthy();
    expect(document.body.textContent).not.toContain("ps1");
  });

  it("names no commands when the server was started from the source", async () => {
    show(200, RUNNING, "source");
    expect(await screen.findByText("Both run.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("ps1");
    expect(document.body.textContent).not.toContain("recallspring status");
  });
});
