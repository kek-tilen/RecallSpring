"""Behind a reverse proxy (2026-11-28, docs/install-linux-server.md): which addresses are believed, and settings
that Docker Compose passes as empty strings."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from recallspring_api.config import Settings


def test_an_empty_remote_url_is_not_set() -> None:
    assert Settings(remote_url="", _env_file=None).remote_url is None  # type: ignore[call-arg]
    assert Settings(remote_url="  ", _env_file=None).remote_url is None  # type: ignore[call-arg]
    assert Settings(remote_url="https://study.example.org", _env_file=None).remote_url == "https://study.example.org"  # type: ignore[call-arg]


def test_trusted_proxies_are_addresses_or_networks_only() -> None:
    assert (
        Settings(trusted_proxies=" 10.0.0.1 , 172.16.0.0/12 ", _env_file=None).trusted_proxies
        == "10.0.0.1,172.16.0.0/12"
    )  # type: ignore[call-arg]
    assert Settings(trusted_proxies="", _env_file=None).trusted_proxies == ""  # type: ignore[call-arg]
    assert Settings(_env_file=None).trusted_proxies == "127.0.0.1"  # type: ignore[call-arg]
    for bad in ("*", "proxy.example.org", "10.0.0.1,*"):
        with pytest.raises(ValidationError):
            Settings(trusted_proxies=bad, _env_file=None)  # type: ignore[call-arg]
