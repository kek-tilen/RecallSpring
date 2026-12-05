import type { KeyboardEvent } from "react";
import { NavLink } from "react-router";
import { plural } from "../format";
import { useNotes, useSources } from "../queries";

// Courses, Library and Notes as one area: a row of pills on all three pages, so each is one click from the
// others (2026-12-06). Library and Notes show how much is in them.

function move(e: KeyboardEvent<HTMLElement>) {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  const links = [...e.currentTarget.querySelectorAll<HTMLAnchorElement>("a")];
  const at = links.indexOf(document.activeElement as HTMLAnchorElement);
  if (at < 0) return;
  e.preventDefault();
  links[(at + (e.key === "ArrowRight" ? 1 : links.length - 1)) % links.length]?.focus();
}

export function CoursesAreaNav() {
  const files = useSources().data?.length;
  const notes = useNotes().data?.length;
  return (
    <nav className="area-nav" aria-label="Courses area" onKeyDown={move}>
      <NavLink to="/courses" end>
        Courses
      </NavLink>
      <NavLink to="/library" end>
        Library
        {files !== undefined && <span className="count">{plural(files, "file")}</span>}
      </NavLink>
      <NavLink to="/notes" end>
        Notes
        {notes !== undefined && <span className="count">{notes}</span>}
      </NavLink>
    </nav>
  );
}
