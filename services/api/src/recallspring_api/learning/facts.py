"""Facts: things to learn by heart (ADR-015, 2026-11-29). Pure and deterministic: no I/O and no model calls.

- **Checking an answer** (``facts-check-v1``) needs no model. Case, spaces and punctuation do not count; any accepted
  answer counts; numbers must be exact; an answer of several parts may come in any order. One letter off in an answer
  of 6 letters or more, or only missing diacritics (č, š, ž, ć, đ …), is *close*: the learner decides, never the app.
- **When a fact comes back** (``rs-facts-fsrs6-v1``): FSRS-6 (py-fsrs, default parameters, desired retention 0.90, no
  fuzz, no learning steps) replays the fact's counted answers: the first decided answer of each local day, a pass
  (Good) or a miss (Again). Tries later the same day help the learner, never the date.
- **Before an exam:** a fact due after the day before the exam whose expected recall on the exam morning is under the
  exam's target comes back the day before the exam; a fact missed in the last 7 days comes back every day until it
  was recalled on 3 separate days since (successive relearning).
- **Learning or recalled (2026-11-30):** a fact is *recalled* when its first try of a day after the day it was learnt
  (or after its last miss) was right; until then it is *learning*, also when it was right on the day it was learnt.
  Only the word: the dates are the same.
- **New facts a day:** 15 by default, 1-200 or no limit per course (2026-11-30). When the number is too few for every
  new fact to come up on at least 3 days before the exam, :func:`pace` says how many a day would be enough; the learner
  decides.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fsrs import Card, Rating, Scheduler, State

CHECK_VERSION = "facts-check-v1"
POLICY_VERSION = "rs-facts-fsrs6-v1"
DESIRED_RETENTION = 0.90
MAXIMUM_INTERVAL = 365
NEW_PER_DAY = 15
MAX_PER_DAY = 200  # or no limit (None)
ROUND_SIZE = 30
RELEARN_WINDOW_DAYS = 7
RELEARN_DAYS = 3  # recalled on this many separate days after a miss in the last week
MIN_DAYS_BEFORE_EXAM = 3  # every fact should come up on at least this many days before the exam
INTRO_LEAD_DAYS = 4  # introduced at the latest this many days before the exam to come up on 3 days

SCHEDULER = Scheduler(
    learning_steps=(),
    relearning_steps=(),
    enable_fuzzing=False,
    desired_retention=DESIRED_RETENTION,
    maximum_interval=MAXIMUM_INTERVAL,
)

Result = Literal["right", "wrong", "close"]

_DIACRITIC_FREE = str.maketrans({"đ": "d", "Đ": "D", "ß": "ss", "ł": "l", "Ł": "L", "ø": "o", "Ø": "O"})


# --------------------------------------------------------------------------- checking


def _parts(text: str) -> list[str]:
    """Lower-case words and numbers of an answer: case, spaces and punctuation do not count."""
    norm = unicodedata.normalize("NFKC", text).casefold()
    return [p for p in re.split(r"[^\w]+", norm) if p and p != "_"]


def _plain(text: str) -> str:
    """Without diacritics (č → c, đ → d)."""
    decomposed = unicodedata.normalize("NFKD", text.translate(_DIACRITIC_FREE))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _one_edit(a: str, b: str) -> bool:
    """True when ``a`` and ``b`` differ by exactly one insertion, deletion, substitution or swap of neighbours."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(short) and short[i] == long_[i]:
        i += 1
    return short[i:] == long_[i + 1 :]


def _matches(given: list[str], expected: list[str]) -> bool:
    return given == expected or (len(expected) > 1 and sorted(given) == sorted(expected))


def check(written: str, answers: Sequence[str]) -> Result:
    """Right, wrong or close, against the answer and its accepted variants (``answers``, the first is the answer)."""
    given = _parts(written)
    if not given:
        return "wrong"
    options = [p for p in (_parts(a) for a in answers) if p]
    if any(_matches(given, exp) for exp in options):
        return "right"
    has_digit = any(ch.isdigit() for ch in "".join(given))
    for exp in options:
        if has_digit or any(ch.isdigit() for ch in "".join(exp)):
            continue  # numbers must be exact
        if _matches([_plain(p) for p in given], [_plain(p) for p in exp]):
            return "close"  # only diacritics differ
        joined_given, joined_exp = " ".join(given), " ".join(exp)
        if len(joined_exp.replace(" ", "")) >= 6 and _one_edit(joined_given, joined_exp):
            return "close"
    return "wrong"


# --------------------------------------------------------------------------- scheduling


@dataclass(frozen=True)
class FactReview:
    """A counted answer: the first decided answer of a local day."""

    day: date
    passed: bool


@dataclass(frozen=True)
class FactSchedule:
    state: Literal["new", "learning", "recalled"]
    due: date | None  # None while the fact is new
    stability: float | None
    difficulty: float | None
    last_day: date | None
    reviews: int
    lapses: int


