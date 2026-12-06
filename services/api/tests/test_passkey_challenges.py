"""Anyone can ask for passkey sign-in options, so those challenges cannot block passkey sign-in for everybody
(2026-12-06): each address holds only a few, a full anonymous budget makes room by dropping the oldest, and signed-in
learners adding or confirming a passkey have a budget of their own."""

from __future__ import annotations

import time
import uuid

import pytest

from recallspring_api.errors import ApiError
from recallspring_api.services.passkeys import Challenge, ChallengeStore, Party


def _challenge(client: str = "", session: uuid.UUID | None = None, purpose: str = "login") -> Challenge:
    party = Party("example.org", "https://example.org")
    return Challenge(purpose, b"x" * 32, party, None, session, time.monotonic() + 300, client)


def test_one_address_holds_only_a_few_prompts() -> None:
    store = ChallengeStore(limit=100, per_caller=3)
    keys = [store.put(_challenge("198.51.100.7")) for _ in range(5)]
    for old in keys[:2]:  # the oldest made room
        with pytest.raises(ApiError):
            store.take(old, "login")
    assert store.take(keys[-1], "login").client == "198.51.100.7"


def test_a_whole_ipv6_network_counts_as_one_caller() -> None:
    store = ChallengeStore(limit=100, per_caller=2)
    keys = [store.put(_challenge(f"2001:db8:1:2::{n:x}")) for n in range(1, 5)]
    with pytest.raises(ApiError):
        store.take(keys[0], "login")
    assert store.take(keys[-1], "login")


def test_a_flood_from_many_addresses_does_not_refuse_a_learner() -> None:
    store = ChallengeStore(limit=50, per_caller=10)
    for n in range(500):
        store.put(_challenge(f"203.0.113.{n % 250}"))
    mine = store.put(_challenge("192.0.2.1"))  # still accepted, and valid right after
    assert store.take(mine, "login").client == "192.0.2.1"


def test_signed_in_learners_have_their_own_budget() -> None:
    store = ChallengeStore(limit=5, per_caller=10)
    for n in range(20):
        store.put(_challenge(f"203.0.113.{n}"))
    session = uuid.uuid4()
    adding = store.put(_challenge(session=session, purpose="register"))
    assert store.take(adding, "register").session_id == session
    for _ in range(5):
        store.put(_challenge(session=uuid.uuid4(), purpose="confirm"))
    with pytest.raises(ApiError) as full:
        store.put(_challenge(session=uuid.uuid4(), purpose="confirm"))
    assert full.value.status == 429
