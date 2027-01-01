# 08 — Security, Deployment and Operations Runbook

## Production protection policy

**ProtectedApp must remain online.** Any step that risks ProtectedApp downtime, any global Nginx change, resource contention, container recreation, Docker daemon restart, firewall alteration, certificate action affecting existing hosts, or pruning requires explicit owner review. A procedure described here is **not** authorization to execute it.

## Known starting state (private snapshot)

The owner provided a dated system and Docker snapshot for a Linux VPS: limited memory and disk, active ProtectedApp Compose services and host Nginx. **Precise hostnames, existing Compose paths, container IDs, current port binds and firewall forwarding topology are in `private/INFRASTRUCTURE-OWNER-ONLY.md`**, which must not be pushed to a public repository. Live state must be verified before any authorized deployment.

## Safe host inspection: read-only commands

```bash
uname -a
free -h
df -h /
docker compose ls
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
docker system df
ss -lntp | grep -E ':(80|443|3000|8000|4317)\b' || true
nginx -t
ufw status verbose
```

**Avoid copying sensitive environment values, certificates, or private keys into issue trackers or chats.** `nginx -T` may expose confidential hostnames and upstream details; redact before sharing.

## Space recovery (manual owner-approved operation only)

`docker builder prune` targets unused build cache (not running containers). It might slow next ProtectedApp rebuild; do not run during a build or without explicit owner approval. **Never** issue broad `docker system prune -a --volumes`, `docker volume prune`, `docker compose down` or unscoped deletion. After any cleanup, record `df -h /` and `docker system df`; do not rely on cache-reclaimable numbers alone. Suggested launch gate: **>=10 GiB** free after cleanup, with external backup provisioned and additional reserve for documents/migrations; reconsider on actual projected workload.

## Application isolation

- Project files: `/opt/recallspring` (or another new owner-approved path); no writes to the protected application's directory (see private operator snapshot).
- Compose project name `recallspring` specified explicitly. Backend, worker and db bound only to internal network; only frontend uses host `127.0.0.1:4317:80`.
- No Docker socket or host mount broad access; images pinned, drop privileges/capabilities, read-only FS where possible, per-service resource limits and health checks.
- Postgres volume and source file volume exclusively RecallSpring; database not exposed to host internet. Application database role has least privilege; migration role separated if feasible.
- Host Nginx new vhost for approved FQDN; host proxy to `http://127.0.0.1:4317`. No changes to the existing enabled site (see private operator snapshot).
- Since Docker port publishing can bypass ordinary UFW handling, explicitly test the external reachability of every published port before concluding it is protected; don't fix without a downtime-reviewed procedure.
- HTTPS: wait for owned domain, DNS and certificate; do not launch login or OAuth over plain public HTTP.

## Security controls

**Identity:** single-user app private login (Argon2id, 2FA optional but recommended, secure HttpOnly SameSite cookies, session expiry), distinct from any AI provider connection or connector token. Rate-limit login and consent requests, CSRF protection on state-changing routes, no public account sign-up. CORS closed by default. Restrict admin actions to authenticated owner.

**Files:** MIME sniffing, extension allowlist, max upload size per kind of file (100 MiB documents, 10 MiB text, 20 MiB photos, 2 GiB per library, uploads pause below 2 GiB free disk; all configurable), path traversal defense, no inline active HTML/SVG, malware scanning as availability permits, no arbitrary archive extraction, CPU and memory quotas for PDF parser, never execute document scripts. Office Open XML (.docx/.pptx/.xlsx) is read as a ZIP of XML parts only: the ZIP index is checked before opening (at most 10 000 entries, no ZIP64), each part is capped at 64 MiB and the total at 256 MiB uncompressed, XML with DTD or entity declarations is refused, relationship targets must stay inside the package, and macros, OLE objects, pictures and external links are never opened. Extraction runs in a separate `python -I` process with a timeout and, on Linux, a 2 GiB address-space limit. Page images for Claude are rendered by PDFium (pypdfium2, pinned with hashes) in the same kind of isolated, time-limited process; pictures embedded in Office/OpenDocument files and notebooks are passed on as they are when their first bytes show PNG/JPEG/GIF/WebP within 4.5 MB and 8000 px; anything else (TIFF, BMP, oversized photos) is decoded only by Pillow (pinned with hashes) inside that isolated process, with a 60-megapixel limit against decompression bombs. Vector drawings are never decoded. OpenDocument packages get the same ZIP/XML guards as Office files; an encrypted manifest is refused. CSV, subtitles, notebooks, LaTeX and code are read as text only: notebook HTML outputs are skipped and nothing is executed. The optional LibreOffice page renderer (`ingest/renderer.py`) converts the learner's own file to PDF in a throwaway profile (macros disabled, untrusted links blocked) with a timeout that kills the process tree; in production run it without network access, or switch it off with `RS_OFFICE_RENDERER=off`. Rendered PDFs are cached under `storage_dir/renders` by content hash. The web app's page images (2026-11-30) are drawn from the original PDF or that cached PDF by PDFium in the same isolated process, at most two at a time per API process, and kept as WebP under `storage_dir/renders/<sha>.pages-<version>/`; they are not in backups (they can be drawn again) and are served only to the file's owner. The worker converts a Word, PowerPoint or OpenDocument file right after upload when LibreOffice is installed (job `render_pages`; no model calls). Source text is untrusted prompt content and cannot override tutor rules.

**Background jobs (2026-12-06):** one job never stops the worker. Any error of a job, or of storing its result, is that job's error: it is retried with backoff and, after `RS_JOB_MAX_ATTEMPTS` (3), fails visibly on the file or the transcription. A job whose lease ran out after its last attempt (its worker was killed during it) is given up as `worker_stopped` instead of being run again. Extracted text is made storable before it is saved: a NUL character or a lone surrogate, which PostgreSQL refuses, becomes U+FFFD (one for one, so offsets stay right). A failing round of the worker loop (e.g. while the database restarts) is logged and the next round follows.

**Request bodies and sign-in (2026-12-06):** before a route reads a body, the API checks its size and who sends it (`body_limit.py`). File uploads may be up to the file limit, imports and ZIPs up to `RS_MAX_IMPORT_BYTES`, every other body up to `RS_MAX_JSON_BODY_BYTES` (16 MiB); larger is `413 body_too_large`, also when a body turns out longer than it said. A body over `RS_ANONYMOUS_BODY_BYTES` (64 KiB), or of unknown length, needs a valid session, connector token or transcriber token first (`401 not_authenticated`), so an anonymous request cannot fill the temp space. Uploads spool to `storage_dir/tmp`, not `/tmp`. Password hashing (Argon2id, 64 MiB each) runs at most two at a time; a sign-in that cannot get a turn within 10 seconds gets `429 sign_in_busy`. The failed-sign-in limiter forgets a key once it has no recent failures. The reverse proxy should still cap bodies (`client_max_body_size`).

**Operator and suspended accounts (2026-12-06, ADR-016 §1):** `users.role` is `operator` or `learner` (migration 0065). What belongs to the whole server is the operator's only (`403 operator_only` for everyone else): backup status, settings and *Back up now*, the backups' cloud copy, the synced folder, transcriber nodes. Backup warnings show in the operator's Today only; learners see in Settings that the operator backs up the server and use Export for a copy of their own. The oldest account became the operator in the migration, and a new server's first account becomes one, so an install with one owner works as before; `recallspring create-owner` makes an operator. A suspended account (`users.suspended_at`) is refused everywhere (`403 account_suspended`), except that its learner may take their data and go (below); the password is checked first, so a stranger does not learn that an account is suspended. `RS_DEPLOYMENT=cloud` turns on the stricter rules for a server of unrelated learners: no synced folder for Your cloud folder (it would put every learner's material, readable, in the operator's own account; the operator cannot choose one either, and encrypted backups to a synced folder stay), page, slide and waveform caches per learner (see below), and AI only as the learner's own: their assistant through the connector, or their own key for Claude, Claude in Foundry, Azure OpenAI or OpenAI (no free address, no private addresses, no Sign in with ChatGPT; a saved connection to another provider is kept but never used, and nothing switches to another key; ADR-016 §8, migration 0070). The join page says so before the account is made, and the key form says that the operator of a shared server could technically use a stored key.

**Invitations, accounts and sign-in links (2026-12-07, ADR-016 §1 and §3a; migration 0066):** accounts come from invitations, and from open sign-up only where the operator opened it (below). The operator makes an invitation in Settings › Server: a link that works once, for 7 days, with an optional note only the operator sees. The code (192 random bits) travels after `#`, so it never reaches a server or proxy log; the server keeps only its SHA-256 and shows the link once. When it is used, the invitation records the account it made (`invitations.used_by`), and the audit has `invite.used`; the note is the operator's label, not proof of who used the link, which is why it works once and expires. Sign-in names are stored in small letters (see below). Wrong codes are limited per address like failed sign-ins. The accounts view shows name, since, last active (`users.last_active_at`, written at most every 15 minutes), the learner's whole space (as in their Your space) and whether the account is suspended; never their material. *Suspend* ends every session, revokes every connector token and withdraws open sign-in links; nothing is deleted, and after *Resume* everything works again (assistants are connected again with a new token). A learner who forgot their password gets a sign-in link from the operator (once, 24 hours, only its hash stored, a new one replaces the old): it sets a new password and ends every other session; the operator never sees or sets a password. The operator's own account is not suspended or reset here (`recallspring reset-password` on the server). How full the server may get: allowances are not reserved; at 70 % of the disk that holds the learners' files the operator is told on Today, at 80 % new invitations stop (everyone already here carries on), and `RS_MAX_ACCOUNTS` caps accounts plus open invitations. In the Docker install `RS_MAX_ACCOUNTS` and `RS_LEARNER_STORAGE_BYTES` go in `.env` in the install folder, then `recallspring start` (2026-12-10). How many accounts one server carries is measured on a separate test instance with the capacity test tools (`tools/loadtest/README.md`, 2026-12-09).

