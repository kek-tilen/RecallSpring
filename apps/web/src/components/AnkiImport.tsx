/**
 * Import from Anki (F1, mockup `anki-import`, approved 2026-12-05): one screen to check, one button. RecallSpring
 * reads the deck without a model and shows what it will make with counts and examples; the only required answer is
 * where the cards belong. The same deck again is recognised and offered as an update.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router";
import { get, request } from "../api";
import { plural } from "../format";
import { factKeys, keys, useCourses } from "../queries";
import type { AnkiExample, AnkiImportResult, AnkiImportView, Course, CourseKind } from "../types";
import { StudyIn } from "./StudyIn";
import { ErrorNote } from "./ui";

const NEW_COURSE = "new:course";
const NEW_INTEREST = "new:interest";
const LEAVE_OUT = "leave-out"; // a sub-deck the learner does not import (2026-12-06)

/** A choice of course or interest, or a new one with its title. */
export interface Target {
  id: string;
  title: string;
}

export function makeConceptsMessage(deck: string, source: { id: string; filename: string }): string {
  return `I imported my Anki deck "${deck}". Its long answers are in the source "${source.filename}" (source_id ${source.id}). Read it and propose concepts and questions from it; ask me before you create anything.`;
}

function CoursePicker({
  courses,
  value,
  newTitle,
  label,
  onChange,
  onTitle,
  canLeaveOut = false,
}: {
  courses: Course[];
  value: string;
  newTitle: string;
  label: string;
  onChange: (v: string) => void;
  onTitle: (t: string) => void;
  canLeaveOut?: boolean;
}) {
  const uni = courses.filter((c) => c.kind !== "interest");
  const interests = courses.filter((c) => c.kind === "interest");
  return (
    <div className="stack" style={{ gap: 6 }}>
      <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} className="anki-select">
        <option value="">Choose a course or interest…</option>
        {uni.length > 0 && (
          <optgroup label="Courses">
            {uni.map((c) => (
              <option key={c.id} value={c.id}>
                {c.title}
              </option>
            ))}
          </optgroup>
        )}
        {interests.length > 0 && (
          <optgroup label="Interests">
            {interests.map((c) => (
              <option key={c.id} value={c.id}>
                {c.title}
              </option>
            ))}
          </optgroup>
        )}
        <option value={NEW_COURSE}>+ New course…</option>
        <option value={NEW_INTEREST}>+ New interest…</option>
        {canLeaveOut && <option value={LEAVE_OUT}>Leave out</option>}
      </select>
      {(value === NEW_COURSE || value === NEW_INTEREST) && (
        <input
          className="anki-new"
          aria-label={`Name of the new ${value === NEW_COURSE ? "course" : "interest"}`}
          placeholder={value === NEW_COURSE ? "Course name" : "Interest name"}
          value={newTitle}
          maxLength={200}
          onChange={(e) => onTitle(e.target.value)}
        />
      )}
    </div>
  );
}

