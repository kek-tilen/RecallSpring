import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CompareRow, OperatorNote, OperatorReminder, PrivacyRow, type OperatorInfo } from "./components/Privacy";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const unnamed: OperatorInfo = {
  name: null,
  contact: null,
  contact_kind: null,
  named: false,
  privacy_url: "https://recallspring.org/privacy/",
  retention_url: "https://recallspring.org/retention/",
};
const named: OperatorInfo = { ...unnamed, name: "Example Study Group", contact: "privacy@example.org", contact_kind: "email", named: true };

function show(info: OperatorInfo, ui: ReactNode) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    expect(String(input)).toContain("/auth/operator");
    return new Response(JSON.stringify(info), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Who runs this server", () => {
  it("names the operator under the join and sign-in forms, with both policies", async () => {
    show(named, <OperatorNote />);
    expect(await screen.findByText("Example Study Group")).toBeTruthy();
    expect(screen.getByRole("link", { name: "privacy@example.org" }).getAttribute("href")).toBe("mailto:privacy@example.org");
    expect(screen.getByRole("link", { name: "Privacy Notice" }).getAttribute("href")).toBe("https://recallspring.org/privacy/");
    expect(screen.getByRole("link", { name: "Data retention" }).getAttribute("href")).toBe("https://recallspring.org/retention/");
  });

  it("says when the server has not named its operator", async () => {
    show(unnamed, <OperatorNote />);
    expect(await screen.findByText(/This server has not named its operator yet\. Ask the person who invited you\./)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Privacy Notice" })).toBeTruthy();
  });

  it("opens a web contact in a new tab", async () => {
    show({ ...named, contact: "https://example.org/contact", contact_kind: "web" }, <PrivacyRow />);
    const link = await screen.findByRole("link", { name: "https://example.org/contact" });
    expect(link.getAttribute("href")).toBe("https://example.org/contact");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.getByRole("heading", { level: 3, name: "Privacy" })).toBeTruthy();
  });

  it("reminds the operator to name themselves, and says how learners see it once named", async () => {
    show(unnamed, <OperatorReminder />);
    expect(await screen.findByText("Name this server's operator.")).toBeTruthy();
    expect(screen.getByText("RS_OPERATOR_NAME")).toBeTruthy();
    cleanup();
    vi.restoreAllMocks();
    show(named, <OperatorReminder />);
    expect(await screen.findByText(/Learners see this server as run by/)).toBeTruthy();
  });
});

describe("When the server does not say who runs it", () => {
  it("still links both policies", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response("{}", { status: 503, headers: { "Content-Type": "application/json" } }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}>{<OperatorNote />}</QueryClientProvider>);
    expect(await screen.findByText(/Who runs this server could not be loaded/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Privacy Notice" }).getAttribute("href")).toBe("https://recallspring.org/privacy/");
    expect(screen.getByRole("link", { name: "Data retention" })).toBeTruthy();
  });
});

describe("Comparing review methods", () => {
  it("is the learner's switch, and says that turning it off deletes the results", async () => {
    let on = false;
    const sent: unknown[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      expect(String(input)).toContain("/settings/study");
      if (init?.method === "PUT") {
        sent.push(JSON.parse(String(init.body)));
        on = (sent.at(-1) as { compare_schedules: boolean }).compare_schedules;
      }
      return new Response(JSON.stringify({ compare_schedules: on }), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}>{<CompareRow />}</QueryClientProvider>);
    const box = (await screen.findByRole("switch", { name: /Compare review methods/ })) as HTMLInputElement;
    expect(box.checked).toBe(false);
    fireEvent.click(box);
    expect(await screen.findByText(/Turning this off deletes it/)).toBeTruthy();
    await waitFor(() => expect(sent).toEqual([{ compare_schedules: true }]));
    await waitFor(() => expect(box.disabled).toBe(false));
    fireEvent.click(box);
    await waitFor(() => expect(sent).toEqual([{ compare_schedules: true }, { compare_schedules: false }]));
  });
});