**A suspended learner can take their data and go (2026-12-20, ADR-016 §1; migration 0082; `services/suspension.py`):** after signing in, with the second step if they have one, a suspended learner sees one page: why, whom to write to, *Export* and *Delete my account*. The server keeps it that way, not the page: a route is closed to them unless it asks for `deps.leaving_ctx`, only the twelve routes of that page do, and `tests/test_suspension.py` goes over the whole API and fails for any other. Assistants, the settings of the cloud folder and AI keys stay refused. A *reason* is needed (a kind and the operator's words, `suspensions`); the learner reads it on the page and in the message, with how to disagree. *Closed completely* is for an account somebody else got into, where that page would hand a thief a copy of everything: nobody signs in and no link for a new password is sent. *Resume* can then make the old password and the passkeys stop working; the address is marked as after an undo (`users.email_put_back_at`), because the thief may have changed it, so only the operator's sign-in link opens the account. An account suspended before migration 0082 has no reason and stays closed completely. *Deleting* a learner's account is planned for 14 days later by default: the account is suspended, the learner is told at once and again 3 days before, and the operator can take it back. The worker deletes it, never less than 2 days after the reminder, also when the server was off. At once only because the learner asked, or the law or somebody's safety needs it. The audit has that kind of reason until the account is removed, never the operator's words. A restore from a backup forgets planned deletions (one may have been taken back since) and keeps the reasons. Not covered: without email the learner learns of it only when they sign in, so write to them another way. Rollback: downgrade 0082 drops the reasons and planned deletions; suspended accounts stay suspended, completely. Tested: `tests/test_suspension.py`, `suspended.test.tsx`.

**A sign-in link is confirmed, announced and can be cancelled (2026-12-18, ADR-016 §1; migration 0076):** a sign-in link gives whoever opens it control of a learner's account, so making one needs the operator's password or passkey again (5 minutes, `403 confirm_required`) and how they checked that the request came from the learner (`in_person`, `known_channel`, `other`; in the audit, shown to the learner). The learner has a notice (`account_notices`) on Today and in Settings › Sign-in: while the link waits, *Cancel the link* stops it at once (the same row lock as using it, so exactly one of the two happens); once it was used, the notice returns, even if it was closed before, and says what to do if that was not them: change the password, remove unknown passkeys and connections, tell the operator. `recallspring reset-password` leaves the same notice. History shows the learner what the operator did to their account (link made, suspended, resumed) and their own cancel or use; closing a notice does not change it. The operator's phone gets an alert when a link is made and when a learner cancels one (on by default, at most one a minute each, never with a name), so a stolen operator session is noticed. Before making a link: never act on a message alone; call back or meet the learner, or write to a contact you had before the request. Limits: without e-mail a learner who is signed out everywhere sees the notice only at the next sign-in; whoever used the link can close the notice (History still shows it); and whoever controls the server or its database can bypass all of this. Rollback: downgrade 0076 drops `account_notices` (open notices are lost; History and the audit stay). Tested: `tests/test_account_notices.py`, the isolation sweep, and the web pages.

**Email addresses and messages (2026-12-18, ADR-016 §1; migration 0077; docs/email.md):** off until `RS_SMTP_HOST`, `RS_MAIL_FROM` and `RS_REMOTE_URL` are set. `users.email` holds only a confirmed address, unique without regard to capitals. A code is six digits, valid 30 minutes and 5 tries, stored as a SHA-256 bound to its row; a new one ends the one before it. Codes are limited to 3 an hour and 8 a day for an address, 6 an hour and 12 a day for an account or invitation. When the address already belongs to another account, the page answers the same and the mailbox gets a message saying so. Changing or removing an address needs `403 confirm_required` satisfied; the old address gets a link that puts it back within 7 days, ends every session and cancels every other open code of the account. Links in messages carry 192 random bits after `#`, open a page that changes nothing until its button is pressed (mail scanners open links), and work once. An emailed invitation's link is never shown to the operator (`code: null`); its address is wiped once the invitation was used, withdrawn or has expired. Messages wait in `mail_messages`, written in the same transaction as what they are about; the API sends them after its answer and the worker every 30 seconds sends what is left (`FOR UPDATE SKIP LOCKED`), again after 1, 5, 15, 60 and 240 minutes. Text and address are wiped once a message was sent or given up, the row goes after 7 days, and a recovery from a backup empties both tables. TLS with a checked certificate is required whenever there is a password. `RS_MAIL_DAILY_LIMIT` refuses codes and invitations beyond it (`503 mail_busy`); security notices may go up to twice that. No address is written to the audit or a log, only the kind of an error. History shows `auth.email_changed`, `auth.email_removed` and `auth.email_undone`. Not covered: whoever controls a learner's mailbox can read its codes and undo a change for 7 days, and whoever controls the server can read the addresses.

**A forgotten password by email (2026-12-18, ADR-016 §1; migration 0078; `services/new_password.py`):** only where email is set up. `POST /auth/forgot-password` answers the same for every address and before any work is done, so neither the text nor the time says whether it has an account; an address without one gets nothing, so nobody can write to strangers through the server. Limits: 5 requests an hour from one visitor, 3 messages an hour and 6 a day to one address (then silently none), and at most a third of `RS_MAIL_DAILY_LIMIT`, with an alert to the operator when it is used up. The link carries 192 random bits after `#`, only its SHA-256 is stored, it works once within an hour, and a newer one replaces it. Using it locks the account's row (of two uses at once, one wins), checks again that the address is still the account's, ends every session, every assistant sign-in and every other link that could set a password (the operator's too; a password changed in Settings or on the server ends them as well), leaves a notice on Today and tells the mailbox. Passkeys and connector tokens stay; the page lists them with *Remove*. *Who gets a message without a link:* an operator without two-step sign-in (a mailbox alone must not open the account that runs the server), an account that is closed completely, and an account whose address was put back from a message. That last one closes the way in for someone who reads an old mailbox: the undo link restores the notices but marks the address (`users.email_put_back_at`), and only a signed-in learner who confirms it is them (`/auth/email/keep`) or confirms another address clears the mark; time does not. Undo links survive a new password on purpose, so a thief who moved the address and set a password cannot stop the old address from coming back. Not covered: whoever reads the current mailbox of a learner without two-step sign-in can take the account, and a learner whose address was put back and who has neither the password nor a passkey needs the operator. Rollback: downgrade 0078 ends open links and drops the mark. Tested: `tests/test_new_password.py`, `newPassword.test.tsx`.

**Open sign-up (2026-12-19, ADR-016 §1; migration 0080; `services/sign_up.py`; docs/open-sign-up.md):** closed unless two locks are open. `RS_OPEN_SIGN_UP=true` on a Cloud server allows it and no page can change that; then the operator opens it in Settings › Server after confirming it is them. Closing needs no confirmation and works at once, also for someone halfway. A server that stops allowing it closes it within ten minutes for good, and a restore from a backup closes it, so nothing reopens by itself. It opens only when email works, the operator and the terms are named, `RS_MAX_ACCOUNTS` is set, the last backup succeeded and the learners' disk is under 70 %. Two limits: accounts altogether, open invitations included, and new ones in the last 24 hours (a rolling window, deleted accounts included, so deleting and making again gains nothing). New accounts and invitations count places one at a time under a database lock, so two people never get the last one. The pause is worked out at each request, never stored: either limit, disk at 70 %, backups a day late, email that fails (looked at an hour back, so one visitor's code shows whether it works again) or sign-up's share of messages used up. The public page never says which. **The way in:** `POST /auth/sign-up/email` sends six digits (the codes of joining: 30 minutes, 5 tries) and gives the page a token whose SHA-256 is kept (`sign_ups`, 2 hours), so a code is useless anywhere else. The answer is the same for a known address, whose owner gets a message instead of a code. The sign-in name is checked only after the code, so nobody tries names without a mailbox, and 20 taken names an hour are the most one visitor hears about. Limits: 3 an hour and 8 a day per address, 6 an hour per start, 5 an hour per visitor, and a third of `RS_MAIL_DAILY_LIMIT` for everyone together; links for forgotten passwords keep a third of their own. Started sign-ups and their addresses are deleted about a day after they ended. No CAPTCHA of another company: it would see every visitor, and the daily limit bounds what someone with many mailboxes can do.

**The browser check (2026-12-21; migration 0083; `services/browser_check.py`):** every limit above is per network address, so many addresses could still make the server write to strangers. The four forms anybody can send that make RecallSpring write to somebody (a code for a new account, a code for an invitation, a link for a forgotten password, a request for an invitation) therefore need a task solved first. The server signs it (HMAC-SHA-256 with `secrets_dir/browser-check.key`, owner only, made on first use, never in the database or a backup) and keeps the answer only as a signature of it, so checking costs one HMAC. The browser derives PBKDF2/SHA-256 keys (1000 iterations) for counters from 0 until one starts with the signed prefix: about 500 tries on average, a quarter of a second on a computer and about a second on a phone. Nobody solves a puzzle (WCAG 2.2 3.3.8, ISO/IEC 25010:2023 inclusivity); the page says only that it checks, and only once someone starts typing. A task works for 5 minutes and once: a SHA-256 of its signature is kept for an hour in `used_checks`, with nothing about the sender. More than 30 used tasks in an hour make new ones twice as big, more than 60 four times, never more. 60 tasks an hour per visitor. A field people never see (`website`) catches programs that fill in everything: they get the usual answer and nothing is sent. Sign-in with a password has no check: its limits and two-step sign-in are enough, and it must stay quick. On with `RS_DEPLOYMENT=cloud`; `RS_PUBLIC_CHECK` turns it on or off (the browser needs https or 127.0.0.1 for Web Crypto); `RS_CHECK_COST` and `RS_CHECK_COUNTER` change the size. It slows programs down and makes each message cost them; it does not stop someone who pays for the computing.

**Terms of use (2026-12-19; `services/terms.py`):** with `RS_TERMS_URL` set, a new account ticks two boxes (at least 16, accepts the terms), with an invitation too. The server keeps `users.terms_version` and `terms_accepted_at`, never a date of birth. Earlier accounts are asked on Today and never locked out; raising `RS_TERMS_VERSION` asks everyone again. The operator is not asked.

**When the server does not answer (2026-12-19; `infra/proxy`; docs/outages.md):** the proxy serves its own static page or JSON with `503`, with a CSP that allows no script, and only for a server that does not answer; RecallSpring's own errors pass unchanged. `recallspring-watch` runs on the proxy as a systemd user that exists only while it runs, reads its settings from a file only root may read, and hands the alert address to `curl` on standard input, so it is in no log and no process list. It sends no learner data.

**Message to learners (2026-12-19; migration 0081; `services/server_message.py`):** only the operator writes it, with the two-step sign-in that a Cloud operator needs. It is shown as plain text, never as Markdown or HTML, and is not passed to assistants, where it could read like an instruction. The audit keeps that it was shown or taken back, not the words. A restore from a backup removes it.

**Two-step sign-in (2026-12-18, ADR-016 §1; migration 0079; `services/second_step.py`, `totp.py`; how to use it: docs/two-step-sign-in.md):** a password, or a link that can set one, also needs a code from an authenticator app, a passkey or a recovery code. A passkey alone signs in as before, since it already joins the device and its PIN or fingerprint. *One door:* every session starts in `api/auth.py` `_signed_in`, which looks for the second step first, under a lock on the account's row, so a password sign-in at the moment it is turned on either ends with the other sessions or is asked; a test checks that nothing else creates a session. *Started sign-ins* live in the API process for 5 minutes, tied to the browser by an HttpOnly, SameSite=strict cookie; five wrong codes or a changed password end them. *App codes* are TOTP (RFC 6238: SHA-1, 6 digits, 30 seconds, one step either way), each accepted once; 10 wrong ones in 15 minutes make the account wait and 50 in a row stop app codes until a passkey or recovery code (NIST SP 800-63B-4 allows 100); after five the learner is told, at most once a day. *Recovery codes* are ten, 80 random bits each, stored as SHA-256, used once. Their limit counts per visitor, so nobody can lock the learner out of them. *The app's secret* must be readable, so it is encrypted to the server's key (`server.agekey` or `RS_SECRETS_KEY`, in no backup) and names its account, so a row copied to another account is useless; when it cannot be opened, codes are refused, never let through. `recallspring server-key --check -` compares a saved copy of the key without printing it. *Confirm it is you* with the password needs the code too; signing in with the second step counts as confirmed for 5 minutes. The last way in cannot be removed while it is on. Every change is announced on Today, in Settings and to the confirmed address, and audited; no code or secret is in the audit, a log or a message. *The operator of a Cloud server* needs it: `require_operator` answers `403 second_step_required` until it is on, and it can be replaced but not turned off. *A learner who lost everything:* the operator, confirmed and saying how they checked, starts a removal that happens after 72 hours (`services/second_step_removal.py`, the worker's round); the learner is told at once and anyone signed in or with the mailbox stops it; the operator's phone gets an alert, and no call makes it shorter. Suspending or deleting the account ends it, so a suspended learner is not left without a say. *An operator who lost everything:* `recallspring remove-second-step` on the server, which refuses learners. *Not covered:* codes typed into a fake sign-in page can be passed on within their 30 seconds (a passkey cannot); assistants' tokens never ask for a second step, so they are listed when it is turned on; whoever controls the server or its database can bypass it. Passkeys are deleted by a whole-server restore, and recovery codes used since the backup would work again, so everyone is asked to make new ones. Rollback: downgrade 0079 **turns it off for everyone**; run it only on purpose. Tested: `tests/test_second_step.py`, `tests/test_second_step_operator.py`, `secondStep.test.tsx`.

