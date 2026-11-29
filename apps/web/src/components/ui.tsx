import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { ApiError } from "../api";
import { BAND_LABEL, DIFFICULTY_SOURCE, STUDY_LABEL, gradeHelp, gradeLabel } from "../format";
import type { Band, Progress, StudyStatus } from "../types";

export function Card({ title, meta, children, tint, action, id, level = 2 }: {
  id?: string;
  /** 3 when the card sits under a section heading (Settings). */
  level?: 2 | 3;
  title?: ReactNode;
  meta?: ReactNode;
  children: ReactNode;
  tint?: boolean;
  action?: ReactNode;
}) {
  return (
    <section id={id} className={tint ? "card tint" : "card"}>
      {(title || meta || action) && (
        <div className="card-head">
          {title && (level === 3 ? <h3>{title}</h3> : <h2>{title}</h2>)}
          <div className="row">
            {meta && <span className="meta">{meta}</span>}
            {action}
          </div>
        </div>
      )}
      {children}
    </section>
  );
}

/** A small arrow that points right when closed and down when open (styles.css `.chev`). */
export function Chevron({ open }: { open: boolean }) {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" focusable="false" className={open ? "chev open" : "chev"}>
      <path d="M4 2.5 7.5 6 4 9.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <h3>{title}</h3>
      {children && <div className="small">{children}</div>}
    </div>
  );
}

export function Loading({ lines = 3 }: { lines?: number }) {
  return (
    <div className="stack" role="status" aria-label="Loading">
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="skeleton" style={{ width: `${90 - i * 15}%` }} />
      ))}
    </div>
  );
}

export function ErrorNote({ error }: { error: unknown }) {
  const message = error instanceof Error ? error.message : "Something went wrong.";
  const id = error instanceof ApiError ? error.requestId : undefined;
  return (
    <div className="notice bad" role="alert">
      {message}
      {id && <span className="muted tiny"> (request {id})</span>}
    </div>
  );
}

/**
 * Loading / error / content in one place. ``head`` is drawn while loading and on an error (2026-11-29), usually a
 * HeadLoading or the page's own title, so the page title does not appear late and push everything down.
 */
export function Async<T>({ q, children, lines, head }: {
  q: { data: T | undefined; error: unknown; isPending: boolean };
  children: (data: T) => ReactNode;
  lines?: number;
  head?: ReactNode;
}) {
  if (q.isPending) {
    return (
      <>
        {head}
        <Loading lines={lines} />
      </>
    );
  }
  if (q.error) {
    return (
      <>
        {head}
        <ErrorNote error={q.error} />
      </>
    );
  }
  return <>{children(q.data as T)}</>;
}

/**
 * The page head while its data loads (2026-11-29): the known title, or a grey bar where a title from the data goes,
 * and grey lines for the breadcrumb and the line under it, so the page does not jump when it arrives.
 */
export function HeadLoading({ title, crumbs, sub = true }: { title?: ReactNode; crumbs?: boolean; sub?: boolean }) {
  return (
    <header className="page-head head-loading">
      <div>
        {crumbs && (
          <div className="crumbs" aria-hidden="true">
            <span className="skeleton skeleton-crumbs" />
          </div>
        )}
        <h1>{title ?? <span className="skeleton skeleton-title" aria-hidden="true" />}</h1>
        {sub && (
          <p className="sub" aria-hidden="true">
            <span className="skeleton skeleton-sub" />
          </p>
        )}
      </div>
    </header>
  );
}

export function PageHead({ title, sub, crumbs, children }: {
  title: ReactNode;
  sub?: ReactNode;
  crumbs?: { to: string; label: string }[];
  children?: ReactNode;
}) {
  return (
    <header className="page-head">
      <div>
        {crumbs && (
          <nav className="crumbs" aria-label="Breadcrumb">
            {crumbs.map((c, i) => (
              <span key={c.to}>
                {i > 0 && " / "}
                <Link to={c.to}>{c.label}</Link>
              </span>
            ))}
          </nav>
        )}
        <h1>{title}</h1>
        {sub && <p className="sub">{sub}</p>}
      </div>
      {children && <div className="row">{children}</div>}
    </header>
  );
}

const STUDY_TONE: Record<StudyStatus, string> = { not_studied: "chip", studied: "chip good", known: "chip solid" };

