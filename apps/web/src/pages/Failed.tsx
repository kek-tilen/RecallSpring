import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useRouteError } from "react-router";
import { BrandMark } from "../components/BrandMark";
import { CopyButton } from "../components/Copy";

const STACK_LINES = 12;

/** What to send to the operator: where it failed. The path only, since a link can carry a one-time code after # or ?. */
export function failureDetails(error: unknown, path: string, at: Date, browser: string): string {
  const what = error instanceof Error ? `${error.name}: ${error.message}` : "Unknown error";
  const stack = error instanceof Error && error.stack ? error.stack.split("\n") : [];
  const places = stack.filter((line) => /^\s*at |@/.test(line)).slice(0, STACK_LINES); // Chrome and Edge · Firefox and Safari
  return [what.slice(0, 500), ...places.map((line) => `  ${line.trim()}`), "", `Page: ${path}`, `Time: ${at.toISOString()}`, `Browser: ${browser}`].join("\n");
}

/**
 * A page that could not be drawn (2026-12-19), in place of the router's bare error. Inside the app the menu, the focus
 * timer and the recording go on; `whole` stands for everything else, and starts the app again instead of following a link.
 */
export function FailedPage({ whole = false }: { whole?: boolean }) {
  const error = useRouteError();
  const path = useLocation().pathname;
  const [at] = useState(() => new Date());
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    title.current?.focus(); // what had the focus is gone
  }, []);
  const details = failureDetails(error, path, at, navigator.userAgent);
  const card = (
    <section className="not-found-card" aria-labelledby="failed-title">
      <span className="not-found-mark">
        <BrandMark size={56} />
      </span>
      <h1 id="failed-title" ref={title} tabIndex={-1} className="failed-title">
        This page stopped working
      </h1>
      <p className="muted">
        The fault is in RecallSpring, not in what you did. Everything already saved is still there. If you were just saving something, look whether it
        is there before you do it again.
      </p>
      <div className="not-found-actions">
        <button type="button" className="btn primary" onClick={() => window.location.reload()}>
          Reload the page
        </button>
        {whole ? (
          <a className="btn" href="/">
            Go to Today
          </a>
        ) : path === "/" ? (
          <Link className="btn" to="/courses">
            Courses
          </Link>
        ) : (
          <Link className="btn" to="/">
            Go to Today
          </Link>
        )}
      </div>
      <details className="failed-details small">
        <summary>Details for a report</summary>
        <p className="muted small">
          If it happens again, send this to the person who runs this server. Read it first: it can hold a few words from the page.
        </p>
        <pre className="mono" tabIndex={0} aria-label="Details of the error">
          {details}
        </pre>
        <CopyButton text={details} label="Copy the details" />
      </details>
    </section>
  );
  return whole ? <main className="login">{card}</main> : <div className="page not-found">{card}</div>;
}
