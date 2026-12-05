import { SavedPhotos } from "../components/Photos";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { get, request } from "../api";
import { MathText } from "../components/Markdown";
import { Async, Card, Difficulty, Empty, ErrorNote, GradeChip, HeadLoading, PageHead, StudyChip } from "../components/ui";
import { CourseDialog, CourseDot, FocusControl, cc, groupPath } from "../components/organise";
import { TargetDialog } from "../components/TargetDialog";
import { CheckChip, CheckFirstPanel, PracticeLimitControl } from "../components/CheckFirst";
import { CourseProgress, hasTargetScope, readinessOf, scopedConcepts, countReadiness, type ProgressScope } from "../components/CourseProgress";
import { ExplanationPaceControl } from "../components/ExplanationPace";
import { StudiedInControl } from "../components/StudiedIn";
import { SelfAssessOffer, SelfCheckNote, SelfTag } from "../components/SelfAssess";
import { GradeWithKey } from "../components/GradeWithKey";
import { ATTEMPT_KIND, CAPTURED_VIA, TARGET_KIND, attemptKind, dateLabel, dateTime, gradeLabel, gradedBy, plural, relativeDay } from "../format";
import { keys, useCourseOverview, useGroups, useReviews, useSources } from "../queries";
import { StudyIn } from "../components/StudyIn";
import type { AttemptDetail, AttemptRow, ConceptRow, CourseOverview, ProfileTopic, ReadinessState, Target, TargetProfile } from "../types";
import { NewNoteButton, NoteList } from "./Notes";
import { FolderBrowser } from "./Library";
import { CourseResults } from "./Results";
import { CourseFactsTab } from "./Facts";
import { ConfirmProfile, Papers } from "./WhyPlan";
import { READINESS_CHIP, READINESS_LABEL, READINESS_ORDER } from "./Readiness";
import { ExamStyleCard } from "../components/SelectAll";

// A course as drawn (UI direction, 2026-11-27): four tabs instead of six. Material and notes share one tab, the
// course's simulations and answers are its Results; colour, pace, practice limit and archive sit behind Course
// settings. Older links (?tab=notes, simulations, answers) still land on the tab that holds them now.
const TABS = [
  { id: "concepts", label: "Concepts" },
  { id: "facts", label: "Facts" },
  { id: "materials", label: "Material & notes" },
  { id: "results", label: "Results" },
  { id: "targets", label: "Exams" },
] as const;
type Tab = (typeof TABS)[number]["id"];
const MOVED: Record<string, Tab> = { notes: "materials", simulations: "results", answers: "results" };

function inDays(n: number): string {
  if (n < 0) return "date passed";
  if (n === 0) return "today";
  if (n === 1) return "tomorrow";
  return `in ${n} days`;
}

