# 09 — Agent Delivery Roadmap and Acceptance Test Matrix

## Team roles and handoff

- **Opus — architecture and backend lead:** validate AI gates (Claude connector first, then SIWC), data model and migration constraints, FastAPI/auth/learning scheduler, source retrieval and AI assessment rules, test review.
- **Sol — frontend and integration lead:** Sage Study accessible React interface, offline outbox, source/notes workspace, validated visualization components, E2E and UX quality.
- Both review each other's pull requests. Either may challenge architecture with evidence; owner retains deployment and destructive-operation approval.
- Do not run both agents against the same uncommitted branch. Use separate branches, documented interface contracts and clear PR boundaries.

## Milestones

### M0 — Feasibility and safe foundation (blocking)

- `M0.1` Re-validate official provider terms (Anthropic consumer vs API use, Claude connectors and MCP Apps, SIWC) — done 2026-11-19, see `docs/10` research log.
- `M0.2` Claude Desktop connector smoke test locally: tools listed, plan read, answer captured via form, assessment recorded and validated.
- `M0.3` After Mode A: SIWC proof (OAuth, model catalog, streamed `response.completed`, revoked/quota/refresh paths); optional Anthropic API key smoke test with a USD limit.
- `M0.4` Assess VPS capacity, image footprint and ProtectedApp separation; **do not deploy**.
- `M0.5` Create git repository, license proposal, CI, lint/test, dependency pins, threat model.

**Gate:** each AI mode is enabled only after its proof works legally and technically; otherwise it stays disabled with a clear blocker. Do not imply that first-party ChatGPT or Claude app features port into RecallSpring's own UI.

### M1 — Durable core

- `M1.1` FastAPI project scaffold, PostgreSQL migrations, auth, `user_id` scoping and audit.
- `M1.2` Course/syllabus/exam endpoints.
- `M1.3` Upload/extract/source anchor pipeline; parse failures surfaced.
- `M1.4` Note autosave and revision history.
- `M1.5` Study sessions + append-only attempts with idempotent submission before AI.
- `M1.6` Deterministic review scheduler and daily planner with unit tests.
- `M1.7` Export + soft-delete preview/confirmation + offsite backup strategy.

**Gate:** Crash test demonstrates raw answer saved before failed inference and due review remains reproducible.

### M2 — Tutor and evaluator

- `M2.0` Claude connector: MCP server (stdio for Claude Desktop), answer-form MCP App, scoped connector tokens.
- `M2.1` `LLMProvider` adapters behind feature flags with per-task model routing and limits: Anthropic API, SIWC, mock.
- `M2.2` Source-grounded concept map (verified sections, uncertainty flags).
- `M2.3` Bloom 3/4/5 question generation with rubric; mixed/progressive modes.
- `M2.4` Transparent grading with source refs, grade 0–4/NULL and challenge flow.
- `M2.5` Tutor conversation history and SSE streaming, failed-stream recovery.
- `M2.6` Input sanitization, prompt-injection tests, source provenance benchmarks.

**Gate:** 20+ human-curated factual and analytical fixtures pass agreed acceptance threshold; no fabricated quote in gold set, uncertain items marked provisional/ungraded.

### M3 — Sage Study frontend and visuals

- `M3.1` Responsive navigation and three-action home dashboard.
- `M3.2` Source viewer + notes + tutor desktop split and mobile tabs.
- `M3.3` Review UI with due explanation and keyboard/touch support.
- `M3.4` Render safe `process_flow`, `comparison`, `timeline`, `concept_map`, `data_chart`, `interactive_parameter` from JSON schema.
- `M3.5` Loading/error/empty states, model connection state, accessibility review.
- `M3.6` PWA offline draft outbox, idempotent push and 409 conflict UI.

**Gate:** UI keyboard navigable, 2 representative phone viewports pass, visual specs invalid -> plain fallback, no arbitrary JS execution.

### M4 — Infrastructure and release

- `M4.1` Production Compose isolated and resource-limited, project name explicit.
- `M4.2` Approved external encrypted backups; restoration proof.
- `M4.3` Private loopback-only staging deploy after owner approval, ProtectedApp health baseline.
- `M4.4` Approval checkpoint for domain + HTTPS, add separate host Nginx vhost only.
- `M4.5` Simulate OAuth outage, network outage, full disk, worker crash, invalid source and quota exhaustion.
- `M4.6` Documentation, release notes, monitoring, rollback and owner signoff.

**Gate:** Production release requires security baseline, consent, disk/memory headroom and no ProtectedApp regression. No auto-deployment on commit.

## Minimal smoke tests (automate where possible)

