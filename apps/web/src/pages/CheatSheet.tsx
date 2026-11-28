import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { Link, useParams } from "react-router";
import { API, request } from "../api";
import {
  FONT_MAX,
  FONT_MIN,
  FONT_STEP,
  GAP_MM,
  PX_PER_MM,
  capacityMm,
  columnWidthMm,
  pageCss,
  pageLimit,
  planDrops,
} from "../cheatSheetFit";
import { CopyButton } from "../components/Copy";
import { MathText } from "../components/Markdown";
import { Formula } from "../components/Math";
import { CourseDot } from "../components/organise";
import { Async, Card, Confirm, ErrorNote, PageHead } from "../components/ui";
import { dateLabel, dateTime, plural } from "../format";
import { keys, useCheatSheet } from "../queries";
import type { CheatSheet, CheatSheetConcept, CheatSheetItem, CheatSheetOptions } from "../types";

/**
 * Cheat sheet for one exam (2026-11-28): lines by material, written by the assistant on request (key points and
 * formulas from the material, and what the learner's notes add), with the learner's options. Printed through the
 * browser (Print or save as PDF): an A4 sheet in black and grey with one small header line, no logo.
 */

type Patch = { pinned?: boolean; hidden?: boolean; edited_text?: string; revert_edit?: boolean; removed?: boolean };
type Mistake = CheatSheet["mistakes"][number];

interface Fit {
  key: string;
  font: number;
  dropped: string[];
  overflow: boolean;
  done: boolean;
}

const KIND_LABEL: Record<CheatSheetItem["kind"], string> = { point: "Key point", formula: "Formula", note: "From your note" };

/** The lines the printed sheet shows for one concept, with the learner's choices applied. */
function printedLines(c: CheatSheetConcept, o: CheatSheetOptions): CheatSheetItem[] {
  return c.items.filter((i) => !i.hidden && (i.kind === "note" ? o.include.notes : o.include.key_points));
}

function refLabel(i: CheatSheetItem): string {
  if (i.refs.length > 0) return i.refs.map((r) => r.label).join("; ");
  if (i.note) return `note ${dateLabel(i.note.saved_at)}`;
  return "";
}

export function CheatSheetPage() {
  const { targetId = "" } = useParams();
  const q = useCheatSheet(targetId);
  return (
    <div className="page cheat-sheet-page">
      <Async q={q} lines={8}>
        {(s) => <SheetView s={s} />}
      </Async>
    </div>
  );
}

