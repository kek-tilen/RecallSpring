// Shapes returned by the RecallSpring API (services/api). Kept narrow: only what the web app reads.

export type StudyStatus = "not_studied" | "studied" | "known";
export type Band = "not_started" | "emerging" | "developing" | "reliable";

export type AssistantKey = "claude" | "codex" | "chatgpt" | "antigravity";
/** The welcome page's choice: one assistant, or a mix of two or three (listed in `assistant_mix`). */
export type AssistantChoice = AssistantKey | "mix";

/** Settings → Assistants: what RecallSpring's own records say is connected (GET /settings/assistants). */
export interface AssistantsStatus {
  /** `in_mix`: one of the learner's mix (listed first). */
  /** `sign_ins`: how many times it signed in (OAuth, ADR-016 §9) and can still use RecallSpring. */
  items: { key: AssistantKey; connected: boolean; tokens: number; sign_ins?: number; last_used_at: string | null; in_mix?: boolean }[];
  /** The assistant the wording names: the only connected one, the welcome choice while none is, null when several are. */
  in_use: AssistantKey | null;
  chosen: AssistantChoice | null;
  mix?: AssistantKey[];
}

export interface User {
  id: string;
  username: string;
  timezone: string;
  assistant: AssistantChoice | null;
  assistant_mix?: AssistantKey[];
  greeting_name?: string | null;
  /** how assistants explain new material by default (2026-11-26) */
  explanation_pace?: ExplanationPace;
  /** The operator manages the whole server: backups, transcribers, invitations, accounts (ADR-016). */
  operator?: boolean;
  /** The operator suspended the account: the app shows one page only (pages/Suspended.tsx). */
  suspended?: boolean;
  /** The first steps (/welcome) were finished or skipped (2026-12-10); null = Home opens them after sign-in. */
  onboarded_at?: string | null;
}

export type ExplanationPace = "step" | "balanced" | "chunks" | "auto";

/** Settings › Server (ADR-016 §1, §3a): operator only. */
export interface ServerStatus {
  disk: { used_bytes: number; total_bytes: number; share: number; state: "ok" | "told" | "full"; tell_at: number; stop_at: number };
  accounts: { count: number; max: number | null; average_bytes: number; allowance_bytes: number };
  invitations: { open: number; stopped: "disk_full" | "accounts_full" | null; days: number };
  deployment: "self_hosted" | "cloud";
  /** How this server was installed (2026-12-21): which commands Settings › Running in the background names. */
  install?: "docker" | "windows" | "source";
  /** Background work (ADR-016 §7): numbers only, never names or titles. */
  background?: {
    worker: "running" | "stopped" | "unknown";
    waiting: number;
    learners: number;
    longest_wait_seconds: number;
    last_backup_at: string | null;
    limited_today: { times: number; learners: number };
    requests_per_minute: number;
  };
  /** Requests with X-Forwarded-For came in the last hour from a private address not in RS_TRUSTED_PROXIES. */
  proxy_warning?: { address: string } | null;
  mail?: ServerMail;
}

/** Settings › Server › Apps that sign in (OG6): numbers only, never which learners. */
export interface OAuthAppClient {
  id: string;
  client_id: string;
  name: string;
  kind: "metadata" | "registered";
  created_at: string | null;
  last_sign_in_at: string | null;
  learners: number;
  blocked: boolean;
}

export interface OAuthAppGroup {
  key: string;
  title: string;
  known: boolean;
  host: string;
  on_learners_computers: boolean;
  registrations: number;
  learners: number;
  assistants: Record<string, number>;
  last_sign_in_at: string | null;
  host_blocked: boolean;
  blocked: boolean;
  clients: OAuthAppClient[];
  more: number;
}

export interface OAuthApps {
  offered: boolean;
  groups: OAuthAppGroup[];
  blocked_hosts: { host: string; created_at: string | null; by: "operator" | "command line" }[];
  protected_hosts: string[];
  ended?: number;
}

export interface ServerInvitation {
  id: string;
  note: string | null;
  created_at: string | null;
  expires_at: string;
  state: "waiting" | "used" | "withdrawn" | "expired";
  used_at: string | null;
  used_by: string | null;
  /** Where RecallSpring sent it, while it waits. */
  email?: string | null;
  mail?: "waiting" | "sent" | "failed" | null;
}

/** Settings › Server › Email: numbers only, never a learner's address. */
export interface ServerMail {
  set: boolean;
  problem: string | null;
  from: string | null;
  host: string | null;
  sent_today: number;
  waiting: number;
  late: number;
  failed_today: number;
  limit: number;
  /** The operator has a confirmed address a test can go to. */
  test_to_you: boolean;
}

export type SuspensionGround = "not_allowed" | "content" | "safety" | "other";

/** What a suspended learner reads (GET /auth/suspension). */
export interface SuspensionView {
  since: string;
  ground: SuspensionGround;
  ground_text: string;
  reason: string;
  /** When the account will be deleted, while that is planned. */
  delete_at: string | null;
}

export interface ServerAccount {
  id: string;
  username: string;
  operator: boolean;
  created_at: string | null;
  last_active_at: string | null;
  bytes: number;
  near_limit: boolean;
  suspended_at: string | null;
  /** What the operator wrote; null for an account suspended before a reason was needed. */
  suspension?: { ground: SuspensionGround; reason: string; closed: boolean; delete_at: string | null } | null;
  invited: boolean;
  invitation_note: string | null;
  second_step?: boolean;
  /** When the operator's removal of the second step happens, while it waits. */
  second_step_removal_at?: string | null;
  /** How the account was made; null = on the server itself. */
  joined_by?: "invitation" | "sign_up" | null;
  /** Nothing in it and unused for 60 days. */
  empty_unused?: boolean;
}

/** Settings › Server › Open sign-up (services/sign_up.py). */
export interface SignUpState {
  /** RS_OPEN_SIGN_UP on a Cloud server; without it nobody can open sign-up from here. */
  allowed: boolean;
  state: "open" | "paused" | "closed";
  reason: string | null;
  /** Why it is paused, in a sentence. */
  text: string | null;
  opened_at: string | null;
  total: number;
  daily: number;
  places_taken: number;
  places_left: number | null;
  day: number;
  week: number;
  checks: { key: string; ok: boolean; label: string }[];
}

export interface SessionInfo {
  user: User;
  expires_at: string;
}

export interface Progress {
  study: Record<StudyStatus, number>;
  bands: Record<Band, number>;
  /** The exam page's states (services/readiness.py), over the whole course. */
  readiness?: ReadinessCounts;
  concepts: number;
}

export type CourseColor = "blue" | "orange" | "aqua" | "yellow" | "magenta" | "green" | "violet" | "red";
export type MaterialCategory = "material" | "notes" | "exercises" | "past_paper" | "chat" | "other";

export type CourseKind = "course" | "interest";

export interface CourseInfo {
  id: string;
  title: string;
  description: string | null;
  status: string;
  /** "interest": personal learning without exams or a deadline; its description is the learner's goal. */
  kind: CourseKind;
  /** The learner chose to concentrate on it until this day (inclusive). */
  focus_until: string | null;
  color: CourseColor | null;
  group_id: string | null;
  long_term_retention: boolean;
  created_at: string;
}

export interface Group {
  id: string;
  parent_id: string | null;
  /** "interest" (2026-12-04): a top-level group of personal interests only. */
  kind: "university" | "faculty" | "semester" | "other" | "interest";
  name: string;
  position: number;
  status: "active" | "archived";
  starts_on: string | null;
  ends_on: string | null;
  archived_at: string | null;
  courses: number;
}

export interface CourseSummary extends CourseInfo {
  group_path: string[];
  active_target: { id: string; kind: string; name: string; due_date: string; days_left: number; status: string } | null;
  /** With no exam coming up: the latest one behind the learner. */
  last_target?: { id: string; kind: string; name: string; due_date: string; days_left: number; status: string } | null;
  progress: Progress;
  sources: number;
  notes: number;
  simulations: number;
  due_reviews: number;
}

