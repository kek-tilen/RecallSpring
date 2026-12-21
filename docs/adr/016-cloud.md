# ADR-016 — Cloud: one server for many unrelated learners

Status: accepted 2026-12-06 (decisions and design approved; implemented in the order below).
Builds on ADR-001 (one owner, isolated parsing), ADR-002 (AI providers), ADR-004 (Claude connector) and the
security notes in docs/08. Self-hosted installs keep working as today; everything below that would change them is
switched on by `RS_DEPLOYMENT=cloud`.

## Context

RecallSpring was built for one owner on their own computer or server. A Cloud-readiness review of v0.1.0-beta.5
(2026-12-06) found cross-learner isolation sound and ten defects, all fixed since (one bad file no longer stops the
worker; bodies are bounded before they are read; untrusted decks and exports are read in a separate process; model
addresses are resolved and replies capped; passkey prompts and the sign-in limiter cannot be filled by strangers;
transcriptions of deleted recordings end). It also found nine design gaps that are right for one owner and wrong
for strangers sharing a server. This ADR decides each of them.

Decisions of 2026-12-06:

1. An explicit **operator** role; accounts come from **invitation links**; e-mail sign-up and password recovery
   later.
2. **Deleting means deleting**: a purge after the restore window, "Delete now", "Delete this file", "Delete my
   account".
3. A storage **allowance that holds**; deleted files count until purged, and the learner can always free the space
   at once.
4. **One API process and one worker per server**, checked at start; shared state in PostgreSQL only when needed.
5. **One server to start**; more regions only after load tests show the need, and then each region is a separate
   installation with its accounts living in one region.
6. **One transcription node may serve every region** once there is more than one.
7. **Per-learner limits** on parallel work, fair turns in the worker and a request rate limit.
8. **AI in Cloud** is the learner's own assistant (connector) or own API key from a list of providers; Sign in
   with ChatGPT stays self-hosted only.
9. **OAuth on the remote connector** is required (an assistant such as Claude cannot connect remotely without it).
10. The small things that only matter with strangers (caches, synced folder, user names) are settled here too.

## Decision

### 1. Operator and accounts

- `users.role`: `learner` or `operator`. The migration makes today's "admin" (the oldest account) the operator, so a
  self-hosted install behaves as before. `recallspring create-owner` creates an operator.
- **Operator only** (others get `403 operator_only`): backup settings, *Back up now*, backup status (folders, sizes,
  errors), cloud copy of backups, synced cloud folder, transcription nodes, server limits, invitations, accounts.
  Backup failures show in the operator's Today only.
- **Invitations:** the operator makes a link (single use, valid 7 days, optional note), sent by the operator by any
  means. Opening it shows the sign-up page: user name, password, time zone; then the first-run steps. The link
  mechanism is the one the first-run setup link already uses. Audited (`invite.created`, `invite.used`).
- **Accounts view** (operator): user name, created, last active, storage used, suspended or not. *Suspend* ends
  every session and revokes every connector token; *Delete account* is the learner's own flow (§2) or the
  operator's with the same confirmation.
  - *A suspended learner (2026-12-20):* reads why, exports their data or deletes the account, and nothing else. The
    operator must give a reason. An account somebody else got into is closed completely instead.
  - *The operator's deletion (2026-12-20)* waits 14 days, with the account suspended and the learner told twice, unless
    the learner asked for it or the law or somebody's safety does not let it wait.
- **Getting back in:** for the beta the operator resets a password (`recallspring reset-password` or the accounts
  view, which shows a one-time setup link instead of a password). Where email is set up, a
  learner does it themselves (below). Two-step sign-in (below) came before open sign-up (2026-12-18).
  - *Who may make the link, and who is told (2026-12-18):* the link gives control of the account, so the operator
    confirms it is them (password or passkey, 5 minutes) and says how they checked that the request came from the
    learner: in person, through a contact they already had, or another way. The learner sees it on Today and in
    Settings › Sign-in and can cancel the link while it waits; after it was used, or after
    `recallspring reset-password`, they are told the password was set and what to do if that was not them. Closing
    the notice hides it; History keeps it. The operator's phone gets an alert.
  - *What this does not do:* without email a learner who is signed out everywhere sees the notice only at their
    next sign-in, and whoever controls the server or its database can bypass all of it.