export function StudyChip({ status }: { status: StudyStatus }) {
  return <span className={STUDY_TONE[status]}>{STUDY_LABEL[status]}</span>;
}

const BAND_STEP: Record<Band, number> = { not_started: 0, emerging: 1, developing: 2, reliable: 3 };

export function BandChip({ band }: { band: Band }) {
  return (
    <span className="chip" title="Estimated from practice, not a guarantee of recall">
      <span className={`sw-inline r${BAND_STEP[band]}`} aria-hidden="true" style={{ width: 8, height: 8, borderRadius: 2 }} />
      {BAND_LABEL[band]}
    </span>
  );
}

export function Difficulty({ value, source }: { value: number; source?: string }) {
  const label = `Difficulty ${value} of 5${source ? ` (${DIFFICULTY_SOURCE[source] ?? source})` : ""}`;
  return (
    <span className="row" style={{ gap: 6 }} title={label}>
      <span className="dots" aria-hidden="true">
        {[1, 2, 3, 4, 5].map((i) => (
          <i key={i} className={i <= value ? "on" : ""} />
        ))}
      </span>
      <span className="sr-only">{label}</span>
    </span>
  );
}

export function GradeChip({ grade, status }: { grade: number | null | undefined; status?: string | null }) {
  const tone = grade === null || grade === undefined ? "chip" : grade >= 3 ? "chip good" : grade === 2 ? "chip warn" : "chip bad";
  return (
    <span className="grade-chip">
      <span className={tone}>
        {gradeLabel(grade)}
        {status && status !== "final" && <span className="muted">· {status}</span>}
      </span>
      <HelpTip text={gradeHelp(grade)} label="What does this grade mean?" />
    </span>
  );
}

/** A small "?" that explains something on hover or keyboard focus. */
/** Room the tip needs above the "?" before it opens below instead. */
const TIP_ROOM = 150;
/** Half the tip's widest size plus a margin: its centre stays this far from the window's edges. */
const TIP_HALF = 172;

/**
 * A small "?" with an explanation on hover or keyboard focus. The tip is placed in the viewport (position: fixed),
 * above the "?" or below it near the top, so a table's scroll box or a card never cuts it off; scrolling hides it.
 */
export function HelpTip({ text, label }: { text: string; label: string }) {
  const id = useId();
  const btn = useRef<HTMLButtonElement>(null);
  const [at, setAt] = useState<{ left: number; top: number; below: boolean } | null>(null);
  const show = () => {
    const r = btn.current?.getBoundingClientRect();
    if (!r) return;
    const below = r.top < TIP_ROOM;
    const centre = r.left + r.width / 2;
    const left = Math.min(Math.max(centre, TIP_HALF), Math.max(TIP_HALF, window.innerWidth - TIP_HALF));
    setAt({ left, top: below ? r.bottom + 8 : r.top - 8, below });
  };
  const hide = () => setAt(null);
  useEffect(() => {
    if (!at) return;
    const away = () => setAt(null);
    window.addEventListener("scroll", away, true);
    window.addEventListener("resize", away);
    return () => {
      window.removeEventListener("scroll", away, true);
      window.removeEventListener("resize", away);
    };
  }, [at]);
  return (
    <span className="help-tip" onMouseEnter={show} onMouseLeave={hide}>
      <button
        ref={btn}
        type="button"
        className="help-tip-btn"
        aria-label={label}
        aria-describedby={id}
        onFocus={show}
        onBlur={hide}
        onKeyDown={(e) => {
          if (e.key === "Escape") hide();
        }}
      >
        ?
      </button>
      <span
        role="tooltip"
        id={id}
        className={`help-tip-text${at ? " open" : ""}${at?.below ? " below" : ""}`}
        style={at ? { left: at.left, top: at.top } : undefined}
      >
        {text}
      </span>
    </span>
  );
}

interface Segment {
  label: string;
  value: number;
  step: number | "w"; // 0-3 along the ramp; "w" marks a warning (weak)
}