export interface ReviewInfo {
  due_at: string;
  is_due: boolean;
  /** Learnt only for a passed exam: not reviewed unless kept in memory (2026-11-30). */
  resting?: boolean;
  step: number;
  reason: string | null;
  evidence_count: number;
  lapse_count: number;
  last_review_at: string;
}

export interface SectionRef {
  section_id: string;
  source_id: string;
  label: string;
  filename: string;
}

export interface ConceptRow {
  id: string;
  term: string;
  definition_draft: string | null;
  study_status: StudyStatus;
  band: Band;
  /** Where the learner stands on it, in the exam page's words (readiness-v1). */
  readiness?: ReadinessState;
  difficulty: number;
  difficulty_source: string;
  review: ReviewInfo | null;
  sections: SectionRef[];
  check?: CheckResult | null;
}

/** The latest Check first result of a concept (services/check_first.py). */
export interface CheckResult {
  result: "green" | "yellow" | "red" | "pending";
  label: string;
  why: string;
  greens: number;
  checked_at: string | null;
  quiz_id: string;
}

export interface Chapter {
  key: string;
  title: string;
  concept_ids: string[];
}

export interface PracticeLimit {
  level: number;
  label: string;
  set_by_learner: boolean;
  /** without a limit of the learner's own: why it is 5, or 6 when an exam paper asks for Create (2026-11-26) */
  automatic?: string | null;
  exam_profile_above: { target_id: string; target: string; share: number; confirmed: boolean } | null;
  warning: string | null;
  /** at 6 Create: use a more capable model */
  model_tip?: string | null;
}

export interface TargetProfile {
  id: string;
  source_id?: string | null;
  /** The old paper in RecallSpring the analysis came from; null when it was only shared in a chat. */
  source?: { id: string; filename: string; removed: boolean } | null;
  item_types: { type: string; share: number }[];
  bloom_mix: Record<string, number>;
  topic_weights: { label: string; weight: number; concept_id?: string | null }[];
  example_items: string[];
  notes: string | null;
  derived_by: string;
  created_at: string;
  /** ADR-013: 2 = topics mapped to concepts, points, papers and the learner's confirmation; 1 = before that. */
  version?: number;
  topics?: ProfileTopic[];
  papers?: ProfilePaper[];
  /** Past papers of the course left out on the learner's word (owner 2026-11-25). */
  skipped_papers?: { source_id: string; reason: string; source: { id: string; filename: string; removed: boolean } | null }[];
  /** Past papers of the course the analysis has not looked at. */
  not_looked_at?: { id: string; filename: string }[];
  /** Files of the papers without a stated reason they belong there. */
  evidence_missing?: { id: string; filename: string }[];
  unreadable?: string[];
  confirmation?: "confirmed" | "unconfirmed" | "before_confirmation";
  confirmed_at?: string | null;
  confirmed_via?: "assistant" | "web" | null;
}

/** One file of an analysed paper, with what shows it belongs there (owner 2026-11-25). */
export interface PaperFile {
  id: string;
  filename: string;
  removed: boolean;
  why?: string | null;
  /** strong: the file itself shows it (header, date); weak: only inferred (numbering, layout). */
  strength?: "strong" | "weak" | null;
}

export interface ProfilePaper {
  source_id: string | null;
  label: string | null;
  total_points: number | null;
  duration_minutes: number | null;
  source: { id: string; filename: string; removed: boolean } | null;
  /** The exam the paper was for, e.g. "2. kolokvij 2026". */
  exam?: string | null;
  /** "style": only its kind of questions counts; "style_and_topics": its topics weigh too. */
  use?: "style" | "style_and_topics";
  /** Further files of the same paper, e.g. its second photo. */
  extra_source_ids?: string[];
  /** Every file of the paper in RecallSpring, the first one first (owner 2026-11-25). */
  files?: PaperFile[];
}

export interface ProfileTopic {
  label: string;
  concept_ids: string[];
  not_in_material: boolean;
  points: number | null;
  share: number | null;
  where: string | null;
  papers: string[];
  weight: number;
  /** Only on papers used for their style: listed, but it does not weigh. */
  style_only?: boolean;
}

export interface ScopeItem {
  kind: string;
  source_id?: string;
  filename?: string | null;
  pages?: [number, number];
  topic_id?: string;
  concept_id?: string;
}

/** ADR-014 §4: how the reviews go in the days before an exam. */
export type BeforeExam = "regular" | "extra_review" | "intense";

export interface Target {
  id: string;
  kind: string;
  name: string;
  due_date: string;
  days_left: number;
  status: string;
  result: string | null;
  goal: string | null;
  /** The learner's choice (chosen) or the goal's default, in words; never a chance of remembering. */
  before_exam?: { choice: BeforeExam; label: string; goal_default: BeforeExam; chosen: boolean };
  scope_description: string;
  scope: ScopeItem[];
  notes: string | null;
  concepts_in_scope: number;
  profile: TargetProfile | null;
  duplicates?: string[];
}

// ADR-013 §5: a page an assistant read for something on an old paper that the material does not cover
export interface WebLink {
  url: string;
  title: string | null;
  read_on: string;
}

export interface Source {
  id: string;
  course_id: string;
  filename: string;
  kind: string;
  mime_type: string;
  byte_size: number;
  origin: string;
  category: MaterialCategory;
  folder_id: string | null;
  folder: string | null; // "Lectures / Week 3"
  archived: boolean; // archived itself
  hidden: boolean; // archived itself or inside an archived folder
  archived_at: string | null;
  duplicate_of_id: string | null;
  parse_state: "pending" | "processing" | "ready" | "needs_attention" | "failed";
  parse_message: string | null;
  parse_notes: string[];
  page_count: number | null;
  version: number;
  section_count: number;
  uploaded_at: string;
  parsed_at: string | null;
  web_links?: WebLink[]; // origin "web" only
  duration_seconds?: number | null; // audio: the length a browser read
  transcript_source_id?: string | null; // audio: the linked subtitles or text file
  /** waiting its turn: how many of the learner's own files are read before it (GET /sources/{id} only) */
  files_ahead?: number | null;
}

/** A chapter of an audio file: from the file, the transcript's headings, the learner, or an assistant's suggestion. */
export interface AudioChapter {
  start: number;
  end: number;
  title: string;
}

/** GET /sources/{id}/waveform: the bar's heights and the chapters in force (2026-12-02: with where they come from
 *  and an assistant's suggestion waiting for the learner). */
export interface AudioWaveform {
  state: "ready" | "preparing" | "unavailable";
  peaks: number[];
  duration: number | null;
  chapters?: AudioChapter[];
  chapters_origin?: "yours" | "file" | "transcript" | null;
  own_chapters?: "file" | "transcript" | null;
  suggested?: AudioChapter[] | null;
  suggested_by?: string | null;
}

/** A concept of the course whose evidence is in the recording's transcript, with the part it covers (seconds). */
export interface TranscriptConcept {
  id: string;
  term: string;
  start: number | null;
  end: number | null;
}

export interface AudioPlayback {
  position_seconds: number;
  /** the furthest point reached on any device (2026-12-02) */
  furthest_seconds?: number;
  speed: number;
  updated_at: string | null;
  duration_seconds: number | null;
}

export interface TranscriptCue {
  start: number;
  end: number;
  speaker: string | null;
  text: string;
}

export interface AudioTranscript {
  source_id: string | null;
  filename: string | null;
  timed: boolean;
  cues: TranscriptCue[];
  paragraphs: string[];
  notes: string[];
  concepts?: TranscriptConcept[];
}

export interface Folder {
  id: string;
  course_id: string;
  parent_id: string | null;
  name: string;
  path: string;
  archived: boolean;
  hidden: boolean; // archived itself or inside an archived folder
  archived_at: string | null;
  files: number;
  revision: number;
  created_at: string;
}

export interface CourseRef {
  id: string;
  title: string;
  color: CourseColor | null;
}

export interface ArchivedView {
  groups: (Group & { path: string })[];
  courses: (Course & { group_path: string; long_term_retention: boolean })[];
  folders: (Folder & { course: CourseRef })[];
  sources: (Source & { course: CourseRef })[];
}