- **Email (2026-12-18):** optional on a self-hosted server; on Cloud, once a mail server is set, every new account has a
  confirmed address. Existing accounts are asked on Today and never locked out.
  - *Why:* it reaches a learner who is signed out, and it is the way back in after a forgotten password.
  - *What is sent:* codes, invitations and notices about the account's sign-in. Never news, reminders, course names or
    anything a learner wrote. Plain text, no tracking.
  - *How an address is confirmed:* six digits typed into the page. An invitation RecallSpring emailed confirms the
    address itself, because nobody else sees that link, the operator included.
  - *Changing it* needs the password or a passkey and the code; the old address can undo it for 7 days and signs
    everyone out by doing so.
  - *No hints:* asking for a code gives the same answer whether or not the address has an account here; only its
    mailbox is told.
  - *A forgotten password (2026-12-18):* a link to the confirmed address, once, 1 hour; the page never says whether an
    address has an account. The operator's account gets one only with two-step sign-in on, because a mailbox
    alone must not open the server. An
    address that was put back with the undo link gets none until a signed-in learner confirms it: RecallSpring cannot
    tell a learner undoing a thief's change from a thief in the old mailbox, so undoing never leads into the account by
    itself. A learner who signs in with a passkey can set a new password without the old one.
  - *Any SMTP server,* so the provider is a setting, not a dependency. A queue in the database sends again when the
    mail server is down.
- **Two-step sign-in (2026-12-18):** after the password, a code from an authenticator app, a passkey or one of ten
  recovery codes. A passkey alone stays one tap, because it already checks the device and the person.
  - *Who:* the operator of a Cloud server needs it before the server's pages open, at once and without a transition
    period, and cannot turn it off. Learners, and everyone on their own server, choose.
  - *What else asks for it:* both links that set a password, and *Confirm it is you* with the password.
  - *Recovery codes first:* it is on only when the learner says they saved them. Turning it on signs out every other
    browser and shows what else opens the account.
  - *A learner who lost everything:* the operator checks who they are and starts a removal. It happens after 72 hours,
    and whoever is signed in or reads the mailbox can stop it. Nobody can make it faster in the app, the operator
    included: a hurried request is how such help is abused. An operator who lost everything uses the server.
  - *No text messages and no "trust this browser":* the first is weak and needs another processor, the second would
    leave a way in on a device nobody thinks about.
  - *Guide:* docs/two-step-sign-in.md.
- **Open sign-up (2026-12-19):** an account without an invitation, off until the operator opens it.
  - *Two locks:* a setting on the server, which no page can change, and the switch in Settings › Server after confirming
    it is the operator. A wrong click or a borrowed session opens nothing. Closing is one click.
  - *Ready first:* email, the operator's name, terms of use, a limit of accounts, a good backup and room on the disk.
  - *Two limits:* all accounts with open invitations, and new ones in 24 hours. The limit of the load tests is higher;
    what one operator can help with is the real one.
  - *It pauses itself* and goes on again; the operator's phone hears of each pause once.
  - *One way to make an account:* invitation and sign-up end in the same code, which counts places one at a time.
  - *At least 16, by their own statement:* one rule for the whole EU; no date of birth is asked or kept.
  - *Terms of use* belong to the operator. A server without `RS_TERMS_URL` has none and asks nothing.
  - *No CAPTCHA of another company.* Since 2026-12-21 a browser check that runs on the server itself: the public forms
    that send a message solve a signed task of about a second first (docs/08, migration 0083). Nobody solves a puzzle.
  - *Guide:* docs/open-sign-up.md.

### 2. Deleting

- **Default stays reversible:** deleting a file, course, note or fact hides it for 30 days in *Recently deleted*
  (unchanged).
- **Purge job** (worker, daily): rows soft-deleted more than 30 days ago are removed with everything derived from
  them (sections, rendered pages, waveforms, transcripts, transcription pieces). A stored file is removed when no
  row of the same learner refers to it any more (files are stored per learner and content, so another learner's
  copy is never touched).
- **Delete now** (Recently deleted only, after the normal delete): a typed confirmation, then the same purge at
  once; the space is free when the dialog closes. Never offered to an assistant (MCP parity rule: no permanent
  deletion by a model).
- **Delete this file:** a single file can be deleted (today only its whole course can), into Recently deleted.
- **Delete my account:** typed user name plus password or passkey. Sessions and tokens end at once; everything of
  the account is purged within 24 hours; the audit keeps only that an account was deleted and when.
- **Copies that stay today:** idempotency records (full write responses, including note text) are removed after
  24 hours; learning events and audit entries of purged material keep the kind and time, not the content.
- **Backups:** deleted data leaves the backups when the backups that hold it expire; the retention (days) is shown
  in the privacy notice.
- **Export my data** is complete since 2026-12-20 (chats, explanations, exam targets, Focus, History and settings
  were missing), because it is also how an account moves between regions (§5). What is in it and what is not:
  `docs/export-format.md`. Reading one in again is not built yet.

