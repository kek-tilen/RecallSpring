import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CourseProgress, type ProgressScope } from "./components/CourseProgress";
import type { ConceptRow, CourseOverview, ReadinessState } from "./types";

afterEach(cleanup);

const concept = (id: string, readiness: ReadinessState, check: ConceptRow["check"] = null) =>
  ({
    id,
    term: `Concept ${id}`,
    definition_draft: null,
    study_status: readiness === "not_studied" ? "not_studied" : "studied",
    band: "not_started",
    readiness,
    difficulty: 3,
    difficulty_source: "default",
    review: null,
    sections: [],
    check,
  }) as ConceptRow;

const course = (scope: string[] | null, concepts: ConceptRow[]) =>
  ({
    course: { id: "c1", title: "Digital forensics" },
    active_target_id: scope ? "t1" : null,
    active_scope: scope,
    targets: scope ? [{ id: "t1", name: "1st midterm" }] : [],
    concepts,
  }) as unknown as CourseOverview;

function Harness({ o, onCheckFirst }: { o: CourseOverview; onCheckFirst?: () => void }) {
  const [scope, setScope] = useState<ProgressScope>("target");
  return (
    <MemoryRouter>
      <CourseProgress o={o} scope={scope} onScope={setScope} onCheckFirst={onCheckFirst} />
    </MemoryRouter>
  );
}

const bar = () => screen.getByRole("img", { name: /^Where you stand/ }).getAttribute("aria-label");

describe("Course progress", () => {
  const rows = [
    concept("a", "not_studied"),
    concept("b", "not_studied"),
    concept("c", "not_practised"),
    concept("d", "developing"),
    concept("e", "solid"),
  ];

  it("counts the next kolokvij first, in the exam page's words, and the whole course on request", () => {
    render(<Harness o={course(["a", "c", "d"], rows)} />);
    expect(screen.getByRole("heading").textContent).toBe("Where you stand · 3 concepts on 1st midterm");
    expect(bar()).toBe(
      "Where you stand. Not studied yet: 1, Weak: 0, Studied, not practised: 1, Getting there: 1, Solid: 0",
    );
    expect(screen.getByRole("link", { name: "Full readiness" }).getAttribute("href")).toBe("/exams/t1");
    fireEvent.click(screen.getByRole("button", { name: "Whole course · 5" }));
    expect(screen.getByRole("heading").textContent).toBe("Where you stand · all 5 concepts");
    expect(bar()).toContain("Not studied yet: 2");
    expect(bar()).toContain("Solid: 1");
  });

  it("has no switch without a kolokvij, or when the kolokvij covers the whole course", () => {
    render(<Harness o={course(null, rows)} />);
    expect(screen.getByRole("heading").textContent).toBe("Where you stand · all 5 concepts");
    expect(screen.queryByRole("group", { name: "Count" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Full readiness" })).toBeNull();
    cleanup();
    render(<Harness o={course(["a", "b", "c", "d", "e"], rows)} />);
    expect(screen.queryByRole("group", { name: "Count" })).toBeNull();
    expect(screen.getByRole("link", { name: "Full readiness" })).toBeTruthy();
  });

  it("offers Check first only when most of it is not studied yet and nothing was checked", () => {
    const onCheckFirst = vi.fn();
    render(<Harness o={course(["a", "b", "c"], rows)} onCheckFirst={onCheckFirst} />);
    fireEvent.click(screen.getByRole("button", { name: "Check first…" }));
    expect(onCheckFirst).toHaveBeenCalledOnce();
    cleanup();
    render(<Harness o={course(["a", "c", "d"], rows)} onCheckFirst={onCheckFirst} />);
    expect(screen.queryByRole("button", { name: "Check first…" })).toBeNull();
    cleanup();
    const checked = [
      concept("a", "not_studied", { result: "red", label: "Not yet", why: "", greens: 0, checked_at: null, quiz_id: "q" }),
      ...rows.slice(1),
    ];
    render(<Harness o={course(["a", "b", "c"], checked)} onCheckFirst={onCheckFirst} />);
    expect(screen.queryByRole("button", { name: "Check first…" })).toBeNull();
  });
});