export interface QuizSummary {
  id: string;
  course_id: string;
  title: string;
  mode: "practice" | "diagnostic";
  status: "open" | "submitted";
  items: number;
  created_at: string;
  submitted_at: string | null;
  earned_points: number | null;
  max_points: number | null;
  pending_items: number | null;
  /** retakes (2026-11-26): 1 = the first version (the benchmark); later ones answer seen questions */
  version?: number;
  retake_of?: string | null;
  same_day_practice?: boolean;
}

/** A page of Results › Simulations (2026-11-30): every version of the families on the page. */
export interface SimulationPage {
  items: QuizSummary[];
  /** first version's id → the question that matched the search */
  matches: Record<string, string>;
  total: number;
  offset: number;
  limit: number;
}

/** A page of Results › Answers (2026-11-30). */
export interface AnswerPage {
  items: AttemptRow[];
  total: number;
  offset: number;
  limit: number;
}

/** Every version of a simulation side by side (2026-11-26); null without retakes. */
export interface QuizComparison {
  benchmark_quiz_id: string;
  versions: {
    version: number;
    quiz_id: string;
    status: "open" | "submitted";
    scope: "first" | "all" | "not_full";
    submitted_at: string | null;
    earned_points: number | null;
    max_points: number | null;
    pending_items: number | null;
    same_day_practice: boolean;
  }[];
  questions: {
    position: number;
    question_id: string;
    prompt: string;
    points: number;
    versions: ({ version: number; quiz_id: string; earned: number | null; grade: number | null; kind: string | null } | null)[];
  }[];
}

export interface CourseOverview {
  course: CourseInfo;
  active_target_id: string | null;
  /** The concepts of the active kolokvij or exam; null without one. */
  active_scope?: string[] | null;
  targets: Target[];
  progress: Progress;
  concepts: ConceptRow[];
  chapters?: Chapter[];
  practice_limit?: PracticeLimit;
  sources: Source[];
  notes: number;
  quizzes: QuizSummary[];
  note: string;
}

export interface AttemptHistory {
  attempt_id: string;
  question: string | null;
  bloom_level: number | null;
  answer: string;
  kind: string;
  unsure?: boolean;
  captured_via: string;
  submitted_at: string;
  status: string;
  quiz: { id: string; title: string; mode: string } | null;
  grade: number | null;
  assessment_status: string | null;
  graded_by: string | null;
  grader?: Grader | null;
  feedback: string | null;
}

export interface ConceptDetail {
  id: string;
  course_id: string;
  term: string;
  definition_draft: string | null;
  study_status: StudyStatus;
  study_source: string | null;
  studied_at: string | null;
  band: Band;
  difficulty: number;
  difficulty_source: string;
  review: ReviewInfo | null;
  sections: SectionRef[];
  attempts: AttemptHistory[];
  note: string;
}

/** One grade of an answer (GET /attempts/{id}); the newest one that counts is `effective_assessment_id`. */
export interface AssessmentDetail {
  id: string;
  evaluator_kind: string;
  provider: string | null;
  model: string | null;
  status: string; // final | provisional | ungraded | superseded ...
  grade: number | null;
  confidence: string;
  feedback: string;
  evidence_refs: unknown[];
  strengths: unknown[];
  gaps: unknown[];
  remediation: string | null;
  factuality_flags: unknown[];
  created_at: string;
}

export interface AttemptDetail {
  id: string;
  question_id: string;
  kind: string;
  answer_text: string;
  answer_mode: string;
  captured_via: string;
  status: string;
  submitted_at: string;
  assessments: AssessmentDetail[];
  effective_assessment_id: string | null;
  photos?: { id: string; filename: string | null; available: boolean }[];
  /** the learner marked it as unsure (an open answer) or a guess (a closed one); graded normally when open */
  unsure?: boolean;
}

export interface AttemptRow {
  attempt_id: string;
  course_id: string;
  /** Results → Answers (2026-11-27) */
  question_id?: string;
  concepts?: { id: string; term: string }[];
  feedback?: string | null;
  question: string;
  question_type: QuestionType;
  bloom_level: number;
  kind: string;
  unsure?: boolean;
  captured_via: string;
  status: string;
  submitted_at: string;
  quiz_id: string | null;
  grade: number | null;
  assessment_status: string | null;
  graded_by: string | null;
  grader?: Grader | null;
  /** 2026-11-29: when the newest grade was given; how many grades; may the learner's key grade it (again). */
  graded_at?: string | null;
  grades?: number;
  in_app?: boolean;
  evaluation_error?: string | null;
}

/** "multi": select all that apply (F2, 2026-12-05). */
export type QuestionType = "open" | "mcq" | "multi";
export type SelectAllRule = "no_penalty" | "penalty" | "voids";
export type CountDisplay = "hidden" | "points" | "shown";

/** What a select-all grade was made with; kept with the grade, never recomputed. */
export interface SelectAllScoring {
  kind: "select_all";
  rule: SelectAllRule;
  count_display: CountDisplay;
  score: number;
  correct_options: string[];
  ticked: string[];
  right: number;
  wrong: number;
}

/** A course's exam style for select-all questions, and an assistant's suggestion from an old paper. */
export interface ExamStyle {
  rule: SelectAllRule;
  count_display: CountDisplay;
  set: boolean;
  suggestion: {
    rule: SelectAllRule;
    count_display: CountDisplay;
    evidence: string[];
    paper: string | null;
    profile_id: string;
    suggested_at: string;
  } | null;
}

export interface QuizOption {
  key: string;
  text: string;
}

export interface QuizItemView {
  position: number;
  question_id: string;
  type: QuestionType;
  prompt: string;
  options: QuizOption[] | null;
  points: number;
  /** Select-all with the count hidden, not answered yet: do not show the points (they would give the number away). */
  points_hidden?: boolean;
  /** Select-all: the count display in force, and "Select N" when it is shown. */
  count_display?: CountDisplay | null;
  select?: number | null;
  bloom_level?: number;
  earned?: number | null;
  answer?: string | null;
  kind?: string | null;
  guessing?: boolean; // a closed answer marked as a guess
  unsure?: boolean; // an open answer marked as unsure (graded normally)
  grade?: number | null;
  assessment_status?: string | null;
  feedback?: string | null;
  graded_by?: string | null;
  grader?: Grader | null;
  correct_option?: string | null;
  correct_options?: string[];
  selected_options?: string[];
  scoring?: SelectAllScoring | null;
  expected_points?: string[];
  source_refs?: string[];
  /** Grading with the learner's key (2026-12-04): the saved answer, its status, gradable in the app, the last failure. */
  attempt_id?: string | null;
  status?: string | null;
  in_app?: boolean;
  evaluation_error?: string | null;
}

export interface TimelineTarget extends Target {
  course_id: string;
  course_title: string;
  course_color: CourseColor | null;
  course_status: string;
  revision: number;
  created_at: string;
  simulations: number;
  duplicates: string[];
}

export interface UploadLimits {
  document_bytes: number;
  text_bytes: number;
  image_bytes: number;
  library_bytes: number;
  library_used_bytes: number;
  page_renderer_available: boolean;
  extensions: { document: string[]; text: string[]; image: string[]; audio?: string[] };
}

export interface DeletedTarget {
  id: string;
  name: string;
  kind: string;
  due_date: string;
  course_id: string;
  course_title: string;
  course_color: CourseColor | null;
  deleted_at: string | null;
}

export interface QuizView {
  quiz_id: string;
  opened_at?: string | null;
  deadline?: string | null;
  draft?: Record<string, { option?: string | null; text?: string | null; dont_know?: boolean; guessing?: boolean; unsure?: boolean }>;
  draft_saved_at?: string | null;
  draft_revision?: number;
  course_id: string;
  title: string;
  status: "open" | "submitted";
  mode: "practice" | "diagnostic";
  created_at: string;
  submitted_at?: string | null;
  time_limit_minutes?: number | null;
  earned_points?: number;
  max_points?: number;
  pending_items?: number;
  complete?: boolean;
  items: QuizItemView[];
  note?: string;
  version?: number;
  retake_of?: string | null;
  seen_questions?: boolean;
  same_day_practice?: boolean;
  comparison?: QuizComparison | null;
}

