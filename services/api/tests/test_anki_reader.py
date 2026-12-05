"""Reading Anki decks (F1, 2026-12-05): both package schemas, cloze, reversed cards, long answers, skipped cards,
history and the text export. Pure: no database."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from recallspring_api.ingest import anki

from .anki_decks import T0, apkg


def _by_guid(deck: anki.Deck) -> dict[str, anki.Note]:
    return {n.guid: n for n in deck.notes}


@pytest.mark.parametrize("modern", [True, False])
def test_a_package_becomes_facts_a_source_and_skipped_cards(tmp_path: Path, modern: bool) -> None:
    deck = anki.read_package(apkg(tmp_path, modern=modern))
    notes = _by_guid(deck)
    assert deck.name == "Spanish A2" and deck.has_history and deck.images == 1
    spoon = notes["g-spoon"]
    assert spoon.kind == "short" and spoon.deck == "Spanish A2::Food" and spoon.tags == ["food"]  # "marked" dropped
    assert [(c.key, c.prompt, c.answer) for c in spoon.cards] == [("g-spoon:0", "la cuchara", "the spoon")]
    # the learner's history: a miss, then Good (twice on the first day), then Easy
    assert spoon.cards[0].history == [
        (T0, False),
        (T0 + 1000, True),
        (T0 + 86_400_000, True),
        (T0 + 3 * 86_400_000, True),
    ]
    glass = notes["g-drink"]
    assert glass.reverse is not None and (glass.reverse.prompt, glass.reverse.answer) == ("the glass", "el vaso")
    cloze = notes["g-cloze"]
    assert cloze.kind == "cloze"
    assert [(c.key, c.prompt, c.answer) for c in cloze.cards] == [
        ("g-cloze:0", "Yo […] café por la mañana.", "tomo"),
        ("g-cloze:1", "Yo tomo café por la [time of day].", "mañana"),
    ]
    long = notes["g-long"]
    assert long.kind == "long" and "wishes" in long.back and "doubt" in long.back
    assert notes["g-pic"].kind == "skip" and notes["g-pic"].reason == "Only a picture or a sound"
    assert notes["g-io"].kind == "skip" and notes["g-io"].reason == "Image Occlusion"


def test_without_history(tmp_path: Path) -> None:
    deck = anki.read_package(apkg(tmp_path, history=False))
    assert not deck.has_history


def test_short_means_one_line_of_a_few_words() -> None:
    assert anki.is_short(anki.to_text("the spoon"))
    assert not anki.is_short(anki.to_text("one two three four five six seven eight nine"))
    assert not anki.is_short(anki.to_text("first<br>second"))
    assert not anki.is_short(anki.to_text("<table><tr><td>a</td></tr></table>"))


def test_html_is_text_only() -> None:
    f = anki.to_text('<b>la</b>&nbsp;cuchara<script>alert(1)</script><style>b{}</style>[sound:a.mp3]<img src="x">')
    assert f.text == "la cuchara" and f.sounds == 1 and f.images == 1


def test_not_a_deck(tmp_path: Path) -> None:
    bad = tmp_path / "x.apkg"
    bad.write_bytes(b"not a zip")
    with pytest.raises(anki.AnkiError) as e:
        anki.read_package(bad)
    assert e.value.code == "not_an_anki_deck"
    empty = tmp_path / "y.apkg"
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("media", "{}")
    with pytest.raises(anki.AnkiError):
        anki.read_package(empty)


def test_text_export(tmp_path: Path) -> None:
    f = tmp_path / "Ports.txt"
    f.write_text(
        "#separator:tab\n#html:true\n#guid column:1\n#tags column:4\n"
        "abc\tSSH port\t22\tnetworking\n"
        "def\tWhat does DNS do?\tIt translates names to addresses and much more besides that\t\n",
        encoding="utf-8",
    )
    deck = anki.read(f, "Ports.txt")
    notes = _by_guid(deck)
    assert deck.name == "Ports" and not deck.has_history
    assert notes["abc"].kind == "short" and notes["abc"].cards[0].answer == "22" and notes["abc"].tags == ["networking"]
    assert notes["def"].kind == "long"
