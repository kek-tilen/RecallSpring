"""Request/response models of the public API (published as OpenAPI at /api/v1/openapi.json)."""

from __future__ import annotations

import math
import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator

Grade = int


OptionKey = Annotated[str, Field(pattern=r"^[A-H]$")]


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- auth


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


AssistantKey = Literal["claude", "codex", "chatgpt", "antigravity"]
AssistantChoice = Literal["claude", "codex", "chatgpt", "antigravity", "mix"]
# How assistants explain new material (migration 0035, 2026-11-26; services/explanation_pace.py).
ExplanationPace = Literal["step", "balanced", "chunks", "auto"]


class UserOut(_Out):
    id: uuid.UUID
    username: str
    timezone: str
    assistant: AssistantChoice | None = None
    assistant_mix: list[AssistantKey] = []
    greeting_name: str | None = None
    explanation_pace: ExplanationPace = "auto"
    # ADR-016 §1: the operator manages the whole server (backups, transcribers, invitations, accounts).
    operator: bool = False
    # The operator suspended the account: only its data can be taken (GET /auth/suspension says why).
    suspended: bool = False
    # The first steps were finished or skipped (2026-12-10); null = the web app opens /welcome after sign-in.
    onboarded_at: datetime | None = None


class FirstRunIn(BaseModel):
    """The first account on a new install (first-run page; only on this computer, only while no account exists)."""

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    password: str = Field(min_length=12, max_length=256)
    timezone: str = Field(min_length=1, max_length=64)
    # From the setup link (setup_link.py): needed where "this computer" cannot be told, e.g. in Docker.
    setup_code: str | None = Field(default=None, max_length=32)


class ProfileIn(BaseModel):
    """Only the fields sent change; ``assistant: null`` means "decide later". ``assistant: "mix"`` needs
    ``assistant_mix``: two or three different assistants."""

    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    assistant: AssistantChoice | None = None
    assistant_mix: list[AssistantKey] | None = Field(default=None, max_length=4)
    # What Home calls the learner; null or blank = no name ("Good evening").
    greeting_name: str | None = Field(default=None, max_length=40)
    # The default explanation pace for every course (a course may choose its own).
    explanation_pace: ExplanationPace | None = None
    # true: the first steps are done (or skipped). Only marks them once; they cannot be marked undone.
    onboarded: Literal[True] | None = None


class SessionOut(BaseModel):
    user: UserOut
    expires_at: datetime


# ---------------------------------------------------------------- courses


CourseKind = Literal["course", "interest"]


CourseColor = Literal["blue", "orange", "aqua", "yellow", "magenta", "green", "violet", "red"]


class CourseIn(BaseModel):
    """``kind`` 'interest' is personal learning without a deadline (planned after university work); its
    ``description`` is the learner's goal."""

    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    long_term_retention: bool = True
    kind: CourseKind = "course"
    color: CourseColor | None = None  # one of the app's palette (2026-12-17: an assistant may set it at once)


class CourseOut(_Out):
    id: uuid.UUID
    title: str
    description: str | None
    long_term_retention: bool
    status: str
    kind: CourseKind = "course"
    focus_until: date | None = None
    color: str | None = None
    group_id: uuid.UUID | None = None
    # null = the learner's default explanation pace
    explanation_pace: ExplanationPace | None = None
    # null = any assistant (Today and the tips say "your assistant" or name the one in use)
    usually_studied_in: AssistantKey | None = None
    revision: int
    created_at: datetime
    updated_at: datetime


MaterialCategory = Literal["material", "notes", "exercises", "past_paper", "chat", "other"]


class CoursePatch(BaseModel):
    """Only the fields sent are changed; send ``null`` for ``color`` or ``group_id`` to clear them."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    color: CourseColor | None = None
    group_id: uuid.UUID | None = None
    long_term_retention: bool | None = None
    archived: bool | None = None
    kind: CourseKind | None = None


class FocusIn(BaseModel):
    """Concentrate on one course or interest until ``until`` (inclusive; default today). ``course_id`` null ends
    the focus."""

    course_id: uuid.UUID | None = None
    until: date | None = None


class InterestGoalIn(BaseModel):
    goal: str = Field(min_length=1, max_length=5000)


class OrganiseCoursesIn(BaseModel):
    """Names of the levels to file courses under, e.g. university "UM", faculty "FERI", semester "5. semester";
    or, for personal interests, the name of an interest group (e.g. "Programming"). One of the two."""

    course_ids: list[uuid.UUID] = Field(min_length=1, max_length=30)
    semester: str | None = Field(default=None, min_length=1, max_length=200)
    faculty: str | None = Field(default=None, min_length=1, max_length=200)
    university: str | None = Field(default=None, min_length=1, max_length=200)
    interest_group: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _one_place(self) -> OrganiseCoursesIn:
        if (self.semester is None) == (self.interest_group is None):
            raise ValueError("Give either semester (for courses) or interest_group (for interests).")
        if self.interest_group is not None and (self.faculty or self.university):
            raise ValueError("An interest group has no university or faculty.")
        return self


GroupKind = Literal["university", "faculty", "semester", "other", "interest"]


class GroupIn(BaseModel):
    """``kind`` 'interest' (2026-12-04) is a top-level group of personal interests (no parent, no nested groups)."""

    kind: GroupKind
    name: str = Field(min_length=1, max_length=200)
    parent_id: uuid.UUID | None = None
    starts_on: date | None = None
    ends_on: date | None = None


class GroupPatch(BaseModel):
    """Only the fields sent are changed; send ``null`` for ``parent_id`` to move a group to the top level."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: GroupKind | None = None
    parent_id: uuid.UUID | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    position: int | None = Field(default=None, ge=0, le=10_000)


class MergeIn(BaseModel):
    into_id: uuid.UUID


class ArchiveIn(BaseModel):
    archived: bool


class SourcePatch(BaseModel):
    category: MaterialCategory


class AudioPlaybackIn(BaseModel):
    """Where the learner is in an audio file, the speed, and the length their browser read (optional)."""

    position_seconds: float = Field(ge=0, le=86_400)
    speed: Literal[0.75, 1.0, 1.25, 1.5, 1.75, 2.0] = 1.0
    duration_seconds: float | None = Field(default=None, gt=0, le=86_400)


class AudioTranscriptIn(BaseModel):
    """A subtitles or text file of the learner's as the audio's transcript; null unlinks it."""

    transcript_source_id: uuid.UUID | None = None


class AudioChapterIn(BaseModel):
    """One chapter: where it starts (seconds) and its title (plain text; cleaned and cut to 120 characters)."""

    start: float = Field(ge=0, le=86_400)
    title: str = Field(default="", max_length=300)


class AudioChaptersIn(BaseModel):
    """The learner's own chapters for an audio file (2026-12-02): an accepted suggestion
    (``accept_suggestion``), possibly edited, or chapters they edited or added."""

    chapters: list[AudioChapterIn] = Field(min_length=2, max_length=200)
    accept_suggestion: bool = False


class ConnectorAudioChaptersIn(BaseModel):
    """Chapters an assistant read from the recording's timed transcript; saved as a suggestion only."""

    chapters: list[AudioChapterIn] = Field(min_length=2, max_length=200)
    model_name: str | None = Field(default=None, max_length=120)


class FolderIn(BaseModel):
    course_id: uuid.UUID
    parent_id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=200)


