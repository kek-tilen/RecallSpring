"""Settings › Running in the background names the commands of the way the server was installed (2026-12-21)."""

from __future__ import annotations

import os

import pytest

from recallspring_api.services import accounts

from .conftest import Api


def test_the_docker_image_is_known_by_its_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RS_IMAGE_VERSION", "v0.1.0-beta.6")
    assert accounts.install_kind() == "docker"
    monkeypatch.delenv("RS_IMAGE_VERSION")
    assert accounts.install_kind() == ("windows" if os.name == "nt" else "source")


def test_the_operator_sees_it_with_the_server_status(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RS_IMAGE_VERSION", "v0.1.0-beta.6")
    assert owner_api.get("/server").json()["install"] == "docker"