AGENTS.md asks for reversible soft delete with audit; that stays the default. A permanent delete is only ever the
learner's own, confirmed second step (or the account deletion they confirm), and the audit records that it happened.

### 3. Storage allowance

- One allowance per learner (`RS_LEARNER_STORAGE_BYTES`; Cloud starts at 200 MB, self-hosted keeps the 2 GiB
  library limit) covers: originals, files in Recently deleted until purged, staged imports, exports, transcription
  pieces and derived files (rendered pages, waveforms). Settings shows the use by kind.
- Over the allowance: new uploads, imports and transcriptions are refused with what to delete; studying goes on.
- Row counts get generous per-learner limits (notes, facts, questions, chats) so the database cannot be filled
  through text alone.
- When the server's disk is low (`min_free_disk_bytes`), uploads pause as today and the operator is told.

### 3a. Disks and how full the server may get

- **Disks by role:** the database and working space (temporary files, staged imports, exports) on one disk; the
  learners' files (`storage_dir`) on their own disk, so neither can fill the other; backups on a third disk (an
  always-on HDD is fine), apart from live data, plus the encrypted off-site copy.
- **Allowances are not reserved.** Most learners use a fraction of theirs, so reserving every allowance would turn
  away learners while most of the disk stays empty. The operator instead sets how many accounts the server takes
  (`RS_MAX_ACCOUNTS`) from the disk size, the allowance and the measured average use, and the server watches what is
  really used:
  - **70 %** of the learners' disk: the operator is told (Today, log).
  - **80 %**: new invitations stop; existing learners carry on.
  - **`min_free_disk_bytes`**: uploads pause for everyone with a clear message; studying, reviews and grading go
    on, they hardly use space.
- **More room**, in this order: purge and allowances (§2, §3) make deleting give space back; then a bigger or second
  disk for learners' files. Several file disks are supported by storing which disk holds each file, new files going
  to the one with the most free space. Moving originals nobody opened for months to a slower disk is possible the
  same way, since grading, search and citations use the text in the database, not the original; it is built only if
  measurements show the need.

### 4. One process per server

- One API process and one worker per server. At start each takes a PostgreSQL advisory lock (`api`, `worker`); a
  second one refuses to start and says why. The connection pool is sized for one process.
- In-process state (sign-in limiter, passkey prompts, page-drawing slots, per-learner request slots) is therefore
  correct, and documented as such. Moving it to PostgreSQL is a later step, taken only when one process is not
  enough.

### 5. Regions

- **Start with one server** (in the EU). Latency matters little for this kind of app, so more regions come only
  when load tests on that server show it is needed (several learners uploading, grading and reviewing at once).
  Until then everything below is the plan for later, and nothing leaves the one server's region.
- Each region is its own installation: own database, storage, backups (off-site copies stay in the same
  jurisdiction), secrets and operator. No data is shared or replicated between regions.
- An account belongs to one region, chosen at sign-up (the invitation is made in that region). A shared entry
  page lists the regions and sends a learner to theirs.
- Moving an account to another region is a complete export (§2) imported in the new region, then *Delete my
  account* in the old one.

### 6. Transcription across regions

- One transcription node run by the operator may serve several regions: it registers in each region with that
  region's node token and leases pieces from each in turn.
- Audio pieces then leave the region for the time they are transcribed; the privacy notice says where
  transcription runs. Nothing else leaves the region.