**Removing for good, the space allowance and deleting an account (2026-12-07, ADR-016 §2 and §3; migration 0067):** deleting stays reversible: a course, file, note, exam, fact, chat or Focus block waits in Recently deleted for 30 days, then the worker removes it for good (`services/purge.py`, every 10 minutes). *Delete now* in Recently deleted removes chosen items, or all, at once after the learner types `delete`; it is a web-session endpoint only, never a connector tool, so no assistant can remove anything for good. What goes with a row follows the database's own foreign keys: a row that cannot exist without the removed one (`NOT NULL`) goes too, an optional reference is cleared and the referring row stays (a question made from a deleted file stays without its link), and a course or an account takes everything that names it. The audit and the learning events of removed rows keep kind and time, not content; a learner's stored write replays (idempotency records, which may hold removed text) go at once, and everyone's after 24 hours. A stored file goes when no row of that learner refers to it any more; page and waveform caches when no learner has that content (on Cloud, when that learner no longer has it); transcription pieces with their transcription. Backups keep a copy until they expire (Recently deleted says for how long); the *Delete now* dialog says so: "You cannot undo this yourself. Backups keep a copy for up to 5 weeks; the operator can restore from them only if you ask." (2026-12-08). *Delete my account* (Account & system) asks for the typed sign-in name and the password or a passkey: the account is shut out at once (sessions, connector tokens, sign-in links; it cannot sign in and leaves the operator's list) and removed by the worker within minutes, with its folders in storage, exports, imports and its secrets. There is no waiting period: what the dialog says is what happens, and Export gives a copy first. The operator deletes a learner's account in Settings › Server, with the operator's own password, 14 days later or at once for a reason (above); the operator's own account is not deleted from the web while it is the only one. Space: one allowance per learner (`RS_LEARNER_STORAGE_BYTES`; unset, 200 MB on a Cloud server and the 2 GiB library limit on a self-hosted one) counts the library, Recently deleted, staged imports, exports waiting to be downloaded and what is made from the learner's files; identical files count once and archived files count. Over it, uploads, imports and transcriptions are refused (`413 space_full`, saying what to delete); nothing saved is touched and studying, reviews and grading go on.

**Fair turns and per-learner limits (2026-12-07, ADR-016 §7; migration 0068):** the worker runs one job at a time for each learner (reading a file, drawing pages, a waveform, an export, preparing a transcription) and gives the next turn to the learner whose last job started longest ago, so one learner's 50 uploads do not hold up another's single file; the file shows *Waiting its turn* and, on its page, how many of the learner's own files come first (never how many others wait). A running job renews its lease every fifth of `RS_JOB_LEASE_SECONDS`, so a long job is never started twice; a worker that stops stops renewing and its job is taken up again once the lease runs out. Two workers never run two jobs of one learner (a transaction-level advisory lock while claiming). The server's own work (backups, the cloud copy, expiries, removing for good, learners' cloud folders) runs in a thread of its own beside the queue: a long backup no longer stops uploads. Requests: `RS_LEARNER_REQUESTS_PER_MINUTE` (300 by default, 0 = off) per learner, web and assistants together, counted in the API process (one process, ADR-016 §4); over it `429 too_many_requests` with `Retry-After`. Pages and assistants' page images are drawn two at a time in the API process and one at a time per learner; a request waits for its slot on the event loop without holding one of the 40 request threads, and after a minute gets `503 drawing_busy`. The connector sends at most `RS_MCP_API_CONCURRENCY` (4) calls at once per token and `RS_MCP_API_TOTAL` (16) in all; a refused token is remembered for a minute by the connector and the API (only its hash, at most 10,000), so a client repeating a wrong token costs no database lookups. The reverse proxy limits requests per address on the web routes (`limit_req`, see install-linux-server.md); keep its rate generous, because many learners may share one address (a university network). `/mcp` has no per-address limit: assistants such as Claude call from their provider's cloud, so many learners arrive from a few addresses; the per-token and per-learner limits cover it. Settings › Server › *Background work* shows the operator the queue in numbers: jobs waiting, from how many learners, the longest wait, the last backup and how often the request limit answered today. Rollback: downgrade 0068 (the queue goes back to first come, first served); `RS_LEARNER_REQUESTS_PER_MINUTE=0` turns the request limit off without a release.

**Learners never reach each other's records (tested 2026-12-08):** `services/api/tests/test_isolation.py` gives learner A one record of every kind (course, file of each type, note, answer, grade, target, quiz, fact, export, Anki and ChatGPT import, connector token, passkey, grading connection, ...) with a marker word in every text, then calls all of the API's operations, read from its OpenAPI description, as learner B with A's ids in the path, the query and the body: through the web session and, for `/api/v1/connector` (what the MCP tools call), with B's connector token. It fails if any answer contains the marker, if B gets anything but 404 on a route about one of A's records (403 on the operator's server pages, 401 on the transcriber's routes; a 422 counts as a failure, since validation then stopped the call before ownership was checked), if anything A reads changed, or if the API has a kind of id the test has no record of. Breaking one ownership check (exports, facts) makes it fail. It found one gap, fixed the same day: changing a grading connection by id from an account that had not set up grading yet started that account's own setup instead of answering 404. Not covered by it: what the operator can see across accounts (by design), and restoring one learner's data from a backup (a later step).

**One process per server, sign-in names and Cloud's own caches (2026-12-07, ADR-016 §4 and §10; migration 0069):** some state lives in the API process and is right only when there is one: the sign-in limits (per address and per account), the per-learner request limit, the drawing slots, passkey prompts and the refused-token memory; the worker's server thread likewise. So `recallspring serve` and `recallspring worker` each take a PostgreSQL advisory lock (`api`, `worker`) on a connection of their own (`singleton.py`). A second one prints that it waits, tries for up to a minute (during an update the old process may still be stopping), then refuses to start: "Another RecallSpring worker already runs against this database. One worker per server (ADR-016): stop the other one first, or check that two installations do not share one database." The lock is checked every minute and taken again after a database restart; a worker that finds another one holding it stops. Backups, migrations, `worker --once` and the other commands take no lock. Moving that state into PostgreSQL is a later step, taken only when one process is not enough. Sign-in names are stored in small letters: "Ana.B", "ana.b" and "ANA.B" are one account at sign-in, in the limits and in folder names; the join page says so as soon as a capital is typed, and the greeting keeps the learner's own spelling (greeting name). Migration 0069 changes existing names once and adds `ck_users_username_folded`; if two names differ only in capitals it stops, lists them and changes nothing: `recallspring rename-user OLD NEW` (exact spelling; the new name stored in small letters, audited `user.renamed`) and run the update again. A limit per account: after `RS_LOGIN_ACCOUNT_MAX_FAILURES` (20) wrong passwords for one name, from any address, in `RS_LOGIN_FAILURE_WINDOW_SECONDS` (15 minutes), password sign-in for it answers `429 too_many_attempts_account`; a passkey and a sign-in link from the operator still work, so someone guessing cannot lock a learner out, and the right password or a sign-in link clears the count. Names that do not exist are counted the same way, so the answer never shows whether an account exists; the per-address limit (5) stays. On Cloud, drawn pages and slides, office PDFs and waveforms are kept per learner (`render_key`: a digest of the learner and the file), so a faster first page never tells anyone that another learner holds the same file; a self-hosted server keeps one cache per file. Rollback: downgrade 0069 drops the check; names stay in small letters, so older versions sign in with the small-letter name. Cloud caches made before an update are drawn again on first view.

**Restore one learner on request, the removed-for-good list and alerts (2026-12-08; migration 0072):** what is gone for good (30 days after it was deleted, or at once with *Delete now*) can come back only from a backup, and only on the learner's request. *Settings › Data & backups › Restore from a backup* (and a link at the end of Recently deleted) sends the operator a request: one course by its name as remembered, or everything that is missing, roughly when it was still there, a note, and whether the learner removed it with *Delete now* (`POST /settings/restore-requests`, web session only, idempotent; one open request per learner; `restore_requests`). The learner sees *Sent → In progress → Done* or *Not possible* with the operator's reason, may withdraw while it is *Sent*, and dismisses a closed one; closed requests are deleted 30 days after they closed. The operator sees a pointer to the command there instead (they restore themselves); the row says so when the server makes no backups. The operator sees the requests in *Settings › Server › Restore requests* (a badge on *Server* while any wait): the learner's sign-in name and what they wrote, nothing else of theirs, the command to run, *Mark in progress* and *Not possible…* with a message to the learner (also `recallspring restore-requests close <id> --not-possible "…"`). The restore itself is only `recallspring restore-learner --request <id> --identity -` on the server, so the recovery key never goes through a browser: it is read from stdin and kept in memory. Without `--from` it lists the backups that hold what was asked for; with `--from <snapshot or date>` it makes a dry run (a transaction that is rolled back, so it reports exactly what would happen); `--apply` restores. The backup is restored into a throwaway database `<db>_restore_learner`, brought to the current structure with the migrations, and dropped afterwards; the decrypted dump lives in `RS_RUN_DIR/backup-work/` only while it runs. Only that learner's rows are read, only missing rows are inserted (never an update), and never sign-ins, tokens, passkeys, keys, grading connections, usage, jobs, the audit, exports or caches. A course whose name is taken comes back as "<name> (restored)". Review dates and fact schedules are worked out again (deterministic, no model). Files are copied from the backup with their SHA-256 checked. `--apply` marks the request *Done* with what came back; the learner sees it in Settings and in History ("Restored from a backup"); audited as `restore.requested`, `restore.withdrawn`, `restore.in_progress`, `restore.not_possible`, `restore.done` (the course name stays in the request, not in the audit). The **removed-for-good list** (`RS_REMOVED_LIST_FILE`, default `local-data/removed-for-good.jsonl`, `/data/removed-for-good.jsonl` in Docker; outside the database and the backups; ids, reason and time only, never content) records every removal for good with its reason: `expired` (comes back on request), `delete_now` (comes back only when the learner said so and the operator passes `--include-deleted-on-purpose`) and `account_deleted` (never). The whole-server restore applies the current journal to the new database and excludes removed files before the restored service opens. Missing, invalid or insufficient history blocks recovery. The journal records confirmed deletions before the database commits and stays on storage separate from its snapshots; what a learner's restore brought back is marked `restored`. Records expire as backups age out, and the journal retains the boundary for safely restoring an older snapshot. See [whole-server recovery](restore-from-backup.md#restoring-the-whole-server). **Alerts to the operator's phone:** *Settings › Server › Alerts* takes an ntfy topic or any https webhook that accepts a plain-text POST (public addresses only, checked like grading addresses). The address is a secret: kept in `RS_SECRETS_DIR/alerts.json` (owner-only file, not in the database or the backups), never shown again (only its last four characters), never in the audit (`alerts.changed` says only replaced/kept/removed and which alerts are on) or a log. An alert never names a learner, a course or anything they wrote and says where to look; each kind is sent at most once an hour (`RS_RUN_DIR/alerts-state.json`; the two about sign-in links at most once a minute, 2026-12-18); a failed alert is logged and never stops the work that sent it. Alerts: a learner asks for a restore; the backup disk is not connected (2026-12-17: each good backup leaves a marker `.recallspring-backup-folder` in the backup folder and remembers it in `RS_RUN_DIR/backup-folder.json`; when the same folder no longer shows it, as when a disk is not mounted and an empty folder is left in its place, no backup is written there, Today and Settings say so and the alert goes out at once); a backup failed, or none was made for `RS_ALERT_BACKUP_DAYS` (2) days (none before the first backup); less than `RS_ALERT_DISK_GB` (5) GB free where the files are kept; no transcriber seen for `RS_ALERT_TRANSCRIBER_MINUTES` (30) minutes (off by default: a computer that transcribes is often off at night). The worker checks every 10 minutes. *Send a test* checks the address. Rollback: downgrade 0072 drops `restore_requests` (open requests are lost; the learner asks again); the list file and the alert files can stay or be deleted; nothing else changes. Operator guide: docs/restore-from-backup.md. Tested: the API, the command end to end against real backups (plain and encrypted, expired, *Delete now* with and without the learner's word, a taken name, everything missing, another learner's data never read or changed, a dry run changes nothing), the alerts with a fake address, and the web pages.

**Assistants sign in (OAuth; 2026-12-07, ADR-016 §9; migration 0071):** the remote connector's address is also an OAuth 2.1 authorization server, as the MCP authorization specification describes (docs/remote-connector.md). An app without a token gets `401` with `WWW-Authenticate: Bearer resource_metadata=…`, reads `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-authorization-server`, and sends the learner to `/oauth/authorize`, which checks the app and its exact return address before anything is shown: an unknown app or an unchecked return address gets RecallSpring's own error page, never a redirect. Only public clients (no secrets), only authorization code with PKCE `S256`, `resource` bound to `<RS_REMOTE_URL>/mcp`, `iss` in every answer to the app. With `RS_DEPLOYMENT=cloud` only the known return addresses (claude.ai, claude.com, chatgpt.com) and loopback apps on the learner's computer may sign in; a self-hosted server also accepts other https apps and its page warns that RecallSpring does not know them. Apps known by a client ID metadata document are read from their https address: public addresses only (names resolved, the same guard as grading addresses), no redirects, 16 KB, 5 seconds, cached a day. The page (`/oauth/consent`) needs the learner's session; Allow and Cancel need CSRF, the request id travels in the body, the page cannot be framed (`frame-ancestors 'none'`), and it states what the app may do (exactly what a connector token allows) and where it returns. Request ids (10 minutes), codes (one use within a minute), access tokens (one hour) and refresh tokens (30 days, rotated on each use) are random and stored only as SHA-256 hashes. A code or refresh token used twice ends its sign-in (it may have been copied). Sign-ins end on Disconnect, a password change or sign-in link, suspension, deletion, a change of `RS_REMOTE_URL`, or 30 days without use; History records each with the reason. A signed-in assistant counts like the assistant's connector token (daily limit, per-learner limits, grade labels); its token works only on `/api/v1/connector/*`. `/oauth/authorize`, `/oauth/token` and `/oauth/register` are limited per address in the app; never limit `/mcp` per address in the proxy. Every other `/.well-known/` path answers `404` JSON. Without `RS_REMOTE_URL`, or with a plain http address over a network, none of this is offered (`404`). The worker, with the purge, removes old requests and tokens, apps that never started a sign-in within a day and apps unused for a year. After the independent review (2026-12-07): "known" is only a verified return address (Claude's and ChatGPT's documented callbacks, exactly) or Claude Code's metadata address, never an app's name, and every consent page says to allow only a sign-in the learner started (a warning for loopback and unknown apps); errors are redirected automatically only to known callbacks and loopback; a metadata read has a 5-second deadline for the whole read, asks for an uncompressed body, holds no database connection, runs at most four at once and remembers a failed address for a minute; control characters, repeated parameters and malformed JSON are `400`, never `500`; a code allowed before a Disconnect or password change cannot be exchanged afterwards; a refresh token used again within 30 seconds is refused without ending the sign-in; `/oauth/revoke` lets an app sign out and the same app signing in again replaces its earlier sign-in; IPv6 callers count by their /64. After a re-check of the fixes (2026-12-08): each caller has its own share of open sign-in requests (20 in 10 minutes) and of registrations made (20 a day); server-wide, past 5000 unanswered requests the oldest expire and at most 5000 registrations are made a day (refused ones never count); a metadata read is cut off by a watchdog at 5 seconds whatever step it is in, eight run at once and two per caller, and a document stored in the last 7 days serves when reading it again fails; a body over 64 KB of any framing on the sign-in paths is `413`; text that cannot be stored (a lone surrogate) is refused in addresses and replaced in names; a refresh token used again within 30 seconds from another address than its first use ends the sign-in, from the same address it is refused and noted in History; Claude Code's sign-ins on two computers both stay (its metadata address is the same everywhere); Settings and History show an app that only named itself as "An app calling itself …"; the remote connector's checker holds no token, its clients share one connection pool, and its 401 names the sign-in only while the API offers it for that address. Limits see real addresses only when the proxy is in `RS_TRUSTED_PROXIES`. Claude's and ChatGPT's servers, inside the address ranges their providers publish, count as one caller each with larger shares, so many learners can connect them (2026-12-10; `RS_OAUTH_OPENAI_RANGES_FILE` for a newer copy of OpenAI's list; docs/remote-connector.md). Rollback: downgrade 0071 drops the four tables; signed-in assistants lose access and use a connector token again; nothing else changes.

