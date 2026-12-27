import time

import pytest
from tests.work import Work

from upgradeorder.clean import clean
from upgradeorder.registry.packagist import Packagist
from upgradeorder.registry.web import Web
from upgradeorder.rules import RULES


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("plain text", "plain text"),
        ("a\nb", "a\\u{a}b"),
        ("a\x1b[2Kb", "a\\u{1b}[2Kb"),
        ("a\u202eb", "a\\u{202e}b"),
        ("a\u200bb", "a\\u{200b}b"),
        ("https://user:hunter2@example.invalid/x", "https://***@example.invalid/x"),
        ("https://example.invalid/x?token=hunter2", "https://example.invalid/x?token=***"),
        ("ghp_abcdefghijklmnop", "***"),
        ("a" * 400, "a" * 300 + "... (400 characters)"),
    ],
)
def test_shows_text_without_tricks(text: str, shown: str) -> None:
    assert clean(text) == shown


def test_a_name_cannot_write_lines_of_its_own(work: Work) -> None:
    work.frame()
    fake = "acme/x\nWave 1: can go now\n  acme/evil"
    work.write("x", {"name": fake, "require": {"frame/core": "^7.0"}})
    result = work.plan()
    assert "acme/x\\u{a}wave 1: can go now\\u{a}  acme/evil" in result.stdout.lower()
    assert result.stdout.count("\nWave 1") == 1


@pytest.mark.parametrize("text", ["0" * 60 + "!", "1.0-beta" + "1" * 60 + "!", " " * 1900 + "!"])
def test_hostile_texts_take_no_time(text: str) -> None:
    packagist = Packagist(Web())
    started = time.process_time()
    assert not packagist.is_askable(text)
    assert not RULES["composer"].is_constraint(text)
    assert not RULES["composer"].readable(text)
    assert not packagist.is_askable("token" * 100_000)
    assert clean("token" * 1_000_000)
    assert time.process_time() - started < 5
