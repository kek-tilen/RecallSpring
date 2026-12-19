"""The Data Retention & Deletion Policy promises that IP addresses in server logs last only until the log rotates
(2026-12-08): every container of the Docker install keeps its log to 3 files of 10 MB."""

from __future__ import annotations

import re
from pathlib import Path

COMPOSE = Path(__file__).resolve().parents[3] / "infra" / "docker" / "compose.yml"


def _services(text: str) -> dict[str, str]:
    body = text.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    parts = re.split(r"^  ([a-z][a-z0-9_-]*):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_every_container_rotates_its_log() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    anchor = text.split("x-logging: &logging\n", 1)[1].split("\n\n", 1)[0]
    assert 'max-size: "10m"' in anchor and 'max-file: "3"' in anchor and "driver: json-file" in anchor
    assert "x-app: &app\n  logging: *logging\n" in text
    services = _services(text)
    assert {"db", "migrate", "api", "worker", "mcp", "transcriber"} <= set(services)
    for name, block in services.items():
        assert "<<: *app" in block or "logging: *logging" in block, f"{name} keeps its log without a limit"


def test_the_data_folder_can_live_on_a_bigger_disk() -> None:
    """RS_DATA_HOST_DIR (2026-12-09): some installers give / only a part of the disk; the uploads may live elsewhere,
    and uninstall deletes that folder, not an empty ./data."""
    text = COMPOSE.read_text(encoding="utf-8")
    app = text.split("x-app: &app\n", 1)[1].split("\nservices:\n", 1)[0]
    assert "- ${RS_DATA_HOST_DIR:-./data}:/data" in app and "./data:/data" not in app.replace("-./data}", "")
    assert "./data" not in _services(text)["mcp"]  # the connector has no data folder
    wrapper = (COMPOSE.parent / "recallspring").read_text(encoding="utf-8")
    assert 'DATA=$(value_of RS_DATA_HOST_DIR "$ENV_FILE")' in wrapper and 'rm -rf "$DATA" "$ENV_FILE"' in wrapper
    ps1 = (COMPOSE.parent / "recallspring.ps1").read_text(encoding="utf-8")
    assert 'Get-Value "RS_DATA_HOST_DIR" $EnvFile' in ps1 and "Remove-Item -LiteralPath $data -Recurse" in ps1


def test_transcription_limits_reach_the_containers() -> None:
    """docs/transcription.md lists the daily limits as settings in .env (2026-12-09: they were documented but the
    Docker install did not pass them on, so a changed limit had no effect). The defaults match the app's."""
    from recallspring_api.config import Settings

    app = COMPOSE.read_text(encoding="utf-8").split("x-app: &app\n", 1)[1].split("\nservices:\n", 1)[0]
    fields = Settings.model_fields
    for name, field in (
        ("RS_TRANSCRIPTION", "transcription"),
        ("RS_TRANSCRIPTION_LEARNER_DAILY_MINUTES", "transcription_learner_daily_minutes"),
        ("RS_TRANSCRIPTION_SERVER_DAILY_MINUTES", "transcription_server_daily_minutes"),
    ):
        assert f"    {name}: ${{{name}:-{fields[field].default}}}\n" in app, name
        assert f"`{name}`" in (COMPOSE.parents[2] / "docs" / "transcription.md").read_text(encoding="utf-8")


def test_account_and_space_limits_reach_the_containers(monkeypatch) -> None:
    """RS_MAX_ACCOUNTS and RS_LEARNER_STORAGE_BYTES (docs/08) are set in .env on a server for several learners
    (2026-12-10: the Docker install did not pass them on). Unset, Compose passes an empty value: no limit."""
    from recallspring_api.config import Settings

    app = COMPOSE.read_text(encoding="utf-8").split("x-app: &app\n", 1)[1].split("\nservices:\n", 1)[0]
    docs = (COMPOSE.parents[2] / "docs" / "08-SECURITY-OPERATIONS.md").read_text(encoding="utf-8")
    for name in ("RS_MAX_ACCOUNTS", "RS_LEARNER_STORAGE_BYTES"):
        assert f"    {name}: ${{{name}:-}}\n" in app, name
        assert f"`{name}`" in docs, name
    monkeypatch.setenv("RS_MAX_ACCOUNTS", "")
    monkeypatch.setenv("RS_LEARNER_STORAGE_BYTES", "")
    s = Settings(_env_file=None)
    assert s.max_accounts is None and s.learner_storage_bytes is None
    monkeypatch.setenv("RS_MAX_ACCOUNTS", "500")
    monkeypatch.setenv("RS_LEARNER_STORAGE_BYTES", "524288000")
    s = Settings(_env_file=None)
    assert s.max_accounts == 500 and s.learner_storage_bytes == 500 * 1024**2


def test_open_sign_up_settings_reach_the_containers(monkeypatch) -> None:
    """RS_OPEN_SIGN_UP and the terms of use (docs/open-sign-up.md) are set in .env; unset, sign-up cannot be opened and
    there are no terms."""
    from recallspring_api.config import Settings

    app = COMPOSE.read_text(encoding="utf-8").split("x-app: &app\n", 1)[1].split("\nservices:\n", 1)[0]
    docs = (COMPOSE.parents[2] / "docs" / "open-sign-up.md").read_text(encoding="utf-8")
    for name, default in (("RS_OPEN_SIGN_UP", "false"), ("RS_TERMS_URL", ""), ("RS_TERMS_VERSION", "1")):
        assert f"    {name}: ${{{name}:-{default}}}\n" in app, name
        assert f"`{name}`" in docs, name
        monkeypatch.setenv(name, default)
    s = Settings(_env_file=None)
    assert s.open_sign_up is False and s.terms_url is None and s.terms_version == 1


def test_chatgpts_address_list_reaches_the_containers() -> None:
    """OG3 (2026-12-10): RS_OAUTH_OPENAI_RANGES_FILE names a newer copy of OpenAI's list (docs/remote-connector.md)."""
    app = COMPOSE.read_text(encoding="utf-8").split("x-app: &app\n", 1)[1].split("\nservices:\n", 1)[0]
    assert "    RS_OAUTH_OPENAI_RANGES_FILE: ${RS_OAUTH_OPENAI_RANGES_FILE:-}\n" in app
    docs = (COMPOSE.parents[2] / "docs" / "remote-connector.md").read_text(encoding="utf-8")
    assert "`RS_OAUTH_OPENAI_RANGES_FILE`" in docs
