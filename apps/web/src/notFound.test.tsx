import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";
import { NotFoundPage } from "./pages/NotFound";

function at(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/" element={<h1>Today</h1>} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("An unknown address", () => {
  it("names the address and offers Today, Courses and Recently deleted", () => {
    at("/libary/old-link");
    expect(screen.getByRole("heading", { level: 1, name: "This page is not here" })).toBeTruthy();
    expect(screen.getByText("/libary/old-link")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Courses" }).getAttribute("href")).toBe("/courses");
    expect(screen.getByRole("link", { name: "Recently deleted" }).getAttribute("href")).toBe("/settings#recently-deleted");
    expect(screen.queryByRole("button", { name: "Back" })).toBeNull(); // opened directly: nowhere to go back to
    fireEvent.click(screen.getByRole("link", { name: "Go to Today" }));
    expect(screen.getByRole("heading", { name: "Today" })).toBeTruthy();
  });

  it("shortens a very long address", () => {
    at(`/${"x".repeat(200)}`);
    expect(screen.getByText(/^\/x+…$/).textContent?.length).toBe(78);
  });
});