export function CoursePage() {
  const { courseId = "" } = useParams();
  const [params] = useSearchParams();
  const asked = params.get("tab") ?? "";
  const tab = (TABS.find((t) => t.id === asked)?.id ?? MOVED[asked] ?? "concepts") as Tab;
  const q = useCourseOverview(courseId);
  const groups = useGroups();
  const reviews = useReviews();
  const [editCourse, setEditCourse] = useState(false);
  const [settings, setSettings] = useState(false);

  return (
    <div className="page course-page">
      <Async q={q} lines={8} head={<HeadLoading crumbs />}>
        {(o) => {
          const active = o.targets.find((t) => t.id === o.active_target_id);
          const isInterest = o.course.kind === "interest";
          const tabs = TABS.filter((t) => !(isInterest && t.id === "targets"));
          const due = (reviews.data?.items ?? []).filter((i) => i.course_id === o.course.id && i.is_due).length;
          const path = groupPath(groups.data, o.course.group_id);
          const line = [
            isInterest ? o.course.description || "Personal interest: no exam, no deadline" : active ? `${active.name} ${inDays(active.days_left)}` : "No exam or midterm set",
            plural(o.concepts.length, "concept"),
            due > 0 ? `${due} due` : null,
          ]
            .filter(Boolean)
            .join(" · ");
          return (
            <>
              {/* Header card with the course colour as a thin line and the tabs inside it (2026-12-05). */}
              <div className={`course-head-card ${cc(o.course.color)}`}>
                <PageHead
                  title={
                    <span className="course-page-title">
                      <CourseDot color={o.course.color} />
                      {o.course.title}
                      {isInterest && <span className="chip">Interest</span>}
                      {o.course.status === "archived" && <span className="chip">Archived</span>}
                    </span>
                  }
                  sub={line}
                  crumbs={[{ to: "/courses", label: path ? `Courses · ${path.replace(/ › /g, " · ")}` : "Courses" }]}
                >
                  {o.course.status !== "archived" && <StudyIn course={o.course} />}
                  <button type="button" className="btn small" aria-expanded={settings} onClick={() => setSettings(!settings)}>
                    Course settings
                  </button>
                </PageHead>
                {editCourse && <CourseDialog course={o.course} open onClose={() => setEditCourse(false)} />}

                <nav className="tabs course-tabs" aria-label="Course sections">
                  {tabs.map((t) => (
                    <Link key={t.id} to={`?tab=${t.id}`} aria-current={tab === t.id ? "page" : undefined} replace>
                      {t.label}
                    </Link>
                  ))}
                </nav>
              </div>
              {settings && (
                <section className="card stack course-settings" aria-label="Course settings">
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <span className="small muted">
                      {isInterest ? "Name, goal, colour, group and archive" : "Name, description, colour, semester and archive"}
                    </span>
                    <button type="button" className="btn small" onClick={() => setEditCourse(true)}>
                      {isInterest ? "Edit interest" : "Edit course"}
                    </button>
                  </div>
                  <FocusControl course={o.course} />
                  {o.practice_limit && <PracticeLimitControl courseId={o.course.id} limit={o.practice_limit} />}
                  <ExplanationPaceControl courseId={o.course.id} />
                  <StudiedInControl courseId={o.course.id} />
                </section>
              )}

              {tab === "concepts" && <ConceptsTab o={o} />}
              {tab === "facts" && <CourseFactsTab courseId={o.course.id} concepts={o.concepts} />}
              {tab === "targets" && !isInterest && <TargetsTab targets={o.targets} activeId={o.active_target_id} courseId={o.course.id} />}
              {tab === "materials" && (
                <div className="course-mn">
                  <section aria-labelledby="course-material">
                    <h2 id="course-material" className="course-mn-h">
                      Material
                    </h2>
                    <FolderBrowser
                      courseId={o.course.id}
                      folderId={params.get("folder")}
                      href={(id) => `?tab=materials${id ? `&folder=${id}` : ""}`}
                      addCategory={params.get("add") === "past_paper" ? "past_paper" : undefined}
                      concepts={o.concepts}
                    />
                  </section>
                  <section aria-labelledby="course-notes">
                    <div className="course-mn-head">
                      <h2 id="course-notes" className="course-mn-h">
                        Notes
                      </h2>
                      <NewNoteButton courseId={o.course.id} />
                    </div>
                    <NoteList courseId={o.course.id} rows />
                  </section>
                </div>
              )}
              {tab === "results" && <CourseResults courseId={o.course.id} answers={asked === "answers" || params.get("view") === "answers"} />}
            </>
          );
        }}
      </Async>
    </div>
  );
}

