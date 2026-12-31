"""Owner administration CLI. There is no public sign-up: the single owner account is created here.

recallspring create-owner --username <name>      (password is prompted, never passed as an argument)
recallspring reset-password --username <name>    (new password, prompted twice; signs out every session)
recallspring remove-second-step --username <name>
                                                 (the operator lost their app, passkeys and recovery codes: turns
                                                 two-step sign-in off at once and signs out every session)
recallspring server-key [--check -]              (where the key is that encrypts AI keys and app sign-in secrets;
                                                 --check compares a saved copy from stdin, never prints it)
recallspring seed-demo --username <name>         (adds a clearly labelled demo course)
recallspring worker [--once]                     (processes source extraction jobs; no model calls)
recallspring connector-token --username <name> [--client codex|antigravity]
                                                 (writes a connector token to a private file)
recallspring backup [--if-due]                   (database + uploaded files, checked by a test restore)
recallspring backup-status                       (last backup, kept snapshots, location)
recallspring backup-restore --database <new> [--snapshot <name>|latest] [--storage <empty folder>]
                            [--key <recovery key file>] [--from <backup folder>]
                                                 (restores into a NEW database / folder; never overwrites)
recallspring recompute-reviews                   (replays every review state with the current scheduler policy;
                                                 a derived cache, evidence untouched, no model calls)
recallspring shadow-report [--username <name>] [--save]
                                                 (what FSRS-6 in shadow would have done; local, no model calls;
                                                 --save writes it under local-data/reports)
recallspring setup-link [--url <address>] [--hours 24]
                                                 (a one-time link for the first account, e.g. in Docker)
recallspring upgrade-db [--no-backup]            (backs up a database that holds data, then updates its structure;
                                                 replays review states of an older scheduler policy)
recallspring restore-requests [list | close <id> --not-possible "<why>"]
                                                 (learners' requests to restore something from a backup)
recallspring restore-learner --request <id> [--from <snapshot or date>] [--course-id <id>]
                             [--include-deleted-on-purpose] [--apply] [--identity -|<key file>]
                             [--backups <folder>]
                                                 (without --from: which backups hold it; with --from: a dry run;
                                                 --apply restores what is missing; the recovery key on stdin;
                                                 --backups: e.g. a weekly copy downloaded from Azure)
recallspring offsite [status | set --sas - | copy | stop]
                                                 (the weekly off-site copy to Azure Blob; the key on stdin)
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select

from . import clock
from .db import new_session
from .models import Concept, Course, Question, QuestionConcept, SyllabusItem, User
from .security import fold_username, hash_password
from .services.events import audit

DEMO_TITLE = "Demo — Cellular respiration (sample data)"


def create_owner(username: str, timezone: str | None = None) -> int:
    from .config import get_settings
    from .services import timezones

    zone = timezone or get_settings().default_timezone
    if zone not in timezones.names():
        print(f"Unknown time zone {zone!r} (use an IANA name such as Europe/Ljubljana).", file=sys.stderr)
        return 2
    password = getpass.getpass("New password (min 12 characters): ")
    if len(password) < 12:
        print("Password must have at least 12 characters.", file=sys.stderr)
        return 2
    if getpass.getpass("Repeat password: ") != password:
        print("Passwords do not match.", file=sys.stderr)
        return 2
    with new_session() as db:
        if db.scalar(select(User).where(User.username == fold_username(username))):
            print(f"User {username!r} already exists.", file=sys.stderr)
            return 1
        user = User(
            username=fold_username(username), password_hash=hash_password(password), timezone=zone, role="operator"
        )
        db.add(user)
        db.flush()
        audit(db, actor_id=user.id, action="user.created", target_type="user", target_id=user.id)
        db.commit()
    print(f"Owner account {username!r} created.")
    return 0


def rename_user(old: str, new: str) -> int:
    """Give an account another sign-in name (ADR-016 §10). Needed before migration 0069 when two names differ only
    in capitals; the new name is stored in small letters. Sessions, passkeys and connector tokens keep working."""
    import re

    from sqlalchemy import func, update

    name = fold_username(new)
    if not re.fullmatch(r"[a-z0-9._@-]{3,64}", name):
        print("The new name needs 3 to 64 letters, digits or . _ @ -", file=sys.stderr)
        return 2
    # Only the id and the name: this runs on a database that stopped before migration 0069, which lacks the users
    # columns of later migrations (onboarded_at, 0074).
    with new_session() as db:
        user_id = db.scalar(select(User.id).where(User.username == old.strip()))  # the exact spelling first
        if user_id is None:
            found = list(db.scalars(select(User.id).where(func.lower(User.username) == old.strip().lower())))
            if len(found) > 1:
                print(f"Several accounts match {old!r} in other capitals; give the exact spelling.", file=sys.stderr)
                return 1
            user_id = found[0] if found else None
        if user_id is None:
            print(f"User {old!r} not found.", file=sys.stderr)
            return 1
        if db.scalar(select(User.id).where(func.lower(User.username) == name, User.id != user_id)):
            print(f"The name {name!r} is taken.", file=sys.stderr)
            return 1
        db.execute(update(User).where(User.id == user_id).values(username=name))
        audit(db, actor_id=None, action="user.renamed", target_type="user", target_id=user_id, details={"by": "cli"})
        db.commit()
    print(f"Renamed: the account now signs in as {name!r}.")
    return 0


def reset_password(username: str) -> int:
    """For when nobody can sign in: a new password, every session signed out, recorded in History. Passkeys and
    connector tokens are not affected."""
    from .api.auth import set_password
    from .services import account_notices, addresses

    with new_session() as db:
        user = db.scalar(select(User).where(User.username == fold_username(username)))
        if user is None:
            print(f"User {username!r} not found.", file=sys.stderr)
            return 1
        password = getpass.getpass("New password (min 12 characters): ")
        if len(password) < 12:
            print("Password must have at least 12 characters.", file=sys.stderr)
            return 2
        if getpass.getpass("Repeat password: ") != password:
            print("Passwords do not match.", file=sys.stderr)
            return 2
        signed_out = set_password(db, user, password, None)
        audit(
            db,
            actor_id=user.id,
            action="auth.password_reset",
            target_type="user",
            target_id=user.id,
            details={"via": "command", "signed_out": signed_out},
        )
        account_notices.add(db, user.id, account_notices.COMMAND)
        addresses.tell(db, user, "password_on_server")  # the worker sends it
        db.commit()
    print(f"Password for {username!r} changed; {signed_out} session(s) signed out.")
    return 0


def remove_second_step(username: str) -> int:
    """For an operator who lost their app, passkeys and recovery codes. Learners have Settings › Server and 72 hours."""
    from .errors import ApiError
    from .services import second_step_removal

    try:
        name, signed_out = second_step_removal.remove_for_operator(fold_username(username))
    except ApiError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    print(f"Two-step sign-in is off for {name!r}; {signed_out} session(s) signed out. The password did not change.")
    print("Sign in and turn it on again in Settings > Account & system > Sign-in.")
    return 0


def server_key(check: str | None) -> int:
    """The server's own key is in no backup, so the operator keeps a copy (docs/two-step-sign-in.md). Only its public
    part is ever printed; a copy is read from stdin, so it lands in no shell history."""
    import pyrage

    from .ai import keys
    from .config import get_settings

    public = str(keys._identity().to_public())  # noqa: SLF001 - same package
    if check is None:
        set_ = get_settings().secrets_key is not None
        print(f"Key: {'RS_SECRETS_KEY in the settings' if set_ else keys._dir() / keys.SERVER_KEY_FILE}")  # noqa: SLF001
        print(f"Public part: {public}")
        print("Keep a copy of the key apart from the backups; check it with: recallspring server-key --check -")
        return 0
    if check != "-":
        print("Usage: recallspring server-key --check - < copy.txt  (the copy on stdin)", file=sys.stderr)
        return 2
    try:
        copy = pyrage.x25519.Identity.from_str(sys.stdin.read(4096).strip("\ufeff \r\n\t"))
    except (pyrage.IdentityError, ValueError):
        print("That is not a server key. Copy the whole line that starts with AGE-SECRET-KEY-1.", file=sys.stderr)
        return 1
    if str(copy.to_public()) != public:
        print("That is a key, but not the one this server uses now.", file=sys.stderr)
        return 1
    print("The copy is the key this server uses.")
    return 0


def seed_demo(username: str) -> int:
    with new_session() as db:
        user = db.scalar(select(User).where(User.username == fold_username(username)))
        if user is None:
            print(f"User {username!r} not found. Run create-owner first.", file=sys.stderr)
            return 1
        if db.scalar(select(Course).where(Course.user_id == user.id, Course.title == DEMO_TITLE)):
            print("Demo course already exists.")
            return 0
        course = Course(
            user_id=user.id, title=DEMO_TITLE, description="Labelled demo data for trying RecallSpring. Safe to delete."
        )
        db.add(course)
        db.flush()
        topic = SyllabusItem(user_id=user.id, course_id=course.id, title="Energy release in cells", position=0)
        db.add(topic)
        db.flush()
        concepts = {
            "Glycolysis": "Splits glucose into two pyruvate molecules in the cytoplasm, yielding a small net ATP "
            "gain and NADH.",
            "Citric acid cycle": "Oxidises acetyl-CoA in the mitochondrial matrix, producing CO2, NADH and FADH2.",
            "Oxidative phosphorylation": "Uses the electron transport chain and a proton gradient to produce "
            "most of the ATP.",
        }
        rows = {}
        for term, definition in concepts.items():
            c = Concept(
                user_id=user.id,
                course_id=course.id,
                syllabus_item_id=topic.id,
                term=term,
                definition_draft=definition,
                source_confidence="inferred",
            )
            db.add(c)
            rows[term] = c
        db.flush()
        q = Question(
            user_id=user.id,
            course_id=course.id,
            bloom_level=4,
            prompt="Compare glycolysis and the citric acid cycle: where does each happen, what goes in, and "
            "what does each contribute to the cell's ATP supply?",
            rubric={
                "expected_points": [
                    "Glycolysis happens in the cytoplasm; the citric acid cycle in the mitochondrial matrix",
                    "Glycolysis starts from glucose; the cycle oxidises acetyl-CoA from pyruvate",
                    "Both produce reduced carriers (NADH, FADH2) that feed oxidative phosphorylation",
                ]
            },
            source_refs=[],
            provenance={"origin": "demo_seed"},
            created_at=clock.now(),
        )
        db.add(q)
        db.flush()
        for term in ("Glycolysis", "Citric acid cycle"):
            db.add(QuestionConcept(question_id=q.id, concept_id=rows[term].id))
        db.commit()
    print(f"Demo course created: {DEMO_TITLE}")
    return 0


def default_token_file(client: str = "claude") -> Path:
    """Claude Desktop, Codex and Antigravity each get their own file, so revoking one never disconnects another."""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "RecallSpring" if base else Path.home() / ".config" / "recallspring"
    return root / ("connector-token" if client == "claude" else f"{client}-connector-token")


def connector_token(username: str, label: str | None, path: Path, client: str = "claude") -> int:
    """Create a connector token and write it to a private file; the token is never printed."""
    from .api.settings import issue_token

    with new_session() as db:
        user = db.scalar(select(User).where(User.username == fold_username(username)))
        if user is None:
            print(f"User {username!r} not found. Run create-owner first.", file=sys.stderr)
            return 1
        row, token = issue_token(db, user.id, label, client)
        written_label = row.label
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)
        os.replace(tmp, path)
        db.commit()
    print(f"Connector token '{written_label}' written to {path}")
    print("Revoke it any time in RecallSpring settings (or create a new one with this command).")
    return 0


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def backup_now(if_due: bool) -> int:
    from . import backup

    if if_due and not backup.due():
        print("No backup due.")
        return 0
    try:
        view = backup.run("cli")
    except backup.BackupError as exc:
        print(f"Backup failed ({exc.code}): {exc.message}", file=sys.stderr)
        return 1
    last = view["last"]
    print(f"Backup {last['snapshot']} (UTC) in {view['location']}")
    print(f"  database: {last['tables']} tables, {last['rows']} rows, dump {_size(last['dump_bytes'])}")
    print(f"  files: {last['files']} ({last['files_copied']} new), {_size(last['files_bytes'])}")
    if last["files_missing"]:
        print(f"  WARNING: {last['files_missing']} uploaded file(s) were missing from storage")
    print(f"  check: {last['check']}; kept snapshots: {len(view['snapshots'])}; removed: {last['removed_snapshots']}")
    return 0


def backup_status() -> int:
    from . import backup

    view = backup.status_view()
    print(f"Backups {'on' if view['enabled'] else 'OFF'}, {view['schedule_label'].lower()}, in {view['location']}")
    if view["same_disk_as_storage"]:
        print("  Same disk as the uploaded files: choose another disk or a synced folder in Settings.")
    enc = view["encryption"]
    print(f"  encryption: {'on, key ' + enc['key_id'] if enc['on'] else 'off'}")
    print(f"  last good: {view['last_success_at'] or 'never'}; next due: {view['next_due']}")
    if view["last_error"]:
        print(f"  LAST ATTEMPT FAILED ({view['last_error']['code']}): {view['last_error']['message']}")
    print(f"  snapshots (UTC, newest first): {', '.join(view['snapshots']) or 'none'}; {_size(view['disk_bytes'])}")
    print(f"  tools: {view['tools'] or 'pg_dump not found'}")
    return 0


def backup_restore(
    snapshot: str,
    database: str,
    storage: Path | None,
    key: Path | None = None,
    root: Path | None = None,
    removed_list: Path | None = None,
) -> int:
    from . import backup

    try:
        result = backup.restore(snapshot, database, storage, key_file=key, root=root, removed_list=removed_list)
    except backup.BackupError as exc:
        print(f"Restore refused or failed ({exc.code}): {exc.message}", file=sys.stderr)
        return 1
    print(f"Restored backup {result['snapshot']} into the new database {result['database']} ({result['rows']} rows).")
    print(f"  Removed {result['purged_rows']} rows covered by permanent deletions.")
    print("  Sign in and reconnect again after switching. Keep the current deletion journal available at startup.")
    if result["storage"]:
        print(f"  {result['files']} of {result['files_expected']} files copied to {result['storage']}")
    if os.environ.get("RS_IMAGE_VERSION"):  # the Docker image (docs/install-docker.md > Going back)
        print("Nothing was switched. To use it, run `recallspring stop`, then add to .env next to compose.yml")
        print(f"  RS_DB_NAME={result['database']}")
        if result["storage"]:
            print(f"  RS_STORAGE_DIR={result['storage']}")
        print("and run `recallspring start` (it updates the structure first). Keep the old database until sure.")
        return 0
    print("Nothing was switched. To use it, stop RecallSpring, then in services/api/.env set")
    print(f"  RS_DATABASE_URL={result['database_url']}  (keep your password in place of ***)")
    if result["storage"]:
        print(f"  RS_STORAGE_DIR={result['storage']}")
    print("run `alembic upgrade head` and start RecallSpring again. Keep the old database until you are sure.")
    return 0


def replay_reviews(only_older: bool, trigger: str) -> tuple[int, int, int]:
    """Replay review states with the current scheduler policy: every state, or with ``only_older`` only those stored
    by an older policy version (after an update). Review states are a derived cache: the evidence is not touched, and
    the same evidence always gives the same schedule. Audited per account. Returns (replayed, changed, removed)."""
    from .learning.scheduler import POLICY_VERSION
    from .models import ReviewState
    from .services.reviews import recompute

    now = clock.now()
    total = changed = removed = 0
    with new_session() as db:
        for user in db.scalars(select(User).order_by(User.created_at)).all():
            query = select(ReviewState).where(ReviewState.user_id == user.id)
            if only_older:
                query = query.where(ReviewState.policy_version != POLICY_VERSION)
            before = {r.concept_id: (r.due_at, r.due_reason.get("code"), r.policy_version) for r in db.scalars(query)}
            if not before:
                continue
            older = sorted({v[2] for v in before.values() if v[2] != POLICY_VERSION})
            after = recompute(db, user, sorted(before, key=str), now)
            moved = sum(1 for cid, s in after.items() if s is not None and (s.due_at, s.reason.code) != before[cid][:2])
            gone = sum(1 for s in after.values() if s is None)
            audit(
                db,
                actor_id=user.id,
                action="reviews.recomputed",
                target_type="user",
                target_id=user.id,
                details={
                    "policy_version": POLICY_VERSION,
                    "from_versions": older,
                    "trigger": trigger,
                    "states": len(before),
                    "changed": moved,
                    "removed": gone,
                },
            )
            total += len(before)
            changed += moved
            removed += gone
        db.commit()
    return total, changed, removed


def recompute_reviews() -> int:
    """Replay every review state with the current scheduler policy (ADR-014: e.g. the exam layer of rs-interval-v3
    applies to concepts practised before it). ``upgrade-db`` does this on its own for states of an older policy."""
    from .learning.scheduler import POLICY_VERSION

    total, changed, removed = replay_reviews(only_older=False, trigger="command")
    print(f"Replayed {total} review state(s) with {POLICY_VERSION}; {changed} got a new date or reason.")
    _say_removed(removed)
    return 0


def _say_removed(removed: int) -> None:
    if removed:
        print(
            f"{removed} had no evidence left under the current rules (e.g. only Check first answers, which never "
            "schedule reviews) and were removed; their answers and grades are kept."
        )


def replay_older_reviews() -> None:
    """After an update (2026-12-05): review states stored by an older scheduler policy are replayed with the current
    one, so a new policy applies without a manual recompute-reviews. Nothing happens when every state is current."""
    from .learning.scheduler import POLICY_VERSION

    total, changed, removed = replay_reviews(only_older=True, trigger="update")
    if total:
        print(f"Review schedule updated to {POLICY_VERSION}: {total} state(s) replayed, {changed} got a new date.")
        _say_removed(removed)


def reports_dir() -> Path:
    """Private reports next to the uploaded files (local-data/reports by default; never committed)."""
    from .config import get_settings

    return get_settings().storage_dir.parent / "reports"


def shadow_report(username: str | None, save: bool) -> int:
    """ADR-014 §5: the FSRS-6 shadow against the ladder, for the owner's checkpoint before phase B. Reads only; no
    model calls. Run recompute-reviews once first so the shadow covers answers given before it existed."""
    import json

    from .models import ReviewShadow
    from .services import shadow_report as report

    now = clock.now()
    with new_session() as db:
        query = select(User).order_by(User.created_at)
        if username:
            query = query.where(User.username == fold_username(username))
        users = list(db.scalars(query))
        if username and not users:
            print(f"No account named {username}.", file=sys.stderr)
            return 1
        texts, data = [], []
        for user in users:
            has_rows = db.scalar(select(ReviewShadow.id).where(ReviewShadow.user_id == user.id).limit(1))
            if not username and has_rows is None:
                continue
            built = report.build(db, user, now)
            data.append(built)
            texts.append(report.render(built))
        db.rollback()  # read only
    if not texts:
        print("No shadow data yet. Run `recallspring recompute-reviews` once, then answer and grade as usual.")
        return 0
    text = "\n".join(texts)
    print(text)
    if save:
        folder = reports_dir()
        folder.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        (folder / f"shadow-report-{stamp}.md").write_text(text, encoding="utf-8")
        (folder / f"shadow-report-{stamp}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(f"Saved in {folder} (shadow-report-{stamp}.md and .json; private, never committed).")
    return 0


def setup_link_now(url: str, hours: int) -> int:
    """Print a one-time link for the first account (setup_link.py). Refused once an account exists."""
    from . import setup_link

    with new_session() as db:
        if db.scalar(select(User.id).limit(1)) is not None:
            print("RecallSpring already has an account. Sign in, or use reset-password.", file=sys.stderr)
            return 1
    code, expires = setup_link.issue(hours)
    until = expires.strftime("%Y-%m-%d %H:%M UTC")
    print(f"Open this link to create your account (it works once, until {until}):")
    print(f"  {url.rstrip('/')}/login#setup={code}")
    return 0


def alembic_config(path: Path | None = None) -> Any:
    from alembic.config import Config

    ini = path or Path(__file__).resolve().parents[2] / "alembic.ini"
    config = Config(str(ini))
    config.set_main_option("script_location", str(ini.parent / "migrations"))
    return config


def upgrade_db(no_backup: bool, ini: Path | None = None) -> int:
    """Bring the database structure to this version. A database that already holds data and is behind is backed up
    first, and nothing changes when that backup fails (as scripts/install.ps1 does; the Docker install runs this as
    its own step before the new version starts)."""
    from alembic import command
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from .db import get_engine

    config = alembic_config(ini)
    head = ScriptDirectory.from_config(config).get_current_head()
    with get_engine().connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    if current == head:
        print(f"Database structure is up to date ({head}).")
        replay_older_reviews()
        return 0
    if current is not None and not no_backup:
        print(f"Your data is backed up before the database changes ({current} -> {head}).")
        if backup_now(False) != 0:
            print("Nothing was changed. Fix the backup, or run with --no-backup at your own risk.", file=sys.stderr)
            return 1
    command.upgrade(config, "head")
    print(f"Database structure updated to {head}.")
    replay_older_reviews()
    return 0


def _read_identity(value: str | None) -> str | None:
    """The recovery key: ``-`` reads it from stdin (from another computer: ``ssh server '…' < key.txt``), else a file.
    Kept in memory only, never printed."""
    if value is None:
        return None
    if value == "-":
        return sys.stdin.read(65536)
    return Path(value).read_text(encoding="utf-8", errors="replace")[:65536]


def oauth_apps_cli(action: str, target: str | None, also_host: bool) -> int:
    """The apps that sign in (OG6), for a server whose web page cannot be reached. Audited like the web's."""
    from .errors import ApiError
    from .services import oauth, oauth_apps

    usage = {
        "end": "recallspring oauth-apps end <group|client_id>  (claude, chatgpt, claude_code, local, host:<host>)",
        "block": "recallspring oauth-apps block <client_id> [--also-host]",
        "unblock": "recallspring oauth-apps unblock <client_id>",
        "block-host": "recallspring oauth-apps block-host <host>",
        "unblock-host": "recallspring oauth-apps unblock-host <host>",
    }
    with new_session() as db:
        if action != "list":
            if not target:
                print(f"Usage: {usage[action]}", file=sys.stderr)
                return 2
            try:
                if action in ("block-host", "unblock-host"):
                    if action == "block-host":
                        ended = oauth_apps.block_host(db, None, target, None)
                        print(f"Blocked {oauth_apps.clean_host(target)}; {ended} sign-in(s) ended.")
                    else:
                        oauth_apps.unblock_host(db, None, target, None)
                        print(f"Unblocked {target}.")
                else:
                    client = oauth_apps.find_client_row(db, target)
                    if action == "end" and client is None:
                        print(f"Ended {oauth_apps.end_group(db, None, target, None)} sign-in(s) of {target}.")
                    elif client is None:
                        print("No app with that client_id (the list shows them).", file=sys.stderr)
                        return 1
                    elif action == "end":
                        print(f"Ended {oauth_apps.end_client(db, None, client.id, None)} sign-in(s).")
                    elif action == "block":
                        ended = oauth_apps.block_client(db, None, client.id, None)
                        host = next((h for u in client.redirect_uris if (h := oauth.return_host(str(u)))), "")
                        if also_host and host:
                            ended += oauth_apps.block_host(db, None, host, None)
                        print(f"Blocked {client.client_name}; {ended} sign-in(s) ended.")
                    else:
                        oauth_apps.unblock_client(db, None, client.id, None)
                        print(f"Unblocked {client.client_name}.")
            except ApiError as exc:
                print(exc.message, file=sys.stderr)
                return 1
            db.commit()
            return 0
        view = oauth_apps.view(db, limit=None)
    if not view["offered"]:
        print("Sign-in for assistants is not offered on this server (no RS_REMOTE_URL over https).")
    if not view["groups"]:
        print("No app has signed in here.")
    for g in view["groups"]:
        state = " [blocked]" if g["blocked"] else ""
        where = g["host"] or ("learners' computers" if g["on_learners_computers"] else "")
        print(f"{g['key']:<24} {g['title']}{state} · {where} · {g['learners']} learner(s) · {g['registrations']} reg.")
        for c in g["clients"]:
            mark = " [blocked]" if c["blocked"] else ""
            print(f"    {c['client_id']:<22} {c['name']}{mark} · {c['learners']} learner(s) · {c['kind']}")
        if g["more"]:
            print(f"    … {g['more']} more")
    for h in view["blocked_hosts"]:
        print(f"blocked host: {h['host']} (since {h['created_at'][:10]})")
    return 0