/** Ordinal stacked meter (one hue, light → dark) with an always-visible legend carrying the counts. */
/** ``compact``: the bar alone (its numbers stay in its label), for a row in a list. */
export function Meter({ segments, label, compact }: { segments: Segment[]; label: string; compact?: boolean }) {
  const total = segments.reduce((s, x) => s + x.value, 0);
  const summary = segments.map((s) => `${s.label}: ${s.value}`).join(", ");
  return (
    <figure style={{ margin: 0 }}>
      <div className="meter" role="img" aria-label={`${label}. ${summary}`}>
        {total === 0 ? (
          <span className="r0" style={{ flex: 1 }} />
        ) : (
          segments
            .filter((s) => s.value > 0)
            .map((s) => (
              <span key={s.label} className={`r${s.step}`} style={{ flex: s.value }} title={`${s.label}: ${s.value} of ${total}`} />
            ))
        )}
      </div>
      {!compact && (
      <figcaption className="legend">
        {segments.map((s) => (
          <span key={s.label} className="key">
            <span className={`sw r${s.step}`} aria-hidden="true" />
            {s.label} <b>{s.value}</b>
          </span>
        ))}
      </figcaption>
      )}
    </figure>
  );
}

export function StudyMeter({ progress, compact }: { progress: Progress; compact?: boolean }) {
  return (
    <Meter
      compact={compact}
      label="Study progress"
      segments={[
        { label: "Not studied", value: progress.study.not_studied, step: 0 },
        { label: "Studied", value: progress.study.studied, step: 2 },
        { label: "Known", value: progress.study.known, step: 3 },
      ]}
    />
  );
}

export function BandMeter({ progress }: { progress: Progress }) {
  return (
    <Meter
      label="Knowledge estimate"
      segments={[
        { label: "Not started", value: progress.bands.not_started, step: 0 },
        { label: "Emerging", value: progress.bands.emerging, step: 1 },
        { label: "Developing", value: progress.bands.developing, step: 2 },
        { label: "Reliable", value: progress.bands.reliable, step: 3 },
      ]}
    />
  );
}

export function Confirm({ open, title, children, confirmLabel, danger, busy, onConfirm, onClose }: {
  open: boolean;
  title: string;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  // Its own id: several dialogs on one page (one per grading connection) must not share a title.
  const titleId = useId();
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog ref={ref} onClose={onClose} aria-labelledby={titleId}>
      <div className="stack">
        <h2 id={titleId}>{title}</h2>
        <div className="small">{children}</div>
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className={danger ? "btn danger" : "btn primary"} disabled={busy} onClick={onConfirm}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </dialog>
  );
}

/** Text with search highlights marked «like this» by the server; rendered as text nodes, never as HTML. */
export function Highlighted({ text }: { text: string }) {
  const parts = text.split(/(«[^»]*»)/g);
  return (
    <>
      {parts.map((p, i) => (p.startsWith("«") && p.endsWith("»") ? <mark key={i}>{p.slice(1, -1)}</mark> : <span key={i}>{p}</span>))}
    </>
  );
}

/** Native modal dialog (focus trap, Escape to close) for forms. */
export function Modal({ open, title, children, onClose, wide }: {
  open: boolean;
  title: string;
  children: ReactNode;
  onClose: () => void;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog ref={ref} onClose={onClose} aria-label={title} style={wide ? { maxWidth: "min(720px, calc(100vw - 32px))", width: "100%" } : { width: "100%" }}>
      {open && (
        <div className="stack">
          <h2>{title}</h2>
          {children}
        </div>
      )}
    </dialog>
  );
}

/** A small menu for the rarer actions of a section, so its heading stays one quiet line. */
export function SectionMenu({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <details className="section-menu">
      <summary aria-label={label} title={label}>
        ⋯
      </summary>
      <div className="section-menu-list">{children}</div>
    </details>
  );
}

/**
 * A sheet that slides up from the bottom of a phone (2026-11-29), as a modal dialog: the page behind is inert,
 * Escape or a tap outside closes it. Each choice inside is a full-width row (``.sheet-row``).
 */
export function Sheet({ open, label, onClose, children }: { open: boolean; label: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      if (typeof d.showModal === "function") d.showModal();
      else d.setAttribute("open", "");
    } else if (!open && d.open) {
      if (typeof d.close === "function") d.close();
      else d.removeAttribute("open");
    }
  }, [open]);
  return (
    <dialog
      ref={ref}
      className="sheet"
      aria-label={label}
      onClose={onClose}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === ref.current) onClose(); // the backdrop
      }}
    >
      <div className="sheet-body">
        <span className="sheet-grab" aria-hidden="true" />
        {open && children}
      </div>
    </dialog>
  );
}