class FolderPatch(BaseModel):
    """Rename and/or move; send ``parent_id: null`` to move the folder to the course's top level."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    parent_id: uuid.UUID | None = None


class ChatImportSaveIn(BaseModel):
    """Save conversations of a staged ChatGPT export into a course; ``folder`` (e.g. "Chats from ChatGPT") is
    created below ``folder_id`` when missing."""

    course_id: uuid.UUID
    folder_id: uuid.UUID | None = None
    folder: str | None = Field(default=None, max_length=600)
    keys: list[str] = Field(min_length=1, max_length=200)
    include_files: bool = True


class ChatGptMessageIn(BaseModel):
    """A message to ChatGPT; without ``conversation_id`` a new conversation starts. Earlier turns are kept by
    RecallSpring and sent again in full."""

    conversation_id: uuid.UUID | None = None
    model: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=4000)
    # Tell ChatGPT it may add visual explanations as allowlisted JSON (services/visual_blocks.py); the learner
    # can switch this off.
    visuals: bool = True
    # Only for a new conversation: the files whose matching excerpts may be sent (services/chat_material.py).
    source_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    # Images pasted or dropped into this message, saved first in the course Library; sent to ChatGPT to look at.
    photo_ids: list[uuid.UUID] = Field(default_factory=list, max_length=4)
    # "Use RecallSpring": ChatGPT may read and add study records through RecallSpring's tools
    # (services/chat_tools.py) while answering this message.
    recallspring: bool = False
    # Only for a new conversation: study mode for this course (ChatGPT starts from its study context and plan).
    course_id: uuid.UUID | None = None
    # Only for a new conversation: a plain chat (ADR-012 §5), no course and never RecallSpring's tools.
    plain: bool = False


class ChatGptConversationPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ChatFolderIn(BaseModel):
    """A Chat folder (ADR-012 §4); ``parent_id`` makes it a subfolder of a top-level folder."""

    name: str = Field(min_length=1, max_length=60)
    parent_id: uuid.UUID | None = None
    icon: str = Field(default="folder", max_length=20)
    color: str | None = Field(default=None, max_length=7, description="#rrggbb; null: the default colour")
    course_id: uuid.UUID | None = None
    pinned: bool = False


class ChatFolderPatch(BaseModel):
    """Only the fields sent are changed; ``parent_id``, ``color`` and ``course_id`` may be set to null."""

    name: str | None = Field(default=None, min_length=1, max_length=60)
    parent_id: uuid.UUID | None = None
    icon: str | None = Field(default=None, max_length=20)
    color: str | None = Field(default=None, max_length=7)
    course_id: uuid.UUID | None = None
    pinned: bool | None = None


class ChatFolderMoveIn(BaseModel):
    """ "Move to…": a folder, or null for "No folder"."""

    folder_id: uuid.UUID | None


class GhostTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=40_000)
    model: str | None = Field(default=None, max_length=120)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("empty turn")
        return value


def _ghost_turns(turns: list[GhostTurn]) -> list[GhostTurn]:
    for t in turns:
        if t.role == "user" and len(t.text) > 4000:
            raise ValueError("a message is at most 4000 characters")
    if not any(t.role == "user" for t in turns):
        raise ValueError("a ghost chat starts with the learner's message")
    return turns


class GhostMessageIn(BaseModel):
    """A ghost chat turn (ADR-012 §5): the page holds the whole conversation and sends it with every message; the
    server keeps none of it. The last turn is the learner's new message."""

    model: str = Field(min_length=1, max_length=120)
    turns: list[GhostTurn] = Field(min_length=1, max_length=120)
    course_id: uuid.UUID | None = None
    plain: bool = False
    recallspring: bool = True
    visuals: bool = True

    @field_validator("turns")
    @classmethod
    def _turns(cls, turns: list[GhostTurn]) -> list[GhostTurn]:
        if turns[-1].role != "user":
            raise ValueError("the last turn is the learner's new message")
        return _ghost_turns(turns)


class GhostKeepIn(BaseModel):
    """ "Keep this chat": save the ghost chat the page holds as a normal conversation."""

    turns: list[GhostTurn] = Field(min_length=1, max_length=120)
    course_id: uuid.UUID | None = None
    plain: bool = False

    @field_validator("turns")
    @classmethod
    def _turns(cls, turns: list[GhostTurn]) -> list[GhostTurn]:
        return _ghost_turns(turns)


class ChatGptMaterialIn(BaseModel):
    """The files a conversation may use; an empty list sends no material."""

    source_ids: list[uuid.UUID] = Field(max_length=20)


class PreferencesIn(BaseModel):
    text: str = Field(max_length=8000)


class ProfileSourceIn(BaseModel):
    """Which file of the course the exam-style analysis came from; null unlinks it."""

    source_id: uuid.UUID | None


class SourcesMoveIn(BaseModel):
    """``folder_id`` null files the material at its course's top level."""

    source_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    folder_id: uuid.UUID | None = None


class SourcesArchiveIn(BaseModel):
    source_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    archived: bool


class SourcesDeleteIn(BaseModel):
    source_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class PurgeItemIn(BaseModel):
    type: Literal["course", "file", "note", "exam", "fact", "chat", "focus"]
    id: uuid.UUID


class PurgeIn(BaseModel):
    """Delete now (Recently deleted): the learner types ``delete``; either some items or all of them."""

    confirm: str = Field(max_length=40)
    items: list[PurgeItemIn] | None = Field(default=None, min_length=1, max_length=500)
    all: bool = False


class AccountDeleteIn(BaseModel):
    """Delete an account: the account's sign-in name, typed."""

    username: str = Field(max_length=200)


class SyllabusItemIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    parent_id: uuid.UUID | None = None
    position: int = Field(default=0, ge=0, le=10_000)


class SyllabusItemOut(_Out):
    id: uuid.UUID
    course_id: uuid.UUID
    parent_id: uuid.UUID | None
    title: str
    position: int
    revision: int


class ConceptIn(BaseModel):
    term: str = Field(min_length=1, max_length=200)
    definition_draft: str | None = Field(default=None, max_length=5000)
    syllabus_item_id: uuid.UUID | None = None
    source_confidence: Literal["high", "medium", "low", "inferred"] | None = None
    source_section_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)


class ConceptOut(_Out):
    id: uuid.UUID
    course_id: uuid.UUID
    syllabus_item_id: uuid.UUID | None
    term: str
    definition_draft: str | None
    source_confidence: str | None
    revision: int
    source_section_ids: list[uuid.UUID] = Field(default_factory=list)


# ---------------------------------------------------------------- study sessions


class StudySessionIn(BaseModel):
    course_id: uuid.UUID | None = None
    mode: Literal["new_learning", "review"]


class StudySessionOut(_Out):
    id: uuid.UUID
    course_id: uuid.UUID | None
    mode: str
    started_at: datetime
    ended_at: datetime | None


# ---------------------------------------------------------------- questions


class QuestionIn(BaseModel):
    course_id: uuid.UUID
    concept_ids: list[uuid.UUID] = Field(min_length=1, max_length=10)
    bloom_level: int = Field(ge=1, le=6)
    prompt: str = Field(min_length=1, max_length=4000)
    expected_points: list[str] = Field(default_factory=list, max_length=12)
    source_refs: list[str] = Field(default_factory=list, max_length=20)
    difficulty: int | None = Field(default=None, ge=1, le=5)


class QuestionGenerateIn(BaseModel):
    course_id: uuid.UUID
    concept_ids: list[uuid.UUID] = Field(min_length=1, max_length=10)
    bloom_levels: list[int] = Field(default_factory=lambda: [3, 4, 5], min_length=1, max_length=10)
    order: Literal["progressive", "mixed"] = "progressive"