def restore_requests_cli(action: str, request: str | None, why: str | None) -> int:
    from .errors import ApiError
    from .services import restore_requests

    with new_session() as db:
        if action == "close":
            if not request or not why:
                print('Usage: recallspring restore-requests close <id> --not-possible "<why>"', file=sys.stderr)
                return 2
            try:
                row = restore_requests.find(db, request)
                restore_requests.not_possible(db, None, row.id, why, None)
            except ApiError as exc:
                print(exc.message, file=sys.stderr)
                return 1
            db.commit()
            print(f"Request {str(row.id)[:8]} closed as not possible; the learner sees your note.")
            return 0
        items = restore_requests.for_operator(db)["items"]
    if not items:
        print("No restore requests.")
    for i in items:
        what = "everything missing" if i["scope"] == "everything" else f"one course: {i['course_name']}"
        print(f"{i['id'][:8]}  {i['status']:<12} {i['username']} · {what} · sent {i['created_at'][:16]}")
        if i["when"]:
            print(f"          still there: {i['when']}")
        if i["note"]:
            print(f"          “{i['note']}”")
        if i["deleted_on_purpose"]:
            print("          the learner says they removed it themselves with Delete now")
        if i["status"] in ("sent", "in_progress"):
            print(f"          {i['command']}")
    return 0