**First steps (2026-12-10; migration 0074):** `users.onboarded_at` says when an account finished or skipped the first steps (/welcome); every account that exists at the migration is set to its creation time, so nobody is interrupted. Set only by the account itself (`PUT /settings/profile {onboarded: true}`, CSRF, audited in `profile.changed`), never cleared. The connection check of the first steps only reads the learner's own connector settings (no model call, no background request). Rollback: downgrade 0074 drops the column; the web app then no longer opens the first steps by itself.

**Apps that sign in: the operator's view and blocks (2026-12-10; migration 0073):** *Settings › Server › Apps that sign in* (operator only; also `recallspring oauth-apps`) lists the apps that signed learners in, grouped by the assistant behind a known return address (Claude, ChatGPT), Claude Code, apps on learners' computers (with how many learners each assistant has there) and otherwise by return host ("An app calling itself …"). For each: how many learners have a running sign-in (a number, never who), registrations and the last sign-in. The operator can end a group's or one registration's sign-ins, block one registration (`oauth_clients.blocked_at`: it cannot start a sign-in, its code or refresh token is refused, its sign-ins end at once and the housekeeping keeps it), block a whole unknown group, and block a return host (`oauth_blocked_hosts`: the host and every host below it; no app may register with it or sign in to it, and apps already registered with it are covered). Known assistants are never blocked as a whole and claude.ai, claude.com and chatgpt.com cannot be blocked as hosts (that would be a server setting, not a click); their single registrations can be. A block also refuses a sign-in page that was already open and a code that was allowed before it. The learner sees in *Settings › Assistants › Ended by the operator* "Blocked by the operator of this server" or "The operator of this server ended this sign-in on …" (until they connect again or the app is unblocked), and History records the end. Audited `oauth.app_ended`, `oauth.app_blocked`, `oauth.app_unblocked`, `oauth.host_blocked`, `oauth.host_unblocked` (no learner names). The command line does the same for a server whose page cannot be reached: `recallspring oauth-apps [list|end|block|unblock|block-host|unblock-host] <group|client_id|host> [--also-host]`, audited without an actor. The phone alert kind *unknown_app* (on by default) says when an app RecallSpring does not know signs a learner in, once per return host, so a look-alike of a known assistant is seen at once; it is sent after the answer to the app and never names the learner. When requests carry `X-Forwarded-For` from a private address that is not in `RS_TRUSTED_PROXIES`, *Space and accounts* warns the operator for an hour (in memory only): every learner then counts as the proxy's address for the limits. Rollback: downgrade 0073 drops the column and the table; every block is lost (blocked apps and hosts can sign in again), sign-ins ended by a block stay ended; nothing else changes.

**Untrusted files, model addresses, passkeys, deleted recordings (2026-12-06):**
- **Anki decks and ChatGPT exports** are read in a separate `python -I` process (`ingest/isolated.py`), like PDFs: a timeout (`RS_IMPORT_TIMEOUT_SECONDS`, 300 s), a 2 GiB address-space limit where the OS allows it, and unpacked decks under `storage_dir/tmp`. A file that breaks the reader fails its own import (`import_timeout`, `import_unreadable`), not the API. The deck reader reads only real tables (a view named like an Anki table is ignored) and refuses more than 200 000 cards, 2 000 000 reviews or a plan over 64 MB (`deck_too_large`). The preview still comes back in the same request.
- **A learner's own model address** (OpenAI-compatible): the reply is read in pieces and refused above 1 MB, and the whole call ends after `RS_GRADING_TIMEOUT_SECONDS`, not only each read. The address is refused unless every address its name resolves to is on the internet: names are resolved (so `localhost.`, Docker service names, intranet names, `127.1` and `2130706433` are refused), and the check runs again before every call, since a name can change. `RS_GRADING_ALLOW_PRIVATE_URLS=true` still allows a model on the own network. For Cloud a list of allowed providers is planned.
- **Passkey prompts:** asking for sign-in options needs no session, so those prompts have their own budget: one address (one IPv6 /64) holds at most 10, and when the budget is full the oldest anonymous prompt makes room instead of everybody being refused. Adding or confirming a passkey (signed in) has a separate budget.
- **Deleted recordings:** deleting a course stops the open transcriptions of its recordings at once (pieces dropped, so they no longer count against the daily minutes; audio pieces removed); the worker also stops any whose recording is gone. Restoring the course does not restart them.

**AI:** no secrets in browser. Provider secrets (Anthropic API key, SIWC credential files) only in a protected owner-controlled runtime path, chmod 0600 / owner-only ACL on Windows, app-user ownership, written atomically; never in the database in plaintext, exports, logs or backups sent to third parties. Connector tokens are stored hashed, scoped to `connector`, revocable and shown once. Confirm the exact SIWC self-hosted VM method in the current official guide; do not fabricate OAuth redirects. No transcript sharing with other users. Implement model request concurrency bound, timeout, quota and USD-limit handling and separate background AI consent. A remote Claude connector (Claude web/mobile) needs public HTTPS plus OAuth on the MCP endpoint — deferred (desktop-only decision).