class QuestionOut(BaseModel):
    id: uuid.UUID
    course_id: uuid.UUID
    concept_ids: list[uuid.UUID]
    bloom_level: int
    prompt: str
    source_refs: list[str]
    difficulty: int | None
    provenance: dict[str, Any]
    created_at: datetime
    rubric: dict[str, Any] | None = Field(
        default=None, description="Only present once the learner has submitted an attempt for this question."
    )
    latest_attempt_id: uuid.UUID | None = Field(
        default=None, description="The learner's newest answer to this question (Chat shows it under its form)."
    )


class QuestionListOut(BaseModel):
    questions: list[QuestionOut]


# ---------------------------------------------------------------- attempts and assessments


def _answer_seconds(value: Any) -> int | None:
    """Timing never stops an answer from being saved (ADR-014 §3): anything that is not a number of seconds is
    dropped, and a longer time is capped at two hours."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    seconds = int(value)
    return min(seconds, 7200) if seconds >= 1 else None


# Seconds the question was open and visible in a RecallSpring answer form, without pauses over 5 minutes.
AnswerSeconds = Annotated[
    int | None,
    BeforeValidator(_answer_seconds),
    Field(description="answer forms only: seconds the question was open and visible, without pauses over 5 minutes"),
]


class AttemptIn(BaseModel):
    question_id: uuid.UUID
    session_id: uuid.UUID | None = None
    client_request_id: uuid.UUID
    kind: Literal["answer", "dont_know", "skip"] = "answer"
    answer_text: str = Field(default="", max_length=20_000)
    answer_mode: Literal["closed_notes", "open_notes"] = "closed_notes"
    # Photos of work solved on paper: image sources in the question's course (saved first, e.g. "Answer photos").
    photo_ids: list[uuid.UUID] = Field(default_factory=list, max_length=4)
    answer_seconds: AnswerSeconds = None
    unsure: bool = Field(
        default=False, description="the learner marked the answer as unsure: graded normally, only shown with it"
    )


class ReviewRunStartIn(BaseModel):
    course_id: uuid.UUID


class WarmUpStartIn(BaseModel):
    """The exam-day warm-up (2026-12-02) of this exam."""

    target_id: uuid.UUID


class SelfCheckIn(BaseModel):
    """The learner's own view after a warm-up question's key points; never a grade."""

    self_check: Literal["got_it", "partly", "missed"]


class ReviewRunAnswerIn(BaseModel):
    """One answer in a Review now run (2026-11-28): the fields of an attempt, plus a note for the assistant, the
    option of a multiple-choice question, and ``replace`` for Change answer."""

    client_request_id: uuid.UUID
    kind: Literal["answer", "dont_know"] = "answer"
    answer_text: str = Field(default="", max_length=20_000)
    answer_mode: Literal["closed_notes", "open_notes"] = "closed_notes"
    photo_ids: list[uuid.UUID] = Field(default_factory=list, max_length=4)
    answer_seconds: AnswerSeconds = None
    unsure: bool = False
    learner_note: str | None = Field(default=None, max_length=1000)
    option: str | None = Field(default=None, max_length=10)
    # The options ticked on a question with several correct options (F2, 2026-12-05).
    options: list[OptionKey] | None = Field(default=None, max_length=8)
    guessing: bool = False
    replace: bool = False


class AttemptCreatedOut(BaseModel):
    attempt_id: uuid.UUID
    status: str
    saved_at: datetime


class AssessmentOut(_Out):
    id: uuid.UUID
    evaluator_kind: str
    provider: str | None
    model: str | None
    model_reported_by: str | None
    simulated: bool
    rubric_version: str
    status: str
    grade: Grade | None
    confidence: str
    feedback: str
    evidence_refs: list[Any]
    strengths: list[Any]
    gaps: list[Any]
    remediation: str | None
    factuality_flags: list[Any]
    supersedes_id: uuid.UUID | None
    created_at: datetime


class AttemptOut(BaseModel):
    id: uuid.UUID
    question_id: uuid.UUID
    session_id: uuid.UUID | None
    kind: str
    answer_text: str
    answer_mode: str
    captured_via: str
    status: str
    submitted_at: datetime
    last_evaluation_error: str | None
    assessments: list[AssessmentOut]
    effective_assessment_id: uuid.UUID | None
    photos: list[dict[str, Any]] = Field(default_factory=list)  # [{id, filename, available}]
    answer_seconds: int | None = None  # time spent in the answer form (ADR-014 §3), never a measure of learning
    unsure: bool = False  # marked unsure (an open answer) or a guess (a closed one) by the learner
    # Review now (2026-11-28): the learner's note for the assistant (read when grading, never graded) and, for a
    # changed answer, the attempt that replaced it (a replaced answer is never graded).
    learner_note: str | None = None
    replaced_by_id: uuid.UUID | None = None


class SelfAssessmentIn(BaseModel):
    """The learner's own check of a saved answer: one state per expected point, in order, and the grade they chose
    (RecallSpring suggests one from the states; 4 needs a reason)."""

    points: list[Literal["met", "partial", "missing"]] = Field(min_length=1, max_length=12)
    grade: int = Field(ge=0, le=4)
    reason: str | None = Field(default=None, max_length=2000)


class ChallengeIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    corrected_grade: int | None = Field(default=None, ge=0, le=4)


# ---------------------------------------------------------------- reviews


class ReviewItemOut(BaseModel):
    concept_id: uuid.UUID
    course_id: uuid.UUID
    term: str
    due_at: datetime
    is_due: bool
    step: int
    evidence_count: int
    lapse_count: int
    last_review_at: datetime
    due_reason: dict[str, Any]
    policy_version: str


class ReviewQueueOut(BaseModel):
    items: list[ReviewItemOut]
    generated_at: datetime
    note: str = "Estimated from practice, not a guarantee of recall."


class DeferIn(BaseModel):
    days: int = Field(ge=1, le=30)
    reason: str | None = Field(default=None, max_length=300)


# ---------------------------------------------------------------- sources


class SourceTextIn(BaseModel):
    """Pasted content (e.g. when a PDF has no extractable text). written_by_assistant: a document an assistant wrote
    in a chat that the learner chose to keep (2026-12-04), saved as material labelled as written by the assistant,
    never as the learner's own words."""

    course_id: uuid.UUID
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=2_000_000)
    format: Literal["markdown", "plain"] = "markdown"
    folder_id: uuid.UUID | None = None
    written_by_assistant: bool = False


class ConnectorSourceTextIn(SourceTextIn):
    """Claude names a folder by its path ("Lectures / Week 3"); missing folders are created."""

    folder: str | None = Field(default=None, max_length=600)


class WebLinkIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000, pattern=r"^https?://[^\s]+$")
    title: str | None = Field(default=None, max_length=200)


class WebSourceIn(BaseModel):
    """Content an assistant read on the web for something on an old paper the material does not cover (ADR-013 §5).
    Only after the learner agreed; saved apart from the course material, with the pages it came from."""

    model_config = ConfigDict(extra="forbid")

    course_id: uuid.UUID
    title: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=100_000)
    links: list[WebLinkIn] = Field(min_length=1, max_length=10)
    learner_agreed: bool
    folder: str | None = Field(default=None, max_length=600)


class SourceOut(BaseModel):
    id: uuid.UUID
    course_id: uuid.UUID
    filename: str
    kind: str
    mime_type: str
    byte_size: int
    sha256: str
    origin: str
    category: str = "material"
    folder_id: uuid.UUID | None = None
    folder: str | None = None
    archived: bool = False
    hidden: bool = False
    archived_at: datetime | None = None
    duplicate_of_id: uuid.UUID | None
    duplicate_of_course_id: uuid.UUID | None
    parse_state: Literal["pending", "processing", "ready", "needs_attention", "failed"]
    parse_error: str | None
    parse_message: str | None
    parse_notes: list[str]
    page_count: int | None
    version: int
    section_count: int
    uploaded_at: datetime
    parsed_at: datetime | None
    web_links: list[dict[str, Any]] = Field(default_factory=list)
    duration_seconds: float | None = None
    transcript_source_id: uuid.UUID | None = None
    # A file waiting its turn (ADR-016 §7): how many of the learner's own files are read before it. Only on
    # GET /sources/{id}; None otherwise.
    files_ahead: int | None = None


