"""Closed questions with several correct options ("select all that apply", F2, agreed 2026-12-05).

Deterministic: the score depends only on the answer key, the options ticked and the course's rule at the time of the
answer. Each grade keeps the rule and the count display it was made with (``rubric_scores``); changing either later
never regrades.

Rules (N = correct options, k = correct ones ticked, w = wrong ones ticked, t = all ticked):

* ``no_penalty``: k / N while t <= N; each tick beyond N costs one: max(0, (k - (t - N)) / N).
* ``penalty``: max(0, (k - w) / N).
* ``voids``: 0 when w > 0, else k / N (a missing correct option still gives partial credit).

Nothing ticked is 0 under every rule. Score to grade: 1 -> Solid (Partial in a review, like a single choice),
>= 0.5 -> Partial, > 0 -> Fragile, 0 -> No evidence. Simulation points are the item's points x the score.

Count display (whether the learner is told how many options are correct):

* ``hidden``: each question's points appear only after it is answered, so they do not give the number away.
* ``points``: points shown as on the paper, one per correct option; the learner works out the number.
* ``shown``: "Select N" above the options.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

Rule = Literal["no_penalty", "penalty", "voids"]
CountDisplay = Literal["hidden", "points", "shown"]
RULES: tuple[Rule, ...] = ("no_penalty", "penalty", "voids")
COUNT_DISPLAYS: tuple[CountDisplay, ...] = ("hidden", "points", "shown")
DEFAULT_RULE: Rule = "no_penalty"
DEFAULT_COUNT: CountDisplay = "hidden"
RUBRIC = "select-all-key-v1"
REVIEW_RUBRIC = "select-all-review-v1"

RULE_LABEL = {"no_penalty": "No penalty", "penalty": "Wrong ticks subtract", "voids": "A wrong tick voids"}
COUNT_LABEL = {"hidden": "count hidden", "points": "count via points", "shown": "count shown"}


def score(rule: str, correct: Iterable[str], ticked: Iterable[str]) -> float:
    right = set(correct)
    chosen = set(ticked)
    n = len(right)
    if n == 0 or not chosen:
        return 0.0
    k = len(chosen & right)
    w = len(chosen - right)
    if rule == "penalty":
        return max(0.0, (k - w) / n)
    if rule == "voids":
        return 0.0 if w else k / n
    t = len(chosen)
    return k / n if t <= n else max(0.0, (k - (t - n)) / n)


def grade(value: float, *, review: bool = False) -> int:
    """0-4 from the score. In a review a full score counts as Partial: recognition is easier than recall."""
    if value >= 0.999:
        return 2 if review else 3
    if value >= 0.5:
        return 2
    if value > 0:
        return 1
    return 0


def scores_record(rule: str, count: str, correct: list[str], ticked: list[str]) -> dict[str, object]:
    """What a grade keeps (Assessment.rubric_scores): the rule, the count display and the tally at the time."""
    right = set(correct)
    chosen = set(ticked)
    return {
        "kind": "select_all",
        "rule": rule,
        "count_display": count,
        "score": round(score(rule, correct, ticked), 4),
        "correct_options": sorted(right),
        "ticked": sorted(chosen),
        "right": len(chosen & right),
        "wrong": len(chosen - right),
    }


def feedback(rule: str, count: str, correct: list[str], ticked: list[str], keys: dict[str, str]) -> str:
    value = score(rule, correct, ticked)
    right = set(correct)
    chosen = set(ticked)
    shown = "; ".join(f"{k}) {keys.get(k, '')}".strip() for k in sorted(right))
    return (
        f"{RULE_LABEL.get(rule, rule)}, {COUNT_LABEL.get(count, count)}: {len(chosen & right)} right, "
        f"{len(chosen - right)} wrong of {len(right)} correct -> {round(value * 100)} %. Correct: {shown}."
    )