def offsite_cli(action: str, sas: str | None) -> int:
    """The weekly off-site copy to Azure Blob (offsite.py) from the server, e.g. where Settings cannot change
    backups. The key is read from stdin only, so it never lands in the shell history."""
    from . import offsite

    try:
        if action == "set":
            if sas != "-":
                print("Usage: recallspring offsite set --sas - < sas.txt  (the address on stdin)", file=sys.stderr)
                return 2
            offsite.set_key(sys.stdin.read(offsite.MAX_URL + 2).strip())
            print("Saved. The first copy runs now…")
            action = "copy"
        if action == "copy":
            st = offsite.copy("manual")
            if st.get("waiting_for") == "backup":
                print(f"Nothing to copy yet: {offsite.WAITING_TEXT}")
            elif st.get("state") != "ok":
                print(f"Copy failed: {(st.get('error') or {}).get('message', 'see the log')}", file=sys.stderr)
                return 1
        if action == "stop":
            offsite.stop()
            print("Off-site copy stopped. The copies in Azure stay until Azure deletes them.")
            return 0
    except offsite.OffsiteError as exc:
        print(f"Refused ({exc.code}): {exc.message}", file=sys.stderr)
        return 1
    v = offsite.view()
    if v["state"] == "off":
        print("Off-site copy: off. Set it up with: recallspring offsite set --sas - < sas.txt")
        return 0
    print(f"Off-site copy: {v['state']} · Azure {v['account']}/{v['container']} · key ends {v['expires_at'][:10]}")
    if v.get("last_success_at"):
        print(f"  last copy {v['last_success_at'][:16]} ({v['last_snapshot']}, {_size(v.get('bytes') or 0)})")
    if v.get("error"):
        print(f"  {v['error']['message']}")
    if v.get("waiting_for") == "backup":
        print(f"  {offsite.WAITING_TEXT}")
    return 0


