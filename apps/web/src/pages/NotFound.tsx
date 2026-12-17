import { Link, useLocation, useNavigate } from "react-router";
import { BrandMark } from "../components/BrandMark";

/** An address the app does not know (2026-12-17): say which one, and offer the usual ways on. */
export function NotFoundPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const canGoBack = typeof window !== "undefined" && (window.history.state?.idx ?? 0) > 0;
  const path = location.pathname.length > 80 ? `${location.pathname.slice(0, 77)}…` : location.pathname;
  return (
    <div className="page not-found">
      <section className="not-found-card" aria-labelledby="not-found-title">
        <span className="not-found-mark">
          <BrandMark size={56} />
        </span>
        <p className="not-found-code">404</p>
        <h1 id="not-found-title">This page is not here</h1>
        <p className="muted">
          Nothing lives at <code className="not-found-path">{path}</code>. The link may be old, or the address has a
          typo.
        </p>
        <div className="not-found-actions">
          <Link className="btn primary" to="/">
            Go to Today
          </Link>
          <Link className="btn" to="/courses">
            Courses
          </Link>
          {canGoBack && (
            <button type="button" className="btn" onClick={() => navigate(-1)}>
              Back
            </button>
          )}
        </div>
        <p className="muted small">
          Looking for something you deleted? It stays in{" "}
          <Link to="/settings#recently-deleted">Recently deleted</Link> for 30 days.
        </p>
      </section>
    </div>
  );
}