class SectionOut(BaseModel):
    id: uuid.UUID
    source_id: uuid.UUID
    source_version: int
    position: int
    page: int | None
    heading: str | None
    citation_label: str
    text: str
    char_start: int
    char_end: int


class SectionPageOut(BaseModel):
    sections: list[SectionOut]
    total: int
    offset: int
    limit: int


class SearchIn(BaseModel):
    """A search is sent in the body, not in the address: server and proxy logs keep addresses (2027-01-01)."""

    query: str = Field(min_length=1, max_length=200)
    course_id: uuid.UUID | None = None
    limit: int = Field(default=10, ge=1, le=50)


class ConnectorSearchIn(SearchIn):
    limit: int = Field(default=5, ge=1, le=20)


class _ResultsSearchIn(BaseModel):
    query: str | None = Field(default=None, max_length=200)
    course_id: uuid.UUID | None = None
    when: Literal["7d", "30d"] | None = None
    offset: int = Field(default=0, ge=0, le=100_000)


class SimulationsSearchIn(_ResultsSearchIn):
    kind: Literal["practice", "diagnostic"] | None = None
    score: Literal["low", "mid", "high"] | None = None
    limit: int = Field(default=10, ge=1, le=100)


class AnswersSearchIn(_ResultsSearchIn):
    grade: Literal["waiting", "low", "0", "1", "2", "3", "4"] | None = None
    limit: int = Field(default=20, ge=1, le=100)


class SearchHitOut(BaseModel):
    section_id: uuid.UUID
    source_id: uuid.UUID
    filename: str
    citation_label: str
    snippet: str
    rank: float


class SearchOut(BaseModel):
    hits: list[SearchHitOut]
    note: str = "Snippets are excerpts of your uploaded material."


# ---------------------------------------------------------------- notes


class NoteIn(BaseModel):
    course_id: uuid.UUID
    topic_id: uuid.UUID | None = None
    client_note_id: uuid.UUID
    title: str = Field(default="Untitled note", min_length=1, max_length=200)
    body: str = Field(default="", max_length=200_000)


class NotePatch(BaseModel):
    base_revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, max_length=200_000)


class NoteRefOut(BaseModel):
    """A Library file the note links with ``[name](source:<id>)``; ``missing`` when it is deleted or not found."""

    id: uuid.UUID
    filename: str | None
    kind: str | None
    course_id: uuid.UUID | None
    missing: bool


class NoteOut(BaseModel):
    id: uuid.UUID
    course_id: uuid.UUID
    topic_id: uuid.UUID | None
    client_note_id: uuid.UUID
    title: str
    body: str
    revision: int
    saved_at: datetime
    created_at: datetime
    references: list[NoteRefOut] = []
    deleted_at: datetime | None = None
    captured_via: Literal["app_ui", "summary_form", "assistant_transcription"] = "app_ui"


class NoteRevisionOut(BaseModel):
    id: uuid.UUID
    kind: Literal["autosave", "conflict"]
    revision: int
    base_revision: int | None
    title: str
    body: str
    saved_at: datetime


# ---------------------------------------------------------------- planner


class PlanSectionRef(BaseModel):
    section_id: uuid.UUID
    citation_label: str
    filename: str


class PlanItemOut(BaseModel):
    category: Literal["Review due", "Relearn", "Strengthen", "Learn next", "Practice", "Maintain"]
    concept_id: uuid.UUID
    term: str
    course_id: uuid.UUID
    course_title: str
    why_selected: str
    estimated_minutes: int
    target: str | None = None
    course_kind: CourseKind = "course"
    focus: bool = False
    band: Literal["not_started", "emerging", "developing", "reliable"]
    study_status: Literal["not_studied", "studied", "known"]
    difficulty: int
    difficulty_source: str
    sections: list[PlanSectionRef] = Field(default_factory=list)
    # How deep a review goes (ADR-014): quick (one short question), standard, relearn (feedback and another try).
    depth: Literal["quick", "standard", "relearn"] | None = None


class PlanLeftOutOut(BaseModel):
    concept_id: uuid.UUID
    term: str
    course_id: uuid.UUID
    target: str | None = None
    category: str


class TargetCapacityOut(BaseModel):
    course_id: uuid.UUID
    course_title: str
    target_id: uuid.UUID
    target: str
    due_date: str
    days_left: int
    concepts_in_scope: int
    bands: dict[str, int]
    remaining_minutes: int
    available_minutes: int
    status: Literal["ok", "tight", "at_risk"]
    message: str


class InterestPlanOut(BaseModel):
    policy: Literal["university_first", "share"]
    percent: int
    reserved_minutes: int
    planned_minutes: int
    message: str


class FocusOut(BaseModel):
    course_id: uuid.UUID
    course_title: str
    kind: CourseKind
    until: str
    message: str


class PlanEstimateOut(BaseModel):
    minutes: int
    timed_answers: int
    source: Literal["default", "your_pace"]


class PlanWaitingOut(BaseModel):
    """Reviews of passed material that wait while an exam is at risk or tight (2026-11-30); they stay in Review."""

    count: int
    status: Literal["at_risk", "tight"]


class PlanWarmUpItemOut(BaseModel):
    concept_id: uuid.UUID
    term: str


class PlanWarmUpDoneOut(BaseModel):
    """How today's warm-up went, from the learner's own self-checks (never a grade)."""

    answered: int
    got_it: int
    not_yet: list[str]
    total: int


class PlanWarmUpOut(BaseModel):
    """The exam-day warm-up (2026-12-02): what it asks (or is asking), about how long, how it went once ended."""

    items: list[PlanWarmUpItemOut]
    minutes: int
    run_id: uuid.UUID | None = None
    done: PlanWarmUpDoneOut | None = None


class PlanExamTodayOut(BaseModel):
    """An exam today: nothing of it is planned; an optional five-question warm-up instead."""

    target_id: uuid.UUID
    target: str
    course_id: uuid.UUID
    course_title: str
    warm_up: PlanWarmUpOut


class PlanAskOutcomeOut(BaseModel):
    """A target whose date is past and still marked upcoming: ask how it went."""

    target_id: uuid.UUID
    target: str
    course_id: uuid.UUID
    course_title: str
    due_date: date


class PlanRestingOut(BaseModel):
    """An exam-only target passed in the last two weeks whose material now rests (scheduler v4)."""

    target_id: uuid.UUID
    target: str
    course_id: uuid.UUID
    course_title: str
    concepts: int


class PlanOut(BaseModel):
    policy_version: str
    generated_at: datetime
    available_minutes: int
    planned_minutes: int
    maintenance_percent: int
    items: list[PlanItemOut]
    targets: list[TargetCapacityOut]
    message: str | None
    note: str
    interests: InterestPlanOut | None = None
    focus: FocusOut | None = None
    left_out: list[PlanLeftOutOut] = Field(default_factory=list)
    # ADR-014 §3: minutes per review depth, from the learner's timed answers once there are enough.
    estimates: dict[str, PlanEstimateOut] = Field(default_factory=dict)
    # 2026-11-30: the next exams first.
    maintenance_waiting: PlanWaitingOut | None = None
    exam_today: list[PlanExamTodayOut] = Field(default_factory=list)
    ask_outcome: list[PlanAskOutcomeOut] = Field(default_factory=list)
    resting: list[PlanRestingOut] = Field(default_factory=list)


