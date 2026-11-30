# ADR-015 — Facts: things to learn by heart, checked without a model and scheduled by FSRS-6

Status: accepted 2026-11-29 (design and screens approved). Backend in migration 0050; the web screens follow.
Builds on ADR-014 (exam targets, FSRS-6 research, successive relearning) and keeps ADR-003's rule that a schedule is a
replay of stored evidence.

## Context

Concepts are learned with open answers graded against the material (ADR-003, ADR-014). Some of every course is
different: ports, abbreviations, definitions, dates, formulas, terms. They are short, have one right answer and are
best learned by heart. Writing them as open questions costs a model call per answer and a grade that says little.
Flashcard schedulers (FSRS) were built and benchmarked for exactly this kind of item: binary recall of short
answers (see ADR-014, Key sources).

Decisions of 2026-11-29:

1. The learner **types** the answer; **Show answer** is always there too. Typed answers are checked without a model.
2. The **assistant creates facts** from the material (a must); the learner can add one in a very simple form.
3. Facts are a **separate block**, not concepts: they never affect concept mastery, readiness grades or the Bloom
   ramp.
4. **More reviews before an exam**, as for concepts (ADR-014), and FSRS-6 for real (not in shadow).
5. A fact can be asked **both ways**; **15 new a day** by default; a new fact is **shown first, then asked**.

## Decision

### 1. What a fact is

`facts`: a question (≤ 500 characters) with one answer (≤ 200) and up to 10 other accepted answers, in a course,
optionally in a group ("Ports") and linked to a concept, with the sections it comes from (`source_refs`, checked to be
sections of the course) and its provenance (`learner`, or the assistant and model as for questions). `pair_id` links
the two directions of a fact asked both ways. A question the course already has (compared without case, spaces and
punctuation) is skipped, so an assistant can send a batch twice. Removing a fact is a soft delete, restorable for 30
days (Recently deleted); its answers stay. A deleted course hides its facts with it and brings them back.

### 2. Checking a typed answer (`facts-check-v1`, no model)

- Unicode NFKC, case folding, and only words and numbers count: `ssh.` = `SSH`, `TCP 443` = `443/TCP`.
- Any accepted answer counts. An answer of several parts may come in any order.
- **Numbers must be exact**: `433` for `443` is wrong, never close.
- **Close**, and the learner decides (Count as right / Not this time), when only diacritics differ (`sifriranje` for
  `šifriranje`) or when one letter is off (inserted, missing, changed or two neighbours swapped) in an answer of 6
  letters or more. RecallSpring never decides a close answer itself.
- Everything else is wrong. The learner sees the answer and what they wrote; a fact that needs more than this check
  belongs in a question instead.

Fuzzy matching was weighed: it accepts more real typos, but in short terms it also accepts a different term
(`SSH` / `SHH`). One edit on long answers only, with the learner deciding, keeps the check predictable.

### 3. When a fact comes back (`rs-facts-fsrs6-v1`)

- Every answer is saved as written **before** it is checked (`fact_answers`), with the check version, the result
  and the learner's decision.
- The **first decided answer of each local day** counts: a pass is Good, a miss (or Didn't know) is Again. Tries
  later the same day help the learner, never the date. Hard and Easy are not offered: only Again is a failure in
  FSRS (ADR-014), and asking for four ratings slows a round down.
- The schedule is a **replay** of the counted answers through py-fsrs 6 (default parameters, desired retention 0.90,
  maximum interval 365 days, no fuzz, no learning or relearning steps, each answer at UTC midnight of its local
  date). The same answers always give the same dates; the cached columns on `facts` are rebuilt on every counted
  answer. A fact is due at least one day after its last counted answer.
- Personal parameters are not optimised; ADR-014 §6 applies here too (not before 512 day-separated reviews).

### 4. Before an exam

The course's next upcoming target sets the exam day and its target T (ADR-014: `exam_only` 0.95, `long_term` 0.90, or
the learner's choice).

- **Cap:** a fact due after the day before the exam whose expected recall on the exam morning is under T comes back
  the day before the exam.
- **Successive relearning:** a fact missed in the 7 days before the exam comes back every day until it was recalled
  on 3 separate days since the miss (Rawson & Dunlosky 2011).
- **Pace:** every new fact should come up on at least 3 days before the exam, so it must be introduced at least 4 days
  before. When 15 a day is too few for that, RecallSpring suggests a number (rounded up to a multiple of 5) until the
  exam. **The learner decides**; nothing changes unasked. After the exam day the boost ends by itself.

### 5. A round

Review shows a Facts line per course (due, new, about how long). A round has at most 30 facts: those due (the most
overdue first), then new ones up to today's limit, in the order they were added. The two directions of a fact are
never asked on the same day. A new fact is shown with its answer and sources first, then asked.

### 6. The assistant

`create_facts` (up to 40 a call, with `reverse` for both ways and `source_refs`) and `get_facts` (state and pace) on
the connector. The assistant writes facts only from the material it read; RecallSpring checks and schedules them
itself, so a round needs no model call and no assistant.

## What RecallSpring does not claim

FSRS's expected recall is an estimate for scheduling, not a measure of what the learner knows. Facts recalled are
not a grade, do not raise concept mastery and are not shown as exam readiness.

## Rollout

1. Migration 0050 (additive: two tables, three course columns; downgrade drops them — take a backup first), the
   check, the replay, the owner and connector API, the MCP tools, tests. Export: `<course>/facts.csv` with answers.
2. Web: Review › Facts line and round page, the course's Facts tab with Add a fact, the pace offer on the exam card,
   Recently deleted.

## Amendment (2026-11-30)

- **Learning until a later day:** a fact right only on the day it was learnt is *learning*; it becomes *recalled*
  when its first try of a later day is right (with one counted answer a day: the last counted answer passed and there
  are at least two). Only the word changes: the replay and its dates are the same. Migration 0053 sets existing
  recalled facts with one counted answer to learning.
- **New facts a day:** each course has the learner's own number, 1–200 (15 by default), or **no limit** (`NULL`):
  every new fact can come the same day. The exam offer works on top of a number until the exam (suggestions up to
  200); with no limit there is nothing to offer. Changing the number keeps an accepted offer. A round still holds at
  most 30 facts; when more are left for today the round page offers **Another round**.

## Consequences

- A round costs no model calls and works offline from the assistant.
- Typing is slower than flipping a card; Show answer keeps the quick path, and its decision is the learner's.
- A strict check marks some right answers wrong; accepted answers and the learner's decision on close answers are
  the remedy, and fixing a fact (PATCH) keeps its schedule.
- History gets one line per batch of facts added, not one per answer; `fact_answers` is the record of answers.
