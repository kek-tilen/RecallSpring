import { useQuery } from "@tanstack/react-query";
import { get } from "./api";
import type { ArchivedView, AssistantsStatus, GradingSettings, BackupStatus, ChatImport, ChatImportSummary, CheatSheet, ConceptDetail, ConnectorSettings, Course, CourseFacts, CourseOverview, CourseSummary, Dashboard, DeletedTarget, ExamReadiness, FactsDue, FocusSummary, Folder, Group, HistoryRow, Note, PlanRationale, QuizSummary, ReviewItem, WaitingAnswers, QuizView, SessionInfo, Source, StudyPreferences, StudySettings, TimelineTarget, UploadLimits, WeekReview } from "./types";

export const keys = {
  session: ["session"] as const,
  dashboard: ["dashboard"] as const,
  courses: ["courses"] as const,
  courseSummary: ["courses", "summary"] as const,
  course: (id: string) => ["courses", id, "overview"] as const,
  concept: (id: string) => ["concepts", id] as const,
  quizzes: (courseId?: string) => ["quizzes", courseId ?? "all"] as const,
  quiz: (id: string) => ["quiz", id] as const,
  sources: (courseId?: string, withArchived = false) => ["sources", courseId ?? "all", withArchived ? "with-archived" : "current"] as const,
  folders: (courseId?: string) => ["folders", courseId ?? "all"] as const,
  archived: ["library", "archived"] as const,
  notes: (courseId?: string) => ["notes", courseId ?? "all"] as const,
  history: ["history"] as const,
  groups: ["groups"] as const,
  targets: ["targets"] as const,
  reviews: ["reviews"] as const,
  reviewRuns: ["review-runs"] as const,
  waiting: (courseId?: string) => ["answers", "waiting", courseId ?? "all"] as const,
  studySettings: ["settings", "study"] as const,
  connector: ["settings", "connector"] as const,
  // Under connector, so creating or revoking a token refreshes it too.
  assistants: ["settings", "connector", "assistants"] as const,
  grading: ["settings", "grading"] as const,
  backup: ["settings", "backup"] as const,
  readiness: (id: string) => ["targets", id, "readiness"] as const,
  cheatSheet: (id: string) => ["targets", id, "cheat-sheet"] as const,
  rationale: (id: string) => ["targets", id, "rationale"] as const,
  week: (weeksAgo: number) => ["week", weeksAgo] as const,
  chatImports: ["imports", "chatgpt"] as const,
  chatImport: (id: string) => ["imports", "chatgpt", id] as const,
  preferences: ["settings", "preferences"] as const,
  focusSummary: ["focus", "summary"] as const,
};

export const useChatImports = () =>
  useQuery({ queryKey: keys.chatImports, queryFn: () => get<ChatImportSummary[]>("/imports/chatgpt") });
export const useChatImport = (id: string) =>
  useQuery({ queryKey: keys.chatImport(id), queryFn: () => get<ChatImport>(`/imports/chatgpt/${id}`) });
export const usePreferences = () =>
  useQuery({ queryKey: keys.preferences, queryFn: () => get<StudyPreferences>("/settings/preferences") });

export const useFocusSummary = () =>
  useQuery({ queryKey: keys.focusSummary, queryFn: () => get<FocusSummary>("/focus/summary") });

export const useSession = () =>
  useQuery({ queryKey: keys.session, queryFn: () => get<SessionInfo>("/auth/session"), retry: false, staleTime: 60_000 });
export const useDashboard = () => useQuery({ queryKey: keys.dashboard, queryFn: () => get<Dashboard>("/dashboard") });
/** Due and upcoming reviews (14 days): the Review page, and the due count on the Review tab and on Today. */
export const useReviews = () =>
  useQuery({ queryKey: keys.reviews, queryFn: () => get<{ items: ReviewItem[]; note: string }>("/reviews/due", { horizon_days: 14 }) });
/** Saved answers waiting for a grade (Grade my answers in…, 2026-11-27). */
export const useWaitingAnswers = (courseId?: string, watch = false) =>
  useQuery({
    queryKey: keys.waiting(courseId),
    queryFn: () => get<WaitingAnswers>("/answers/waiting", courseId ? { course_id: courseId } : undefined),
    // While answers are being graded in the app (or were just sent to be graded), look again until they are done.
    refetchInterval: (q) => (watch || q.state.data?.items?.some((i) => i.status === "evaluating") ? 2500 : false),
  });
/** Grading in the app with the learner's own key (2026-11-29). */
export const useGrading = () =>
  useQuery({ queryKey: keys.grading, queryFn: () => get<GradingSettings>("/settings/grading"), staleTime: 30_000 });
/** How many reviews are due now: the same number the Review page shows (today's plan may hold fewer). */
export const useDueCount = () => useReviews().data?.items.filter((i) => i.is_due).length ?? 0;
export const useCourses = () => useQuery({ queryKey: keys.courses, queryFn: () => get<Course[]>("/courses"), staleTime: 60_000 });
export const useCourseSummary = () =>
  useQuery({ queryKey: keys.courseSummary, queryFn: () => get<CourseSummary[]>("/overview/courses") });
export const useCourseOverview = (id: string) =>
  useQuery({ queryKey: keys.course(id), queryFn: () => get<CourseOverview>(`/courses/${id}/overview`) });