function SheetView({ s }: { s: CheatSheet }) {
  const qc = useQueryClient();
  const t = s.target;
  const o = s.options;
  const key = keys.cheatSheet(t.id);

  const saveOptions = useMutation({
    mutationFn: (next: CheatSheetOptions) => request<{ options: CheatSheetOptions; revision: number }>(`/targets/${t.id}/cheat-sheet/options`, { method: "PUT", json: next }),
    onMutate: (next) => qc.setQueryData<CheatSheet>(key, (old) => (old ? { ...old, options: next } : old)),
    onSuccess: (r) => qc.setQueryData<CheatSheet>(key, (old) => (old ? { ...old, options: r.options, revision: r.revision } : old)),
    onError: () => void qc.invalidateQueries({ queryKey: key }),
  });
  const setOptions = (change: Partial<CheatSheetOptions>) => saveOptions.mutate({ ...o, ...change });
  const setInclude = (change: Partial<CheatSheetOptions["include"]>) => setOptions({ include: { ...o.include, ...change } });

  const [removed, setRemoved] = useState<CheatSheetItem | null>(null);
  const change = useMutation({
    mutationFn: ({ id, patch }: { id: string; patch: Patch }) => request<CheatSheetItem>(`/cheat-sheet-items/${id}`, { method: "PATCH", json: patch }),
    onSuccess: (item, { patch }) => {
      if (patch.removed === true) setRemoved(item);
      if (patch.removed === false) setRemoved(null);
      void qc.invalidateQueries({ queryKey: key });
    },
  });

  // ---- fitting (only with a length limit)
  const printRef = useRef<HTMLDivElement>(null);
  const limit = pageLimit(o);
  const capacity = capacityMm(o);
  const fitKey = JSON.stringify([s.revision, o]);
  const [fit, setFit] = useState<Fit>({ key: fitKey, font: FONT_MAX, dropped: [], overflow: false, done: false });
  useLayoutEffect(() => {
    if (fit.key !== fitKey) {
      setFit({ key: fitKey, font: FONT_MAX, dropped: [], overflow: false, done: false });
      return;
    }
    if (fit.done) return;
    const el = printRef.current;
    const heightMm = el ? el.scrollHeight / PX_PER_MM : 0;
    if (capacity === null || heightMm <= capacity) {
      setFit({ ...fit, done: true });
      return;
    }
    if (fit.font > FONT_MIN) {
      setFit({ ...fit, font: fit.font - FONT_STEP });
      return;
    }
    const pinned = new Set(s.groups.flatMap((g) => g.concepts).filter((c) => c.items.some((i) => i.pinned && !i.hidden)).map((c) => c.id));
    const candidates = s.groups
      .flatMap((g) => g.concepts)
      .map((c) => {
        const block = el?.querySelector<HTMLElement>(`[data-concept="${c.id}"]`);
        return { id: c.id, dropRank: c.drop_rank, pinned: pinned.has(c.id), heightMm: block ? block.offsetHeight / PX_PER_MM : 0 };
      });
    const plan = planDrops(candidates, heightMm - capacity);
    setFit({ ...fit, dropped: plan.dropped, overflow: plan.overflow, done: true });
  });
  const font = limit === null ? FONT_MAX : fit.font;
  const dropped = limit === null || fit.key !== fitKey ? [] : fit.dropped;
  const termOf = new Map(s.groups.flatMap((g) => g.concepts).map((c) => [c.id, c.term]));

  const written = s.counts.points + s.counts.notes + s.counts.hidden > 0;
  const updated = s.updated_at ? ` · updated ${dateTime(s.updated_at)}` : "";
  return (
    <>
      <PageHead
        title="Cheat sheet"
        sub={
          <span className="row" style={{ gap: 6, flexWrap: "wrap" }}>
            <CourseDot color={t.course.color} />
            <span>
              {t.course.title} · {t.name} · {dateLabel(t.due_date)}
            </span>
          </span>
        }
        crumbs={[
          { to: "/exams", label: "Exams" },
          { to: `/courses/${t.course.id}?tab=targets`, label: t.course.title },
          { to: `/exams/${t.id}`, label: t.name },
        ]}
      >
        <a className="btn" href={`${API}/targets/${t.id}/cheat-sheet.md`} download>
          Export Markdown
        </a>
        <button type="button" className="btn primary" onClick={() => window.print()}>
          Print or save as PDF
        </button>
      </PageHead>
      <p className="small muted" style={{ marginTop: -8 }}>
        {plural(s.counts.concepts, "concept")} in scope · {plural(s.counts.points, "key point")} from your material ·{" "}
        {s.counts.notes} from your notes
        {o.include.mistakes ? ` · ${plural(s.counts.mistakes, "mistake")} of yours` : ""}
        {updated}
      </p>
      <div className="cheat-layout">
        <div className="stack" style={{ gap: 20, minWidth: 0 }}>
          {removed && (
            <div className="notice small row" role="status" style={{ justifyContent: "space-between" }}>
              <span>Line removed. It stays in the history.</span>
              <button type="button" className="btn small" onClick={() => change.mutate({ id: removed.id, patch: { removed: false } })}>
                Undo
              </button>
            </div>
          )}
          {change.error && <ErrorNote error={change.error} />}
          {!written && <FillIt prompt={s.prompt} empty />}
          <Card title="Lines" meta="In the order of the material">
            <Lines s={s} onChange={(id, patch) => change.mutate({ id, patch })} busy={change.isPending} />
          </Card>
          {o.include.mistakes && (
            <Card title="Your mistakes" meta="From the feedback on your graded answers">
              <Mistakes mistakes={s.mistakes} />
            </Card>
          )}
          {o.include.review_first && (
            <Card title="Review first" meta="Your weakest concepts">
              {s.review_first.length === 0 ? (
                <p className="small muted">No weak concepts in your answers so far.</p>
              ) : (
                <ul className="list">
                  {s.review_first.map((r) => (
                    <li key={r.concept_id}>
                      <Link to={`/concepts/${r.concept_id}`} style={{ fontWeight: 600 }}>
                        {r.term}
                      </Link>
                      <div className="small muted">{r.reason}</div>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          )}
        </div>
        <aside className="stack" style={{ gap: 20 }} aria-label="Cheat sheet options">
          <Options o={o} setOptions={setOptions} setInclude={setInclude} />
          {limit !== null && fit.done && (fit.font < FONT_MAX || dropped.length > 0) && (
            <Card title="To fit">
              <div className="stack small" style={{ gap: 6 }}>
                {fit.font < FONT_MAX && <p style={{ margin: 0 }}>Text at {fit.font} pt.</p>}
                {dropped.length > 0 && (
                  <p style={{ margin: 0 }}>
                    Left out (your strongest concepts): {dropped.map((id) => termOf.get(id)).join(", ")}. Pin a line to keep its concept.
                  </p>
                )}
                {fit.overflow && <p className="warn-text" style={{ margin: 0 }}>Your pinned lines alone need more room than {plural(limit, "page")}.</p>}
              </div>
            </Card>
          )}
          {saveOptions.error && <ErrorNote error={saveOptions.error} />}
          {written && <FillIt prompt={s.prompt} />}
        </aside>
      </div>
      {createPortal(<PrintSheet ref={printRef} s={s} font={font} dropped={dropped} />, document.body)}
    </>
  );
}

function FillIt({ prompt, empty }: { prompt: string; empty?: boolean }) {
  return (
    <Card title={empty ? "Ask your assistant to fill this part" : "Fill it"} tint={empty}>
      <div className="stack small" style={{ gap: 8 }}>
        <p style={{ margin: 0 }}>
          Ask your assistant: <q>{prompt}</q> <CopyButton text={prompt} className="btn small ghost" />
        </p>
        <p className="muted" style={{ margin: 0 }}>
          It writes the key points and formulas from your material, each with its page, and from your notes only what the material does not have.
          It writes only when you ask.
        </p>
      </div>
    </Card>
  );
}

function Options({
  o,
  setOptions,
  setInclude,
}: {
  o: CheatSheetOptions;
  setOptions: (c: Partial<CheatSheetOptions>) => void;
  setInclude: (c: Partial<CheatSheetOptions["include"]>) => void;
}) {
  const include: [keyof CheatSheetOptions["include"], string, string][] = [
    ["key_points", "Key points and formulas", "from your material"],
    ["notes", "From your notes", "only what the material lacks"],
    ["mistakes", "Your mistakes", "from your graded answers"],
    ["review_first", "Review first", "weakest concepts"],
    ["refs", "Page references", ""],
  ];
  return (
    <Card title="Options">
      <div className="stack small" style={{ gap: 14 }}>
        <fieldset className="cheat-fieldset">
          <legend>Length</legend>
          <div className="seg" role="group" aria-label="Length">
            <button type="button" aria-pressed={o.length === "none"} onClick={() => setOptions({ length: "none" })}>
              No limit
            </button>
            <button type="button" aria-pressed={o.length === "one"} onClick={() => setOptions({ length: "one" })}>
              One sheet
            </button>
            <button type="button" aria-pressed={o.length === "max"} onClick={() => setOptions({ length: "max" })}>
              At most
            </button>
          </div>
          {o.length === "max" && (
            <label className="row" style={{ gap: 6, marginTop: 6 }}>
              <input
                type="number"
                min={1}
                max={20}
                value={o.max_sheets}
                style={{ width: 64 }}
                onChange={(e) => {
                  const n = Math.round(Number(e.target.value));
                  if (n >= 1 && n <= 20) setOptions({ max_sheets: n });
                }}
              />
              sheets
            </label>
          )}
          {o.length !== "none" && (
            <>
              <label className="cheat-check" style={{ marginTop: 6 }}>
                <input type="checkbox" checked={o.both_sides} onChange={(e) => setOptions({ both_sides: e.target.checked })} />
                Both sides of the paper
              </label>
              <p className="tiny muted" style={{ margin: "4px 0 0" }}>
                When it has to fit, the text gets smaller (down to 7 pt), then your strongest concepts are left out first. Pinned lines always stay.
              </p>
            </>
          )}
        </fieldset>
        <fieldset className="cheat-fieldset">
          <legend>Include</legend>
          <div className="stack" style={{ gap: 4 }}>
            {include.map(([k, label, hint]) => (
              <label key={k} className="cheat-check">
                <input type="checkbox" checked={o.include[k]} onChange={(e) => setInclude({ [k]: e.target.checked })} />
                <span>
                  {label}
                  {hint && <span className="muted"> · {hint}</span>}
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset className="cheat-fieldset">
          <legend>Columns</legend>
          <div className="seg" role="group" aria-label="Columns">
            {[1, 2, 3].map((n) => (
              <button key={n} type="button" aria-pressed={o.columns === n} onClick={() => setOptions({ columns: n })}>
                {n}
              </button>
            ))}
          </div>
        </fieldset>
        <p className="tiny muted" style={{ margin: 0 }}>
          Many exams allow only a sheet written by hand. You can copy this one out as a draft.
        </p>
      </div>
    </Card>
  );
}

function Lines({ s, onChange, busy }: { s: CheatSheet; onChange: (id: string, patch: Patch) => void; busy: boolean }) {
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [removing, setRemoving] = useState<CheatSheetItem | null>(null);
  const o = s.options;
  const mistakes = new Map(s.mistakes.map((m) => [m.concept_id, m]));
  if (s.groups.length === 0) return <p className="small muted">No concepts in scope yet. Import the material for this exam and create concepts from it.</p>;
  return (
    <div className="stack" style={{ gap: 18 }}>
      {s.groups.map((g) => {
        const withLines = g.concepts.filter((c) => c.items.length > 0);
        const without = g.concepts.filter((c) => c.items.length === 0);
        return (
          <section key={g.title} aria-label={g.title}>
            <h3 className="cheat-group">
              {g.title}
              {g.pages && <span className="muted"> · {g.pages}</span>}
            </h3>
            <ul className="cheat-lines">
              {withLines.map((c) => (
                <li key={c.id}>
                  <Link to={`/concepts/${c.id}`} className="cheat-term">
                    {c.term}
                  </Link>
                  <ul>
                    {c.items.map((i) => (
                      <li key={i.id} className={i.hidden ? "cheat-line hidden-line" : "cheat-line"}>
                        {editing?.id === i.id ? (
                          <form
                            className="stack"
                            style={{ gap: 6 }}
                            onSubmit={(e) => {
                              e.preventDefault();
                              onChange(i.id, { edited_text: editing.text });
                              setEditing(null);
                            }}
                          >
                            <label className="sr-only" htmlFor={`edit-${i.id}`}>
                              Edit line for this sheet
                            </label>
                            <textarea
                              id={`edit-${i.id}`}
                              value={editing.text}
                              maxLength={600}
                              rows={3}
                              onChange={(e) => setEditing({ id: i.id, text: e.target.value })}
                            />
                            <div className="row" style={{ gap: 6 }}>
                              <button type="submit" className="btn small primary" disabled={busy || !editing.text.trim()}>
                                Save
                              </button>
                              <button type="button" className="btn small" onClick={() => setEditing(null)}>
                                Cancel
                              </button>
                              {i.edited && (
                                <button
                                  type="button"
                                  className="btn small ghost"
                                  onClick={() => {
                                    onChange(i.id, { revert_edit: true });
                                    setEditing(null);
                                  }}
                                >
                                  Back to the original
                                </button>
                              )}
                              <button type="button" className="btn small ghost danger-text" onClick={() => setRemoving(i)}>
                                Remove
                              </button>
                            </div>
                            <span className="tiny muted">The edit applies to this sheet only. Your notes and the material stay as they are.</span>
                          </form>
                        ) : (
                          <>
                            <div className="cheat-line-text">
                              {i.kind === "note" ? <em>“{i.text}”</em> : <MathText text={i.text} />}
                              {i.formula && (
                                <div className="cheat-formula">
                                  <Formula tex={i.formula} display />
                                </div>
                              )}
                              <span className="tiny muted">
                                {" "}
                                {i.kind === "note" && i.note ? (
                                  <Link to={`/notes/${i.note.id}`} className="chip">
                                    from your note · {dateLabel(i.note.saved_at)}
                                  </Link>
                                ) : (
                                  refLabel(i)
                                )}
                                {i.note?.changed_since && " · the note changed since"}
                                {i.note?.deleted && " · the note was deleted"}
                                {i.edited && " · edited"}
                                {i.pinned && " · pinned"}
                                {i.carried_over && " · from another sheet"}
                                {i.hidden && " · hidden"}
                              </span>
                            </div>
                            <span className="cheat-actions" role="group" aria-label={`${KIND_LABEL[i.kind]}: ${i.text.slice(0, 40)}`}>
                              <button type="button" className="linklike" aria-pressed={i.pinned} disabled={busy} onClick={() => onChange(i.id, { pinned: !i.pinned })}>
                                {i.pinned ? "Unpin" : "Pin"}
                              </button>
                              <button type="button" className="linklike" disabled={busy} onClick={() => setEditing({ id: i.id, text: i.text })}>
                                Edit
                              </button>
                              <button type="button" className="linklike" disabled={busy} onClick={() => onChange(i.id, { hidden: !i.hidden })}>
                                {i.hidden ? "Show" : "Hide"}
                              </button>
                            </span>
                          </>
                        )}
                      </li>
                    ))}
                    {o.include.mistakes && mistakes.has(c.id) && <MistakeLine m={mistakes.get(c.id)!} />}
                  </ul>
                </li>
              ))}
            </ul>
            {without.length > 0 && (
              <p className="tiny muted" style={{ margin: "6px 0 0" }}>
                No lines yet: {without.map((c) => c.term).join(", ")}
              </p>
            )}
          </section>
        );
      })}
      <p className="tiny muted" style={{ margin: 0 }}>
        Hidden lines stay here, greyed out, until you show them again; they are not printed. Your own notes are never changed.
      </p>
      <Confirm
        open={removing !== null}
        title="Remove this line?"
        confirmLabel="Remove"
        danger
        busy={busy}
        onClose={() => setRemoving(null)}
        onConfirm={() => {
          if (removing) onChange(removing.id, { removed: true });
          setRemoving(null);
          setEditing(null);
        }}
      >
        It leaves the sheet and stays in the history; you can undo it right after. To keep it out of print only, hide it instead.
      </Confirm>
    </div>
  );
}

function MistakeLine({ m }: { m: Mistake }) {
  return (
    <li className="cheat-line cheat-mistake">
      <div className="cheat-line-text">
        <strong>Mistake:</strong> {m.gaps.join("; ")} <span className="tiny muted">your answer · {dateLabel(m.answered_at)}</span>
      </div>
    </li>
  );
}

function Mistakes({ mistakes }: { mistakes: Mistake[] }) {
  if (mistakes.length === 0) return <p className="small muted">No gaps in the feedback on your answers in this exam's scope.</p>;
  return (
    <ul className="list">
      {mistakes.map((m) => (
        <li key={m.concept_id}>
          <Link to={`/concepts/${m.concept_id}`} style={{ fontWeight: 600 }}>
            {m.term}
          </Link>
          <span className="small"> · {m.gaps.join("; ")}</span>
          <div className="tiny muted">Your answer · {dateLabel(m.answered_at)}</div>
        </li>
      ))}
    </ul>
  );
}

/**
 * The @page rule (A4, the header line, page numbers) while this page is open. A constructed stylesheet, because the
 * app's Content-Security-Policy does not allow <style> elements.
 */
function usePageRule(css: string) {
  useEffect(() => {
    if (typeof CSSStyleSheet === "undefined" || !("adoptedStyleSheets" in document)) return;
    const sheet = new CSSStyleSheet();
    try {
      sheet.replaceSync(css);
    } catch {
      return;
    }
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    return () => {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter((s) => s !== sheet);
    };
  }, [css]);
}

/**
 * The printed sheet. On screen it sits off screen as one column at the real column width (to measure it); in print
 * it is the only thing on the page, in its columns. An @page rule gives the header line and the page numbers.
 */
function PrintSheet({ ref, s, font, dropped }: { ref: React.Ref<HTMLDivElement>; s: CheatSheet; font: number; dropped: string[] }) {
  const o = s.options;
  const t = s.target;
  const out = new Set(dropped);
  const mistakes = new Map(s.mistakes.map((m) => [m.concept_id, m]));
  const header = `${t.course.title} · ${t.name} · ${dateLabel(t.due_date)}`;
  usePageRule(pageCss(header));
  const style = {
    "--cs-font": `${font}pt`,
    "--cs-cols": o.columns,
    "--cs-gap": `${GAP_MM}mm`,
    "--cs-colw": `${columnWidthMm(o.columns)}mm`,
  } as CSSProperties;
  const leftOut = s.groups.flatMap((g) => g.concepts).filter((c) => out.has(c.id));
  return (
    <div className="cs-print" ref={ref} style={style} aria-hidden="true" data-testid="cheat-print" data-header={header}>
      {s.groups.map((g) => {
        const shown = g.concepts
          .filter((c) => !out.has(c.id))
          .map((c) => ({ c, lines: printedLines(c, o), mistake: o.include.mistakes ? mistakes.get(c.id) : undefined }))
          .filter((x) => x.lines.length > 0 || x.mistake);
        if (shown.length === 0) return null;
        return (
          <section key={g.title} className="cs-group">
            <h2>{g.title}</h2>
            {shown.map(({ c, lines, mistake }) => (
              <div key={c.id} className="cs-concept" data-concept={c.id}>
                <strong>{c.term}.</strong>{" "}
                {lines.map((i) => (
                  <span key={i.id} className="cs-line">
                    {i.kind === "note" ? <em>“{i.text}”</em> : <MathText text={i.text} />}
                    {i.formula && (
                      <span className="cs-formula">
                        <Formula tex={i.formula} display />
                      </span>
                    )}
                    {o.include.refs && refLabel(i) && <span className="cs-ref"> {refLabel(i)}</span>}{" "}
                  </span>
                ))}
                {mistake && (
                  <div className="cs-mistake">
                    <strong>Mistake:</strong> {mistake.gaps.join("; ")}
                  </div>
                )}
              </div>
            ))}
          </section>
        );
      })}
      {o.include.review_first && s.review_first.length > 0 && (
        <section className="cs-group">
          <h2>Review first</h2>
          <div className="cs-concept">{s.review_first.map((r) => r.term).join(" · ")}</div>
        </section>
      )}
      {leftOut.length > 0 && <p className="cs-left-out">Left out to fit: {leftOut.map((c) => c.term).join(", ")}</p>}
    </div>
  );
}