def _midnight(day: date) -> datetime:
    """A local date as FSRS sees it: UTC midnight, so elapsed time is whole calendar days."""
    return datetime.combine(day, time(0), UTC)


def first_per_day(answers: Iterable[tuple[datetime, date, bool]]) -> list[FactReview]:
    """The first decided answer of each local day, in date order. ``answers`` are (when, local date, passed)."""
    by_day: dict[date, bool] = {}
    for _, day, passed in sorted(answers, key=lambda a: a[0]):
        by_day.setdefault(day, passed)
    return [FactReview(day=d, passed=by_day[d]) for d in sorted(by_day)]


def replay(reviews: Sequence[FactReview]) -> FactSchedule:
    """FSRS-6 over a fact's counted answers. Deterministic: the same answers always give the same dates."""
    if not reviews:
        return FactSchedule(state="new", due=None, stability=None, difficulty=None, last_day=None, reviews=0, lapses=0)
    card = Card(card_id=1)
    lapses = 0
    for r in reviews:
        card, _ = SCHEDULER.review_card(
            card, Rating.Good if r.passed else Rating.Again, review_datetime=_midnight(r.day)
        )
        lapses += 0 if r.passed else 1
    last = reviews[-1]
    due = card.due.astimezone(UTC).date()
    if due <= last.day:
        due = last.day + timedelta(days=1)
    return FactSchedule(
        # right on a later day than the first (one counted answer a day): the day it was learnt does not count
        state="recalled" if last.passed and len(reviews) > 1 else "learning",
        due=due,
        stability=float(card.stability) if card.stability is not None else None,
        difficulty=float(card.difficulty) if card.difficulty is not None else None,
        last_day=last.day,
        reviews=len(reviews),
        lapses=lapses,
    )


def recall_on(schedule: FactSchedule, day: date) -> float | None:
    """FSRS's expected recall on the morning of ``day``: an estimate, never a measure of knowing."""
    if schedule.stability is None or schedule.difficulty is None or schedule.last_day is None:
        return None
    card = Card(
        card_id=1,
        state=State.Review,
        stability=schedule.stability,
        difficulty=schedule.difficulty,
        due=_midnight(day),
        last_review=_midnight(schedule.last_day),
    )
    return float(SCHEDULER.get_card_retrievability(card, _midnight(day)))


@dataclass(frozen=True)
class Exam:
    day: date
    target: float  # expected recall wanted on the exam morning


def due_with_exam(
    schedule: FactSchedule, reviews: Sequence[FactReview], exam: Exam | None, today: date
) -> tuple[date | None, str]:
    """The day a fact is due, with the exam taken into account, and why: ``fsrs``, ``exam_cap`` or ``relearn``."""
    if schedule.due is None:
        return None, "new"
    due, reason = schedule.due, "fsrs"
    if exam is None or exam.day <= today:
        return due, reason
    before = exam.day - timedelta(days=1)
    # successive relearning: a miss in the last week before the exam brings the fact back every day until it was
    # recalled on RELEARN_DAYS separate days since
    window_start = exam.day - timedelta(days=RELEARN_WINDOW_DAYS)
    misses = [r.day for r in reviews if not r.passed and r.day >= window_start]
    if misses:
        since = [r for r in reviews if r.passed and r.day > misses[-1]]
        if len(since) < RELEARN_DAYS and schedule.last_day is not None:
            nxt = schedule.last_day + timedelta(days=1)
            if nxt < due and nxt < exam.day:
                return nxt, "relearn"
    if due > before:
        r = recall_on(schedule, exam.day)
        if r is not None and r < exam.target and schedule.last_day is not None and before > schedule.last_day:
            return before, "exam_cap"
    return due, reason


@dataclass(frozen=True)
class Pace:
    per_day: int | None  # what is set now; None = no limit
    new_left: int
    enough: bool
    suggested: int | None  # how many a day would be enough, when the current pace is not
    until: date | None  # the exam the suggestion is for


def pace(new_left: int, per_day: int | None, exam: Exam | None, today: date) -> Pace:
    """Whether ``per_day`` new facts a day is enough for each to come up on 3 days before the exam (no limit always
    is: every new fact can come today)."""
    if per_day is None or exam is None or new_left == 0 or exam.day <= today:
        return Pace(per_day=per_day, new_left=new_left, enough=True, suggested=None, until=None)
    last_intro = exam.day - timedelta(days=INTRO_LEAD_DAYS)
    days = (last_intro - today).days + 1
    if days <= 0:
        return Pace(per_day=per_day, new_left=new_left, enough=False, suggested=None, until=exam.day)
    needed = math.ceil(new_left / days)
    if needed <= per_day:
        return Pace(per_day=per_day, new_left=new_left, enough=True, suggested=None, until=None)
    suggested = min(MAX_PER_DAY, 5 * math.ceil(needed / 5))
    return Pace(per_day=per_day, new_left=new_left, enough=False, suggested=suggested, until=exam.day)