function Examples({ items }: { items: AnkiExample[] }) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return <span />;
  return (
    <>
      <button type="button" className="linklike small" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide examples" : "Examples"}
      </button>
      {open && (
        <ul className="anki-examples">
          {items.map((e, i) => (
            <li key={i}>
              <span className="pre">{e.prompt}</span> <span className="muted">→ {e.answer}</span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function MakeList({ v }: { v: AnkiImportView }) {
  const rows: { n: number; what: string; detail: string; ex: AnkiExample[]; skip?: boolean }[] = [
    { n: v.counts.short, what: "facts from short answers", detail: "Basic, Type in the answer", ex: v.examples.short },
    {
      n: v.counts.cloze,
      what: "facts from cloze gaps",
      detail: `${plural(v.counts.cloze_notes, "cloze note")}, one fact per gap`,
      ex: v.examples.cloze,
    },
    {
      n: v.counts.long,
      what: "long answers kept as a source",
      detail: "your assistant can read them and make concepts",
      ex: v.examples.long,
    },
    {
      n: v.counts.skipped,
      what: "not imported yet",
      detail: v.skipped_reasons.map((r) => r.reason).join(", "),
      ex: v.examples.skipped,
      skip: true,
    },
  ];
  return (
    <ul className="anki-make" aria-label="What RecallSpring will make">
      {rows
        .filter((r) => r.n > 0)
        .map((r) => (
          <li key={r.what} className={r.skip ? "skip" : undefined}>
            <span className="anki-num">{r.n}</span>
            <span>
              {r.what} <span className="tiny muted">· {r.detail}</span>
            </span>
            <Examples items={r.ex} />
          </li>
        ))}
    </ul>
  );
}

function Done({ v, result }: { v: AnkiImportView; result: AnkiImportResult }) {
  const first = result.courses[0];
  return (
    <div className="stack" role="status" style={{ gap: 10 }}>
      <p className="ok-line" style={{ margin: 0 }}>
        <strong>
          {result.update ? "Updated" : "Imported"}
          {first ? ` into ${result.courses.map((c) => c.title).join(", ")}` : ""}
        </strong>
      </p>
      <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
        {result.update && result.updated + result.created === 0 ? (
          <li>Nothing changed in Anki since the last import. Your progress stayed.</li>
        ) : result.update ? (
          <li>
            {plural(result.updated, "fact")} updated, {plural(result.created, "new fact")} added. Your progress stayed.
          </li>
        ) : (
          <li>
            {plural(result.created, "fact")}
            {result.with_history ? `, ${result.with_history} with your Anki history` : "; new facts start tomorrow"}.{" "}
            {result.duplicates > 0 && `${plural(result.duplicates, "question")} the course already had were left out. `}
          </li>
        )}
        {result.sources.map((s) => (
          <li key={s.id}>
            {plural(s.notes, "long answer")} in your Library as <Link to={`/library/${s.id}`}>{s.filename}</Link>.
          </li>
        ))}
        {(result.left_out ?? []).length > 0 && <li>Left out: {result.left_out!.join(", ")}.</li>}
        {result.skipped > 0 && <li>{plural(result.skipped, "card")} not imported ({v.skipped_reasons.map((r) => r.reason).join(", ")}).</li>}
      </ul>
      <div className="row">
        {result.courses.map((c) => (
          <Link key={c.id} to={`/courses/${c.id}?tab=facts`} className="btn">
            Open facts{result.courses.length > 1 ? ` · ${c.title}` : ""}
          </Link>
        ))}
        {result.sources[0] && first && (
          <StudyIn
            course={{ id: result.sources[0].course_id, title: result.courses.find((c) => c.id === result.sources[0]!.course_id)?.title ?? first.title }}
            ask={{ label: "Make concepts from the long answers", message: makeConceptsMessage(v.deck, result.sources[0]) }}
          />
        )}
      </div>
    </div>
  );
}

/** Check and import a staged deck. */
export function AnkiReview({ v, presetCourse, onCancel }: { v: AnkiImportView; presetCourse?: string; onCancel: () => void }) {
  const qc = useQueryClient();
  const courses = useCourses().data ?? [];
  const [asNew, setAsNew] = useState(false);
  // each sub-deck separately only when some already match a course by name; otherwise all into one
  const [split, setSplit] = useState(v.subdecks.some((s) => s.suggested_course_id) && !presetCourse);
  const [one, setOne] = useState(presetCourse ?? v.suggested_course_id ?? "");
  const [oneTitle, setOneTitle] = useState(v.deck.split("::").pop() ?? "");
  const [per, setPer] = useState<Record<string, string>>(() =>
    Object.fromEntries(v.subdecks.map((s) => [s.name, s.suggested_course_id ?? (presetCourse || NEW_COURSE)])),
  );
  const [perTitle, setPerTitle] = useState<Record<string, string>>(() =>
    Object.fromEntries(v.subdecks.map((s) => [s.name, s.name.split("::").pop() ?? s.name])),
  );
  const [reverse, setReverse] = useState(false);
  const [history, setHistory] = useState(false);

  const run = useMutation({
    mutationFn: async (update: boolean) => {
      const created = new Map<string, string>();
      const resolve = async (value: string, title: string) => {
        if (value !== NEW_COURSE && value !== NEW_INTEREST) return value;
        const kind: CourseKind = value === NEW_INTEREST ? "interest" : "course";
        const key = `${kind}:${title.trim()}`;
        if (!created.has(key)) {
          const c = await request<Course>("/courses", { json: { title: title.trim(), kind } });
          created.set(key, c.id);
        }
        return created.get(key)!;
      };
      let body: Record<string, unknown> = { reverse, history, update };
      if (!update) {
        if (split) {
          const decks: Record<string, string> = {};
          const leave_out = v.subdecks.filter((s) => per[s.name] === LEAVE_OUT).map((s) => s.name);
          for (const s of v.subdecks) {
            if (per[s.name] !== LEAVE_OUT) decks[s.name] = await resolve(per[s.name] ?? "", perTitle[s.name] ?? s.name);
          }
          body = { ...body, decks, leave_out };
        } else body = { ...body, course_id: await resolve(one, oneTitle) };
      }
      return request<AnkiImportResult>(`/imports/anki/${v.id}/import`, { json: body });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.courses });
      void qc.invalidateQueries({ queryKey: factKeys.all });
    },
  });
  if (run.data) return <Done v={v} result={run.data} />;

  const filled = (value: string, title: string) =>
    value !== "" && ((value !== NEW_COURSE && value !== NEW_INTEREST) || title.trim().length > 0);
  const kept = v.subdecks.filter((s) => per[s.name] !== LEAVE_OUT);
  const ready = split
    ? kept.length > 0 && kept.every((s) => filled(per[s.name] ?? "", perTitle[s.name] ?? ""))
    : filled(one, oneTitle);
  const prev = v.previous;

  return (
    <div className="stack anki-review" style={{ gap: 16 }}>
      <div className="anki-deck">
        <span className="anki-ico" aria-hidden>
          A
        </span>
        <span>
          <strong>{v.deck}</strong>
          <span className="small muted">
            {" "}
            {plural(v.notes, "note")}
            {v.images ? ` · ${plural(v.images, "image")}` : ""}
            {v.sounds ? ` · ${plural(v.sounds, "sound")}` : ""}
            {v.has_history ? " · with your review history" : ""}
          </span>
        </span>
      </div>

      {prev && !asNew ? (
        <div className="anki-update">
          <strong>
            You imported this deck on {prev.imported_on}
            {prev.course_title ? ` into ${prev.course_title}` : ""}.
          </strong>
          <div className="row small" style={{ gap: 14, margin: "6px 0 10px" }}>
            <span>
              <b>{prev.changed}</b> changed
            </span>
            <span>
              <b>{prev.new}</b> new
            </span>
            <span>
              <b>{prev.removed}</b> removed in Anki
            </span>
          </div>
          <div className="row">
            <button type="button" className="btn primary" disabled={run.isPending} onClick={() => run.mutate(true)}>
              {run.isPending ? "Updating…" : "Update"}
            </button>
            <button type="button" className="btn ghost" onClick={() => setAsNew(true)}>
              Import as a new deck
            </button>
          </div>
          <p className="tiny muted" style={{ margin: "8px 0 0" }}>
            Your progress stays. Removed cards stay here; delete them yourself if you want.
          </p>
        </div>
      ) : (
        <form
          className="stack"
          style={{ gap: 16 }}
          onSubmit={(e) => {
            e.preventDefault();
            if (ready) run.mutate(false);
          }}
        >
          <div className="stack" style={{ gap: 6 }}>
            <div className="row" style={{ gap: 8 }}>
              <strong>Belongs to</strong>
              <span className="chip warn tiny">Required</span>
            </div>
            {v.subdecks.length > 1 && (
              <div className="row small" style={{ gap: 8 }}>
                <span className="muted">This deck has {v.subdecks.length} sub-decks.</span>
                <div className="seg" role="group" aria-label="Sub-decks">
                  <button type="button" aria-pressed={!split} onClick={() => setSplit(false)}>
                    All into one
                  </button>
                  <button type="button" aria-pressed={split} onClick={() => setSplit(true)}>
                    Each sub-deck separately
                  </button>
                </div>
              </div>
            )}
            {split ? (
              <div className="anki-map">
                {v.subdecks.map((s) => (
                  <div key={s.name} className="anki-map-row">
                    <span>
                      {s.name} <span className="tiny muted">· {plural(s.notes, "note")}</span>
                    </span>
                    <CoursePicker
                      courses={courses}
                      label={`${s.name} belongs to`}
                      value={per[s.name] ?? ""}
                      newTitle={perTitle[s.name] ?? ""}
                      onChange={(x) => setPer({ ...per, [s.name]: x })}
                      onTitle={(t) => setPerTitle({ ...perTitle, [s.name]: t })}
                      canLeaveOut
                    />
                  </div>
                ))}
              </div>
            ) : (
              <CoursePicker courses={courses} label="Belongs to" value={one} newTitle={oneTitle} onChange={setOne} onTitle={setOneTitle} />
            )}
          </div>

          <div className="stack" style={{ gap: 6 }}>
            <strong>What RecallSpring will make</strong>
            <MakeList v={v} />
            <p className="tiny muted" style={{ margin: 0 }}>
              Tags become fact groups.{v.images || v.sounds ? " Pictures and sounds are not imported yet." : ""}
            </p>
          </div>

          {v.counts.reversed > 0 && (
            <label className="anki-switch">
              <input type="checkbox" checked={reverse} onChange={(e) => setReverse(e.target.checked)} />
              <span>
                Also ask the other way
                <span className="tiny muted">
                  {plural(v.counts.reversed, "note")} {v.counts.reversed === 1 ? "is" : "are"} "Basic (and reversed)". Off: one fact
                  each, front to back.
                </span>
              </span>
            </label>
          )}
          {v.has_history && (
            <label className="anki-switch">
              <input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} />
              <span>
                Keep my Anki review history
                <span className="tiny muted">
                  Only for your own reviews. Again stays Again; Hard, Good and Easy count as Good. Off: the facts start new.
                </span>
              </span>
            </label>
          )}
          {run.error && <ErrorNote error={run.error} />}
          <div className="row" style={{ justifyContent: "space-between" }}>
            <button type="button" className="btn ghost" onClick={onCancel}>
              Cancel
            </button>
            <button type="submit" className="btn primary" disabled={!ready || run.isPending || v.facts + v.counts.long === 0}>
              {run.isPending ? "Importing…" : v.facts > 0 ? `Import ${plural(v.facts, "fact")}` : "Import"}
            </button>
          </div>
        </form>
      )}
      {prev && !asNew && run.error && <ErrorNote error={run.error} />}
    </div>
  );
}

/** Upload, then check and import. A staged deck is in the address (``stagedId``), so a reload keeps it. */
export function AnkiImport({
  presetCourse,
  stagedId,
  onStaged,
  onClose,
}: {
  presetCourse?: string;
  stagedId?: string;
  onStaged?: (id: string) => void;
  onClose?: () => void;
}) {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const staged = useQuery({
    queryKey: ["anki-import", stagedId],
    queryFn: () => get<AnkiImportView>(`/imports/anki/${stagedId}`),
    enabled: !!stagedId,
    staleTime: Infinity,
    retry: false,
  });
  const stage = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.set("file", file);
      return request<AnkiImportView>("/imports/anki", { form });
    },
    onSuccess: (v) => {
      qc.setQueryData(["anki-import", v.id], v);
      onStaged?.(v.id);
    },
  });
  const view = stagedId ? staged.data : undefined;
  const discard = () => {
    if (view) void request(`/imports/anki/${view.id}`, { method: "DELETE" }).catch(() => undefined);
    onClose?.();
  };
  if (stagedId && staged.isPending) return <p className="small muted">Reading the deck…</p>;
  if (view) return <AnkiReview v={view} presetCourse={presetCourse} onCancel={discard} />;
  return (
    <div className="stack" style={{ gap: 10 }}>
      <p className="small muted" style={{ margin: 0 }}>
        In Anki: <strong>File › Export › Anki Deck Package</strong>. Include scheduling information only if you want to
        keep your own review history. The file itself is not kept.
      </p>
      <div className="row">
        <button type="button" className="btn primary" disabled={stage.isPending} onClick={() => input.current?.click()}>
          {stage.isPending ? "Reading the deck…" : "Choose an Anki deck"}
        </button>
        <input
          ref={input}
          type="file"
          accept=".apkg,.colpkg,.txt,.csv,.tsv"
          hidden
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) stage.mutate(file);
            e.target.value = "";
          }}
        />
      </div>
      {stage.error && <ErrorNote error={stage.error} />}
      {stagedId && staged.error && (
        <p className="small muted" style={{ margin: 0 }}>
          This deck is no longer waiting here; choose it again.
        </p>
      )}
    </div>
  );
}