**Implemented: Sign in with ChatGPT credentials (2026-11-21).** They are kept in `RS_SECRETS_DIR` (default `local-data/secrets`, inside the Git-ignored `local-data/`), one file per learner (`chatgpt-<user id>.bin`), plus `chatgpt-host.json` with this computer's `ext_agent_host_id` (not a secret). On Windows each record is encrypted with DPAPI (CryptProtectData, bound to the Windows account, extra entropy, no UI). Elsewhere it is a 0600 file in a 0700 folder, as OpenAI's guide describes. Files are written atomically. A file copied to another Windows account cannot be read; it counts as signed out and is replaced by the next sign-in. Tokens never reach the database, the browser, API responses, the audit log or backups (backups copy only uploaded material by content hash). The OAuth callback's `code` and `state` are replaced by `[redacted]` in the uvicorn access log. Sign out revokes at OpenAI and deletes the tokens. Saved ChatGPT conversations (`ai_conversations`, `ai_messages`) are learner data in the database, so they are in backups, unlike the tokens. They hold the text, models, times, token counts and the ChatGPT account address, and the audit log never holds message text. Ghost chats (ADR-012 §5) are not stored at all: only `ai_ghost_usage` (model, token counts, outcome); their text lives in the browser tab and is gone when it closes. **Material sent to OpenAI:** only when the learner chose files for a conversation, and then only excerpts of those files (≤ 30 000 characters per message, with `store: false`); which sections went with each message is recorded in `ai_messages.context`, and the choice of files is audited. Excerpts are framed as quoted material so text inside a file is not treated as instructions. Sign-in is only offered on loopback hosts; a server deployment needs the official self-hosted VM procedure first (not built).

**Implemented: imports (2026-11-21).**
- **ChatGPT data exports** are staged under `storage_dir/imports/<user id>/<import id>/`: the ZIP, a parsed index and the rendered chats. Staging is not part of backups. It is deleted when the learner removes it, or by the worker after 7 days (`RS_IMPORT_RETENTION_DAYS`, audited `import.chatgpt_expired`).
- **Limits:** 1 GiB per export, 300 MB for `conversations.json`, 50 000 ZIP entries, 20 000 chats, 200 saved per request; uploads refuse below the free-disk gate. The export is parsed as JSON only; HTML in it (`chat.html`) is never opened or rendered.
- **Untrusted content:** chats and memories are the learner's own but untrusted content. A saved chat is ordinary material (wrapped as document content for Claude). Study preferences are presented to Claude as preferences that cannot override tutor or grading rules (R18).
- **ZIP uploads** (`/sources/zip`) and attachments from exports go through the same per-file checks as a normal upload (sniffing, allowlist, size, Office guards). Paths are only used to name folders, never as file-system paths, and nothing is extracted to disk except into content-addressed storage.

**Implemented: first run (2026-11-21, Phase 3).** A new install creates its first account on the first visit instead
of the command line. `POST /auth/setup` is accepted only while no account exists (checked under a PostgreSQL advisory
lock, so two tabs cannot both create one), only from a loopback client (127.0.0.1 / ::1), never when the request
comes from another site (`Sec-Fetch-Site: cross-site` or a non-loopback `Origin`; there is no session or CSRF cookie
yet), and never in production or with `RS_FIRST_RUN_ENABLED=false` (there: `recallspring create-owner`). The password
rules are the login's (≥ 12 characters, Argon2id); the account creation is audited (`user.created`, via first_run).
It is not self-signup: after the first account the endpoint answers 409.

**Implemented: passkeys, Change password and reset-password (2026-11-27).** Passkeys sit alongside the password
(`services/passkeys.py`, `api/auth.py`); the password stays the fallback. Turning password sign-in off is for a later
MFA step.

- **Standard:** WebAuthn, checked on the server with py_webauthn 3.0.1 (BSD-3-Clause, pinned with hashes with its
  dependencies cbor2, cryptography, pyasn1, pyasn1-modules, pyopenssl). The browser uses `navigator.credentials`
  directly; no extra npm package.
- **Addresses:** a passkey belongs to one relying party: `localhost` (or `<name>.localhost`) on this computer, and the
  host of `RS_REMOTE_URL` when set. Other origins, and IP addresses such as 127.0.0.1 (WebAuthn needs a name), are
  refused; the login page on 127.0.0.1 links to the same page at localhost. Each passkey records its address.
- **Stored (migration 0038):** `passkeys` with the credential id, the **public** key, the signature counter,
  transports, whether a password manager syncs it, the AAGUID, a name, the address, added and last used. No secret:
  the private key never leaves the device. A whole-server restore removes them (docs/restore-from-backup.md).
- **Sign-in:** discoverable credentials with user verification required (fingerprint, face or PIN); autofill in the
  username field where the browser offers it, plus the button. Challenges are random (32 bytes), single use, bound to
  the address (and for adding or confirming, to the session) and expire after 5 minutes; they live in the API process
  (one worker, ADR-001). The counter must grow when the authenticator keeps one. Failures share the password login's
  rate limit window; the session is the same 24-hour session.
- **Confirm it is you:** adding and removing a passkey need the password or a passkey in the last 5 minutes
  (`auth_sessions.confirmed_at`). Renaming does not. Removing is permanent (a removed passkey must stop working at
  once) and asked once more; the last one can be removed, the password still works (not while it is the only second step
  of two-step sign-in).
- **Change password:** the current password, or a passkey used for exactly this when the password was forgotten, then
  the new one (≥ 12 characters) twice; every other session is signed out, this one stays. Connector tokens and passkeys are not affected. `recallspring reset-password --username <name>`
  on the server asks twice without echo and signs out every session; the account is told in Settings › Sign-in and on
  Today (2026-12-18).
- **Audited:** `auth.passkey_added`, `auth.passkey_renamed`, `auth.passkey_removed`, `auth.password_changed`,
  `auth.password_reset`; a passkey sign-in is `auth.login` with method passkey, a failed one `auth.login_failed`.
  Records hold the passkey's row id, name and address, never a credential id or a key.

**Implemented: Windows installer (2026-11-21, Phase 3).** `scripts/install.ps1` installs only from the hashed lock
files (`--require-hashes`, `npm ci`), writes the Git-ignored `.env` files only when missing (random database password
from `secrets`, never printed), keeps the database on 127.0.0.1, changes nothing outside the repository and Docker's
`recallspring-dev` project, stops only the two RecallSpring windows it replaces, and backs up before every database
migration. It installs no system software and makes no scheduled tasks.

**Observability:** structured request ids, metrics for error/latency/queue, sanitized logs; never log submitted source content, complete answers, prompt bodies or OAuth tokens by default. Provide audit records of deletion and grade overrides.

**Implemented: Focus timer in sync (2026-11-30).** One row per learner in `focus_timers` (migration 0052): the timer's state and a change number, owner session + CSRF for changes, bounded fields (lengths, times within 8 days before / 1 day after the server's clock, course dropped unless it is the learner's). A browser reads it at most every 30 s while its tab is visible and on coming back to the front; nothing is sent per second. It is not learner material: not exported and not audited per button press (saved focus blocks stay audited as before). Downgrading 0052 drops the table; each browser then keeps its own timer, as before.

**Supply chain:** dependency lockfiles, container base image pinning, vulnerability scans, CI tests, backup/restore tests, no secrets in build args, non-root containers, migrations with rollback plan.
Vulnerability scans (2026-12-17): `.github/workflows/audit.yml` runs pip-audit over every Python lock and `npm audit`
over the web lock each Monday and when a lock changes; Dependabot (`.github/dependabot.yml`) proposes npm and
GitHub Actions updates monthly. The running images carry no pip (nothing installs packages at run time).

## Backups

- Daily encrypted PostgreSQL logical backup plus source-file backup, both copied **off VPS** to owner-approved destination; periodic restore drill to disposable environment.
- Document retention (e.g. 7 daily / 4 weekly / 3 monthly backups) is a proposal, not an owner-approved storage policy.
- Never keep only backups on the same 38 GB root disk. Never include OAuth tokens unless explicitly planned in a secure user-controlled recovery method.

### Implemented: automatic local backups (`backup.py`)

What a backup holds: a `pg_dump` (custom format) of the whole RecallSpring database and a copy of every uploaded
original (including soft-deleted sources, which can still be restored). Connector tokens are in the database only as
hashes; no OAuth credential, `.env` file or password is copied. The page-render cache is left out (it is rebuilt).

- **When (2026-11-27):** on a schedule: every `RS_BACKUP_EVERY_DAYS` (1) days at `RS_BACKUP_TIME` (03:00) in the
  first account's time zone (UTC before there is one). Settings → Data & backups → *How often* chooses daily, every
  3 days, weekly, every 2 weeks, monthly (on that day of the month; the last day of a shorter month) or every 1-90
  days, and the time; kept in `RS_BACKUP_SETTINGS_FILE` like the folder, the operator only, locked by
  `RS_BACKUP_SETTINGS_FROM_WEB=false`, audited as `backup.schedule_changed`. Every N days counts from the day of
  the last good backup. The worker checks every 10 minutes, so a backup missed while RecallSpring was off runs as
  soon as it runs again; after a failure it waits an hour. *Back up now* in Settings → Backups and
  `recallspring backup` make one at once. One backup at a time (PostgreSQL advisory lock). No model calls.
- **Consistent:** row counts and the file list are read in the same REPEATABLE READ transaction whose snapshot
  `pg_dump --snapshot` uses, so the backup describes one moment.
- **Checked:** every backup is restored into a throwaway database `<db>_restore_check`, every table's row count must
  match, then that database is dropped (never the real one; the name always ends in `_restore_check`). Without
  permission to create databases (a hosted server) the dump is only read back, and Settings says so. Every file is
  checked against its SHA-256 while it is copied.