function ConceptsTab({ o }: { o: CourseOverview }) {
  // The next kolokvij first (course progress, 2026-11-30); the list follows the same switch and the same words.
  const [scope, setScope] = useState<ProgressScope>("target");
  const [filter, setFilter] = useState<ReadinessState | "all">("all");
  const [text, setText] = useState("");
  const [checkOpen, setCheckOpen] = useState(false);
  const inScope = useMemo(() => scopedConcepts(o, hasTargetScope(o) ? scope : "course"), [o, scope]);
  const counts = useMemo(() => countReadiness(inScope), [inScope]);
  const rows = useMemo(() => {
    const needle = text.trim().toLocaleLowerCase();
    return inScope.filter(
      (c) => (filter === "all" || readinessOf(c) === filter) && (!needle || c.term.toLocaleLowerCase().includes(needle)),
    );
  }, [inScope, filter, text]);

  if (o.concepts.length === 0) {
    return <Empty title="No concepts yet">Your assistant creates concepts from your material when it reads it with you.</Empty>;
  }
  const openCheck = () => {
    setCheckOpen(true);
    requestAnimationFrame(() => document.getElementById("check-first")?.scrollIntoView({ behavior: "smooth", block: "start" }));
  };
  return (
    <div className="stack">
      <CourseProgress
        o={o}
        scope={scope}
        onScope={(next) => {
          setScope(next);
          setFilter("all");
        }}
        onCheckFirst={o.chapters?.length ? openCheck : undefined}
      />
      <CheckFirstPanel o={o} open={checkOpen} onToggle={setCheckOpen} />
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="row" role="group" aria-label="Filter by where you stand">
          <button type="button" className="chip chip-filter" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>
            All {inScope.length}
          </button>
          {READINESS_ORDER.filter((f) => counts[f] > 0 || filter === f).map((f) => (
            <button key={f} type="button" className="chip chip-filter" aria-pressed={filter === f} onClick={() => setFilter(f)}>
              {READINESS_LABEL[f]} {counts[f]}
            </button>
          ))}
        </div>
        <label style={{ minWidth: 220 }}>
          <span className="sr-only">Find a concept</span>
          <input type="search" placeholder="Find a concept" value={text} onChange={(e) => setText(e.target.value)} />
        </label>
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Concept</th>
              <th>Study</th>
              <th>Check first</th>
              <th>Where you stand</th>
              <th>Difficulty</th>
              <th>Next review</th>
              <th>Where in the material</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => (
              <ConceptTr key={c.id} c={c} />
            ))}
          </tbody>
        </table>
      </div>
      {rows.length === 0 && <p className="muted small">No concept matches.</p>}
    </div>
  );
}

function ConceptTr({ c }: { c: ConceptRow }) {
  return (
    <tr>
      <td>
        <Link to={`/concepts/${c.id}`} style={{ fontWeight: 600 }}>
          {c.term}
        </Link>
      </td>
      <td>
        <StudyChip status={c.study_status} />
      </td>
      <td>
        <CheckChip check={c.check} />
      </td>
      <td>
        <span className={READINESS_CHIP[readinessOf(c)]}>{READINESS_LABEL[readinessOf(c)]}</span>
      </td>
      <td>
        <Difficulty value={c.difficulty} source={c.difficulty_source} />
      </td>
      <td>
        {c.review ? (
          <span className={c.review.is_due ? "chip warn" : undefined} title={c.review.reason ?? undefined}>
            {c.review.is_due ? "Due" : c.review.resting ? "Resting" : dateLabel(c.review.due_at)}
          </span>
        ) : (
          <span className="muted small">Not scheduled</span>
        )}
      </td>
      <td className="small muted">{c.sections.map((s) => s.label).join(", ") || "—"}</td>
    </tr>
  );
}

const BLOOM = ["", "Remember", "Understand", "Apply", "Analyse", "Evaluate", "Create"];
const pct = (x: unknown) => `${Math.round(Number(x) * 100)}%`;

/** The assistant's exam-profile fields, summarised as plain text (never rendered as markup). */
function ItemTypes({ value }: { value: TargetProfile["item_types"] }) {
  if (!value?.length) return <span className="muted">—</span>;
  return <>{value.map((v) => `${v.type} ${pct(v.share)}`).join(" · ")}</>;
}