export interface HistoryRow {
  at: string;
  kind: "learning" | "audit";
  type: string;
  text: string;
  detail: string | null;
  entity_type: string | null;
  entity_id: string | null;
  label: string | null;
  /** The answer a grade or answer row opens (2026-11-29). */
  attempt_id?: string | null;
}

export interface PlanItem {
  category: "Review due" | "Relearn" | "Strengthen" | "Learn next" | "Practice" | "Maintain";
  concept_id: string;
  term: string;
  course_id: string;
  course_title: string;
  course_kind: CourseKind;
  focus: boolean;
  why_selected: string;
  estimated_minutes: number;
  target: string | null;
  band: Band;
  study_status: StudyStatus;
  difficulty: number;
  difficulty_source: string;
  sections: { section_id: string; citation_label: string; filename: string }[];
  /** ADR-014: how deep a review goes (quick: one short question; relearn: feedback and another try). */
  depth?: "quick" | "standard" | "relearn" | null;
}

export interface TargetCapacity {
  course_id: string;
  course_title: string;
  target_id: string;
  target: string;
  due_date: string;
  days_left: number;
  concepts_in_scope: number;
  remaining_minutes: number;
  available_minutes: number;
  status: "ok" | "tight" | "at_risk";
  message: string;
}

export interface Plan {
  available_minutes: number;
  planned_minutes: number;
  maintenance_percent: number;
  items: PlanItem[];
  targets: TargetCapacity[];
  message: string | null;
  note: string;
  interests: {
    policy: "university_first" | "share";
    percent: number;
    reserved_minutes: number;
    planned_minutes: number;
    message: string;
  } | null;
  focus: { course_id: string; course_title: string; kind: CourseKind; until: string; message: string } | null;
  /** ADR-014: work for the days before an exam that did not fit today; it stays due. */
  left_out?: { concept_id: string; term: string; course_id: string; target: string | null; category: string }[];
  /** 2026-11-30: reviews of passed material that wait while an exam is at risk or tight; they stay in Review. */
  maintenance_waiting?: { count: number; status: "at_risk" | "tight" } | null;
  /** An exam today: nothing of it is planned; an optional five-question warm-up instead (2026-12-02). */
  exam_today?: { target_id: string; target: string; course_id: string; course_title: string; warm_up: WarmUpPlan }[];
  /** Dates that are past and still marked upcoming: how did it go? */
  ask_outcome?: { target_id: string; target: string; course_id: string; course_title: string; due_date: string }[];
  /** Exam-only targets passed in the last two weeks whose material now rests. */
  resting?: { target_id: string; target: string; course_id: string; course_title: string; concepts: number }[];
}

export interface AttentionItem {
  kind: "source" | "quiz" | "answers" | "duplicates" | "backup" | "cloud" | "offsite" | "export" | "drive" | "account" | "email";
  id: string | null;
  course_id: string | null;
  title: string;
  text: string | null;
}

export type ReadinessState = "not_studied" | "weak" | "not_practised" | "developing" | "solid";
export type ReadinessCounts = Record<ReadinessState, number>;

export interface ReadinessConcept {
  id: string;
  term: string;
  state: ReadinessState;
  band: Band;
  last_grade: number | null;
  lapses: number;
  due: boolean;
  next_review: string | null;
  difficulty: number;
  exam_weight: number | null;
  citations: string[];
  feedback: {
    attempt_id: string;
    answered_at: string;
    grade: number | null;
    status: string;
    question: string;
    gaps: string[];
    remediation: string | null;
  } | null;
}

// ADR-013 §2: Why this plan, computed by the server (rationale-v1)
export interface RationaleTopic {
  label: string;
  points: number | null;
  share: number | null;
  where: string | null;
  papers: string[];
  weight: number;
  not_in_material: boolean;
  unmapped: boolean;
  from_web: boolean;
  style_only: boolean;
  status: "not_studied" | "in_progress" | "weak" | "solid" | "not_in_material" | "unmapped";
  concepts: { id: string; term: string; state: ReadinessState; due: boolean; in_scope: boolean }[];
  counts: ReadinessCounts;
}

export interface PlanRationale {
  policy_version: string;
  generated_at: string;
  target: ExamReadiness["target"];
  profile: TargetProfile | null;
  topics: RationaleTopic[];
  coverage: { basis: "points" | "share" | "topics"; studied_percent: number; ready_percent: number; solid_percent: number; not_in_material_percent: number } | null;
  bloom: { paper: Record<string, number>; practised: Record<string, number>; practice_limit: number; paper_above_limit: number };
  today: {
    items: { concept_id: string; term: string; category: string; minutes: number; topics: { label: string; points: number | null; share: number | null }[]; why: string }[];
    minutes: number;
    other_courses_items: number;
    note: string | null;
  };
  order_rules: string[];
  fit: { days_left: number; summary: ExamReadiness["summary"]; capacity: ExamReadiness["capacity"] };
  not_on_paper: { count: number; terms: string[] };
  limits: { code: string; message: string }[];
  note: string;
}

export interface ExamReadiness {
  policy_version: string;
  generated_at: string;
  target: {
    id: string;
    name: string;
    kind: string;
    status: string;
    due_date: string;
    days_left: number;
    scope_description: string;
    course: { id: string; title: string; color: CourseColor | null };
  };
  summary: ReadinessCounts & { concepts: number; due: number; ready_percent: number; remaining_minutes: number };
  capacity: { status: "ok" | "tight" | "at_risk"; remaining_minutes: number; available_minutes: number; message: string } | null;
  groups: {
    kind: "topic" | "source" | "none";
    id: string | null;
    title: string;
    pages: string | null;
    counts: ReadinessCounts;
    concepts: ReadinessConcept[];
  }[];
  weakest: {
    id: string;
    term: string;
    group: string;
    last_grade: number | null;
    reason: string;
    gaps: string[];
    remediation: string | null;
    citations: string[];
  }[];
  simulations: QuizSummary[];
  next_steps: string[];
  note: string;
}

export interface WeekReview {
  policy_version: string;
  generated_at: string;
  week: { start: string; end: string; weeks_ago: number; is_current: boolean; days_counted: number };
  planned_minutes: number;
  session_minutes: number;
  sessions: { timed: number; untimed: number };
  activity: {
    answers: number;
    graded: number;
    concepts_studied: number;
    concepts_known: number;
    simulations: number;
    notes: number;
    materials: number;
    active_days: string[];
  };
  grades: { count: number; average: number | null; previous_average: number | null; distribution: number[] };
  courses: {
    id: string;
    title: string;
    color: CourseColor | null;
    kind: CourseKind;
    answers: number;
    graded: number;
    average_grade: number | null;
    concepts_studied: number;
  }[];
  reviews: { overdue: number; due_next_7_days: number } | null;
  exams: (ReadinessCounts & {
    id: string;
    name: string;
    course_id: string;
    course_title: string;
    course_color: CourseColor | null;
    due_date: string;
    days_left: number;
    concepts: number;
  })[];
  summary: string[];
  note: string;
}

