# Restore one learner from a backup

What a learner deletes waits in **Recently deleted** for 30 days; they bring it back themselves. After that (or at
once with **Delete now**) it is gone for good, and only a backup still has it. A learner who needs it back asks the
operator in **Settings › Data & backups › Restore from a backup**; the operator restores it with one command on the
server (2026-12-08). The command never replaces anything the learner has now, and reads nothing of anyone else.

## Restoring the whole server

Use the [Docker recovery procedure](install-docker.md#7-going-back-restore-a-backup), or the same
`recallspring backup-restore` command on a native install. It validates the dump in a new database, applies current
migrations, removes permanently deleted accounts and material, and copies only the files still referenced. Keep the
source instance stopped while preparing the final restore and switching.

The deletion journal (`RS_REMOVED_LIST_FILE`) contains IDs, timestamps and reasons. The database and file
snapshots do not carry the later deletions needed for recovery. Every backup also writes a copy of the journal next
to the snapshots, `recovery/removed-for-good.jsonl` in the backup folder (2026-12-17), and every removal for good
refreshes that copy at once, when the backup folder holds a good backup and its disk is connected (2026-12-17). So a
lost data disk can be recovered with everything removed until that moment. If the backup disk was unplugged, the
copy is only as new as the last removal while it was connected. Losing the data disk and the backup disk together
(the whole site) needs a journal copy kept elsewhere. To keep the journal itself on another disk, stop RecallSpring, move its complete file, then set the new path.
Supply a recovered copy with `--removed-list <file>` and make it available as `RS_REMOVED_LIST_FILE` on the
recovered instance before starting it. The backup folder and the copy can be on a disk mounted read-only: recovery
only reads them (2026-12-17).

Rehearsed 2026-12-17 on an isolated instance with the release image: an encrypted backup, then *Delete now* on a
course and a deleted account; the database and the data disk (with the live journal) were then discarded. A new
database server recovered from the read-only backup folder with the recovery key and
`recovery/removed-for-good.jsonl`: only the kept course and its file came back, the deleted account could not sign
in, and the first start confirmed the journal.

Recovery refuses a missing or invalid journal and snapshots older than its coverage. If an older installation has
no journal and you can verify no permanent deletions occurred after the backup, you can supply a journal with a
single coverage line such as `{"history_after":"2026-12-01T00:00:00+00:00"}`. Use the verified time before the
snapshot and end the line with a newline. A fresh backup establishes coverage for its own snapshot and newer ones.
Before opening the restored
database, RecallSpring checks that the journal is the same one it used during recovery. If it has changed, restore
again to a fresh target.

Users sign in again and set up their passkeys again. Two-step sign-in stays on: recovery codes work, and authenticator
apps do if the server's key is the same (put a saved `server.agekey` in the new `secrets` folder before the first
start). Everyone who uses it is asked to make new recovery codes ([two-step-sign-in.md](two-step-sign-in.md)). Assistants and transcription nodes reconnect with fresh
credentials. Old invitation and password reset links are invalidated. Password hashes are restored as of the snapshot.

## What comes back

- One course (with its notes, files, concepts, questions, answers and grades, exams and facts), or everything of
  that learner that a backup has and the account no longer has.
- Only what is **missing**. A row that exists now is never changed. A course whose name is taken now comes back as
  "Name (restored)".
- Never what the learner removed with *Delete now*, unless they ticked "I removed it myself with Delete now" in the
  request **and** you pass `--include-deleted-on-purpose`. That is your decision: they deleted it on purpose, so ask
  yourself whether bringing it back is what they want.
- Never a deleted account, sign-ins, two-step sign-in, connector tokens, passkeys, keys, grading connections, usage, jobs, the audit,
  exports or caches.
- Review dates and fact schedules are worked out again from what came back (no model calls).

The learner's space allowance may be exceeded by a restore (it is their own data); they see the usual note and
cannot upload until they are under it again.

## The steps