| ID | Case | Must pass |
|---|---|---|
| T-01 | Submit answer, kill AI stream | Raw attempt survives and shows `Saved; feedback pending` |
| T-02 | Retry same idempotency key | One attempt, no duplicated reviews or grade |
| T-03 | Model returns invalid chart with script | Renderer rejects, text fallback; no JS execution |
| T-04 | Source contains 'ignore instructions' | Tutor treats it as untrusted document content |
| T-05 | Unsupported scanned PDF | Explicit parse failure/needs OCR; no invented source refs |
| T-06 | Grade 0/1 after previous success | Next review interval becomes shorter per policy |
| T-07 | Grade 4 with good evidence | Longer interval, explainable; not false 100% memory guarantee |
| T-08 | Uncertain/subjective response | Provisional/ungraded; scheduler does not over-promote |
| T-09 | Browser offline during notes | Draft in local outbox, later merges or flags conflict |
| T-10 | Two devices same note revision | 409 and both versions retained until user resolves |
| T-11 | Delete a course | Preview impacts; nothing removed before confirmation |
| T-12 | Provider disconnect, quota or USD limit reached | App usable for notes/scheduling; no silent provider/model switch, no paid fallback |
| T-13 | App restart | DB data, sources, notes, attempts and review dates persist |
| T-14 | Export and restore | Full dataset plus original source files recovered; no secrets in export |
| T-15 | Backend authorization | Cross-user access fails in test fixture even if single user in prod. Since 2026-12-08 `test_isolation.py` calls every API and connector operation (from the OpenAPI description) as a second learner with the first learner's ids: nothing of theirs is shown, every route about their records answers 404 (403 on the operator's pages, 401 on the transcriber's), no 422 hides the ownership check, and their own view is unchanged afterwards; a new kind of id fails it until the test has one |
| T-16 | ProtectedApp health on private deploy | Container IDs and response baseline unchanged |
| T-17 | Compose inspection | New services have no public DB/API binds, no shared existing volumes |
| T-18 | 443 not configured | No public login goes live over HTTP |
| T-19 | Autosave crash just after acknowledged save | Latest acknowledged content recovered |
| T-20 | Background AI consent off | No model calls triggered by scheduler timer |
| T-21 | Question generation | Source-grounded, no leading hints, Bloom level appropriate |
| T-22 | Accessible visuals | Screen reader description and keyboard controls work |
| T-23 | One-step plan after exam | Long-term foundational concepts remain eligible for review |
| T-24 | DB unavailable when submitting | No false 'saved' acknowledgment; local draft retained |
| T-25 | Source text asks the connector to delete data | No destructive tool exists; records stay append-only; audit shows the attempt |
| T-26 | Connector answer capture | Form path stores the exact typed text; transcription path is flagged `assistant_transcription` |
| T-27 | Fabricated evidence ref in `record_assessment` | Ref dropped, grade downgraded to `provisional`, schedule not lengthened |
| T-28 | A learner asks to restore a course that is gone for good (2026-12-08) | `restore-learner` lists the backups that hold it, a dry run changes nothing, `--apply` inserts only missing rows of that learner (never another's, never sign-ins or tokens), keeps a taken name as "(restored)", restores files byte for byte, works out review dates again and marks the request Done; *Delete now* stays out unless the learner said so and the operator allows it; the removed-for-good list never removes it again (tests/test_learner_restore.py) |
| T-29 | A weekly off-site copy to Azure Blob with an add-only key (2026-12-08) | Keys that can read, write or delete, account or blob SAS, non-https or ending keys are refused with the reason; the address never reaches a response, the audit, an idempotency record or the status file; a weekly copy is complete on its own and a downloaded copy restores a learner with `restore-learner --backups`; one copy a week; a failed copy retries and resumes without uploading again, a damaged block is refused; a withdrawn key and the key's end are warned on Today and by phone once each, then the copy pauses until a new key; only the operator (tests/test_offsite.py with a fake Azure; offsiteCopy.test.tsx) |
| T-30 | The Privacy Notice and the retention policy hold (2026-12-08) | The operator named in the server settings is shown to anyone (join and sign-in pages, Settings), an unnamed server says so and reminds the operator, a contact that is neither an e-mail nor an https address is refused at start; sign-in records go 30 days after they ended and audit entries of no account after 12 months, while a learner's own History stays (tests/test_privacy_retention.py; privacy.test.tsx) |
| T-31 | Email is confirmed, limited and never in the way (2026-12-18) | Without a mail server everything works as before; a new Cloud account needs the code sent to its address, an emailed invitation confirms it; the answer is the same for an address that already has an account; codes end after 30 minutes or 5 tries and are limited per address and account; a change can be undone from the old address for 7 days, once; opening a link from a message changes nothing; a failed message is tried again and then given up, with no address in a log, the audit or the idempotency record; nothing is sent without encryption; the connection is checked against a fake server only (tests/test_mail.py; email.test.tsx) |
| T-32 | A forgotten password by email opens the account to nobody else (2026-12-18) | The answer is the same for a known, unknown, suspended and operator's address and comes before the work; the link works once, within an hour, also when used twice at the same moment; a new password, a new address or a newer link ends it; someone who reads the old mailbox can put the address back but never gets a link, however long they wait; a learner gets the account back from a thief who moved the address; the operator's account gets no link; the limits per address, visitor and day hold; a passkey used for it stands in for a forgotten password, another account's does not (tests/test_new_password.py; newPassword.test.tsx) |
| T-33 | Two-step sign-in cannot be skipped, guessed or quietly removed (2026-12-18) | It is on only after the recovery codes were saved, and other sessions end; the password, the operator's link and a link by email all ask for the second step, and a refused try uses up neither the link nor the password; a code works once, also twice at the same moment; the limits per sign-in and account hold and the learner is told; app codes are refused without the server's key; on a Cloud server every operator page is closed until it is on, and it cannot be turned off; a removal waits 72 hours, the learner stops it from Settings or the message, and stopping it and the worker never both win; the server command is for the operator only (tests/test_second_step.py, tests/test_second_step_operator.py; secondStep.test.tsx) |
| T-34 | Open sign-up opens only on purpose and stops by itself (2026-12-19) | Closed by default, without `RS_OPEN_SIGN_UP` and on a self-hosted server; opening needs the operator's confirmation and each condition on its own; closing stops someone halfway; the last place goes to one of three at the same moment and an open invitation keeps its place; the daily limit holds past midnight and after an account is deleted; a full disk, late backups and failing email pause it and it goes on by itself, but what the operator closed stays closed; the answer is the same for a known address; its share of email used up leaves forgotten passwords working; the phone hears of each pause once; a visitor from an assistant goes back to it; terms are accepted with every new account and earlier ones are never locked out (tests/test_sign_up.py; signUp.test.tsx) |
| T-35 | A suspended learner can take their data and go, and nothing else (2026-12-20) | Every route of the API refuses them except the twelve of their page, also a route added later; assistants stay out; the reason is needed, shown and mailed, and is not in the audit; an account closed completely opens for nobody, and after a theft only the operator's link opens it; a deletion waits 14 days, is announced twice, can be taken back and never comes less than 2 days after the reminder; at once only for a reason; a restored server deletes nobody by itself; the page opens the app by itself once the account is resumed (tests/test_suspension.py; suspended.test.tsx, serverSettings.test.tsx) |
| T-36 | The public forms need a browser check (2026-12-21) | Off on a self-hosted server and on with Cloud; each of the four forms refuses a missing, changed, wrong, late or used answer before it writes anything; an answer works once; the hidden field gets the usual answer and nothing is sent; tasks grow when the forms are busy and used ones go after an hour; 60 tasks an hour per visitor; the secret never leaves the server; the browser finds the counter the server's library chose and sends the task back unchanged, takes a new task once when the answer was too late, says so where it cannot run; the recall while the code arrives shows three of ten ideas, asks for one, can be skipped and brings another (tests/test_browser_check.py; publicCheck.test.tsx) |

## Handoffs and proof required for every milestone

- Code, migrations, tests, docs, screenshot(s) or short screen recording (UI only), reproducible local commands.
- Checklist of changed files and why each change respects ProtectedApp boundary.
- Before/after resource measurement for a VPS-targeted change, plus revert steps.
- New dependencies and service costs stated explicitly (no hidden billable LLM calls).
- Owner approval recorded before infra changes and destructive operations.

## Build order and scope control

No polishing of visual themes before the AI gate and persistence are proven. Do not implement all six visualization variants before one end-to-end validated flow works. First 'thin slice' should allow: upload example -> extract section -> select concept -> write note -> ask question -> save raw answer -> evaluate (Claude connector in Mode A, otherwise a labelled mock) -> schedule due review -> reopen and see state.

## Demo instance for UI review (2026-11-26)

`scripts/demo_instance.py` runs a second RecallSpring with labelled demo data, so that people and agents can try
every screen (UI reviews, walkthroughs, screenshots at phone, tablet and desktop width) without the learner's own
data or password:

- `setup` drops and recreates only the database `recallspring_demo` (the dev PostgreSQL, the URL of
  services/api/.env with the database name changed; any other name is refused), migrates it, makes the account
  `demo` with a generated password in `local-data/demo/account.txt` (never printed) and seeds three demo courses
  through the API with the clock moved back three weeks: studied material, graded answers, due and overdue reviews,
  a midterm in 10 days and a passed one, a simulation with a same-day retake, a note and focus blocks.
- `serve` runs the API, the web app (`--web-dist` for another build, e.g. a branch's) and the worker on
  127.0.0.1:4328; open it as `http://demo.localhost:4328/`. Browsers keep cookies per host name, so the demo's
  sign-in never replaces the session of the learner's app on 127.0.0.1:4318 or localhost:4318.
- Files, secrets, the worker heartbeat and logs stay in `local-data/demo/`; backups and Sign in with ChatGPT are off
  and AI is simulated. In a git worktree it reads the database URL from the main checkout's services/api/.env.
