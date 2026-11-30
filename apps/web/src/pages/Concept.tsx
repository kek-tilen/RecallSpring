import { Link, useParams } from "react-router";
import { MathText } from "../components/Markdown";
import { ClarityPanel } from "../components/Clarity";
import { StudyIn } from "../components/StudyIn";
import { Async, BandChip, Card, Difficulty, Empty, GradeChip, HeadLoading, PageHead, StudyChip } from "../components/ui";
import { ATTEMPT_KIND, CAPTURED_VIA, DIFFICULTY_SOURCE, STUDY_SOURCE, dateLabel, dateTime, gradedBy, plural, relativeDay } from "../format";
import { useConcept, useCourses } from "../queries";

export function ConceptPage() {
  const { conceptId = "" } = useParams();
  const q = useConcept(conceptId);
  const courses = useCourses();
  return (
    <div className="page">
      <Async q={q} lines={8} head={<HeadLoading crumbs sub={false} />}>
        {(c) => {
          const course = courses.data?.find((x) => x.id === c.course_id);
          return (
            <>
              <PageHead
                title={c.term}
                crumbs={[
                  { to: "/courses", label: "Courses" },
                  { to: `/courses/${c.course_id}`, label: course?.title ?? "Course" },
                ]}
              >
                <StudyChip status={c.study_status} />
                <BandChip band={c.band} />
              </PageHead>

              <div className="split">
                <div className="stack" style={{ gap: 20 }}>
                  {/* 2026-11-26: what to do with this concept now comes first; an explanation is not a review. */}
                  {(() => {
                    const forCourse = { id: c.course_id, title: course?.title ?? "this course" };
                    const concept = { id: c.id, term: c.term };
                    if (c.study_status === "not_studied") {
                      return (
                        <Card title="Study first" tint>
                          <p className="small" style={{ marginTop: 0 }}>
                            Not studied yet: learn it with your assistant first; practice and reviews come after.
                          </p>
                          <StudyIn course={forCourse} />
                        </Card>
                      );
                    }
                    const due = !!c.review?.is_due;
                    return (
                      <Card title={due ? "Review now" : "Practise"} tint={due}>
                        <p className="small" style={{ marginTop: 0 }}>
                          {due
                            ? "Due for review. Your assistant asks one new question from memory at your practice level and grades it; RecallSpring then sets the next date."
                            : c.review?.resting
                              ? "Not reviewed: you learnt it only for an exam you passed. Keep it in memory from the course's exams if you want reviews again. You can still practise."
                              : c.review
                              ? `Next review ${dateLabel(c.review.due_at)} (${relativeDay(c.review.due_at)}). You can practise before then: a new question from memory, graded.`
                              : "A new question from memory at your practice level, graded; the first graded answer schedules reviews."}
                        </p>
                        {/* 2026-11-29: Review now (the course's due concepts, answered here) comes first when it is due. */}
                        <div className="concept-actions">
                          {due && (
                            <Link to={`/review/now/${c.course_id}`} className="btn small primary">
                              Review now
                            </Link>
                          )}
                          <StudyIn course={forCourse} review={{ concept, due }} quiet={due} />
                        </div>
                      </Card>
                    );
                  })()}
                  <Card title="What it is">
                    {c.definition_draft ? (
                      <p className="reading pre">{c.definition_draft}</p>
                    ) : (
                      <p className="muted small">No short definition recorded. Your assistant explains it from your material.</p>
                    )}
                  </Card>

                  <Card title="Your answers" meta={plural(c.attempts.length, "answer")}>
                    {c.attempts.length === 0 ? (
                      <Empty title="No answers yet">
                        {c.study_status === "not_studied"
                          ? "Study this concept with your assistant first; practice comes after."
                          : "Ask your assistant for a question or a simulation on this concept."}
                      </Empty>
                    ) : (
                      <ul className="list">
                        {c.attempts.map((a) => (
                          <li key={a.attempt_id} className="stack" style={{ gap: 8 }}>
                            <div className="row" style={{ justifyContent: "space-between" }}>
                              <span className="small muted" title={dateTime(a.submitted_at)}>
                                {dateTime(a.submitted_at)} · {CAPTURED_VIA[a.captured_via] ?? a.captured_via}
                                {a.quiz && (
                                  <>
                                    {" · "}
                                    <Link to={`/simulations/${a.quiz.id}`}>{a.quiz.title}</Link>
                                    {a.quiz.mode === "diagnostic" && " (diagnostic)"}
                                  </>
                                )}
                              </span>
                              {a.status === "saved_awaiting_evaluation" ? (
                                <span className="chip">Answer saved · feedback pending</span>
                              ) : (
                                <GradeChip grade={a.grade} status={a.assessment_status} />
                              )}
                            </div>
                            {a.question && <div style={{ fontWeight: 600 }}>
                                <MathText text={a.question} />
                              </div>}
                            {a.kind === "answer" && a.unsure && <span className="chip">Marked unsure</span>}
                            <div className="answer pre">{a.kind === "answer" ? a.answer : ATTEMPT_KIND[a.kind] ?? a.kind}</div>
                            {a.feedback && (
                              <div className="feedback">
                                <div className="tiny muted">Feedback from {gradedBy(a.graded_by, a.grader)}</div>
                                <div className="pre small">{a.feedback}</div>
                              </div>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </Card>
                  <Card title="Concept-to-Clarity" meta="Optional · not a review">
                    <details className="c2c-fold">
                      <summary>Explain it in your own words</summary>
                      <p className="tiny muted">Trains understanding with feedback, not a grade; it does not change the review date.</p>
                      <ClarityPanel conceptId={c.id} />
                    </details>
                  </Card>
                </div>

                <div className="stack" style={{ gap: 20 }}>
                  <Card title="Review">
                    {c.review ? (
                      <dl className="kv">
                        <dt>Next</dt>
                        <dd>
                          {c.review.is_due ? (
                            <span className="chip warn">Due now</span>
                          ) : c.review.resting ? (
                            "Resting"
                          ) : (
                            `${dateLabel(c.review.due_at)} (${relativeDay(c.review.due_at)})`
                          )}
                        </dd>
                        <dt>Why</dt>
                        <dd className="small">{c.review.reason ?? "—"}</dd>
                        <dt>Evidence</dt>
                        <dd>
                          {plural(c.review.evidence_count, "graded answer")}, {plural(c.review.lapse_count, "lapse")}
                        </dd>
                        <dt>Last review</dt>
                        <dd>{dateLabel(c.review.last_review_at)}</dd>
                      </dl>
                    ) : (
                      <p className="small muted">Not scheduled yet. The first graded answer schedules a review.</p>
                    )}
                  </Card>
                  <Card title="Study">
                    <dl className="kv">
                      <dt>Status</dt>
                      <dd>
                        <StudyChip status={c.study_status} />
                      </dd>
                      {c.studied_at && (
                        <>
                          <dt>Since</dt>
                          <dd>
                            {dateLabel(c.studied_at)}
                            {c.study_source && ` · ${STUDY_SOURCE[c.study_source] ?? c.study_source}`}
                          </dd>
                        </>
                      )}
                      <dt>Difficulty</dt>
                      <dd className="row">
                        <Difficulty value={c.difficulty} source={c.difficulty_source} />
                        <span className="small muted">{DIFFICULTY_SOURCE[c.difficulty_source] ?? c.difficulty_source}</span>
                      </dd>
                    </dl>
                  </Card>
                  <Card title="In your material">
                    {c.sections.length === 0 ? (
                      <p className="small muted">Not linked to a section (inferred by the assistant).</p>
                    ) : (
                      <ul className="list small">
                        {c.sections.map((s) => (
                          <li key={s.section_id}>
                            <Link to={`/library/${s.source_id}?section=${s.section_id}`}>{s.filename}</Link>
                            <div className="muted">{s.label}</div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </Card>
                  <p className="tiny muted">{c.note}</p>
                </div>
              </div>
            </>
          );
        }}
      </Async>
    </div>
  );
}