def restore_learner(
    request: str,
    snapshot: str | None,
    course_id: str | None,
    on_purpose: bool,
    apply: bool,
    identity: str | None,
    backups: Path | None = None,
) -> int:
    import uuid as _uuid

    from .services import learner_restore as lr

    try:
        row = lr.request_for(request)
        key_text = _read_identity(identity)
        what = "everything missing" if row.scope == "everything" else f'one course: "{row.course_name}"'
        print(f"Request {str(row.id)[:8]} · {what}" + (f" (still there {row.when_text})" if row.when_text else ""))
        if snapshot is None:
            print("Looking through the backups, newest first…")
            for snap in lr.find(row, key_text, backups):
                found = snap["found"]
                if not found:
                    print(f"  {snap['snapshot']}   not in this backup")
                for f in found:
                    size = f" ({_size(f['bytes'])})" if f.get("bytes") else ""
                    gone = " [deleted then]" if f.get("deleted") else ""
                    ident = f"  id {f['id']}" if f.get("id") else ""
                    print(
                        f"  {snap['snapshot']}   {f['title']}{gone}   {f['notes']} notes · {f['files']} files{size}"
                        f" · {f['answers']} answers{ident}"
                    )
            print("Nothing changed. To see what a restore would bring back: add --from <snapshot>")
            return 0
        folder = lr.choose(snapshot, backups)
        outcome = lr.restore(
            row.id,
            folder,
            key_text,
            course_id=_uuid.UUID(course_id) if course_id else None,
            include_deleted_on_purpose=on_purpose,
            apply=apply,
        )
    except lr.RestoreError as exc:
        print(f"Restore refused or failed ({exc.code}): {exc.message}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Could not read the recovery key: {exc.strerror}", file=sys.stderr)
        return 1
    head = "Restored" if apply else "Dry run (nothing written)"
    print(f"{head}. From the backup {outcome.snapshot}:")
    if outcome.course_title:
        print(f"  course     {outcome.course_title}")
    counts = outcome.counts()
    missing = " · ".join(f"{n} {label}" for label, n in counts.items() if n)
    print(f"  missing    {missing or 'nothing'}")
    rows = sum(outcome.restored.values())
    print(f"  rows       {rows} in all; files {outcome.files_copied} ({_size(outcome.files_bytes)})")
    if outcome.skipped_on_purpose:
        print(f"  skipped    {outcome.skipped_on_purpose} removed with Delete now (needs --include-deleted-on-purpose)")
    if outcome.deleted_on_purpose_restored:
        print(
            f"  NOTE       {outcome.deleted_on_purpose_restored} item(s) removed with Delete now come back (exception)"
        )
    if outcome.skipped_deleted:
        print(f"  skipped    {outcome.skipped_deleted} already deleted when the backup was made")
    if outcome.skipped_missing_link or outcome.skipped_conflict:
        print(
            f"  skipped    {outcome.skipped_missing_link} without what they need, {outcome.skipped_conflict} clashing"
        )
    if outcome.files_unavailable:
        print(f"  WARNING    {outcome.files_unavailable} file(s) are not in the backup")
    print(f"  reviews    worked out again: {outcome.due_this_week} due this week")
    if apply:
        print(f"Request {str(row.id)[:8]} is Done; the learner sees it in Settings and History.")
    else:
        print("Run again with --apply to restore.")
    return 0