export const useConcept = (id: string) =>
  useQuery({ queryKey: keys.concept(id), queryFn: () => get<ConceptDetail>(`/concepts/${id}/detail`) });
export const useQuizzes = (courseId?: string) =>
  useQuery({ queryKey: keys.quizzes(courseId), queryFn: () => get<QuizSummary[]>("/quizzes", { course_id: courseId }) });
// Always asked again when a page opens: a draft may have been saved since (2026-11-29).
export const useQuiz = (id: string) =>
  useQuery({ queryKey: keys.quiz(id), queryFn: () => get<QuizView>(`/quizzes/${id}`), refetchOnMount: "always" });
export const useSources = (courseId?: string, withArchived = false) =>
  useQuery({
    queryKey: keys.sources(courseId, withArchived),
    queryFn: () => get<Source[]>("/sources", { course_id: courseId, archived: withArchived ? "true" : undefined }),
    // Keep polling while a file is still being extracted.
    refetchInterval: (q) => (q.state.data?.some((s) => s.parse_state === "pending" || s.parse_state === "processing") ? 2500 : false),
  });
export const useNotes = (courseId?: string) =>
  useQuery({ queryKey: keys.notes(courseId), queryFn: () => get<Note[]>("/notes", { course_id: courseId }) });
export const useHistory = () => useQuery({ queryKey: keys.history, queryFn: () => get<HistoryRow[]>("/history", { limit: 300 }) });
export const useStudySettings = () =>
  useQuery({ queryKey: keys.studySettings, queryFn: () => get<StudySettings>("/settings/study") });
export const useReadiness = (id: string) =>
  useQuery({ queryKey: keys.readiness(id), queryFn: () => get<ExamReadiness>(`/targets/${id}/readiness`) });
export const useCheatSheet = (id: string) =>
  useQuery({ queryKey: keys.cheatSheet(id), queryFn: () => get<CheatSheet>(`/targets/${id}/cheat-sheet`) });
export const useRationale = (id: string) =>
  useQuery({ queryKey: keys.rationale(id), queryFn: () => get<PlanRationale>(`/targets/${id}/rationale`) });
export const useWeek = (weeksAgo: number) =>
  useQuery({ queryKey: keys.week(weeksAgo), queryFn: () => get<WeekReview>("/overview/week", { weeks_ago: weeksAgo }) });
/** The server's backups: the operator's only (ADR-016), so everyone else does not ask. */
export const useBackup = (enabled = true) =>
  useQuery({ queryKey: keys.backup, queryFn: () => get<BackupStatus>("/settings/backup"), enabled });
export const useConnector = () => useQuery({ queryKey: keys.connector, queryFn: () => get<ConnectorSettings>("/settings/connector") });
export const useAssistants = (poll = false) =>
  useQuery({
    queryKey: keys.assistants,
    queryFn: () => get<AssistantsStatus>("/settings/assistants"),
    staleTime: 60_000,
    refetchInterval: poll ? 5000 : false, // Today › Connect notices the first connection by itself (2026-12-21)
  });

export const useFolders = (courseId?: string) =>
  useQuery({ queryKey: keys.folders(courseId), queryFn: () => get<Folder[]>("/folders", { course_id: courseId }) });
export const useArchived = () => useQuery({ queryKey: keys.archived, queryFn: () => get<ArchivedView>("/library/archived") });
export const useGroups = () => useQuery({ queryKey: keys.groups, queryFn: () => get<Group[]>("/groups") });
export const useDeletedTargets = () =>
  useQuery({ queryKey: ["targets", "deleted"], queryFn: () => get<DeletedTarget[]>("/targets/deleted") });
export const useUploadLimits = () =>
  useQuery({ queryKey: ["upload-limits"], queryFn: () => get<UploadLimits>("/sources/limits"), staleTime: 60_000 });
export const useTargets = () => useQuery({ queryKey: keys.targets, queryFn: () => get<TimelineTarget[]>("/targets") });

/** Everything that shows courses, groups or exams; call after any organisation change. */
export const ORGANISATION_KEYS = [["courses"], ["groups"], ["targets"], ["dashboard"], ["history"], ["library"]] as const;

/** Everything that shows material, folders or the archive; call after a library change. */
export const LIBRARY_KEYS = [["sources"], ["source"], ["folders"], ["library"], ["courses"], ["dashboard"], ["history"]] as const;

export function courseTitles(courses: Course[] | undefined): Record<string, string> {
  return Object.fromEntries((courses ?? []).map((c) => [c.id, c.title]));
}

/** Facts (ADR-015): per course, and what is due today on Review. */
export const factKeys = {
  all: ["facts"] as const,
  course: (courseId: string) => ["facts", "course", courseId] as const,
  round: (courseId: string) => ["facts", "round", courseId] as const,
  due: ["facts", "due"] as const,
};
export const useCourseFacts = (courseId: string, enabled = true) =>
  useQuery({ queryKey: factKeys.course(courseId), queryFn: () => get<CourseFacts>(`/courses/${courseId}/facts`), enabled: enabled && !!courseId });
export const useFactsDue = () => useQuery({ queryKey: factKeys.due, queryFn: () => get<FactsDue>("/facts/due") });