- A node token is as sensitive as the database (a node can read any learner's audio pieces); it is stored and
  rotated as such.
- Booking of daily minutes becomes fair: a learner's share of a day is capped, so long recordings of a few cannot
  book the server's minutes for weeks ahead.

### 7. Per-learner limits

- **Worker:** at most one import or extraction running per learner; the next job is taken from the learner whose
  last job ran longest ago (fair turns, as transcription pieces already do). Server jobs (backup, cloud copy,
  purge) run outside the learners' queue. Job leases are renewed while a job runs, so a long job is never started
  twice.
- **Requests:** a per-learner rate limit (requests per minute) in the API, and the reverse proxy limits per
  address. Long steps never hold a request thread while waiting: page drawing waits without a thread, and
  connector visual renders share per-learner slots.
- **Connector:** each token has its own limit of parallel calls instead of four shared by everyone; unknown tokens
  are refused cheaply (cached negative answers).

### 8. AI in Cloud

- Offered: the learner's own assistant through the connector, and the learner's own API key for a provider on the
  Cloud list (Claude API, Claude in Foundry, Azure OpenAI, OpenAI; others when added to the list). Free-form
  "OpenAI-compatible" addresses are self-hosted only.
- Not offered: Sign in with ChatGPT (it needs the official self-hosted VM procedure and keeps tokens as files).
- Keys stay encrypted on the server and are never shown again. The privacy notice says plainly that the operator
  of the server could technically use them, as with any hosted service that calls a provider for you.
- Background model calls still need the learner's separate consent. One monthly limit per learner covers all of
  their keys and connections (as built; stated in the privacy notice since version 4, 2026-12-17).
- RecallSpring without any AI is not useful in practice; Cloud says so at sign-up.

### 9. OAuth on the remote connector

- The API becomes an OAuth 2.1 authorization server for `/mcp`, as the MCP authorization specification describes:
  metadata at `/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource`, dynamic client
  registration, authorization code with PKCE, a consent page ("Claude wants to use your RecallSpring"), access
  tokens of one hour and refresh tokens of 30 days, scoped to the connector.
- Tokens end on password change and on suspend; Settings lists connected assistants with *Disconnect*.
- Bearer connector tokens stay for desktop assistants (Codex, Claude Desktop) on self-hosted installs.
- Built 2026-12-07 (migration 0071), after the mockup: client ID metadata documents as well as dynamic
  registration; on Cloud only known return addresses (claude.ai, claude.com, chatgpt.com) and apps on the learner's
  computer; one permission; every new sign-in asks; refresh tokens rotate and renew with use (no fixed end); tokens
  also end on a sign-in link, deletion, a reused code or refresh token, a change of address and 30 days unused;
  connector tokens stay on Cloud too, with sign-in first where the assistant supports it. Every other
  `/.well-known/` path answers `404` JSON. Details: docs/remote-connector.md.
- Hardened the same day after an independent security review: known = the exact documented callbacks (Claude,
  ChatGPT) or Claude Code's metadata address, never a name; "allow only if you started it" on every consent page;
  no automatic error redirects to unknown apps; metadata reads with a whole-read deadline and no database
  connection held; a 30-second grace for a refresh token used twice; `/oauth/revoke`; a new sign-in of the same app
  replaces the old one; one remote-connector client per sign-in; sign-in only on https; IPv6 limits by /64 and
  server-wide ceilings. Re-checked 2026-12-08: per-caller shares below far higher server-wide last resorts (the
  oldest unanswered request expires; only registrations made count), a watchdog over the whole metadata read with
  the stored document as fallback, the grace only for the same address, Claude Code keeps one sign-in per computer,
  apps that named themselves are shown so after Allow, and the connector's 401 points at sign-in only when the API
  offers it. Still open for Cloud: an operator view of apps and limits for the assistants' own ranges; a sign-in
  request that is stored only once a signed-in learner opens the page.

### 10. Small things

- Render and waveform caches are keyed per learner in Cloud, so an upload does not reveal that someone else has the
  same file.
- The synced cloud folder (a readable copy of every learner's material in the operator's account) is off in Cloud.
- User names are case-insensitive (stored folded), so the sign-in, the limiter and folder names follow one rule.
- Sign-in throttling also counts per account across addresses.

## Order of work

1. Operator role, `RS_DEPLOYMENT`, invitations, accounts view (§1). M.
2. Deleting and allowance together, with X6 *Delete now* (§2, §3). M–L.
3. Per-learner limits and fair worker (§7). M.
4. One-process checks (§4) and the small things (§10). S.
5. AI in Cloud (§8). S–M.
6. OAuth on the connector (§9). M–L.
7. Privacy notice and beta terms; measurements for the beta (storage per learner, import time of a typical course,
   several learners at once, dump and restore time).

Regions (§5) and transcription across regions (§6) wait for the load tests; they need no code beyond §2 (complete
export) and node registration per region, and are deployment work.

## Consequences

- Self-hosted installs change only where it helps them too (operator-only server settings, purge, fair worker,
  OAuth for remote assistants); `RS_DEPLOYMENT=cloud` adds the stricter rules.
- Permanent deletion exists for the first time; it stays a learner's confirmed second step and is audited.
- One process per server limits how far a region scales; adding learners means another server in the region or the
  later move of state to PostgreSQL.
- With one server nothing leaves its region. Once there are more, transcription audio crossing regions is a stated
  exception in the privacy notice until regions have their own nodes.

## Open

- Allowance size after the beta measurements (200 MB is the starting point).
- When a second server or region is needed: decided by the load tests on the first.
- Which providers are on the Cloud list beyond the four above.
- When sign-up is opened on RecallSpring Cloud, and for how many (built 2026-12-19, closed).