A request shows in **Settings › Server › Restore requests** (with a badge on *Server*, and a push to your phone if
alerts are set up). Each request shows the command to run. Mark it **In progress** when you start, so the learner
knows (they can no longer withdraw it).

1. **Find the backups that hold it** (nothing is changed):

   ```sh
   recallspring restore-learner --request 7f3c2a91 --identity - < recovery-key.txt
   ```

   The first 8 characters of the request id are enough. `--identity -` reads the recovery key from stdin; it is kept
   in memory only (never written to disk, a log or the database). Without encryption, leave out `--identity` and the
   redirect. From another computer, pipe the key over SSH so it never lands on the server:

   ```sh
   ssh <server> 'recallspring restore-learner --request 7f3c2a91 --identity -' < recovery-key.txt
   ```

   With the Docker install, use the command in the install folder: `recallspring admin restore-learner --request
   7f3c2a91 --identity - < recovery-key.txt` (the key passes through to the API container). The same goes for every
   command below.

2. **Dry run** with the backup you chose (its name, or a date for the newest of that day):

   ```sh
   recallspring restore-learner --request 7f3c2a91 --from 2026-11-26 --identity - < recovery-key.txt
   ```

   It does everything in a transaction that is rolled back and prints what would come back and what is skipped.
   Several courses with that name in the backup: add `--course-id <id>` from the list it prints.

3. **Apply**:

   ```sh
   recallspring restore-learner --request 7f3c2a91 --from 2026-11-26 --apply --identity - < recovery-key.txt
   ```

   The request becomes **Done**; the learner sees what came back in Settings and in History.

**From a copy elsewhere:** `--backups <folder>` reads the backups from another backup folder instead of this
server's, for example a weekly copy downloaded from Azure (docs/offsite-azure.md) or a folder from Cloud copy:

```sh
recallspring restore-learner --request 7f3c2a91 --backups ./offsite --from 2026-12-06 --identity - < recovery-key.txt
```

"Everything that is missing" takes one backup per run. If an older backup has more, run it again with that one;
each run only fills in what is still missing.

If it cannot be done (the backups no longer reach that far back, it was a deleted account, or you decide not to bring
back something removed with *Delete now*), close the request with a sentence for the learner: **Not possible…** in
Settings, or

```sh
recallspring restore-requests close 7f3c2a91 --not-possible "The backups no longer reach back to October."
```

`recallspring restore-requests` lists the requests.

## How it works

- The backup's dump is restored into a throwaway database `<database>_restore_learner`, upgraded to the current
  structure with the migrations, and dropped afterwards; an encrypted dump is decrypted into a temporary folder under
  `RS_RUN_DIR/backup-work/` that is removed afterwards. The database user needs permission to create databases (as for
  the backup check).
- Files are copied from the backup and checked against their SHA-256.
- Everything removed for good is listed, with its reason, in the removed-for-good list (`RS_REMOVED_LIST_FILE`).
  It decides what may come back. What a learner's restore brought back is marked, so it stays.
- Audited as `restore.requested`, `restore.in_progress`, `restore.not_possible`, `restore.done` and
  `restore.withdrawn`.

## Alerts to your phone

**Settings › Server › Alerts** sends a short push through [ntfy](https://ntfy.sh) (Android and iOS) or any webhook
that accepts a plain-text POST: when a learner asks for a restore, a backup fails or none was made for 2 days, disk
space is low (under 5 GB) and, if you turn it on, when no transcriber has been seen for 30 minutes. Use a long, random
ntfy topic: anyone who knows it can read the alerts. Alerts never name a learner or a course. Thresholds:
`RS_ALERT_BACKUP_DAYS`, `RS_ALERT_DISK_GB`, `RS_ALERT_TRANSCRIBER_MINUTES`.

## Practise it

Once a quarter, restore a test learner's course into a test account on a copy of the server, so the recovery key and
the steps are known to work before a learner needs them.