# ---------------------------------------------------------------- connector settings (owner session)


class ConnectorTokenIn(BaseModel):
    client: Literal["claude", "codex", "antigravity"] = "claude"
    # default: "Claude Desktop" / "Codex" / "Antigravity"
    label: str | None = Field(default=None, min_length=1, max_length=100)


class ConnectorTokenOut(BaseModel):
    id: uuid.UUID
    label: str
    client: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ConnectorTokenCreatedOut(ConnectorTokenOut):
    token: str | None = Field(description="Shown once. Replays of the same request return null.")


class ConnectorSettingsIn(BaseModel):
    limit_percent: int = Field(ge=1, le=500)
    # Turn the daily limit off (or on again). Omitted: unchanged.
    limit_off: bool | None = None


class ConnectorSignInOut(BaseModel):
    """An assistant that signed in (OAuth, ADR-016 §9) and can still use RecallSpring."""

    id: uuid.UUID
    assistant: str  # claude | codex | antigravity | chatgpt | other
    name: str
    return_host: str  # "claude.ai"; "" for an app on the learner's computer
    # RecallSpring knows the app (Claude's or ChatGPT's documented callback, Claude Code's published address); an
    # app that is not verified only named itself, and Settings says "calls itself" (2026-12-08)
    verified: bool
    # OpenAI's app on the learner's computer (Codex, or the ChatGPT app, which signs in as Codex; 2026-12-10)
    openai_app: bool = False
    created_at: datetime
    last_used_at: datetime | None


class ConnectorSignInEndedOut(BaseModel):
    """A sign-in the operator ended or blocked (OG6, 2026-12-10), shown until the learner connects again."""

    id: uuid.UUID
    assistant: str
    name: str
    return_host: str
    reason: str  # operator_ended | app_blocked
    ended_at: datetime


class ConnectorSettingsOut(BaseModel):
    limit_percent: int
    daily_default: int
    daily_limit: int
    limit_off: bool = False
    # What this server allows (a shared server may allow less than 500 % and no switching off).
    max_percent: int = 100
    limit_off_allowed: bool = False
    used_today: int
    tokens: list[ConnectorTokenOut]
    # The remote connector's address (<remote_url>/mcp), or None when it works on this computer only.
    remote_url: str | None = None
    remote_from_internet: bool = False
    # Assistants can sign in (OAuth) at remote_url, and the ones that did.
    sign_in_offered: bool = False
    sign_ins: list[ConnectorSignInOut] = []
    ended_by_operator: list[ConnectorSignInEndedOut] = []


# ---------------------------------------------------------------- connector (Mode A) requests


class ConnectorQuestionItem(BaseModel):
    concept_ids: list[uuid.UUID] = Field(min_length=1, max_length=10)
    bloom_level: int = Field(ge=1, le=6)
    prompt: str = Field(min_length=1, max_length=4000)
    # Required (2026-11-22): the learner checks their answer against them when no assistant is available.
    expected_points: list[str] = Field(min_length=1, max_length=12)
    source_refs: list[str] = Field(default_factory=list, max_length=20)
    difficulty: int | None = Field(default=None, ge=1, le=5)


class ConnectorQuestionsIn(BaseModel):
    course_id: uuid.UUID
    questions: list[ConnectorQuestionItem] = Field(min_length=1, max_length=10)
    model_name: str | None = Field(default=None, max_length=120)


class ConnectorAttemptIn(AttemptIn):
    captured_via: Literal["answer_form", "assistant_transcription"]


class ConnectorAssessmentIn(BaseModel):
    status: Literal["final", "provisional", "ungraded"]
    grade: int | None = Field(default=None, ge=0, le=4)
    confidence: Literal["low", "medium", "high"]
    feedback: str = Field(min_length=1, max_length=3000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)
    strengths: list[str] = Field(default_factory=list, max_length=8)
    gaps: list[str] = Field(default_factory=list, max_length=8)
    remediation: str | None = Field(default=None, max_length=700)
    rubric_scores: dict[str, int] | None = None
    rubric_version: str = Field(default="claude-connector-v1", min_length=1, max_length=60)
    model_name: str | None = Field(default=None, max_length=120)


class ConnectorSessionIn(BaseModel):
    course_id: uuid.UUID | None = None
    mode: Literal["new_learning", "review"] = "review"


class ConnectorSummaryIn(BaseModel):
    summary: str = Field(min_length=1, max_length=4000)


class ConnectorConceptItem(BaseModel):
    term: str = Field(min_length=1, max_length=200)
    definition_draft: str | None = Field(default=None, max_length=5000)
    source_section_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    topic_id: uuid.UUID | None = None


class ConnectorConceptsIn(BaseModel):
    concepts: list[ConnectorConceptItem] = Field(min_length=1, max_length=30)


# ---------------------------------------------------------------- study targets, profiles, availability


class TargetScopeItem(BaseModel):
    kind: Literal["source", "pages", "topic", "concept"]
    source_id: uuid.UUID | None = None
    page_from: int | None = Field(default=None, ge=1)
    page_to: int | None = Field(default=None, ge=1)
    topic_id: uuid.UUID | None = None
    concept_id: uuid.UUID | None = None


# ADR-014 §4: how the reviews go in the days before the exam, per target (stored as exam_retention).
BeforeExamChoice = Literal["default", "regular", "extra_review", "intense"]
BEFORE_EXAM_HELP = (
    "Before this exam, the learner's choice: regular = regular reviews only; extra_review = an extra review "
    "before the exam when the last one would be long before it; intense = reviews closer together before the "
    "exam (needs noticeably more reviews); default = the goal's default (extra_review for exam_only, regular for "
    "long_term). Change it only on the learner's clear request."
)


class TargetIn(BaseModel):
    course_id: uuid.UUID
    kind: Literal["kolokvij", "izpit", "other"]
    name: str = Field(min_length=1, max_length=120)
    due_date: date
    scope_description: str = Field(min_length=1, max_length=2000, description="The learner's own words")
    scope: list[TargetScopeItem] = Field(default_factory=list, max_length=50)
    notes: str | None = Field(default=None, max_length=4000)
    goal: Literal["exam_only", "long_term"] = "long_term"
    before_exam: BeforeExamChoice = Field(default="default", description=BEFORE_EXAM_HELP)


class TargetUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    kind: Literal["kolokvij", "izpit", "other"] | None = None
    goal: Literal["exam_only", "long_term"] | None = None
    before_exam: BeforeExamChoice | None = Field(default=None, description=BEFORE_EXAM_HELP)
    due_date: date | None = None
    status: Literal["upcoming", "passed", "failed", "cancelled"] | None = None
    result: str | None = Field(default=None, max_length=120)
    scope_description: str | None = Field(default=None, min_length=1, max_length=2000)
    scope: list[TargetScopeItem] | None = Field(default=None, max_length=50)
    notes: str | None = Field(default=None, max_length=4000)


class ItemType(BaseModel):
    type: str = Field(min_length=1, max_length=60)
    share: float = Field(ge=0, le=1)


class FileEvidenceIn(BaseModel):
    """Why one file belongs to its paper (owner 2026-11-25: five photos were put on one kolokvij without a reason)."""

    model_config = ConfigDict(extra="forbid")

    source_id: uuid.UUID
    # What on the file shows it, e.g. "header: 2. kolokvij, 16. 01. 2026" or "numbering goes on from 26".
    why: str = Field(min_length=1, max_length=300)
    # strong: the file itself shows it (header, date); weak: only inferred (numbering, layout); ask the learner.
    strength: Literal["strong", "weak"]