export interface BackupStatus {
  enabled: boolean;
  location: string;
  /** Where the folder comes from: chosen in Settings, the server settings (RS_BACKUP_DIR), or the default. */
  location_source: "settings" | "server" | "default";
  server_location: string;
  /** False when the server keeps the folder to its settings. */
  folder_from_web: boolean;
  /** A sync app recognised from the folder's path, e.g. "Dropbox". A hint only. */
  sync: string | null;
  /** Only the first account may change backups (they hold the whole installation). */
  can_change: boolean;
  same_disk_as_storage: boolean;
  /** How often backups run (2026-11-27): chosen in Settings, else the server settings. */
  schedule: { every: "days" | "monthly"; days: number | null; day_of_month: number | null; at: string; source: "settings" | "server" };
  /** For example "Every 2 weeks at 03:00". */
  schedule_label: string;
  /** The first account's time zone, in which the time is meant. */
  timezone: string;
  keep_last: number;
  /** Daily backups keep daily and weekly ones; less frequent ones keep the last keep_last. */
  keeps: "daily_weekly" | "last";
  keep_daily: number;
  keep_weekly: number;
  last_attempt_at: string | null;
  last_success_at: string | null;
  last_error: { code: string; message: string; at: string | null } | null;
  last: {
    snapshot: string;
    reason: string;
    tables: number;
    rows: number;
    files: number;
    files_copied: number;
    files_missing: number;
    files_bytes: number;
    dump_bytes: number;
    check: "restored" | "listed" | "none";
    removed_snapshots: number;
    seconds: number;
    encrypted?: boolean;
  } | null;
  next_due: string | null;
  snapshots: string[];
  disk_bytes: number;
  tools: string | null;
  /** Encryption with a recovery key (2026-11-27): the server holds only the public half. */
  encryption: { on: boolean; key_id: string | null; key_created_at: string | null };
  /** Kept backups made before encryption was turned on. */
  unencrypted_snapshots: number;
  folder_missing?: boolean; // the backup disk is not connected (2026-12-17)
  remove_unencrypted_pending: boolean;
  /** Cloud copy of the encrypted backups (2026-11-27). */
  cloud?: CloudView;
  /** Weekly off-site copy to Azure Blob with an add-only key (2026-12-08). */
  offsite?: OffsiteView;
}

/** What Settings shows of the off-site copy; never the key itself, only its public facts. */
export interface OffsiteView {
  state: "off" | "waiting" | "copying" | "ok" | "failing" | "paused";
  keep_days: number;
  guide: string;
  account?: string;
  container?: string;
  /** The key's permission letters, e.g. "cl" (Create and List). */
  permissions?: string;
  expires_at?: string;
  days_left?: number;
  ends_soon?: boolean;
  last_success_at?: string | null;
  last_snapshot?: string | null;
  bytes?: number | null;
  files?: number | null;
  /** Weekly copies made within keep_days, which Azure still holds. */
  copies?: number;
  next_copy_at?: string | null;
  error?: { code: string; message: string; at: string | null } | null;
  /** "backup": no encrypted backup to copy yet (encryption just turned on); not a failure. */
  waiting_for?: "backup" | null;
  next_try_at?: string | null;
  progress?: { snapshot: string; files: number; done: number; bytes: number; sent: number } | null;
}

/** The answer of Check: the key's public facts and the test file it wrote. */
export interface OffsiteCheck {
  account: string;
  container: string;
  permissions: string;
  expires_at: string;
  test_file: string;
}

/** A code to type at Google; the device code itself never reaches the browser. */
export interface CloudDevice {
  provider?: "google" | "onedrive";
  user_code: string;
  verification_url: string;
  expires_at: string;
  interval: number;
}

/** A Dropbox sign-in under way (2026-11-28): the page to open; Dropbox shows a code to paste back. The PKCE verifier
 * never reaches the browser. */
export interface DropboxPending {
  provider: "dropbox";
  authorize_url: string;
  expires_at: string;
}

export type CloudProvider = "google" | "dropbox" | "onedrive" | "folder";
export type CloudPending = CloudDevice | DropboxPending;

export function isDropbox(p: CloudPending | null | undefined): p is DropboxPending {
  return p?.provider === "dropbox";
}

export const PROVIDER_LABEL: Record<CloudProvider, string> = {
  google: "Google Drive",
  dropbox: "Dropbox",
  onedrive: "OneDrive",
  folder: "Synced folder",
};

/** A folder a sync app usually makes, found on the computer RecallSpring runs on (a synced folder, 2026-11-28). */
export interface FolderSuggestion {
  app: string;
  path: string;
}

export interface CloudView {
  /** Providers this server has an app ID or key for. */
  available: Record<CloudProvider, boolean>;
  provider: CloudProvider | null;
  connected_at: string | null;
  state: "off" | "waiting" | "copying" | "ok" | "failing" | "revoked";
  last_success_at: string | null;
  backups: number | null;
  bytes: number | null;
  free_bytes: number | null;
  error: { code: string; message: string; at: string } | null;
  next_try_at: string | null;
  progress: { done_files: number; total_files: number; done_bytes: number; total_bytes: number } | null;
  pending: CloudPending | null;
  /** Connected to a synced folder: where it is, and whether the server settings give it. Not connected: folders found
   * to pick from. */
  folder?: {
    path?: string;
    where?: string;
    sync?: string | null;
    from_server?: boolean;
    suggestions?: FolderSuggestion[];
  } | null;
}

/** A new recovery key, returned once and never stored by the server. */
export interface BackupKey {
  identity: string;
  recipient: string;
  key_id: string;
}

export interface BackupFolderCheck {
  path: string | null;
  ok: boolean;
  checks: { id: string; level: "ok" | "warn" | "bad"; text: string }[];
  sync?: string | null;
}

/** What the operator tells everybody on this server (services/server_message.py). */
export interface ServerMessage {
  id: string;
  title: string;
  text: string;
  created_at: string;
}

export interface ServerMessageState {
  message: (ServerMessage & { until: string; ended: boolean; closed_by: number }) | null;
  learners: number;
}

export interface Dashboard {
  plan: Plan;
  message?: ServerMessage | null;
  attention: AttentionItem[];
  counts: Record<"courses" | "sources" | "concepts" | "notes" | "answers" | "grades" | "simulations", number> & { facts?: number };
  recent: HistoryRow[];
}

export interface Course {
  id: string;
  title: string;
  description: string | null;
  status: string;
  kind: CourseKind;
  color: CourseColor | null;
  group_id: string | null;
  /** null = the learner's default explanation pace */
  explanation_pace?: ExplanationPace | null;
  /** The assistant Today and the tips name for this course (2026-11-27); null = any. */
  usually_studied_in?: AssistantKey | null;
}

/** A Library file a note links with [name](source:<id>) or shows with ![name](source:<id>). */
export interface NoteRef {
  id: string;
  filename: string | null;
  kind: string | null;
  course_id: string | null;
  missing: boolean; // deleted, or not one of the learner's files
}

export interface Note {
  id: string;
  course_id: string;
  title: string;
  body: string;
  revision: number;
  saved_at: string;
  created_at: string;
  references?: NoteRef[];
  deleted_at?: string | null;
  /** assistant_transcription: an assistant copied it from a chat or transcribed a photo (ADR-011) */
  captured_via?: "app_ui" | "summary_form" | "assistant_transcription";
}

export interface NoteRevision {
  id: string;
  kind: "autosave" | "conflict";
  revision: number;
  base_revision: number | null;
  title: string;
  body: string;
  saved_at: string;
}

/** Review now (2026-11-27): one saved question per due concept of a course (an open one first). */
export interface ReviewQuestions {
  course_id: string;
  items: { concept_id: string; term: string; question_id: string; question_type: QuestionType; bloom_level: number }[];
  without_question: { concept_id: string; term: string }[];
  waiting: { concept_id: string; term: string }[];
}

/** Review now's kept run (2026-11-28): leave and continue, look back at saved answers, change one. */
export interface ReviewRunAnswer {
  attempt_id: string;
  kind: "answer" | "dont_know";
  answer_text: string;
  selected_option: string | null;
  correct_option: string | null;
  selected_options?: string[] | null;
  correct_options?: string[] | null;
  scoring?: SelectAllScoring | null;
  unsure: boolean;
  guessing: boolean;
  learner_note: string | null;
  status: string;
  submitted_at: string;
  photos: { id: string; filename?: string; available?: boolean }[];
  grade: number | null;
  grade_status: string | null;
  evaluator_kind: string | null;
  /** Who graded it and the model the provider reported (grading in the app, 2026-11-29). */
  provider?: string | null;
  model?: string | null;
  evidence?: string[];
  /** Why the last grading try failed, while the answer waits again. */
  evaluation_error?: string | null;
  feedback: string | null;
  can_change: boolean;
}

/** The exam-day warm-up on Today: what it asks (or is asking), about how long, how it went once ended. */
export interface WarmUpPlan {
  items: { concept_id: string; term: string }[];
  minutes: number;
  run_id: string | null;
  /** From the learner's own self-checks, never a grade. */
  done: { answered: number; got_it: number; not_yet: string[]; total: number } | null;
}