- **Chosen in Settings (2026-11-27):** Settings → Data & backups → *Where backups go* takes a folder on the computer
  RecallSpring runs on (typed or pasted: a browser cannot browse the server's folders). *Check folder* creates nothing
  and refuses what cannot hold backups: a relative path, a whole drive or top-level folder, system folders, a file,
  the uploads or secrets folder or a folder holding them, a folder RecallSpring cannot write to. It reports the free
  room, whether it is another disk than the uploads, and a sync app recognised from the path (Dropbox, OneDrive,
  Google Drive, iCloud Drive; a hint only). The choice is kept in `RS_BACKUP_SETTINGS_FILE` (default
  `local-data/backup-settings.json`, not learner data) and replaces `RS_BACKUP_DIR`; *Use the server's folder* goes
  back. Backups already made stay in the old folder (restore from there with `backup-restore --from <old folder>`). Only the
  operator may change it, because a backup holds the whole installation; `RS_BACKUP_SETTINGS_FROM_WEB=false`
  keeps the folder to the server settings (a hosted operator). Refused while a backup runs (same advisory lock);
  audited as `backup.folder_changed` with the old and new folder.
- **Where:** the folder chosen in Settings, else `RS_BACKUP_DIR`, default `local-data/backups` (gitignored), next to
  the uploaded files:
  `snapshots/<YYYYMMDD-HHMMSS UTC>/{db.dump, manifest.json}`, `files/<user>/<ab>/<sha256>` (shared by all snapshots,
  copied once) and `status.json`. Other files in that folder (e.g. hand-made `recallspring-pre-*.dump`) are never
  touched.
- **Kept:** daily backups: the newest of each of the last `RS_BACKUP_KEEP_DAILY` (7) days and of each week of the
  last `RS_BACKUP_KEEP_WEEKLY` (4) weeks by the calendar (2026-12-17: before, the newest weeks that had a backup, so
  after a gap an old week outlived the retention the delete dialogs promise). Less frequent ones: the last `RS_BACKUP_KEEP_LAST` (7), so monthly backups
  reach 7 months back (2026-11-27). The newest is always kept. Files no kept backup needs are removed; if any
  manifest cannot be read, every file is kept.
- **Seen:** Settings → Backups (last backup, what it holds, check, next, folder, size); Today → Needs attention when
  the last attempt failed, there is none yet, or none a day after the scheduled time; History lists backups started from the web
  app; every attempt is audited (`backup.created`, `backup.failed`). Error messages never contain the database
  password (redacted, 300 characters at most).
- **Tools:** `pg_dump`/`pg_restore` from `RS_BACKUP_PG_BIN`, else `PATH`, else, in development and tests only,
  `docker exec` into `RS_BACKUP_DOCKER_CONTAINER` (`recallspring-dev-db-1`, local socket, no password). Production
  images must ship the client tools of the server's major version; the Docker socket is never mounted.
- **Same disk:** the default folder protects against mistakes, a bad migration and a damaged database, not against a
  broken disk or a lost computer. Settings warns while the backup folder is on the same disk as the uploads. Choose
  another disk or a synced folder in Settings (or `RS_BACKUP_DIR`), or copy the folder elsewhere now and then. Without
  encryption, keep backups in places only you can read.
- **Encrypted with a recovery key (2026-11-27):** Settings → Data & backups → *Encryption* → *Turn on* makes an age
  X25519 key pair (pyrage 1.4.0, bindings to rage; `POST /settings/backup/key`, `Cache-Control: no-store`, nothing
  stored, no idempotency record). The private half (`AGE-SECRET-KEY-1…`) is shown once to be downloaded or copied; the
  learner ticks that it is kept off this computer and types its last 4 characters; only then is the public half
  (`age1…`) saved in `RS_BACKUP_SETTINGS_FILE` (`PUT /settings/backup/encryption`). The server can therefore lock
  backups but never open them, and a lost key means those backups cannot be restored by anyone. From then on a
  snapshot holds `db.dump.age` and `secret.json.age` (row counts per table and which sealed file is which upload)
  next to a plain `manifest.json` with totals, the key id and the dump's SHA-256; uploads are sealed once as
  `sealed/<HMAC>.age` (names keyed per installation and key, so they say nothing about the file). The dump is made
  and test-restored in a temporary folder under `RS_RUN_DIR` (`backup-work/`), never in the backup folder, and
  removed afterwards. *Recovery key* › *Make a new key* replaces the key for new backups; older ones still need the key they were made
  with (the manifest names it). Older unencrypted backups are kept (they age out with the usual retention) or,
  when the learner chooses so and confirms, deleted after the first encrypted one (`backup.unencrypted_removed`).
  Audited as `backup.encryption_on` / `backup.key_replaced` with the key id only; no key ever reaches the
  database, the audit log, a log file or a backup. Encryption cannot be turned off from Settings.

#### Restore procedure (never overwrites)

1. Stop the source API and worker before the final restore. `recallspring backup-status` lists the backups.
2. `recallspring backup-restore --database recallspring_restored --storage <empty folder>` (add
   `--key <recovery key file>` for an encrypted backup and `--from <folder>` for backups in a folder used before;
   a wrong key is refused before anything is created; optionally
   `--snapshot <name>`; default `latest`). It refuses the database RecallSpring uses, any database that exists, the
   storage folder in use and any folder that is not empty. It checks row counts, upgrades the recovered schema,
   applies the current deletion journal and copies the surviving files with their checksums checked. Give it
   `--removed-list <file>` if the journal is available at a different path.
3. Set `RS_DATABASE_URL` and `RS_STORAGE_DIR` in `services/api/.env`, and make the same journal available at
   `RS_REMOVED_LIST_FILE`. Start with `scripts/start-local.ps1`. The first start verifies that the journal has not
   changed. Use a fresh restore for the final switch if you started an earlier copy for a drill. Keep the old
   database until you are sure. See [whole-server recovery](restore-from-backup.md#restoring-the-whole-server).

Restore drill, 2026-11-22 (owner's local install): the newest snapshot was restored into a throwaway database and
folder: 36 tables, every row count equal to the manifest, Alembic revision matching, all 27 files with correct
checksums, that day's answers and notes present, and the API started and answered `ready` on the copy. The throwaway
database and folder were then removed.

### Cloud copy to Google Drive, Dropbox, OneDrive or a synced folder (`cloud.py`, 2026-11-27; `cloud_dropbox.py`, `cloud_onedrive.py`, `cloud_folder.py`, 2026-11-28)

Settings → Data & backups → *Cloud copy* uploads the **encrypted** backups to a folder RecallSpring creates in the
learner's Google Drive (`My Drive › RecallSpring backups`), Dropbox (`Dropbox › Apps › RecallSpring › Backups`) or
OneDrive (`OneDrive › Apps › RecallSpring › Backups`), with no sync app. One provider at a time; the local folder
stays the main copy.

- **Needs encryption on.** A snapshot whose manifest is not encrypted is never uploaded; older unencrypted backups stay
  on this computer only.
- **Sign-in:** OAuth device authorization. Google shows a short code the learner types at google.com/device on any
  device; no return address is needed (localhost, home server or hosted work alike). Scope `drive.file` only: the
  app sees only files it created. The app ID comes from the server settings (`RS_CLOUD_GOOGLE_CLIENT_ID`,
  `RS_CLOUD_GOOGLE_CLIENT_SECRET`), never from Git; without them the row says so (docs/cloud-copy-google.md).
- **Sign-in, Dropbox:** OAuth with PKCE and no redirect address: RecallSpring opens Dropbox, the learner allows it,
  and Dropbox shows a code to paste back (it works once, within 30 minutes). App folder access only, permissions
  `files.metadata.read` and `files.content.write`; no `account_info.read`, so no account details and no free room
  (a full Dropbox shows as "Your Dropbox is full" when an upload fails). Only the App key from the server settings
  (`RS_CLOUD_DROPBOX_APP_KEY`), no secret (docs/cloud-copy-dropbox.md).
- **Sign-in, OneDrive:** the same device-code sign-in as Google, at microsoft.com/devicelogin, through
  `login.microsoftonline.com/common` (personal and school or work accounts). Scopes `Files.ReadWrite.AppFolder` and
  `offline_access` only: the app sees only its own folder (`special/approot`), no account details; free room is read
  from the drive quota when Microsoft gives it. Only the Application (client) ID of an app the installation registers
  in its own Entra directory (`RS_CLOUD_ONEDRIVE_CLIENT_ID`), public client, no secret (docs/cloud-copy-onedrive.md).
  A school that blocks code sign-in (Conditional Access, AADSTS53003) is shown as *blocked*, a school whose OneDrive
  refuses the app folder as *not supported*; nothing is connected and wider access is never asked for. Microsoft
  rotates the refresh token on each use and the newest replaces the old one.
- **A synced folder** (iCloud Drive or any other sync app, docs/cloud-copy-synced-folder.md): no sign-in; the
  encrypted backups go into a folder on this computer that a sync app uploads. *Check folder* refuses what
  *Where backups go* refuses, and the backup folder itself or a folder inside it; RecallSpring makes only the last
  folder, the one above must exist, so a missing sync folder or drive is never replaced by a folder on the local
  disk (`folder_missing`: Today says so at once, retries as usual). Each file is written as a hidden `.part` file
  and renamed when complete; the size is read back; room is the free space on that disk. RecallSpring cannot see
  whether the sync app has uploaded it, and Settings says "handed over", not "copied". The folder is kept in the
  backup settings file (`cloud`); when `RS_BACKUP_SETTINGS_FROM_WEB=false`, `RS_CLOUD_FOLDER_DIR` turns the copy on
  by itself (Settings cannot connect anything there) and removing it stops the copy.
- **Grading keys (2026-11-29):** a learner's own AI key for grading in the app is kept only after a test that
  worked, as `secrets_dir/grading-<user id>-<connection id>.age` (several connections, 2026-11-29; the default
  model's connection also as `grading-<user id>.age`, for a rollback), age-encrypted to the server identity: `RS_SECRETS_KEY` when set
  (recommended on a server: then the files are useless without the server's environment), otherwise
  `secrets_dir/server.agekey`, created once, owner-only. Not in the database or backups, never in logs, audit,
  idempotency records or the browser (only its last four characters). Errors keep a short code, never the
  provider's message. Addresses: Azure hosts only for Azure OpenAI; always `https://api.anthropic.com` for Claude
  with Anthropic's key, and only `https://<resource>.services.ai.azure.com/anthropic` for Claude in Foundry (2026-11-29);
  https on the internet for others unless `RS_GRADING_ALLOW_PRIVATE_URLS=true`. A monthly USD limit is required and
  checked before each call. Claude goes through Anthropic's official SDK (`anthropic` 2.14.0, MIT, pinned with
  hashes), given the key and address explicitly, so it never reads `ANTHROPIC_*` variables from the server.
- **Secrets:** only the refresh token is kept, in `secrets_dir` (`cloud-<provider>.bin`, DPAPI on
  Windows, 0600 elsewhere), like the ChatGPT sign-in; the device code or the PKCE verifier waits there while the
  learner signs in (`cloud-<provider>-pending.bin`). Neither reaches the database, a backup, History, logs or the
  browser. The pasted code is used once and never stored or logged. No account name or address is stored.
- **Layout:** the same as the backup folder (`snapshots/<name>/{db.dump.age, secret.json.age, manifest.json}` and
  `sealed/<hmac>.age`; the manifest goes last, so a snapshot is complete when its manifest is there). A folder
  downloaded from drive.google.com, dropbox.com or onedrive.live.com restores with
  `recallspring backup-restore --from <folder> --key <key file> --database <new> --storage <empty folder>`.
- **Day to day:** the worker checks every 10 minutes after its backup check; a copy runs when there is a newer local
  backup (Back up now starts one at once). Only missing files are uploaded, in resumable 8 MiB pieces (10 MiB for
  OneDrive; a dropped piece asks Google how far it got; Dropbox upload sessions resume from the offset Dropbox
  reports; OneDrive upload sessions from the ranges OneDrive still expects); sizes are read
  back; then what the local folder removed (7 daily, 4 weekly or
  the last 7) is removed from the cloud too. One copy at a time (PostgreSQL advisory lock).
- **Failures:** never affect the local backup. Retries wait 15 minutes, 1, 4, then 12 hours; *not enough room* waits
  until the next day. Today → Needs attention shows a failure after a day in a row, and at once when Google,
  Dropbox or Microsoft withdrew access (copying stops until the learner signs in again). If the folder was deleted
  there, it is made again.
- **Disconnect:** forgets the sign-in and asks Google or Dropbox to revoke it (Microsoft has no such call: the row
  says the learner can remove RecallSpring in their Microsoft account); the files stay unless the learner chooses to
  delete them too (asked once more; Dropbox and OneDrive keep deleted files in their own bin for a while).
- **Audited:** `backup.cloud_connected`, `backup.cloud_disconnected` (files kept or deleted), `backup.cloud_failed`
  (once per run of failures), `backup.cloud_files_deleted`. Only the operator may connect or disconnect.
- **Not yet:** a restore command that downloads by itself; telling whether a sync app has finished uploading.

### Off-site copy to Azure Blob (`offsite.py`, 2026-12-08)

Settings → Data & backups → *Off-site copy* (the operator; or `recallspring offsite set --sas - < sas.txt`) uploads the
newest **encrypted** backup once a week to an Azure Blob container, with a key that can only add and list. It runs
next to Cloud copy. Guide: docs/offsite-azure.md.

- **Key:** a container SAS address (`sr=c`, `spr=https`, an `*.blob.core.windows.net` host). Refused: a key with any
  permission beyond Create and List (Add is allowed: it only adds), so none that reads, writes or deletes; an account or blob SAS, a key
  that ends within 7 days, or encryption off. *Check* writes `check/<time>-<random>.txt` and checks it is listed.
  The address is sealed to the server identity in `secrets_dir/offsite-azure.bin` (as grading keys), never in the
  database, a backup, History, the audit, logs, idempotency records or the browser; only the account, container,
  permissions and end date are shown.
- **What goes:** `weekly/<snapshot>/snapshots/<snapshot>/{db.dump.age, secret.json.age, manifest.json}` and
  `weekly/<snapshot>/sealed/<hmac>.age` for every sealed file that snapshot needs, so each weekly copy is a backup
  folder of its own (Azure's lifecycle rule deletes by age; shared files would be deleted under a newer copy). The
  manifest goes last. Block blobs in 8 MiB blocks, each with `Content-MD5`, committed with `If-None-Match: *` and the
  whole file's MD5; then the copy is listed and every size must match.
- **When:** the first good encrypted backup on or after Sunday 00:00 (the server's zone), one per week; *Copy now* any
  time. A run resumes: blobs already there with the right size are skipped (Create cannot overwrite). Failures wait
  15 minutes, 1, 4, 12 hours; a withdrawn key (403) or a paused one waits at least 12 hours. One copy at a time
  (advisory lock). Status in `RS_RUN_DIR/offsite-status.json`.
- **Retention:** Azure's lifecycle rule deletes `weekly/` and `check/` 28 days after creation, soft delete keeps
  them 7 more days; RecallSpring never deletes there (it cannot). The removed-for-good list keeps entries 35 + 7 days
  while the off-site copy is on.
- **Warnings:** Today → Needs attention (the operator) and the phone alert kind *offsite* (on by default): the key
  ends in 60, 30 and 7 days; failing for a day; no copy for 9 days; paused once the key has ended (copying stops,
  local backups go on, until a new key is pasted). Each alert once per event.
- **Audited:** `backup.offsite_on`, `backup.offsite_key_replaced`, `backup.offsite_off`, `backup.offsite_failed`
  (once per run of failures), with the account, container and end date only.
- **Getting it back:** with the operator's own Azure account (azcopy or Storage Explorer); the downloaded
  `weekly/<snapshot>` folder restores with `backup-restore --from <folder>`, or one learner's part with
  `restore-learner --backups <folder>`.
- **Rollback:** no migration. Stop it (or delete `offsite-azure.bin` and `offsite-status.json`); an older version
  ignores both.

### Privacy Notice and Data Retention & Deletion Policy (2026-12-08)

Two public pages on recallspring.org (`site/privacy/`, `site/retention/`; GitHub Pages, so they stay up when a server
is down) describe what RecallSpring does on every server that runs it unchanged, with the defaults. They must match
the code: change them in the same commit as a retention limit, a new kind of data or a new recipient, with a dated
line under *Changes*.

- **The operator (controller):** `RS_OPERATOR_NAME` and `RS_OPERATOR_CONTACT` (an email or an `https://` address;
  control characters and other forms are refused at start). `GET /auth/operator` (public) gives them with the two
  page addresses; the join and sign-in pages and Settings › Data & backups › *Privacy* show them, and Settings ›
  Server reminds the operator while either is empty. Never in Git.
- **The proxy's hosting company is a recipient** (2026-12-31): TLS ends on the proxy, so a proxy on a rented machine
  passes everything on in the clear inside that machine. The notice says so for any server and names the company for
  RecallSpring Cloud; change it when that company changes. RecallSpring cannot see or limit the proxy's own logs: set
  their rotation there, and keep the notice and the retention policy in step with it (Cloud: daily, 14 old files).
- **No words of the learner in an address** (2027-01-01): addresses end up in the API's access log and in the log of a
  proxy in front, which RecallSpring cannot change. So a search is sent in the request's body, and the search words on
  Results and the title and pages of a summary link are after `#`, which a browser never sends (the sign-in page keeps
  that part). `access_log.py` drops the words of older connectors, links and bookmarks from the API's own log. Put new
  free text in the body or after `#`, never in a path or query.
- **Limits the pages promise** (worker, `services/purge.py`, with the 10-minute purge): sign-in records
  (`auth_sessions`) 30 days after they expired or were signed out; audit entries with no actor (a removed account,
  the server's own work) after 12 months; a learner's own History stays as long as the account. Docker keeps each
  container's log to 3 × 10 MB (`compose.yml`, `x-logging`), so IP addresses in the API's access log last until it
  rotates. The rest were already limited: Recently deleted 30 days, exports 24 hours, staged imports 7 days, write
  replays 24 hours, assistant sign-ins (30 days unused, ended ones 30 days, app registrations a year), closed restore
  requests 30 days, backups 7 daily + 4 weekly, the off-site copy 28 + 7 days.
- **Rollback:** no migration. An older version puts search words in addresses again (then the notice must say so) and
  keeps sign-in records and audit entries again; the compose log limit can stay.

### Export (`services/exports.py`, 2026-11-27; everything 2026-12-20)

Settings → Data & backups → *Export* makes a ZIP of everything of one learner as plain files: material, notes, cheat
sheets, explanations, answers and grades, simulations, facts, chats, Focus, History and settings, and the same records
as JSON. What is in it, what is not and the format for programs: `docs/export-format.md`. All courses or a choice, and
any of the parts.

- **Confirm it is you:** making an export and downloading it need the password or a passkey within the last 5 minutes
  (`403 confirm_required`), because a session left open must not be enough to take everything. The learner's confirmed
  address gets a message when one is made (at most three in 24 hours). Assistants cannot make or read one.
- **Complete by test:** which rows are the learner's follows the references of the database, as when an account is
  deleted (`services/purge.py`). Every table is in `PARTS` or in `LEFT_OUT` with a reason
  (`services/export_data.py`), or `tests/test_export_complete.py` fails.
- **Never in it:** another learner's records, password hashes, passkeys' keys, tokens, API keys (nor their last
  characters), two-step sign-in, invitations and other records of the server, and the answer key of a question the
  learner has not answered.
- A file that is missing from storage does not stop the export: the README, the page and `data/manifest.json` name it,
  and the worker logs an error. Look for it in a backup.
- Made by the worker (`make_export` job), no model calls, one at a time per learner, read at one moment of the database
  and in pieces, so a large account does not need much memory. Refused when there is not enough disk space (507).
- Written as `.part`, then renamed, under `storage_dir/exports/<user id>/`; **not encrypted** (the row says so).
  Kept 24 hours, then deleted by the worker; *Delete it now* deletes it at once. A download needs the signed-in
  session (`Cache-Control: no-store`). Today shows a ready export until it is downloaded, and a failed one.
- History: `export.created`, `export.downloaded`, `export.sent_to_drive`.
- **Rollback:** no migration. An older version makes the smaller export again and asks for no confirmation.

### Your cloud folder (`services/my_drive.py`, migration 0040, 2026-11-27; Dropbox 0041, OneDrive 0042, a synced folder 0043, 2026-11-28)

Settings → Data & backups → *Your cloud folder* (called *Your Google Drive* until 2026-11-28) keeps a **readable**
copy of each learner's own material in their own Google Drive, in `My Drive › RecallSpring › <course>/<their
folders>/<file>`, Dropbox, in `Dropbox › Apps › RecallSpring › Material › <course>/…`, or OneDrive, in
`OneDrive › Apps › RecallSpring › Material › <course>/…`. One provider at a time per
learner. It is not a backup (that is Cloud copy, encrypted, for the whole installation) and it is one way:
RecallSpring keeps working from its own copy.

- **Sign-in:** the same device-code sign-in and the same Google app as Cloud copy (`RS_CLOUD_GOOGLE_CLIENT_ID`,
  `RS_CLOUD_GOOGLE_CLIENT_SECRET`), scope `drive.file`, but each learner signs in with their own account. With the
  app published *In production* (docs/cloud-copy-google.md) any Google account can; nothing else to set up.
  Dropbox: the same pasted-code sign-in and Dropbox app as Cloud copy (`RS_CLOUD_DROPBOX_APP_KEY`), each learner
  with their own account (docs/cloud-copy-dropbox.md). Dropbox names are unique regardless of letter case, so a
  second file that differs only in case gets " (1)"; renames are moves within the app folder.
  OneDrive: the same code sign-in and Microsoft app as Cloud copy (`RS_CLOUD_ONEDRIVE_CLIENT_ID`), each learner with
  their own account (docs/cloud-copy-onedrive.md). Names OneDrive refuses (`" * : < > ? / \ |`, a trailing dot or
  space, `CON`, `desktop.ini` and the like) are made safe with `_`; a clash regardless of case gets " 1"; uploads
  are 10 MiB pieces.
  A synced folder (docs/cloud-copy-synced-folder.md): the operator chooses one folder on the server
  (`drive_folder` in the backup settings file, or `RS_DRIVE_FOLDER_DIR`); each learner who uses it gets
  `<folder>/<sign-in name>/<course>/…`, numbered when another learner's subfolder has the same name regardless of
  case, so two learners never share one. A learner cannot type a path (it would write anywhere on the server's
  disk), and only the operator sees the server's own path. The folder syncs to the account of whoever runs
  RecallSpring, and Settings tells both sides so. Items are referred to by their path inside the folder; a renamed
  course or folder renames it there and updates the references under it. *Stop offering the synced folder* leaves
  learners' files in place; their copying stops with a plain message (Today at once). Audited as
  `drive.folder_changed`.
- **Secrets:** each learner's refresh token is kept in `secrets_dir/drive-<user id>.bin` (DPAPI on Windows, 0600
  elsewhere); the device code waits in `drive-<user id>-pending.bin`. Neither reaches the database, a backup,
  History, logs or the browser. No account name or address is stored. The database keeps only the connection state
  (`drive_connections`, with the provider) and which cloud item holds which course, folder or file
  (`drive_items`). Connecting another provider than before forgets the old items (its files stay where they are).
- **What is copied:** material added after connecting. Material from before is copied only with *Copy what is
  already here*, which shows how many files and how much first. Renamed courses and folders are renamed in Drive;
  a folder deleted (or in the bin) in Drive is made again and its files copied again. Moving a folder in RecallSpring
  does not move it in Drive. Material deleted in RecallSpring stays in Drive (it is the learner's copy).
- **Day to day:** the worker looks every minute for waiting material (up to 200 files a run), with a lock per
  learner; uploads are resumable 8 MiB pieces. A failure waits 15 minutes, 1, 4 and 12 hours (no room: until
  tomorrow); Today shows a failing copy after a day, and withdrawn access at once (nothing else stops).
- **Exports:** with *Exports go here too* on, Export offers *To my cloud folder*: the finished ZIP is uploaded to
  `Exports` in that folder and deleted here. If the upload fails, the ZIP stays here to download and Today says so.
- **Disconnect** forgets the sign-in and asks Google or Dropbox to withdraw it (OneDrive: it only forgets it). The
  files stay unless the learner chooses *Delete everything RecallSpring made there* (asked once more), which deletes
  the RecallSpring folder.
- History: `drive.connected`, `drive.copy_existing`, `drive.failed` (once per failing streak), `drive.disconnected`
  (files kept or deleted).
- Rollback: migration 0043 only widens `drive_connections.provider` to allow `folder` and makes `root_id` and
  `drive_items.drive_id` text (paths are longer than cloud ids; `alembic downgrade 0042` is refused while a learner
  uses a synced folder, so disconnect first); migration 0042 only widens `drive_connections.provider` to allow `onedrive` (`alembic downgrade 0041` is
  refused while a learner has OneDrive connected, so disconnect first); migration 0041 only widens
  `drive_connections.provider` to allow `dropbox` (`alembic downgrade 0040`
  is refused while a learner has Dropbox connected, so disconnect first); migration 0040 only adds the two tables
  (`alembic downgrade 0039` drops them); the files in Drive and the
  token files are untouched by a downgrade, so disconnect first.

### Review now runs (`services/review_runs.py`, migration 0045, 2026-11-28)

A Review now run keeps the questions of one review through a course's due concepts and the answer in force for each,
so the learner can leave and continue at the first question without an answer. No model is called and no review date
changes except through grades.

- **Answers first:** every answer is an ordinary attempt, committed before anything grades it. The note for the
  assistant (`attempts.learner_note`, at most 1000 characters) is stored with it, sent to assistants as learner
  material apart from the answer, and never graded.
- **Change answer:** only while an open answer waits for a grade and nothing graded it, not even the learner. The
  earlier attempt keeps its text, gets status `replaced` and `replaced_by_id`; it is refused for grading (web
  evaluation, connector and self-assessment), left out of the answer lists and the week, and kept in the export.
  History: `attempt.replaced`, `review_run.started`, `review_run.finished`, `review_run.ended`, `review_run.expired`.
- **Multiple choice** is asked only for a concept without an open question and checked at once
  (`deterministic-mcq-review-v1`): a correct choice counts as Partial (2), a guess has low confidence and never counts
  as known.
- **Ending:** a run ends when every question has an answer, when the learner ends it, or 3 days after it was last used.
- Rollback: `alembic downgrade 0044` drops `review_runs` and `review_run_items`, `learner_note` and `replaced_by_id`;
  replaced attempts become `not_applicable` so the older app never offers them for grading. Export first to keep the
  notes. The older app ignores the new columns.

### Cheat sheets (`services/cheat_sheets.py`, migration 0044, 2026-11-28)

One printable sheet per exam: key points and formulas from the material and what the learner's notes add, written
by the assistant only when the learner asks (`write_cheat_sheet`); nothing is generated in the background.

- **Sources:** every point or formula names sections of the exam's course, every note line a live note of that
  course; lines without one are refused. Text and LaTeX are stored as data and drawn by the page (formulas through
  the app's MathML renderer); nothing the model sends is run as HTML, CSS or script.
- **The learner's changes:** pin, hide, edit for this sheet only (`edited_text`; the original line, the note and the
  material stay as they were) and remove (soft delete, with Undo). A new write replaces only the assistant's own
  unpinned, unedited lines. History: `cheat_sheet.written`, `cheat_sheet.options_changed`, `cheat_sheet.line_changed`.
- **Print:** the page prints only the sheet (A4, one header line with the course, exam and date, page numbers; no
  logo or watermark). The `@page` rule is a constructed stylesheet while the page is open, because the
  Content-Security-Policy allows no `<style>` elements. Fitting a length is done in the browser: 9 pt down to 7 pt,
  then the strongest concepts are left out (never one with a pinned line), and the page lists them.
- **Export:** with notes, `<course>/cheat sheets/<exam>.md`.
- Rollback: migration 0044 only adds `cheat_sheets` and `cheat_sheet_items`; `alembic downgrade 0043` drops them and
  every cheat sheet with them, so export first if they should be kept. The app before this change does not read the
  tables.

### FSRS-6 shadow report (ADR-014 §5)

`recallspring shadow-report [--username <name>] [--save]` prints what FSRS-6 in shadow would have done, for the
owner's checkpoint before phase B. It only reads (no model calls, nothing changes). `--save` also writes Markdown
and JSON to `local-data/reports/` next to the uploaded files: private learner data, never committed, never sent
anywhere. After installing migration 0033 run `recallspring recompute-reviews` once, so the shadow covers answers
given before it existed. A failure in the shadow is logged without learner data and never stops an answer or a grade.

Since 2026-12-31 (migration 0085) it is each learner's choice in Settings › Data & backups › Compare review methods:
off on RecallSpring Cloud until they turn it on, on elsewhere until they turn it off. Turning it off deletes the rows at
once; the worker deletes those of an earlier version. A report saved with `--save` is a file of the operator's and is not
deleted with them: remove it when it is no longer needed. Rolling back to 0084 drops only the choice.

### Addresses that are secrets stay out of the log (2026-12-31)

httpx writes the whole address of every request to the log at INFO. Two addresses are secrets themselves: the ntfy topic
of the operator's alerts and the signed address (SAS) of the off-site copy. `runtime.quiet_http_clients` lets only its
warnings through, in the API, the worker and the log file. A server that ran an earlier version may still have them in
its log: after the update choose a new ntfy topic and a new SAS key, and do not share older logs.

### Docker install (`infra/docker`, `.github/workflows/release.yml`, 2026-11-28)

The one-command install for any computer with Docker (docs/install-docker.md). No migration; it adds no tables.

- **Image:** one image for `api`, `worker`, `mcp` and the one-shot `migrate` step; base images pinned by digest,
  Python wheels built in a separate stage and installed with `--require-hashes`, the web app built in the image.
  It runs as uid 10001 with `RS_ENVIRONMENT=production` (no API docs). Windows-only packages are dropped from the MCP
  lock for Linux (`infra/docker/linux_lock.py`).
- **Containers:** read-only root file system, tmpfs `/tmp`, `cap_drop: ALL`, `no-new-privileges`, memory and pid
  limits, the user's uid/gid; no host network, no privileged mode, no Docker socket. Ports on 127.0.0.1 only.
  PostgreSQL 16 sits on an internal network with no port and no way out. Writable: `./data` (or `RS_DATA_HOST_DIR`),
  the backups folder and an optional sync folder (`compose.local.yml`).
- **First account:** the loopback check of first run cannot work behind Docker's network, so the install issues a
  **setup link** (`recallspring setup-link`, `setup_link.py`): a 12-character one-time code (Crockford base32, about
  60 bits), only its SHA-256 kept in `RS_SECRETS_DIR/setup-link.json` (0600), valid 24 hours (1-168), one at a time,
  cleared when the first account is made, refused once any account exists. It travels after `#` in the link, so it
  never reaches a server log; the page takes it from the address and removes it. Wrong codes count against the login
  limiter (`setup|<client>`), 429 after too many. In production the first-run page needs the code; on a home server
  (not loopback) it is accepted when a link is pending. Audited as `setup_link`.
- **Folders:** `RS_BACKUP_FOLDERS_FROM_WEB=false` (set by the image) locks only the backup folder and the synced
  folders in Settings (shown read-only, 409 `folder_locked` / `cloud_folder_locked` on change), because a container
  can only write where it was given a mount. Schedule, encryption and the cloud copy stay in Settings.
- **Structure changes:** the `migrate` service runs `recallspring upgrade-db` before `api` and `worker` start; it backs
  up first when the database is behind and holds data, and refuses to migrate when that backup fails.
- **Install and update:** `install.sh` / `install.ps1` check Docker, 4 GB disk, 2 GB memory and free ports, ask, then
  verify `compose.yml`, `images.env` and the helper against `SHA256SUMS`, whose own hash is written into the install
  script at release time. `.env` (random 48-hex-digit database password) is 0600 or, on Windows, an ACL for the user
  only. `recallspring update` backs up first, keeps `*.previous`, and goes back to the old image by itself when the
  new one does not become ready.
- **Rollback:** restore into a new database (`admin backup-restore`), then `RS_DB_NAME` and `RS_STORAGE_DIR` in `.env`
  switch to it; the old database is kept (docs/install-docker.md > Going back). Tested locally on 2026-11-28 in a
  separate Compose project on other ports: install, setup link, backup and restore check, upload processed by the
  worker, connector initialize over HTTP, stop/start, restore and switch, from Git Bash and from Windows PowerShell; the full image converted a document
  with LibreOffice as uid 10001 on a read-only file system, and the arm64 image started under emulation.
- **Release:** a version tag builds amd64 and arm64 images to ghcr.io with SBOM, provenance and attestations, and
  publishes the release files as a draft first. Not run yet; the first release needs the owner's approval, and so
  does making the package public.

Still required before a VPS release: an encrypted copy **off the VPS** to an owner-approved destination (owner choice
2 in docs/10) and a restore drill there; the local backups above do not replace it.

## Rollout stages with approval gates

**Stage A — Offline/local development**: unit/integration tests, ephemeral Postgres, fake AI adapter, no ProtectedApp access.  
**Stage B — Local AI feasibility**: validate the Claude Desktop connector locally; later SIWC OAuth/streams and, optionally, an Anthropic API key smoke test with a USD limit — all without production deployment.  
**Stage C — Isolated VPS private deployment**: only after owner approval, disk/memory check, offsite backup; new project isolated, loopback only, without host Nginx change.  
**Stage D — External HTTPS**: after approved DNS/FQDN and certificate plan, add *new* Nginx vhost, `nginx -t`, approved graceful reload, external TLS test.  
**Stage E — Monitoring**: compare before/after ProtectedApp health, CPU/memory/disk, requests, uptime; roll back RecallSpring immediately if ProtectedApp degrades.

Even a reload normally considered graceful is a change to shared host infrastructure and requires approval. Do not promise mathematically guaranteed zero downtime; the engineering objective is **zero intentional interruption** plus tightly controlled rollout and safe rollback.

## Baseline and verification checklist

1. Capture running ProtectedApp container IDs and uptime (read-only), and identify owner-provided health URLs (do not guess them).
2. Record `df -h`, `free -h`, `docker stats --no-stream`, `ss -lntp`, Docker projects and Nginx syntax validation.
3. Deploy ONLY `recallspring` with explicit Compose file and project flags once approved.
4. Validate RecallSpring health via `curl http://127.0.0.1:4317/...` from host.
5. Confirm ProtectedApp container IDs unchanged, response health unchanged, Nginx existing site unchanged and no new public bind except allowed Nginx HTTPS.
6. Roll back RecallSpring changes alone on resource pressure or degraded ProtectedApp latency. Do not stop ProtectedApp, Docker daemon, or global Nginx service.
7. After SSL and DNS changes, repeat external functional, security and backup restore checks.

## Rollback

Owner-authorized rollback must stop/disable **only RecallSpring** services and remove only newly added RecallSpring Nginx site/cert hooks. Preserve database/volumes by default; never delete learner data as part of a rollback. Host Nginx can be gracefully reloaded after approval and a valid config test. Re-verify existing production app.

## Security release blockers

No secure auth, unencrypted public login, exposed DB port, missing offsite backup, failing restoration, an enabled AI provider whose official terms or eligibility are unverified, active prompt injection into tools, executable AI-generated HTML/JS, or ProtectedApp impact => **no production release**.