class ProfilePaperIn(BaseModel):
    """One old paper the analysis read (ADR-013 §1)."""

    model_config = ConfigDict(extra="forbid")

    source_id: uuid.UUID | None = None
    label: str | None = Field(default=None, min_length=1, max_length=60)
    total_points: float | None = Field(default=None, gt=0, le=1000)
    duration_minutes: int | None = Field(default=None, ge=1, le=600)
    # Which exam the paper was for, e.g. "2. kolokvij 2026" (it may be another exam than the one prepared for), and
    # how it is used: "style" = only the kind of questions (types, Bloom mix, length), its topics do not weigh;
    # "style_and_topics" = its topics weigh too. ADR-013 §1, added 2026-11-25.
    exam: str | None = Field(default=None, min_length=1, max_length=80)
    use: Literal["style", "style_and_topics"] = "style_and_topics"
    # Further files of the same paper, e.g. a second photo or page (owner 2026-11-25).
    extra_source_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    # For every file of the paper: what shows that it belongs to this paper and exam.
    evidence: list[FileEvidenceIn] = Field(default_factory=list, max_length=21)


class SkippedPaperIn(BaseModel):
    """A past paper of the course the analysis leaves out, with the learner's reason (owner 2026-11-25)."""

    model_config = ConfigDict(extra="forbid")

    source_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=200)


class ProfileTopicIn(BaseModel):
    """A topic on the paper. It names the course concepts that cover it, or says it is not in the material."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=200)
    concept_ids: list[uuid.UUID] = Field(default_factory=list, max_length=30)
    not_in_material: bool = False
    points: float | None = Field(default=None, gt=0, le=1000)
    share: float | None = Field(default=None, gt=0, le=1)
    where: str | None = Field(default=None, min_length=1, max_length=200)
    papers: list[str] = Field(default_factory=list, max_length=10)


class SelectAllStyleIn(BaseModel):
    """What an old paper shows about questions with several correct options (F2): the scoring rule, whether the
    number of correct options is given (``points``: one point per correct option), and the evidence from the paper.
    Saved as a suggestion on the course; it applies when the learner confirms the analysis or the suggestion."""

    model_config = ConfigDict(extra="forbid")

    rule: SelectAllRule
    count_display: CountDisplay
    evidence: list[str] = Field(min_length=1, max_length=6)

    @field_validator("evidence")
    @classmethod
    def _short(cls, value: list[str]) -> list[str]:
        if any(not v.strip() or len(v) > 400 for v in value):
            raise ValueError("each line of evidence must have 1-400 characters")
        return value


class TargetProfileIn(BaseModel):
    """Exam profile v2 (ADR-013). The v1 field ``topic_weights`` is refused: every topic must be mapped."""

    model_config = ConfigDict(extra="forbid")

    source_id: uuid.UUID | None = None
    papers: list[ProfilePaperIn] = Field(default_factory=list, max_length=10)
    # Past papers of the course left out on the learner's word; every other past paper must be in papers.
    skipped_papers: list[SkippedPaperIn] = Field(default_factory=list, max_length=40)
    item_types: list[ItemType] = Field(default_factory=list, max_length=12)
    bloom_mix: dict[str, float] = Field(default_factory=dict)
    topics: list[ProfileTopicIn] = Field(default_factory=list, max_length=60)
    example_items: list[str] = Field(default_factory=list, max_length=10)
    unreadable: list[str] = Field(default_factory=list, max_length=20)
    notes: str | None = Field(default=None, max_length=4000)
    model_name: str | None = Field(default=None, max_length=120)
    select_all: SelectAllStyleIn | None = None

    @field_validator("unreadable", "example_items")
    @classmethod
    def _short_lines(cls, value: list[str]) -> list[str]:
        if any(len(v) > 500 for v in value):
            raise ValueError("each line may have at most 500 characters")
        return value


class ExamStyleIn(BaseModel):
    """The course's rule and count display for questions with several correct options (F2). Applies to answers from
    now on; grades already made keep theirs."""

    model_config = ConfigDict(extra="forbid")

    rule: SelectAllRule
    count_display: CountDisplay


class ClosedQuestionPatch(BaseModel):
    """Edit a closed question of a simulation (F2): the options, the correct ones, the count display for this
    question (null = the course's) and its points in this simulation. Earlier answers keep their grades."""

    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=4000)
    options: list[QuizOption] = Field(min_length=2, max_length=8)
    correct_options: list[OptionKey] = Field(min_length=1, max_length=8)
    count_display: CountDisplay | None = None
    points: int = Field(ge=1, le=20)


class ProfileConfirmIn(BaseModel):
    """The learner confirmed this analysis (the latest one) matches the paper."""

    profile_id: uuid.UUID


class DifficultyItem(BaseModel):
    concept_id: uuid.UUID
    difficulty: int = Field(ge=1, le=5)


class DifficultyIn(BaseModel):
    rated_by: Literal["claude", "learner"]
    items: list[DifficultyItem] = Field(min_length=1, max_length=60)


class ConnectorPaceIn(BaseModel):
    """Save the explanation pace the learner asked for (2026-11-26)."""

    pace: ExplanationPace | None = None
    course_id: uuid.UUID | None = Field(default=None, description="this course only; none = the learner's default")


class RetakeIn(BaseModel):
    """Take a submitted simulation again (2026-11-26): every question, or only those without full points."""

    scope: Literal["all", "not_full"] = "all"


class AvailabilityIn(BaseModel):
    weekly_minutes: list[int] | None = Field(default=None, min_length=7, max_length=7)
    day: date | None = None
    minutes: int | None = Field(default=None, ge=0, le=720)
    note: str | None = Field(default=None, max_length=200)
    interest_percent: int | None = Field(default=None, ge=0, le=50)


class StudySettingsIn(BaseModel):
    weekly_minutes: list[int] | None = Field(default=None, min_length=7, max_length=7)
    maintenance_percent: int | None = Field(default=None, ge=0, le=50)
    style_percent: int | None = Field(default=None, ge=0, le=100)
    interest_percent: int | None = Field(default=None, ge=0, le=50)
    learn_first: bool | None = None
    compare_schedules: bool | None = None  # FSRS-6 beside the ladder; only here, never through an assistant


# ---------------------------------------------------------------- exam simulations (quizzes)


class QuizOption(BaseModel):
    key: str = Field(pattern=r"^[A-H]$")
    text: str = Field(min_length=1, max_length=500)


SelectAllRule = Literal["no_penalty", "penalty", "voids"]
CountDisplay = Literal["hidden", "points", "shown"]


class QuizItemIn(BaseModel):
    """``mcq``: one correct option. ``multi`` (F2, 2026-12-05): select all that apply, with ``correct_options``;
    ``count_display`` only to differ from the course's exam style for this question."""

    type: Literal["mcq", "multi", "open"]
    prompt: str = Field(min_length=1, max_length=4000)
    concept_ids: list[uuid.UUID] = Field(min_length=1, max_length=10)
    bloom_level: int = Field(default=3, ge=1, le=6)
    points: int = Field(default=1, ge=1, le=20)
    options: list[QuizOption] = Field(default_factory=list, max_length=8)
    correct_option: str | None = Field(default=None, pattern=r"^[A-H]$")
    correct_options: list[OptionKey] = Field(default_factory=list, max_length=8)
    count_display: CountDisplay | None = None
    expected_points: list[str] = Field(default_factory=list, max_length=12)
    source_refs: list[str] = Field(default_factory=list, max_length=20)
    style: Literal["past_paper", "deeper"] = "past_paper"