function BloomMix({ value }: { value: TargetProfile["bloom_mix"] }) {
  const entries = Object.entries(value ?? {}).sort(([a], [b]) => Number(a) - Number(b));
  if (!entries.length) return <span className="muted">—</span>;
  return <>{entries.map(([level, share]) => `${BLOOM[Number(level)] ?? `Level ${level}`} ${pct(share)}`).join(" · ")}</>;
}

function TopicWeights({ value }: { value: TargetProfile["topic_weights"] }) {
  if (!value?.length) return <span className="muted">—</span>;
  return <>{value.map((w) => `${w.label} ×${w.weight}`).join(" · ")}</>;
}

/** Profile v2 topics (ADR-013): points or share, where on the paper, and whether the material covers it. */
function ProfileTopics({ value }: { value: ProfileTopic[] }) {
  if (!value.length) return <span className="muted">—</span>;
  return (
    <ul style={{ margin: 0, paddingLeft: 18 }}>
      {value.map((t, i) => {
        const size = t.points != null ? `${t.points} points` : t.share != null ? pct(t.share) : null;
        const on = t.papers.length > 1 ? `on ${t.papers.length} papers` : null;
        return (
          <li key={i}>
            {[t.label, size, t.where, on].filter(Boolean).join(" · ")}
            {t.not_in_material && <span className="chip warn" style={{ marginLeft: 6 }}>Not in your material</span>}
            {t.style_only && <span className="chip" style={{ marginLeft: 6 }}>Style only</span>}
          </li>
        );
      })}
    </ul>
  );
}

/** A v2 analysis whose papers have files in RecallSpring: shown as a list of papers with every file. */
const paperFiles = (profile: TargetProfile) =>
  profile.version === 2 && (profile.papers ?? []).some((p) => (p.files ?? (p.source ? [p.source] : [])).length > 0);

const GOAL: Record<string, string> = { long_term: "Remember it long-term", exam_only: "Only for this exam" };

/** Where the old paper behind an exam-style analysis is, or how to bring it into RecallSpring and link it. */
export function OldPaper({ targetId, courseId, profile }: { targetId: string; courseId: string; profile: TargetProfile }) {
  const sources = useSources(courseId);
  const qc = useQueryClient();
  const [choice, setChoice] = useState("");
  const link = useMutation({
    mutationFn: (sourceId: string | null) =>
      request(`/targets/${targetId}/profile/source`, { method: "PUT", json: { source_id: sourceId } }),
    onSuccess: () => {
      setChoice("");
      void qc.invalidateQueries({ queryKey: keys.course(courseId) });
    },
  });
  const papers = (sources.data ?? []).filter((s) => s.category === "past_paper" && !s.hidden);
  const others = (sources.data ?? []).filter((s) => s.category !== "past_paper" && !s.hidden);
  const linkable = [...papers, ...others];
  if (profile.source && !profile.source.removed) {
    return (
      <span className="row" style={{ gap: 10 }}>
        <Link to={`/library/${profile.source.id}`}>{profile.source.filename}</Link>
        <button type="button" className="btn ghost small" disabled={link.isPending} onClick={() => link.mutate(null)}>
          Unlink
        </button>
        {link.error && <ErrorNote error={link.error} />}
      </span>
    );
  }
  return (
    <div className="stack" style={{ gap: 8 }}>
      <span className="muted">
        {profile.source?.removed
          ? `The old paper (${profile.source.filename}) was removed from your material.`
          : "The old paper was only shared in a chat, so RecallSpring has no copy of it."}{" "}
        <Link to={`/courses/${courseId}?tab=materials&add=past_paper`}>Add old paper</Link>
      </span>
      {linkable.length > 0 && (
        <form
          className="row"
          style={{ gap: 8 }}
          onSubmit={(e) => {
            e.preventDefault();
            if (choice) link.mutate(choice);
          }}
        >
          <label className="small">
            Analysed from{" "}
            <select value={choice} onChange={(e) => setChoice(e.target.value)}>
              <option value="">Choose a file…</option>
              {papers.length > 0 && (
                <optgroup label="Past papers">
                  {papers.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.filename}
                    </option>
                  ))}
                </optgroup>
              )}
              {others.length > 0 && (
                <optgroup label="Other material">
                  {others.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.filename}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>
          <button type="submit" className="btn small" disabled={!choice || link.isPending}>
            Link
          </button>
          {link.error && <ErrorNote error={link.error} />}
        </form>
      )}
    </div>
  );
}