def _activate_recovery() -> bool:
    from .backup import BackupError
    from .db import get_engine
    from .services import recovery

    try:
        recovery.activate(get_engine())
    except BackupError as exc:
        print(f"Startup refused ({exc.code}): {exc.message}", file=sys.stderr)
        return False
    return True


def serve_api(host: str, port: int, log_file: Path | None) -> int:
    """scripts/start-local.ps1 runs this without a window, logging to local-data/logs/api.log."""
    import uvicorn

    from . import runtime, singleton
    from .config import get_settings

    try:  # one API process per server (ADR-016 §4): a second one waits a minute, then refuses
        singleton.hold("api")
    except singleton.AlreadyRunning as exc:
        print(exc.code, file=sys.stderr)
        return 1
    if not _activate_recovery():
        return 1
    singleton.keep_in_background("api")
    # Forwarded headers count only from RS_TRUSTED_PROXIES (default 127.0.0.1); empty trusts no proxy.
    trusted = get_settings().trusted_proxies
    proxy = {"proxy_headers": bool(trusted), "forwarded_allow_ips": trusted or None}
    if log_file is None:
        uvicorn.run("recallspring_api.main:app", host=host, port=port, **proxy)
    else:
        runtime.log_to_file(log_file)
        # log_config=None keeps uvicorn from installing console handlers; its loggers reach the file.
        uvicorn.run("recallspring_api.main:app", host=host, port=port, log_config=None, **proxy)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="recallspring")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create-owner", "seed-demo", "reset-password", "remove-second-step"):
        p = sub.add_parser(name)
        p.add_argument("--username", required=True)
        if name == "create-owner":
            p.add_argument("--timezone", help="IANA time zone, e.g. Europe/Ljubljana (default: RS_DEFAULT_TIMEZONE)")
    sk = sub.add_parser("server-key", help="where the server's own key is, or check a saved copy of it")
    sk.add_argument("--check", help="'-' reads the saved copy from stdin (never on the command line)")
    rn = sub.add_parser("rename-user", help="give an account another sign-in name (stored in small letters)")
    rn.add_argument("old")
    rn.add_argument("new")
    token = sub.add_parser("connector-token")
    token.add_argument("--username", required=True)
    token.add_argument(
        "--client", choices=["claude", "codex", "antigravity"], default="claude", help="which assistant uses it"
    )
    token.add_argument("--label", help='default "Claude Desktop", "Codex" or "Antigravity"')
    token.add_argument("--file", type=Path, help="where the token is written (default: one file per assistant)")
    worker = sub.add_parser("worker")
    worker.add_argument("--once", action="store_true", help="process queued jobs, then exit")
    worker.add_argument("--log-file", type=Path, help="log to this rotating file instead of the console")
    serve = sub.add_parser("serve", help="run the API (and the built web app) on 127.0.0.1")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=4318)
    serve.add_argument("--log-file", type=Path, help="log to this rotating file instead of the console")
    bk = sub.add_parser("backup", help="back up the database and uploaded files now")
    bk.add_argument("--if-due", action="store_true", help="only when a backup is due by the schedule")
    sub.add_parser("backup-status", help="show the last backup and the kept snapshots")
    rs = sub.add_parser("backup-restore", help="restore a backup into a NEW database (never overwrites)")
    rs.add_argument("--snapshot", default="latest", help="snapshot name (see backup-status) or 'latest'")
    rs.add_argument("--database", required=True, help="name of a database that does not exist yet")
    rs.add_argument("--storage", type=Path, help="an empty or new folder for the uploaded files")
    rs.add_argument("--key", type=Path, help="the recovery key file, for an encrypted backup")
    rs.add_argument("--from", dest="root", type=Path, help="read backups from this folder instead of the current one")
    rs.add_argument("--removed-list", type=Path, help="complete deletion journal from the original instance")
    sub.add_parser("recompute-reviews", help="replay every review state with the current scheduler policy")
    sr = sub.add_parser("shadow-report", help="what FSRS-6 in shadow would have done (ADR-014; local only)")
    sr.add_argument("--username", help="one account (default: every account with shadow data)")
    sr.add_argument("--save", action="store_true", help="also write the report under local-data/reports")
    sl = sub.add_parser("setup-link", help="a one-time link for the first account (e.g. in Docker)")
    sl.add_argument("--url", default="http://127.0.0.1:4318", help="the address the browser opens")
    sl.add_argument("--hours", type=int, default=24, choices=range(1, 169), metavar="1-168", help="how long it works")
    up = sub.add_parser("upgrade-db", help="back up a database that holds data, then update its structure")
    up.add_argument("--no-backup", action="store_true", help="skip the backup (not recommended)")
    up.add_argument("--config", type=Path, help="alembic.ini (default: the one next to this package)")
    rr = sub.add_parser("restore-requests", help="learners' requests to restore something from a backup")
    rr.add_argument("action", nargs="?", choices=["list", "close"], default="list")
    rr.add_argument("request", nargs="?", help="the request id (its first 8 characters are enough)")
    rr.add_argument("--not-possible", dest="why", help="close it and tell the learner why")
    rl = sub.add_parser("restore-learner", help="restore what one learner is missing from a backup (dry run first)")
    rl.add_argument("--request", required=True, help="the request id (its first 8 characters are enough)")
    rl.add_argument("--from", dest="snapshot", help="snapshot name or date; without it, list the backups that hold it")
    rl.add_argument("--course-id", help="when several courses match the name")
    rl.add_argument(
        "--include-deleted-on-purpose", action="store_true", help="also what the learner removed with Delete now"
    )
    rl.add_argument("--apply", action="store_true", help="restore (without it: a dry run that changes nothing)")
    rl.add_argument("--identity", help="'-' reads the recovery key from stdin; or a key file")
    rl.add_argument("--backups", type=Path, help="another backups folder, e.g. a weekly copy downloaded from Azure")
    oa = sub.add_parser("oauth-apps", help="apps that sign in: list, end sign-ins, block or unblock (OG6)")
    oa.add_argument(
        "action", nargs="?", choices=["list", "end", "block", "unblock", "block-host", "unblock-host"], default="list"
    )
    oa.add_argument("target", nargs="?", help="a group, a client_id (as the list shows it) or a host")
    oa.add_argument("--also-host", action="store_true", help="with block: block the app's return host too")
    off = sub.add_parser("offsite", help="the weekly off-site copy to Azure Blob (status, set, copy, stop)")
    off.add_argument("action", nargs="?", choices=["status", "set", "copy", "stop"], default="status")
    off.add_argument("--sas", help="'-' reads the container SAS address from stdin (never on the command line)")
    args = parser.parse_args(argv)
    if args.command in ("restore-requests", "restore-learner"):
        import logging

        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
        if args.command == "restore-requests":
            return restore_requests_cli(args.action, args.request, args.why)
        return restore_learner(
            args.request,
            args.snapshot,
            args.course_id,
            args.include_deleted_on_purpose,
            args.apply,
            args.identity,
            args.backups,
        )
    if args.command == "offsite":
        import logging

        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
        return offsite_cli(args.action, args.sas)
    if args.command in ("backup", "backup-status", "backup-restore"):
        import logging

        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
        if args.command == "backup":
            return backup_now(args.if_due)
        if args.command == "backup-status":
            return backup_status()
        return backup_restore(args.snapshot, args.database, args.storage, args.key, args.root, args.removed_list)
    if args.command == "create-owner":
        return create_owner(args.username, args.timezone)
    if args.command == "rename-user":
        return rename_user(args.old, args.new)
    if args.command == "reset-password":
        return reset_password(args.username)
    if args.command == "server-key":
        return server_key(args.check)
    if args.command == "remove-second-step":
        return remove_second_step(args.username)
    if args.command == "connector-token":
        return connector_token(args.username, args.label, args.file or default_token_file(args.client), args.client)
    if args.command == "serve":
        return serve_api(args.host, args.port, args.log_file)
    if args.command == "recompute-reviews":
        return recompute_reviews()
    if args.command == "shadow-report":
        return shadow_report(args.username, args.save)
    if args.command == "setup-link":
        return setup_link_now(args.url, args.hours)
    if args.command == "upgrade-db":
        import logging

        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
        return upgrade_db(args.no_backup, args.config)
    if args.command == "worker":
        import logging

        from . import runtime
        from .ingest.jobs import run_pending, run_worker

        if args.log_file:
            runtime.log_to_file(args.log_file)
        else:
            logging.basicConfig(level=logging.INFO, format=runtime.LOG_FORMAT)
        runtime.quiet_http_clients()
        if args.once:
            if not _activate_recovery():
                return 1
            print(f"Processed {run_pending()} job(s).")
        else:
            from . import singleton

            try:  # one worker per server (ADR-016 §4); the worker checks it every heartbeat (jobs._round)
                singleton.hold("worker")
            except singleton.AlreadyRunning as exc:
                print(exc.code, file=sys.stderr)
                return 1
            if not _activate_recovery():
                return 1
            run_worker()
        return 0
    return seed_demo(args.username)


if __name__ == "__main__":
    raise SystemExit(main())