class QuizIn(BaseModel):
    course_id: uuid.UUID
    target_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=200)
    time_limit_minutes: int | None = Field(default=None, ge=1, le=300)
    items: list[QuizItemIn] = Field(min_length=1, max_length=30)
    model_name: str | None = Field(default=None, max_length=120)
    mode: Literal["practice", "diagnostic"] = Field(
        default="practice",
        description="practice needs studied concepts; diagnostic is a pre-test that does not affect reviews",
    )


class QuizAnswer(BaseModel):
    question_id: uuid.UUID
    option: str | None = Field(default=None, pattern=r"^[A-H]$")
    options: list[OptionKey] | None = Field(default=None, max_length=8, description="ticked, for multi")
    text: str | None = Field(default=None, max_length=20_000)
    dont_know: bool = False
    guessing: bool = Field(default=False, description="the learner marked a closed answer as a guess")
    unsure: bool = Field(default=False, description="the learner marked an open answer as unsure; graded normally")
    answer_seconds: AnswerSeconds = None


class QuizDraftIn(BaseModel):
    answers: list[QuizAnswer] = Field(default_factory=list, max_length=30)
    # The draft revision this draft was built on (2026-11-29). When it is given and the saved draft has changed
    # since (another tab, the assistant's form, a page shown from an older copy), the save is refused with
    # 409 draft_changed and the current draft, so a client never overwrites answers it has not seen.
    base_revision: int | None = Field(default=None, ge=0)


class QuizSubmitIn(BaseModel):
    client_request_id: uuid.UUID
    answers: list[QuizAnswer] = Field(default_factory=list, max_length=30)


class AssessmentBatchItem(ConnectorAssessmentIn):
    attempt_id: uuid.UUID


class AssessmentBatchIn(BaseModel):
    items: list[AssessmentBatchItem] = Field(min_length=1, max_length=30)


# ---------------------------------------------------------------- learning first


class LearningSummaryIn(BaseModel):
    course_id: uuid.UUID
    concept_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(default="", max_length=200_000, description="The learner's own summary, exactly as typed")
    client_request_id: uuid.UUID


class ChatNoteIn(BaseModel):
    """A note or summary from an assistant chat, saved only after the learner confirmed it (ADR-011)."""

    course_id: uuid.UUID
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(
        min_length=1,
        max_length=200_000,
        description="Exactly as the learner wrote it in the chat, or a word-for-word transcription of their photo "
        "(unreadable words as [?]), with the learner's corrections",
    )
    concept_ids: list[uuid.UUID] = Field(
        default_factory=list,
        max_length=20,
        description="Only for the summary of a learning chunk: these become studied",
    )
    transcribed_from_photo: bool = False
    client_request_id: uuid.UUID


class ExplanationVersionIn(BaseModel):
    """A new Concept-to-Clarity version (ADR-010): the learner's own text, saved exactly. With ``from_attempt_id`` the
    exact text of that exam answer is used instead (``text`` is ignored)."""

    text: str = Field(default="", max_length=20_000, description="The learner's own explanation, exactly as typed")
    source: Literal["learner", "discuss"] = "learner"
    from_attempt_id: uuid.UUID | None = None
    client_request_id: uuid.UUID


class ExplanationFeedbackIn(BaseModel):
    """An assistant's feedback on one C2C version: never a grade, never a rewrite of the learner's text."""

    correct: list[str] = Field(default_factory=list, max_length=10, description="What the explanation gets right")
    missing: list[str] = Field(default_factory=list, max_length=10, description="Important points it leaves out")
    wrong: list[str] = Field(default_factory=list, max_length=10, description="What it gets wrong")
    evidence_refs: list[str] = Field(default_factory=list, max_length=20, description="Section IDs you read")
    feedback: str = Field(min_length=1, max_length=3000, description="Short feedback in the learner's language")
    model_name: str | None = Field(default=None, max_length=120)

    @field_validator("correct", "missing", "wrong")
    @classmethod
    def _short_items(cls, items: list[str]) -> list[str]:
        cleaned = [i.strip() for i in items if i.strip()]
        if any(len(i) > 500 for i in cleaned):
            raise ValueError("each point can be up to 500 characters")
        return cleaned


class KnownConceptsIn(BaseModel):
    concept_ids: list[uuid.UUID] = Field(min_length=1, max_length=60)
    reason: str = Field(min_length=1, max_length=500, description="What the learner said, e.g. covered in lectures")


# ---------------------------------------------------------------- Pomodoro focus time


class FocusSessionPatch(BaseModel):
    """The course a focus block counted for, set afterwards (null = no course)."""

    course_id: uuid.UUID | None


class FocusSessionIn(BaseModel):
    client_session_id: uuid.UUID
    course_id: uuid.UUID | None = None
    started_at: datetime
    ended_at: datetime
    planned_minutes: int = Field(ge=1, le=240)
    focused_seconds: int = Field(ge=60, le=14_400, description="Time in focus, pauses excluded")
    completed: bool = Field(description="False when the learner stopped the block early")


MAX_PHASE_MS = 180 * 60_000


class FocusTimerLengths(BaseModel):
    """The lengths every device of the learner uses (minutes) and whether the next phase starts by itself."""

    model_config = ConfigDict(extra="forbid")

    focus: int = Field(ge=1, le=180)
    short: int = Field(ge=1, le=60)
    long: int = Field(ge=1, le=90)
    rounds: int = Field(ge=1, le=12)
    auto_start: bool


class FocusTimerState(BaseModel):
    """The shared Focus timer. Times are the server's epoch milliseconds (each device converts with its own clock
    offset); durations are milliseconds."""

    model_config = ConfigDict(extra="forbid")

    phase: Literal["focus", "short", "long"]
    round: int = Field(ge=1, le=12)
    status: Literal["idle", "running", "paused"]
    total_ms: int = Field(ge=0, le=MAX_PHASE_MS)
    remaining_ms: int = Field(ge=0, le=MAX_PHASE_MS)
    ends_at: int | None = Field(default=None, ge=0)
    block_id: uuid.UUID | None = None
    block_started_at: int | None = Field(default=None, ge=0)
    focused_ms: int = Field(ge=0, le=14_400_000)
    running_since: int | None = Field(default=None, ge=0)
    paused_at: int | None = Field(default=None, ge=0)
    course_id: uuid.UUID | None = None
    lengths: FocusTimerLengths


class ConnectorFocusTimerIn(BaseModel):
    """An assistant starting, pausing, resuming or stopping the shared timer (2026-12-06). ``course_id`` only
    with start: the block counts for that course."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["start", "pause", "resume", "stop"]
    course_id: uuid.UUID | None = None


class FocusTimerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_revision: int = Field(ge=0, description="The change number this device last saw (0: none yet)")
    state: FocusTimerState


# ---------------------------------------------------------------- cheat sheets (2026-11-28)


class CheatSheetIncludeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key_points: bool = True
    notes: bool = True
    mistakes: bool = False
    review_first: bool = False
    refs: bool = True


class CheatSheetOptionsIn(BaseModel):
    """The learner's choices for one cheat sheet. ``length``: none (no limit), one (one sheet) or max (at most
    ``max_sheets``). A sheet is one side of A4 unless ``both_sides``."""

    model_config = ConfigDict(extra="forbid")

    length: Literal["none", "one", "max"] = "none"
    max_sheets: int = Field(default=2, ge=1, le=20)
    both_sides: bool = False
    columns: int = Field(default=2, ge=1, le=3)
    include: CheatSheetIncludeIn = Field(default_factory=CheatSheetIncludeIn)


class CheatSheetItemIn(BaseModel):
    """One line written by the assistant. point/formula: from the material, with the section IDs it comes from
    (at least one, of this course). note: something from the learner's own note that the material does not have,
    with the note's ID. Plain text; a formula in LaTeX (it is drawn, never run)."""

    model_config = ConfigDict(extra="forbid")

    concept_id: uuid.UUID
    kind: Literal["point", "formula", "note"]
    text: str = Field(min_length=1, max_length=400, description="Short, in the language of the material")
    formula: str | None = Field(default=None, max_length=300, description="LaTeX, for kind formula")
    evidence_refs: list[str] = Field(default_factory=list, max_length=6, description="Section IDs (point, formula)")
    note_id: uuid.UUID | None = Field(default=None, description="The note it comes from (kind note)")

    @field_validator("text", "formula")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return v.strip() if isinstance(v, str) else v