export type SelfCheck = "got_it" | "partly" | "missed";

export interface ReviewRunItem {
  position: number;
  concept_id: string;
  term: string;
  question_id: string;
  question_type: QuestionType;
  bloom_level: number;
  prompt: string;
  options: { key: string; text: string }[] | null;
  /** Select-all: "Select N" when the course shows the number of correct options. */
  select?: number | null;
  answer: ReviewRunAnswer | null;
  /** Warm-up only: the learner's own view after the key points. */
  self_check?: SelfCheck | null;
  /** Warm-up only: on how many of the exam's past papers the concept appears. */
  papers?: { on: number; of: number } | null;
  /** Warm-up only, once answered: the question's expected points and where they come from. */
  key_points?: string[];
  sources?: string[];
}

export interface ReviewRunView {
  id: string;
  kind?: "review" | "warm_up";
  target_id?: string | null;
  target_name?: string | null;
  course_id: string;
  course_title: string;
  started_at: string;
  last_active_at: string;
  expires_at: string | null;
  ended_at: string | null;
  end_reason: "finished" | "ended" | "expired" | null;
  open: boolean;
  total: number;
  answered: number;
  next_position: number | null;
  items: ReviewRunItem[];
  without_question: { concept_id: string; term: string }[];
}

export interface ReviewRunStart {
  run: ReviewRunView | null;
  started: boolean;
  without_question?: { concept_id: string; term: string }[];
  waiting?: { concept_id: string; term: string }[];
}

export interface OpenReviewRun {
  id: string;
  course_id: string;
  started_at: string;
  last_active_at: string;
  total: number;
  answered: number;
  next_position: number | null;
  states: ("answer" | "dont_know" | null)[];
}

export interface WaitingAnswer {
  attempt_id: string;
  question_id: string;
  course_id: string;
  course_title: string;
  quiz_id: string | null;
  prompt: string;
  unsure: boolean;
  submitted_at: string;
  self_grade: number | null;
  /** Typed in RecallSpring without photos: can be graded with the learner's own key (2026-11-29). */
  in_app?: boolean;
  status?: string;
  evaluation_error?: string | null;
  /** The learner's answer as sent (the web list only, first 2000 characters; 2026-12-04). */
  answer?: string;
  selected_option?: string | null;
}

/** Grading in the app with the learner's own key (Settings › Assistants, 2026-11-29). The key is never sent. */
export type GradingMode = "right_away" | "when_asked" | "assistant";
export type GradingProvider = "azure_openai" | "openai" | "openai_compatible" | "anthropic_api" | "foundry_anthropic";
/** How much a Claude model thinks before it grades (2026-11-29). */
export type GradingEffort = "low" | "medium" | "high";
export interface GradingSettings {
  configured: boolean;
  /** The providers this server offers (ADR-016 §8: on Cloud no free address). */
  providers: GradingProvider[];
  /** A server for many learners: the key hint says what that means. */
  cloud?: boolean;
  allow_private_urls: boolean;
  provider?: GradingProvider;
  provider_label?: string;
  base_url?: string;
  model?: string;
  reported_model?: string | null;
  price_in_per_mtok?: number;
  price_out_per_mtok?: number;
  monthly_limit_usd?: number;
  mode?: GradingMode;
  key_hint?: string | null;
  has_key?: boolean;
  state?: "working" | "not_working";
  last_error?: string | null;
  reason?: string | null;
  tested_at?: string | null;
  month_spent_usd?: number;
  limit_reached?: boolean;
  near_limit?: boolean;
  per_answer_usd?: number;
  /** Several models through one connection (2026-11-29); all models of all connections, in the order of the cards. */
  models?: GradingModel[];
  default_model_id?: string | null;
  harder_model_id?: string | null;
  /** Several connections (2026-11-29): each with its own address, key and models. The top-level fields above are the
   * default model's connection. */
  connections?: GradingConnection[];
  max_connections?: number;
  max_models?: number;
  not_working?: number;
  /** Spent this month through connections removed since. */
  earlier_spent_usd?: number;
  /** The default model is on a connection this server does not offer: answers wait (never another key). */
  default_not_offered?: boolean;
}

export interface GradingConnection {
  id: string;
  provider: GradingProvider;
  provider_label: string;
  base_url: string;
  key_hint: string | null;
  has_key: boolean;
  state: "working" | "not_working";
  /** False: this server does not offer the provider (kept, never used). */
  offered?: boolean;
  last_error: string | null;
  reason: string | null;
  tested_at: string | null;
  month_spent_usd: number;
  /** It holds the default model. */
  is_default: boolean;
  models: GradingModel[];
}

export interface GradingModel {
  id: string;
  model: string;
  reported_model: string | null;
  price_in_per_mtok: number;
  price_out_per_mtok: number;
  per_answer_usd: number;
  is_default: boolean;
  connection_id?: string;
  /** The model for harder questions (Analyze, Evaluate). */
  is_harder?: boolean;
  /** Claude only; null for other providers. */
  effort?: GradingEffort | null;
}

/** Saved answers that still wait for a grade, oldest first (at most 50 listed; total counts all). */
export interface WaitingAnswers {
  items: WaitingAnswer[];
  total: number;
}

export interface ReviewItem {
  concept_id: string;
  course_id: string;
  term: string;
  due_at: string;
  is_due: boolean;
  step: number;
  evidence_count: number;
  lapse_count: number;
  last_review_at: string;
  due_reason: { message?: string };
}

export interface Section {
  id: string;
  position: number;
  page: number | null;
  heading: string | null;
  citation_label: string;
  text: string;
}

export interface SearchHit {
  section_id: string;
  source_id: string;
  filename: string;
  citation_label: string;
  snippet: string;
}

/** Who graded: "Claude", "Codex", "Antigravity", "RecallSpring (answer key)" or "You", and the model the assistant reported. */
export interface Grader {
  name: string;
  model: string | null;
}

export type AssistantClient = "claude" | "codex" | "antigravity";