function TargetsTab({ targets, activeId, courseId }: { targets: Target[]; activeId: string | null; courseId: string }) {
  const [editing, setEditing] = useState<Target | null>(null);
  const [adding, setAdding] = useState(false);
  const dialogs = (
    <>
      {editing && (
        <TargetDialog key={editing.id} target={{ ...editing, course_id: courseId }} open onClose={() => setEditing(null)} />
      )}
      {adding && <TargetDialog courseId={courseId} open onClose={() => setAdding(false)} />}
    </>
  );
  if (targets.length === 0) {
    return (
      <>
        <Empty title="No exams or midterms yet">
          Add one here, or your assistant asks what you prepare for at the start of a study session and records it.
          <div style={{ marginTop: 10 }}>
            <button type="button" className="btn primary" onClick={() => setAdding(true)}>
              Add exam
            </button>
          </div>
        </Empty>
        <ExamStyleCard courseId={courseId} />
        {dialogs}
      </>
    );
  }
  return (
    <div className="stack" style={{ gap: 16 }}>
      <div className="row" style={{ justifyContent: "flex-end" }}>
        <Link to="/exams" className="btn">
          Timeline
        </Link>
        <button type="button" className="btn primary" onClick={() => setAdding(true)}>
          Add exam
        </button>
      </div>
      {dialogs}
      {targets.map((t) => (
        <Card
          key={t.id}
          title={t.name}
          meta={`${TARGET_KIND[t.kind] ?? t.kind} · ${dateLabel(t.due_date)}`}
          action={
            <span className="row">
              {t.id === activeId ? (
                <span className="chip solid">Active</span>
              ) : (
                <span className={t.status === "passed" ? "chip good" : "chip"}>{t.status}</span>
              )}
              <Link to={`/exams/${t.id}`} className="btn small">
                Readiness
              </Link>
              <Link to={`/exams/${t.id}/cheat-sheet`} className="btn small">
                Cheat sheet
              </Link>
              <button type="button" className="btn small" onClick={() => setEditing(t)}>
                Edit
              </button>
            </span>
          }
        >
          <div className="stack">
            {!!t.duplicates?.length && (
              <div className="notice warn small">
                This looks like the same exam as{" "}
                {t.duplicates.map((id) => targets.find((x) => x.id === id)?.name ?? "another entry").join(", ")} (probably
                recorded from two chats). <Link to="/exams">Merge or delete it in Exams</Link>.
              </div>
            )}
            <dl className="kv">
              <dt>When</dt>
              <dd>
                {dateLabel(t.due_date)} ({t.days_left >= 0 ? `in ${plural(t.days_left, "day")}` : "passed"})
              </dd>
              <dt>Scope in your words</dt>
              <dd className="pre">{t.scope_description}</dd>
              <dt>Mapped to</dt>
              <dd>
                {t.scope.length === 0
                  ? "—"
                  : t.scope
                      .map((s) =>
                        s.kind === "pages" && s.pages
                          ? `${s.filename ?? "material"} pp. ${s.pages[0]}–${s.pages[1]}`
                          : s.kind === "source"
                            ? `${s.filename ?? "material"} (whole)`
                            : s.kind,
                      )
                      .join("; ")}{" "}
                · {plural(t.concepts_in_scope, "concept")}
              </dd>
              {t.goal && (
                <>
                  <dt>Goal</dt>
                  <dd>{GOAL[t.goal] ?? t.goal}</dd>
                </>
              )}
              {t.before_exam && (
                <>
                  <dt>Before this exam</dt>
                  <dd>
                    {t.before_exam.label}
                    {!t.before_exam.chosen && <span className="muted"> (default)</span>}
                  </dd>
                </>
              )}
              {t.result && (
                <>
                  <dt>Result</dt>
                  <dd>{t.result}</dd>
                </>
              )}
              {t.notes && (
                <>
                  <dt>Notes</dt>
                  <dd className="pre">{t.notes}</dd>
                </>
              )}
            </dl>
            {t.profile && (
              <details>
                <summary style={{ cursor: "pointer", fontWeight: 600 }}>Exam style from an old paper</summary>
                <div className="stack" style={{ marginTop: 10 }}>
                  <dl className="kv">
                    {/* A newer analysis lists its papers with every file; the single-file link stays for older
                        ones and for papers RecallSpring has no copy of yet (owner 2026-11-25). */}
                    {paperFiles(t.profile) ? (
                      <>
                        <dt>Papers</dt>
                        <dd>
                          <Papers profile={t.profile} />
                        </dd>
                      </>
                    ) : (
                      <>
                        <dt>Old paper</dt>
                        <dd>
                          <OldPaper targetId={t.id} courseId={courseId} profile={t.profile} />
                        </dd>
                      </>
                    )}
                    <dt>Question types</dt>
                    <dd>
                      <ItemTypes value={t.profile.item_types} />
                    </dd>
                    <dt>Thinking levels</dt>
                    <dd>
                      <BloomMix value={t.profile.bloom_mix} />
                    </dd>
                    {t.profile.version === 2 ? (
                      <>
                        {!paperFiles(t.profile) && (t.profile.papers?.length ?? 0) > 0 && (
                          <>
                            <dt>Papers</dt>
                            <dd>
                              <Papers profile={t.profile} />
                            </dd>
                          </>
                        )}
                        <dt>Topics</dt>
                        <dd>
                          <ProfileTopics value={t.profile.topics ?? []} />
                        </dd>
                        {(t.profile.unreadable?.length ?? 0) > 0 && (
                          <>
                            <dt>Could not read</dt>
                            <dd>{t.profile.unreadable!.join(" · ")}</dd>
                          </>
                        )}
                      </>
                    ) : (
                      <>
                        <dt>Topic weights</dt>
                        <dd>
                          <TopicWeights value={t.profile.topic_weights} />
                        </dd>
                      </>
                    )}
                    <dt>Checked</dt>
                    <dd>
                      <ConfirmProfile targetId={t.id} profile={t.profile} />
                    </dd>
                    <dt>Examples</dt>
                    <dd>
                      {t.profile.example_items?.length ? (
                        <ul style={{ margin: 0, paddingLeft: 18 }}>
                          {t.profile.example_items.map((x, i) => (
                            <li key={i} className="pre">
                              {x}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </dd>
                    {t.profile.notes && (
                      <>
                        <dt>Notes</dt>
                        <dd className="pre">{t.profile.notes}</dd>
                      </>
                    )}
                  </dl>
                  <p className="tiny muted">
                    Analysed by {t.profile.derived_by === "assistant" ? "your assistant" : t.profile.derived_by} on {dateTime(t.profile.created_at)}.
                  </p>
                </div>
              </details>
            )}
          </div>
        </Card>
      ))}
      <ExamStyleCard courseId={courseId} />
    </div>
  );
}

/** A strength or gap as the grader stored it: usually text, sometimes {text} / {point}. */
function itemText(x: unknown): string {
  if (typeof x === "string") return x;
  if (x && typeof x === "object") {
    const o = x as Record<string, unknown>;
    for (const k of ["text", "point", "description", "label"]) if (typeof o[k] === "string") return o[k] as string;
  }
  return "";
}

const CONFIDENCE: Record<string, string> = { high: "high", medium: "medium", low: "low" };

/** The learner's exact answer and the explanation of its grade, opened from the Answers tab. */
/**
 * Let's improve (2026-11-28): for an answer graded 0-2, the assistant explains what was missing from the learner's
 * material, then asks one new question on the same concept and level (the same question right after the feedback
 * would only test the feedback).
 */
export function improveMessage(row: AttemptRow, grade: number): string {
  const terms = row.concepts?.map((c) => c.term).join(", ");
  const level = BLOOM[row.bloom_level] ? `Bloom ${row.bloom_level}, ${BLOOM[row.bloom_level]}` : `Bloom ${row.bloom_level}`;
  const first =
    grade === 0
      ? "I could not answer it, so first explain the concept briefly from my material, with page citations"
      : "Go through what was missing in the feedback and explain it from my material, with page citations";
  return `Let's improve my answer (attempt_id ${row.attempt_id}, course_id ${row.course_id})${terms ? ` on ${terms}` : ""}: read it with its grade and feedback (get_attempt). ${first}. Then ask me one new question on the same concept at the same level (${level}), not the same question, and grade my answer.`;
}

export function AnswerDetail({ row }: { row: AttemptRow }) {
  const q = useQuery({ queryKey: ["attempt", row.attempt_id], queryFn: () => get<AttemptDetail>(`/attempts/${row.attempt_id}`) });
  return (
    <Async q={q} lines={3}>
      {(a) => {
        const current = a.assessments.find((s) => s.id === a.effective_assessment_id) ?? a.assessments.at(-1);
        const strengths = (current?.strengths ?? []).map(itemText).filter(Boolean);
        const gaps = (current?.gaps ?? []).map(itemText).filter(Boolean);
        const earlier = a.assessments.filter((s) => s.id !== current?.id);
        return (
          <div className="stack answer-detail" style={{ gap: 10 }}>
            {row.question && (
              <div>
                <div className="tiny muted">
                  Question · Bloom {row.bloom_level}
                  {BLOOM[row.bloom_level] ? ` · ${BLOOM[row.bloom_level]}` : ""}
                  {row.question_type === "mcq" ? " · multiple choice" : row.question_type === "multi" ? " · select all that apply" : ""}
                </div>
                <div className="answer-question">
                  <MathText text={row.question} />
                </div>
              </div>
            )}
            <div>
              <div className="tiny muted">
                Your answer · {a.answer_mode === "open_notes" ? "with notes or material" : "from memory"} · {dateTime(a.submitted_at)}
              </div>
              {(a.kind !== "answer" || a.answer_text) && (
                <div className="answer pre">{a.kind === "answer" ? a.answer_text : ATTEMPT_KIND[a.kind] ?? a.kind}</div>
              )}
              <SavedPhotos ids={a.photos ?? []} label="Photos of your work" />
            </div>
            {!current ? (
              <div className="stack" style={{ gap: 8 }}>
                <p className="small muted" style={{ margin: 0 }}>
                  {a.status === "saved_awaiting_evaluation" ? "Not graded yet: ask your assistant for feedback." : "No grade recorded."}
                </p>
                <GradeWithKey row={row} current={undefined} />
                {a.kind === "answer" && <SelfAssessOffer attemptId={a.id} />}
              </div>
            ) : (
              <div className="feedback stack" style={{ gap: 8 }}>
                <SelfCheckNote attempt={a} />
                <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                  <GradeChip grade={current.grade} status={current.status} />
                  <SelfTag a={current} />
                  <span className="tiny muted">
                    {gradedBy(current.evaluator_kind, row.grader)} · confidence {CONFIDENCE[current.confidence] ?? current.confidence}
                    {current.status === "provisional" && " · provisional"}
                    {current.evidence_refs.length > 0 && ` · based on ${plural(current.evidence_refs.length, "passage")} of your material`}
                  </span>
                </div>
                {current.grade !== null && current.grade <= 2 && (
                  <div className="answer-improve">
                    <StudyIn
                      course={{ id: row.course_id, title: "" }}
                      ask={{ label: "Let's improve", message: improveMessage(row, current.grade) }}
                    />
                  </div>
                )}
                {current.feedback && <div className="pre small">{current.feedback}</div>}
                {strengths.length > 0 && (
                  <div className="small">
                    <strong>What was good</strong>
                    <ul>
                      {strengths.map((s, i) => (
                        <li key={i}>{s}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {gaps.length > 0 && (
                  <div className="small">
                    <strong>What was missing</strong>
                    <ul>
                      {gaps.map((s, i) => (
                        <li key={i}>{s}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {current.remediation && (
                  <div className="small">
                    <strong>Next step</strong>
                    <div className="pre">{current.remediation}</div>
                  </div>
                )}
                <div className="tiny muted">
                  {current.evaluator_kind === "self"
                    ? "Your own check: provisional until an assistant checks it."
                    : "AI grades are study feedback, not a validated score."}
                </div>
              </div>
            )}
            {current && <GradeWithKey row={row} current={current} />}
            {earlier.length > 0 && (
              <details className="small">
                <summary style={{ cursor: "pointer" }}>Earlier grades ({earlier.length})</summary>
                <ul>
                  {earlier.map((s) => (
                    <li key={s.id}>
                      {dateTime(s.created_at)} · {gradeLabel(s.grade)} · {s.status}
                      {s.evaluator_kind === "ai" && s.model ? ` · ${s.model}` : ""}
                      {s.feedback && <div className="pre muted">{s.feedback}</div>}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        );
      }}
    </Async>
  );
}

export function AnswersTab({ courseId }: { courseId: string }) {
  const [open, setOpen] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["attempts", courseId],
    queryFn: () => get<AttemptRow[]>("/attempts", { course_id: courseId, limit: 200 }),
  });
  return (
    <Async q={q}>
      {(rows) =>
        rows.length === 0 ? (
          <Empty title="No answers yet">Answers you give in your assistant's forms are saved here word for word.</Empty>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Saved</th>
                  <th>Question</th>
                  <th>Answer</th>
                  <th>Grade</th>
                  <th>Captured</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((a) => (
                  <Fragment key={a.attempt_id}>
                  <tr className={open === a.attempt_id ? "row-open" : undefined}>
                    <td className="small nowrap" title={dateTime(a.submitted_at)}>
                      {relativeDay(a.submitted_at)}
                    </td>
                    <td>
                      <button
                        type="button"
                        className="linklike row-toggle"
                        aria-expanded={open === a.attempt_id}
                        aria-controls={`answer-${a.attempt_id}`}
                        onClick={() => setOpen(open === a.attempt_id ? null : a.attempt_id)}
                        title="Show your answer and the grade explanation"
                      >
                        <span aria-hidden="true">{open === a.attempt_id ? "▾ " : "▸ "}</span>
                        <MathText text={a.question} />
                      </button>
                      {a.quiz_id && (
                        <div className="tiny">
                          <Link to={`/simulations/${a.quiz_id}`}>From a simulation</Link>
                        </div>
                      )}
                    </td>
                    <td className="small">{attemptKind(a.kind, a.unsure, a.question_type === "mcq" || a.question_type === "multi")}</td>
                    <td>
                      {a.graded_by === "self" ? (
                        <span className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                          <GradeChip grade={a.grade} status={a.assessment_status} />
                          <SelfTag a={{ evaluator_kind: "self" }} />
                        </span>
                      ) : a.status === "saved_awaiting_evaluation" ? (
                        <span className="chip">Awaiting feedback</span>
                      ) : (
                        <GradeChip grade={a.grade} status={a.assessment_status} />
                      )}
                    </td>
                    <td className="small muted">{CAPTURED_VIA[a.captured_via] ?? a.captured_via}</td>
                  </tr>
                  {open === a.attempt_id && (
                    <tr id={`answer-${a.attempt_id}`} className="detail-row">
                      <td colSpan={5}>
                        <AnswerDetail row={a} />
                      </td>
                    </tr>
                  )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )
      }
    </Async>
  );
}
