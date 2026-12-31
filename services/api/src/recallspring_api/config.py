"""Application settings, read from environment variables prefixed ``RS_`` (or a local ``.env``).

The ``.env`` of services/api is read from whichever folder a command runs in (e.g. ``recallspring shadow-report``
from the home folder); a ``.env`` in the current folder still overrides it, and environment variables override both.
"""

from __future__ import annotations

import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The two pages about every server's data (site/privacy, site/retention).
PRIVACY_URL = "https://recallspring.org/privacy/"
RETENTION_URL = "https://recallspring.org/retention/"

EMAIL_RE = re.compile(r"[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"'.]+")
HTTPS_RE = re.compile(r"https://[^\s<>\"']+")
_REPO_ROOT = Path(__file__).resolve().parents[4]
_API_ENV = Path(__file__).resolve().parents[2] / ".env"  # services/api/.env (absent in an installed package)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RS_", env_file=(_API_ENV, ".env"), extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    database_url: str = Field(
        default="postgresql+psycopg://recallspring@127.0.0.1:55432/recallspring",
        description="SQLAlchemy URL. The password belongs in the environment, never in code.",
    )
    # Connections per process (2026-12-01). Pool + overflow must cover the 40 worker threads that run the routes:
    # with fewer, a burst of parallel requests (an assistant reading many sections at once) left requests holding a
    # connection while waiting for a thread, and the others waiting for a connection, until the 30 s pool timeout.
    db_pool_size: int = Field(default=10, ge=1, le=50)
    db_max_overflow: int = Field(default=30, ge=0, le=100)

    # Sessions and cookies
    cookie_secure: bool = True
    session_ttl_hours: int = 24
    login_max_failures: int = 5
    login_failure_window_seconds: int = 900
    # Wrong passwords for one account from any address within the window (ADR-016 §10); then password sign-in waits.
    login_account_max_failures: int = Field(default=20, ge=1, le=10_000)
    # ADR-016 §7: requests a minute per learner, web and assistants together (limits.py); 0 turns the limit off.
    learner_requests_per_minute: int = Field(default=300, ge=0, le=100_000)

    # Learner defaults: accounts made with the CLI get this time zone (the first-run page uses the browser's).
    default_timezone: str = "UTC"
    # The first-run page may create the first account (only from this computer, only while none exists). Never in
    # production: there the account is made with the CLI.
    first_run_enabled: bool = True

    # Input bounds
    max_answer_chars: int = 20_000
    max_prompt_chars: int = 4_000
    max_note_chars: int = 200_000
    note_snapshot_window_seconds: int = 120

    # Sources (docs/08 → Files). Originals are stored privately under storage_dir, keyed by content hash.
    storage_dir: Path = _REPO_ROOT / "local-data" / "storage"
    # Upload limits per kind of file (docs/10 -> Upload limits). Documents carry pictures; text needs far less.
    max_upload_bytes: int = 100 * 1024 * 1024  # PDF, Word/PowerPoint/Excel, OpenDocument, notebooks
    max_text_upload_bytes: int = 10 * 1024 * 1024  # Markdown, text, CSV, subtitles, code, LaTeX
    max_image_upload_bytes: int = 20 * 1024 * 1024  # photos (Claude gets a smaller copy)
    max_library_bytes: int = 2 * 1024**3  # all originals of one learner (identical files count once)
    # ADR-016 §3: everything a learner's files take (library, Recently deleted, imports, exports, derived files).
    # Unset: 200 MB on a Cloud server, max_library_bytes on a self-hosted install (services/space.py).
    learner_storage_bytes: int | None = Field(default=None, ge=1)
    min_free_disk_bytes: int = 2 * 1024**3  # uploads pause before the disk, shared with other apps, runs low
    # Moving in (docs/08 -> Moving from ChatGPT): a ChatGPT data export or a ZIP of material is staged privately
    # under storage_dir/imports until the learner picks what to keep; unsaved uploads are removed after the
    # retention period. Each file inside still has the per-kind limits above.
    max_import_bytes: int = 1024**3
    # conversations.json is read whole: memory use is several times its size.
    max_import_json_bytes: int = 300 * 1024**2
    # Request bodies (body_limit.py, 2026-12-06): any body that is not a file upload or import, and the size above
    # which a body needs a signed-in caller before it is read.
    max_json_body_bytes: int = 16 * 1024**2
    anonymous_body_bytes: int = 64 * 1024
    import_retention_days: int = Field(default=7, ge=1, le=60)
    max_pdf_pages: int = 600
    extraction_timeout_seconds: int = 120
    # ADR-016: "cloud" when one server holds many unrelated learners. It switches on the stricter rules (no synced
    # folder of everyone's material; more follow); "self_hosted" is one owner's install, as before.
    deployment: Literal["self_hosted", "cloud"] = "self_hosted"
    # The installed app's icon and name (2026-11-28, 2026-12-10). "teal": the white symbol on the teal tile; "light":
    # the teal symbol on a white tile, for Cloud and its closed beta, so people with both installed tell them apart.
    # Unset: "light" with RS_DEPLOYMENT=cloud, otherwise "teal". Browsers read them when the app is installed, before
    # anyone signs in, so they belong to the server.
    app_icon: Literal["teal", "light"] | None = None
    app_name: str | None = Field(default=None, max_length=40)
    # Who runs this server (2026-12-08): the controller under the GDPR. Shown on the join and sign-in pages and in
    # Settings › Data & backups › Privacy, next to the Privacy Notice and the Data Retention & Deletion Policy on
    # recallspring.org, which describe every server. Kept in the server's settings, never in Git.
    operator_name: str | None = Field(default=None, max_length=120)
    # The browser check before a public form sends a message (services/browser_check.py, 2026-12-21). Unset: on with
    # RS_DEPLOYMENT=cloud. The page then solves a signed task of about a second; it needs https (or 127.0.0.1).
    public_check: bool | None = None
    check_cost: int = Field(default=1000, ge=1, le=1_000_000)  # PBKDF2 iterations of one try
    check_counter: int = Field(default=1000, ge=2, le=1_000_000)  # tries the browser may need; half on average
    # An e-mail address or an https address where learners reach the operator about their data.
    operator_contact: str | None = Field(default=None, max_length=200)
    # E-mail (ADR-016 §1, 2026-12-18, docs/email.md): any SMTP server. Unset = RecallSpring sends none. Only codes,
    # invitations and notices about sign-in are ever sent. "none" (no encryption) is refused with a password.
    smtp_host: str | None = Field(default=None, pattern=r"^[A-Za-z0-9.-]+$")
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    mail_from: str | None = None
    mail_daily_limit: int = Field(default=300, ge=1)
    # ADR-016 §3a: how many accounts this server takes (RS_MAX_ACCOUNTS); None = no limit (one owner's install).
    # Allowances are not reserved: the operator sets this from the disk size, the allowance and the measured use.
    max_accounts: int | None = Field(default=None, ge=1)
    # Open sign-up (services/sign_up.py, 2026-12-19): whether the operator may open it at all (Settings › Server).
    # Only a Cloud server can; false = accounts come from invitations only, and no page can change that.
    open_sign_up: bool = False
    # The operator's terms of use (services/terms.py): an https address. Unset = nobody is asked to accept any.
    # Raise the version when learners have to accept them again.
    terms_url: str | None = Field(default=None, max_length=300, pattern=r"^https://[^\s/]+(/\S*)?$")
    terms_version: int = Field(default=1, ge=1, le=30_000)
    # Anki decks and ChatGPT exports are read in a separate process too (ingest/isolated.py, 2026-12-06).
    import_timeout_seconds: int = 300
    # "subprocess" isolates parser crashes and enforces the timeout; "inprocess" is only for fast tests.
    extraction_isolation: Literal["subprocess", "inprocess"] = "subprocess"
    # Optional page renderer (renderer.py, docs/08): LibreOffice turns Office/OpenDocument files into PDF pages so
    # Claude can look at whole slides and pages. "auto" uses it when installed; the path overrides the search.
    office_renderer: Literal["auto", "off"] = "auto"
    office_renderer_path: Path | None = None
    office_render_timeout_seconds: int = 120
    # Optional audio tool (ingest/waveform.py): ffmpeg draws an audio file's waveform and reads its exact length.
    audio_tool: Literal["auto", "off"] = "auto"
    audio_tool_path: Path | None = None
    audio_waveform_timeout_seconds: int = 180
    # Transcription by the server's own transcriber (services/transcription.py, 2026-12-04): nodes of the server's
    # owner ask for pieces over HTTPS. Limits count a recording's length once: minutes per learner a day and for the
    # whole server; what does not fit waits for the next day by itself. "off" hides the feature.
    transcription: Literal["auto", "off"] = "auto"
    transcription_learner_daily_minutes: int = Field(default=60, ge=1, le=1440)
    transcription_server_daily_minutes: int = Field(default=480, ge=1, le=100_000)
    transcription_lease_seconds: int = Field(default=300, ge=30, le=3600)
    transcription_max_tries: int = Field(default=3, ge=1, le=10)
    transcription_prepare_timeout_seconds: int = 1800
    job_lease_seconds: int = 300
    job_max_attempts: int = 3

    # Backups (backup.py, docs/08 -> Backups): the worker makes one on schedule: a database dump plus the uploaded
    # files, checked by restoring it into a throwaway database.
    # backup_dir defaults to "backups" next to storage_dir, i.e. the same disk: point it at another disk or a
    # synced folder to survive a broken disk.
    backup_enabled: bool = True
    backup_dir: Path | None = None
    # A folder chosen in Settings → Data & backups replaces backup_dir; it is kept in this small file (never learner
    # data). backup_settings_from_web = false keeps the folder to the server settings (e.g. a hosted operator).
    backup_settings_file: Path = _REPO_ROOT / "local-data" / "backup-settings.json"
    backup_settings_from_web: bool = True
    # The removed-for-good list (services/removed.py): ids of what was removed for good, kept OUTSIDE the backups so
    # a restored backup never brings it back. Must stay on the server's own disk, next to backup_settings_file.
    removed_list_file: Path = _REPO_ROOT / "local-data" / "removed-for-good.jsonl"
    # Alerts to the operator's phone (services/alerts.py): when each one fires.
    alert_backup_days: int = 2
    alert_disk_gb: float = 5.0
    alert_transcriber_minutes: int = 30
    # Only the folders (where backups go, the synced folder) from the server settings; schedule, encryption and the
    # cloud copy stay in Settings. The Docker image sets this (2026-11-28): Settings would see folders inside the
    # container, not on the computer.
    backup_folders_from_web: bool = True
    # Schedule: every backup_every_days days at backup_time in the first account's time zone; Settings can choose
    # another (daily ... monthly, 2026-11-27). Daily backups keep the newest of each of backup_keep_daily days and
    # backup_keep_weekly weeks; less frequent ones keep the last backup_keep_last.
    backup_every_days: int = Field(default=1, ge=1, le=90)
    backup_time: str = Field(default="03:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    backup_keep_daily: int = Field(default=7, ge=1, le=90)
    backup_keep_weekly: int = Field(default=4, ge=0, le=52)
    backup_keep_last: int = Field(default=7, ge=1, le=90)
    backup_verify: bool = True
    backup_timeout_seconds: int = 600
    # pg_dump / pg_restore: in backup_pg_bin, else on PATH, else (development and test only) inside this container.
    backup_pg_bin: Path | None = None
    backup_docker_container: str | None = "recallspring-dev-db-1"

    # Web app: the built single-page app (apps/web/dist) is served by the API when present.
    web_dist: Path = _REPO_ROOT / "apps" / "web" / "dist"

    # Claude connector (Mode A): requests per learner-local day at 100 %; the learner scales it from 1 % up to
    # connector_max_percent, or turns it off after a warning when connector_limit_off_allowed (2026-11-30). A shared
    # server (Cloud) can allow less.
    connector_daily_requests_default: int = 600
    connector_max_percent: int = Field(default=500, ge=1, le=500)
    connector_limit_off_allowed: bool = True
    connector_note_chars: int = 8_000  # per note; keeps tool output (and Claude plan usage) small
    # Remote connector (2026-11-27): the address other computers use to reach this RecallSpring, such as
    # https://study.example.org, where the proxy sends /mcp to `recallspring-mcp --http` (services/mcp). Empty: the
    # connector works on this computer only. remote_from_internet: that address is reachable from the internet over
    # HTTPS on port 443, which Claude needs (it connects from Anthropic's cloud; Codex and Antigravity connect from
    # the computer they run on). Settings only shows these; opening an address is a step on the server and proxy.
    remote_url: str | None = Field(default=None, pattern=r"^https?://[^/\s]+$")
    remote_from_internet: bool = False
    # Behind a reverse proxy (2026-11-28, docs/install-linux-server.md): the addresses (IPs or networks, comma
    # separated) whose X-Forwarded-For and X-Forwarded-Proto are believed. Only those; a request from anywhere else
    # keeps its own address, so sign-in limits count real clients and nobody can claim another address.
    trusted_proxies: str = "127.0.0.1"
    # OG3 (2026-12-10, services/assistant_ranges.py): a newer copy of OpenAI's chatgpt-connectors.json, as OpenAI serves
    # it, so that ChatGPT's new addresses count as ChatGPT. Unset: the list built into this version.
    oauth_openai_ranges_file: Path | None = None

    @field_validator(
        "remote_url",
        "secrets_key",
        "max_accounts",
        "learner_storage_bytes",
        "oauth_openai_ranges_file",
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "mail_from",
        "terms_url",
        "public_check",
        mode="before",
    )
    @classmethod
    def _empty_is_none(cls, v: Any) -> Any:
        # Docker Compose passes an unset RS_REMOTE_URL (or RS_MAX_ACCOUNTS, ...) as an empty string: the same as not
        # set.
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("operator_name", "operator_contact", "app_name", mode="before")
    @classmethod
    def _operator_text(cls, v: Any) -> Any:
        if not isinstance(v, str):
            return v
        v = v.strip()
        if not v:
            return None
        if any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError("RS_OPERATOR_NAME / RS_OPERATOR_CONTACT / RS_APP_NAME: no control characters")
        return v

    @field_validator("app_icon", mode="before")
    @classmethod
    def _app_icon(cls, v: Any) -> Any:
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def app_icon_style(self) -> Literal["teal", "light"]:
        return self.app_icon or ("light" if self.deployment == "cloud" else "teal")

    @field_validator("operator_contact")
    @classmethod
    def _operator_contact(cls, v: str | None) -> str | None:
        if v is None or EMAIL_RE.fullmatch(v) or HTTPS_RE.fullmatch(v):
            return v
        raise ValueError("RS_OPERATOR_CONTACT: an e-mail address or an https:// address")

    @field_validator("mail_from")
    @classmethod
    def _mail_from(cls, v: str | None) -> str | None:
        if v is None or (v.isascii() and EMAIL_RE.fullmatch(v)):
            return v
        raise ValueError("RS_MAIL_FROM: an e-mail address, without a name")

    @model_validator(mode="after")
    def _mail_is_encrypted(self) -> Settings:
        if self.smtp_security == "none" and self.smtp_password is not None:
            raise ValueError("RS_SMTP_SECURITY=none would send RS_SMTP_PASSWORD unencrypted; use starttls or tls")
        return self

    @field_validator("trusted_proxies")
    @classmethod
    def _proxy_addresses(cls, v: str) -> str:
        parts = [x.strip() for x in v.split(",") if x.strip()]
        for x in parts:
            try:
                ipaddress.ip_network(x, strict=False)
            except ValueError as exc:
                raise ValueError(f"RS_TRUSTED_PROXIES: {x!r} is not an IP address or network") from exc
        return ",".join(parts)

    # AI (Mode B). "none" disables in-app AI; "mock" is for development/tests and is always labelled Simulated.
    ai_evaluation_provider: Literal["none", "mock"] = "none"
    ai_question_provider: Literal["none", "mock"] = "none"
    ai_timeout_seconds: float = 90.0
    # Sign in with ChatGPT (ai/siwc.py, docs/04): only while RecallSpring runs on the learner's own computer (the
    # sign-in returns to http://127.0.0.1). Credentials stay in secrets_dir, outside the database and backups.
    chatgpt_signin_enabled: bool = True
    chatgpt_auth_base: str = "https://auth.openai.com"
    chatgpt_api_base: str = "https://api.openai.com/v1"
    secrets_dir: Path = _REPO_ROOT / "local-data" / "secrets"
    # Grading in the app with the learner's own key (ai/keys.py, 2026-11-29): each key is encrypted to this age
    # identity (AGE-SECRET-KEY-1…). Unset: RecallSpring creates one in secrets_dir (server.agekey, owner-only).
    # Setting it here keeps the encrypted key files useless without the server's environment.
    secrets_key: SecretStr | None = None
    # Grading calls (ai/openai_compat.py): how long one call may take, and the largest answer the model may write.
    grading_timeout_seconds: float = 60.0
    grading_max_output_tokens: int = 4000
    # Claude thinks before it answers and thinking counts as output, so its replies get more room (2026-11-29).
    grading_claude_max_output_tokens: int = 8000
    # Thinking takes longer than a plain reply: up to 85 s, still inside ai_timeout_seconds around each call.
    grading_claude_timeout_seconds: float = 85.0
    # Plain http and private addresses (a model server on this network) for "Other (OpenAI-compatible)". Off: the
    # address must be https on the internet, so a learner cannot make the server call inside its own network.
    grading_allow_private_urls: bool = False
    # Cloud copy of encrypted backups (cloud.py, 2026-11-27): the Google app this RecallSpring signs in with (an
    # OAuth client of type "TVs and Limited Input devices", scope drive.file). Only from the server settings, never
    # from Git; without them Settings says a cloud copy needs an app ID.
    cloud_google_client_id: str | None = None
    cloud_google_client_secret: SecretStr | None = None
    # Dropbox (cloud_dropbox.py, 2026-11-28): the App key of a Dropbox app with App folder access. PKCE sign-in, so
    # there is no app secret. Only from the server settings, never from Git.
    cloud_dropbox_app_key: str | None = None
    # OneDrive (cloud_onedrive.py, 2026-11-28): the Application (client) ID of a Microsoft Entra app for personal and
    # school or work accounts, with public client flows on. Device-code sign-in, no secret. Never from Git.
    cloud_onedrive_client_id: str | None = None
    # A synced folder (cloud_folder.py, 2026-11-28): chosen in Settings, or here when backup_settings_from_web is
    # off. cloud_folder_dir takes the encrypted cloud copy; drive_folder_dir holds a subfolder per learner.
    cloud_folder_dir: Path | None = None
    drive_folder_dir: Path | None = None
    # Small runtime files, e.g. the worker heartbeat the API reads (runtime.py); never learner data.
    run_dir: Path = _REPO_ROOT / "local-data" / "run"
    ai_evaluation_lease_seconds: int = 180
    mock_ai_behavior: Literal["normal", "timeout", "error", "invalid"] = "normal"

    schemas_dir: Path = _REPO_ROOT / "packages" / "contracts" / "schemas"


@lru_cache
def get_settings() -> Settings:
    return Settings()