export interface ConnectorToken {
  id: string;
  label: string;
  client: AssistantClient;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface ConnectorSettings {
  limit_percent: number;
  daily_default: number;
  daily_limit: number;
  used_today: number;
  /** The learner turned the daily limit off (2026-11-30). */
  limit_off?: boolean;
  /** What this server allows: the highest percentage, and whether the limit may be turned off. */
  max_percent?: number;
  limit_off_allowed?: boolean;
  tokens: ConnectorToken[];
  /** The remote connector's address (…/mcp) when other computers can reach this RecallSpring, else null. */
  remote_url?: string | null;
  /** That address is reachable from the internet (HTTPS, port 443): Claude needs it. */
  remote_from_internet?: boolean;
  /** Assistants can sign in at that address (OAuth, ADR-016 §9), and the ones that did and still can. */
  sign_in_offered?: boolean;
  sign_ins?: ConnectorSignIn[];
  /** Sign-ins the operator of this server ended or blocked (OG6), until the learner connects again. */
  ended_by_operator?: ConnectorSignInEnded[];
}

export interface ConnectorSignInEnded {
  id: string;
  assistant: AssistantClient | "chatgpt" | "other";
  name: string;
  return_host: string;
  reason: "operator_ended" | "app_blocked";
  ended_at: string;
}

/** An assistant that signed in to RecallSpring (OAuth): listed in Settings with Disconnect. */
export interface ConnectorSignIn {
  id: string;
  assistant: AssistantClient | "chatgpt" | "other";
  name: string;
  /** Where it returns to ("claude.ai"); "" for an app on the learner's computer. */
  return_host: string;
  /** RecallSpring knows the app; otherwise it only named itself, and the row says "calls itself". */
  verified: boolean;
  /** OpenAI's app on the learner's computer: Codex, or the ChatGPT app, which signs in as Codex. */
  openai_app?: boolean;
  created_at: string;
  last_used_at: string | null;
}

/** What an app asks for on RecallSpring's sign-in page (POST /oauth/request). */
export interface SignInRequest {
  assistant: string;
  name: string;
  client_name: string;
  /** RecallSpring knows the app: a known return address, or an assistant on this computer it can name. */
  known: boolean;
  on_this_computer: boolean;
  return_host: string;
  username: string;
  expires_at: string;
}

export interface StudySettings {
  weekly_minutes: number[];
  maintenance_percent: number;
  style_percent: number;
  /** Share of each day kept for interests; 0 = university first. */
  interest_percent: number;
  /** Practice only on studied concepts (default on); off = assistants may ask about anything in the material. */
  learn_first: boolean;
  /** FSRS worked out beside the review plan, to compare them; the learner's choice. */
  compare_schedules: boolean;
  focus: { course_id: string; course_title: string; kind: CourseKind; until: string } | null;
}

/** Files brought in at once (a ZIP, a folder, chats from ChatGPT): what went in and what was left out, and why. */
export interface ImportResult {
  imported: Source[];
  skipped: { name: string; reason: string }[];
  conversations?: number;
}

export interface ChatImportSummary {
  id: string;
  filename: string;
  created_at: string;
  expires_at: string;
  conversations: number;
  saved: number;
}

export interface ChatConversation {
  key: string;
  title: string;
  created: string | null;
  updated: string | null;
  messages: number;
  bytes: number;
  too_large: boolean;
  project: string | null;
  files: number;
  files_missing: number;
  saved: { course_id: string; source_id: string } | null;
}

/** A ChatGPT data export staged privately until the learner picks what to keep. */
export interface ChatImport {
  id: string;
  filename: string;
  bytes: number;
  created_at: string;
  expires_at: string;
  skipped: number;
  instructions: { about_you: string; how_to_respond: string } | null;
  memories: string[];
  projects: { id: string; chats: number }[];
  conversations: ChatConversation[];
}

export interface StudyPreferences {
  text: string;
  max_chars: number;
}

// ---------------------------------------------------------------- Pomodoro focus time

export interface FocusBlock {
  id: string;
  client_session_id: string;
  course_id: string | null;
  course_title: string | null;
  started_at: string;
  ended_at: string;
  planned_minutes: number;
  minutes: number;
  completed: boolean;
  deleted_at: string | null;
}

export interface FocusSummary {
  today: { date: string; minutes: number; sessions: number };
  days: { date: string; minutes: number; sessions: number }[];
  week_minutes: number;
  by_course: { course_id: string | null; course_title: string | null; minutes: number; sessions: number }[];
  recent: FocusBlock[];
  removed: FocusBlock[]; // removed in the last `restore_days` days, newest first
  restore_days: number;
}

/** One item in Settings › Data & backups › Recently deleted (GET /deleted, 2026-11-27). */
export interface DeletedItem {
  type: "course" | "file" | "exam" | "note" | "focus" | "chat" | "fact";
  id: string;
  title: string;
  course_title: string | null;
  deleted_at: string;
  restorable_until: string;
  /** A course: what comes back with it. */
  brings?: { notes: number; exams: number; materials: number };
  color?: string;
  due_date?: string;
  started_at?: string;
  ended_at?: string;
  /** A fact (ADR-015): its answer, shown after the question. */
  answer?: string;
  /** A file: its kind (pdf, audio, …). */
  file_kind?: string;
  /** A file or a course: the space removing it frees (ADR-016 §3). */
  bytes?: number;
}

export interface DeletedList {
  restorable_days: number;
  items: DeletedItem[];
  /** The space removing everything listed frees. */
  bytes: number;
  /** How long the server's backups keep a copy, in days; null when this server makes no backups. */
  backup_days: number | null;
}

/** POST /deleted/purge (Delete now). */
export interface PurgeResult {
  items: number;
  rows: number;
  freed_bytes: number;
  deleted: DeletedList;
}

/** GET /settings/space: one allowance per learner (ADR-016 §3). */
export interface SpaceUsage {
  allowance_bytes: number;
  used_bytes: number;
  kinds: { library: number; deleted: number; imports: number; exports: number; derived: number };
}

/** Settings › Account & system › Sign-in (GET /auth/passkeys; docs/08 -> Passkeys). */
export interface PasskeyItem {
  id: string;
  name: string;
  address: string;
  synced: boolean;
  created_at: string;
  last_used_at: string | null;
}

/** The operator's sign-in link, or a password reset on the server, until the learner closes it (2026-12-18). */
export interface AccountNotice {
  id: string;
  state:
    | "waiting"
    | "used"
    | "reset"
    | "emailed"
    | "put_back"
    | "second_step_on"
    | "second_step_off"
    | "second_step_app"
    | "second_step_codes"
    | "second_step_used"
    | "second_step_guess"
    | "removal_waiting"
    | "removal_done";
  at: string;
  expires_at: string | null;
  checked: string | null;
}

export interface SignInView {
  remote_host: string | null;
  password_changed_at: string;
  password_changed: boolean;
  passkeys: PasskeyItem[];
  confirmed_until: string | null;
  notices: AccountNotice[];
  email?: EmailView;
  second_step?: SecondStepView;
}

/** What the second step can be where this page is open (ADR-016 §1, 2026-12-18). A recovery code always can. */
export interface SecondStepWays {
  app: boolean;
  passkey: boolean;
}

/** Two-step sign-in of the signed-in account. */
export type SecondStepView =
  | { on: false; required?: boolean }
  | {
      on: true;
      /** The operator of a Cloud server: it can be replaced, not turned off. */
      required?: boolean;
      turned_on_at: string;
      app_added_at: string | null;
      /** False after a restore without the server's key: the app is set up again. */
      app_readable: boolean;
      app_stopped: boolean;
      codes_left: number;
      codes_total: number;
      codes_made_at: string;
      codes_restored: boolean;
      few_codes: boolean;
    };

/** The learner's email address (ADR-016 §1, 2026-12-18). */
export interface EmailView {
  /** This RecallSpring can send email. */
  offered: boolean;
  /** An account here needs an address, so it can be changed but not removed. */
  required: boolean;
  address: string | null;
  confirmed_at: string | null;
  /** A code was sent here and waits to be typed. */
  pending: { address: string; expires_at: string } | null;
  /** Put back from a message and not confirmed since: no link for a new password goes to it. */
  put_back?: boolean;
}

/** Settings › Data & backups › Export (GET /exports; BYOS step 1). */
export interface ExportCourse {
  id: string;
  title: string;
  files: number;
  bytes: number;
  notes: number;
  answers: number;
}

export type ExportPart = "material" | "notes" | "answers" | "chats" | "activity" | "account";

export interface ExportItem {
  id: string;
  state: "queued" | "running" | "ready" | "failed" | "cancelled" | "expired";
  destination: "download" | "drive";
  /** The parts after `answers` since 2026-12-20; an older export has only the first three. */
  options: { course_ids: string[] | null; deleted?: boolean } & { [P in ExportPart]?: boolean };
  progress: { done_files: number; total_files: number } | null;
  counts: {
    files: number;
    notes: number;
    cheat_sheets?: number;
    answers: number;
    chats?: number;
    simulations?: number;
    facts?: number;
    history?: number;
    /** Files the server could not find; named in the export's README. */
    missing_files?: number;
  } | null;
  byte_size: number | null;
  file_name: string | null;
  error: string | null;
  created_at: string | null;
  finished_at: string | null;
  expires_at: string | null;
  downloaded_at: string | null;
}

export interface ExportView {
  courses: ExportCourse[];
  /** Conversations in Chat, of all courses and of none. */
  chats: number;
  /** What "Also what waits in Recently deleted" would add. */
  recently_deleted: { items: number; bytes: number };
  current: ExportItem | null;
  last_export_at: string | null;
  keep_hours: number;
  /** "To my cloud folder" is offered (Your cloud folder connected, "Exports go here too" on). */
  drive?: boolean;
}

/** Settings › Your cloud folder (BYOS, 2026-11-27; Dropbox 2026-11-28). No token, code or account details. */
export interface DriveView {
  available: Record<CloudProvider, boolean>;
  state: "off" | "ok" | "copying" | "failing" | "revoked";
  provider: CloudProvider | null;
  pending: CloudPending | null;
  connected_at?: string;
  folder?: string;
  mirror?: boolean;
  exports?: boolean;
  files?: number;
  bytes?: number;
  not_yet?: { files: number; bytes: number };
  free_bytes?: number | null;
  last_success_at?: string | null;
  progress?: { done_files: number; total_files: number; done_bytes: number; total_bytes: number } | null;
  error?: { code: string; message: string; at: string } | null;
  next_try_at?: string | null;
  /** The synced folder the first account chose for learners' copies (a subfolder each). */
  synced_folder?: {
    path: string | null;
    where: string | null;
    mine: string | null;
    sync: string | null;
    can_choose: boolean;
    /** False on a shared server (Cloud): no synced folder is offered there (ADR-016 §10, 2026-12-07). */
    offered?: boolean;
    suggestions: FolderSuggestion[];
  };
}

// ---------------------------------------------------------------- cheat sheets (2026-11-28)

export type CheatSheetLength = "none" | "one" | "max";

export interface CheatSheetOptions {
  length: CheatSheetLength;
  max_sheets: number;
  both_sides: boolean;
  columns: number;
  include: { key_points: boolean; notes: boolean; mistakes: boolean; review_first: boolean; refs: boolean };
}

export interface CheatSheetRef {
  section_id: string;
  source_id: string;
  filename: string;
  page: number | null;
  label: string;
}

export interface CheatSheetItem {
  id: string;
  concept_id: string;
  kind: "point" | "formula" | "note";
  text: string;
  original_text: string | null;
  formula: string | null;
  refs: CheatSheetRef[];
  note: { id: string; title: string; saved_at: string; deleted: boolean; changed_since: boolean } | null;
  pinned: boolean;
  hidden: boolean;
  edited: boolean;
  carried_over: boolean;
  provider: string | null;
  model: string | null;
  updated_at: string | null;
  removed?: boolean;
}

export interface CheatSheetConcept {
  id: string;
  term: string;
  state: ReadinessState;
  /** 0 = the strongest concept, left out first when the sheet has to fit. */
  drop_rank: number;
  items: CheatSheetItem[];
}

export interface CheatSheet {
  id: string;
  revision: number;
  updated_at: string | null;
  target: ExamReadiness["target"];
  options: CheatSheetOptions;
  groups: { title: string; pages: string | null; concepts: CheatSheetConcept[] }[];
  mistakes: { concept_id: string; term: string; attempt_id: string; grade: number; gaps: string[]; answered_at: string; question: string }[];
  review_first: { concept_id: string; term: string; reason: string }[];
  counts: { concepts: number; points: number; notes: number; hidden: number; mistakes: number; without_lines: number };
  prompt: string;
}

// ---------------------------------------------------------------- facts (ADR-015, 2026-11-29)

export interface FactsPace {
  /** null = no limit (all new facts can come today, 2026-11-30) */
  per_day: number | null;
  base_per_day: number | null;
  boost_until: string | null;
  enough: boolean;
  /** How many new a day would be enough before the next exam (a multiple of 5), when the pace is not. */
  suggested: number | null;
  until: string | null;
  exam: { target_id: string; name: string; date: string } | null;
}

export interface FactsSummary {
  course_id: string;
  total: number;
  recalled: number;
  learning: number;
  new: number;
  due: number;
  new_today: number;
  minutes: number;
  pace: FactsPace;
}

export type FactState = "new" | "learning" | "recalled";

export interface Fact {
  id: string;
  course_id: string;
  concept_id: string | null;
  group: string | null;
  prompt: string;
  answer: string;
  accepted: string[];
  pair_id: string | null;
  source_refs: string[];
  sources: string[];
  created_by: "learner" | "assistant" | "anki";
  state: FactState;
  status: FactState | "due";
  due_on: string | null;
  due_reason: "new" | "fsrs" | "exam_cap" | "relearn" | null;
  last_review_on: string | null;
  deleted_at: string | null;
}

export interface CourseFacts {
  summary: FactsSummary;
  items: Fact[];
}

export interface FactRoundItem {
  fact_id: string;
  prompt: string;
  new: boolean;
  /** Only for a new fact: it is shown first, then asked. */
  answer: string | null;
  sources: string[];
  numeric: boolean;
}

export interface FactRound {
  course_id: string;
  items: FactRoundItem[];
  summary: FactsSummary;
}

export interface FactOutcome {
  answer_id: string;
  fact_id: string;
  mode: "typed" | "shown";
  result: "right" | "wrong" | "close" | null;
  written: string;
  answer: string;
  accepted: string[];
  decided: boolean;
  passed: boolean | null;
  counted: boolean;
  next_due_on: string | null;
}

export interface FactsDue {
  items: { course_id: string; due: number; new_today: number; minutes: number }[];
}

/** A staged Anki deck (F1, 2026-12-05): what RecallSpring will make, with examples, and an earlier import. */
export interface AnkiExample {
  prompt: string;
  answer: string;
}
export interface AnkiImportView {
  id: string;
  filename: string;
  deck: string;
  notes: number;
  images: number;
  sounds: number;
  has_history: boolean;
  subdecks: { name: string; notes: number; suggested_course_id: string | null }[];
  suggested_course_id: string | null;
  counts: { short: number; cloze_notes: number; cloze: number; long: number; skipped: number; reversed: number };
  facts: number;
  skipped_reasons: { reason: string; notes: number }[];
  examples: { short: AnkiExample[]; cloze: AnkiExample[]; long: AnkiExample[]; skipped: AnkiExample[] };
  previous: { imported_on: string; course_id: string; course_title: string | null; changed: number; new: number; removed: number } | null;
  expires_at: string;
}
export interface AnkiImportResult {
  created: number;
  updated: number;
  duplicates: number;
  with_history: number;
  sources: { id: string; filename: string; course_id: string; notes: number }[];
  skipped: number;
  courses: { id: string; title: string; kind: CourseKind }[];
  update: boolean;
  /** Sub-decks the learner chose to leave out. */
  left_out?: string[];
}

/** A change an assistant proposed; only the learner's click does it (2026-12-06). */
export interface ChangeProposal {
  id: string;
  kind: string;
  state: "waiting" | "done" | "declined" | "stale" | "expired" | "undone";
  title: string;
  course_id: string | null;
  items: { id: string; label: string; counts?: Record<string, number> }[];
  params: { to?: string; into?: string; [k: string]: unknown };
  notes: { tone: "plain" | "keep" | "danger"; text: string }[];
  confirm_label: string;
  danger: boolean;
  type_to_confirm: string | null;
  proposed_by: string;
  created_at: string;
  expires_at: string;
  decided_at: string | null;
  changed: string[] | null;
  can_undo: boolean;
}

/** A request to the operator to restore something from a backup (2026-12-08). */
export type RestoreRequestStatus = "sent" | "in_progress" | "done" | "not_possible" | "withdrawn";

export interface RestoreRequest {
  id: string;
  scope: "course" | "everything";
  course_name: string | null;
  when: string | null;
  note: string | null;
  deleted_on_purpose: boolean;
  status: RestoreRequestStatus;
  operator_note: string | null;
  result: Record<string, unknown>;
  /** What came back, as the learner reads it (also in History). */
  result_text: string | null;
  created_at: string;
  updated_at: string;
  closed_at: string | null;
  /** Operator list only. */
  username?: string;
  /** Operator list only: what to run on the server. */
  command?: string;
}

export interface MyRestoreRequests {
  items: RestoreRequest[];
  open: RestoreRequest | null;
  /** How long the server's backups keep a copy; null when it makes none. */
  backup_days: number | null;
}

export interface OperatorRestoreRequests {
  items: RestoreRequest[];
  waiting: number;
}

/** Settings › Server › Alerts (2026-12-08): the address itself is never sent back. */
export interface AlertSettings {
  set: boolean;
  ends_with: string | null;
  kinds: { kind: "restore_request" | "backup" | "disk" | "transcriber"; label: string; on: boolean }[];
  last_sent_at: string | null;
}