class CheatSheetWriteIn(BaseModel):
    """Lines for the cheat sheet of one exam. For every concept named here, the assistant's earlier lines are
    replaced (kept in the history); lines the learner pinned or edited stay."""

    model_config = ConfigDict(extra="forbid")

    items: list[CheatSheetItemIn] = Field(min_length=1, max_length=120)
    model_name: str | None = Field(default=None, max_length=120)


class CheatSheetItemPatchIn(BaseModel):
    """The learner's change to one line: pin, hide, edit for this sheet only (null edited_text goes back to the
    original), or remove (soft delete, kept in the history)."""

    model_config = ConfigDict(extra="forbid")

    pinned: bool | None = None
    hidden: bool | None = None
    edited_text: str | None = Field(default=None, max_length=600)
    revert_edit: bool = False
    removed: bool | None = None


# ---------------------------------------------------------------- facts (ADR-015, 2026-11-29)


class FactSideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=500)
    answer: str = Field(min_length=1, max_length=200)
    accepted: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default_factory=list, max_length=10)


class FactIn(FactSideIn):
    group: str | None = Field(default=None, max_length=80)
    concept_id: uuid.UUID | None = None
    source_refs: list[str] = Field(default_factory=list, max_length=10)
    reverse: FactSideIn | None = Field(default=None, description="The same fact asked the other way round")


class FactsIn(BaseModel):
    """The learner's own facts (Course › Facts › Add a fact)."""

    model_config = ConfigDict(extra="forbid")
    facts: list[FactIn] = Field(min_length=1, max_length=40)


class ConnectorFactsIn(FactsIn):
    course_id: uuid.UUID
    model_name: str | None = Field(default=None, max_length=120)


class FactPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str | None = Field(default=None, min_length=1, max_length=500)
    answer: str | None = Field(default=None, min_length=1, max_length=200)
    accepted: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(default=None, max_length=10)
    group: str | None = Field(default=None, max_length=80)


class FactAnswerIn(BaseModel):
    """Saved as written before it is checked. ``shown``: the learner chose Show answer instead of typing."""

    model_config = ConfigDict(extra="forbid")
    client_request_id: uuid.UUID
    mode: Literal["typed", "shown"]
    text: str = Field(default="", max_length=300)
    answer_seconds: int | None = Field(default=None, ge=1, le=3600)


class FactDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["right", "wrong"]


class ConnectorFactAnswerIn(BaseModel):
    """A fact answered in the chat (2026-12-06): the learner's words as they wrote them, or ``shown`` when they asked
    for the answer instead. Checked like a typed answer, without a model."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="", max_length=300)
    shown: bool = False


class FactsPaceIn(BaseModel):
    """New facts a day (1-200, or ``no_limit``); ``boost_per_day`` with ``boost_until`` only when the learner accepted
    more until an exam. Leaving both boost fields out keeps an accepted boost as it is."""

    model_config = ConfigDict(extra="forbid")
    per_day: int | None = Field(default=None, ge=1, le=200)
    no_limit: bool = False
    boost_per_day: int | None = Field(default=None, ge=1, le=200)
    boost_until: date | None = None


class AnkiImportIn(BaseModel):
    """Import a staged Anki deck (F1): into one course (``course_id``), per sub-deck (``decks``: sub-deck name ->
    course), or as an update of the deck imported before (``update``)."""

    course_id: uuid.UUID | None = None
    decks: dict[Annotated[str, StringConstraints(min_length=1, max_length=300)], uuid.UUID] | None = Field(
        default=None, max_length=200
    )
    reverse: bool = False
    history: bool = False
    update: bool = False
    # Sub-decks not to import (2026-12-06), with ``decks`` for the others.
    leave_out: list[Annotated[str, StringConstraints(min_length=1, max_length=300)]] = Field(
        default_factory=list, max_length=200
    )


# ---------------------------------------------------------------- assistant: course, study, files (2026-12-06)


class ConnectorCourseUpdateIn(BaseModel):
    """What an assistant may change in a course on the learner's request: only the fields sent change (``null``
    clears the description or colour). Archiving and deleting stay in the app."""

    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    color: CourseColor | None = None
    long_term_retention: bool | None = None
    facts_pace: FactsPaceIn | None = None
    exam_style: ExamStyleIn | None = None


class ConnectorStudyOptionsIn(BaseModel):
    """The study mix an assistant may set on the learner's request (minutes a day go through availability)."""

    model_config = ConfigDict(extra="forbid")
    maintenance_percent: int | None = Field(default=None, ge=0, le=50)
    style_percent: int | None = Field(default=None, ge=0, le=100)
    learn_first: bool | None = None


class ConnectorCheatSheetIncludeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key_points: bool | None = None
    notes: bool | None = None
    mistakes: bool | None = None
    review_first: bool | None = None
    refs: bool | None = None


class ConnectorCheatSheetOptionsIn(BaseModel):
    """Cheat-sheet options from an assistant: only what is sent changes; the rest stays as the learner set it."""

    model_config = ConfigDict(extra="forbid")
    length: Literal["none", "one", "max"] | None = None
    max_sheets: int | None = Field(default=None, ge=1, le=20)
    both_sides: bool | None = None
    columns: int | None = Field(default=None, ge=1, le=3)
    include: ConnectorCheatSheetIncludeIn | None = None


class ConnectorSourceUpdateIn(BaseModel):
    """Process a file again, or link (unlink) a subtitles or text file as an audio file's transcript."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["reprocess", "link_transcript", "unlink_transcript"]
    transcript_source_id: uuid.UUID | None = None


# ---------------------------------------------------------------- changes an assistant proposes (2026-12-06)

ProposalKind = Literal[
    "archive_files",
    "unarchive_files",
    "move_files",
    "archive_folder",
    "unarchive_folder",
    "archive_course",
    "unarchive_course",
    "delete_course",
    "restore_course",
    "delete_exam",
    "restore_exam",
    "merge_exams",
    "delete_facts",
    "restore_facts",
    "archive_group",
    "unarchive_group",
]


class ProposalIn(BaseModel):
    """An archive, move, delete, merge or restore for the learner to confirm. ``ids``: files, facts (up to 50), or one
    folder, course, exam or group (a semester, faculty, ... with its courses; 2026-12-21). ``folder`` (a path, made
    when confirmed) or ``folder_id`` for a move; ``into_id`` (the exam to keep) for a merge."""

    model_config = ConfigDict(extra="forbid")
    kind: ProposalKind
    ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    folder: str | None = Field(default=None, max_length=600)
    folder_id: uuid.UUID | None = None
    into_id: uuid.UUID | None = None
    model_name: str | None = Field(default=None, max_length=120)


class ProposalConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_title: str | None = Field(default=None, max_length=200)
