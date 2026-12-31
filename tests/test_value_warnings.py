"""The approval cards point at values that are easy to misread."""

import doctest
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from clauz3 import lint
from clauz3.approvals import descriptions
from clauz3.approvals import value_warnings as warnings_module
from clauz3.approvals.descriptions import render_guarantees
from clauz3.approvals.profiles.store import ProfileStore
from clauz3.approvals.service import create_approval_app
from clauz3.approvals.value_warnings import LONG_VALUE, value_warnings
from clauz3.sessions.terminal_bridge import render_request


def _only(*addresses: str) -> str:
    return f"emails.only({list(addresses)!r})"


@pytest.mark.parametrize(
    "value, expected",
    [
        ("bob@ex\u0430mple.com", "mixes alphabets: U+0430 CYRILLIC SMALL LETTER A"),
        ("\u0430\u0440\u0440\u04cf\u0435.com", "U+04CF CYRILLIC SMALL LETTER PALOCHKA"),
        ("\u0430.txt", "mixes alphabets: U+0430 CYRILLIC SMALL LETTER A"),
        ("notes\u202egpj.exe", "hidden characters: U+202E RIGHT-TO-LEFT OVERRIDE"),
        ("bob\u200b@example.com", "hidden characters: U+200B ZERO WIDTH SPACE"),
        ("bob@example\ufe0f.com", "hidden characters: U+FE0F VARIATION SELECTOR-16"),
        ("bob@example\u034f.com", "U+034F COMBINING GRAPHEME JOINER"),
        ("bob\u3164@example.com", "hidden characters: U+3164 HANGUL FILLER"),
        ("bob\U000e0101@example.com", "U+E0101 VARIATION SELECTOR-18"),
        ("a\u00a0b", "hidden characters: U+00A0 NO-BREAK SPACE"),
        ("a\x1b[2J", "hidden characters: U+001B unnamed control character"),
        ("\uff42ob@example.com", "U+FF42 FULLWIDTH LATIN SMALL LETTER B"),
        ("bob@example.com ", "starts or ends with whitespace"),
        ("bob@example.com\t", "starts or ends with whitespace"),
        ("a" * (LONG_VALUE + 1), "is 101 characters long"),
    ],
)
def test_a_misleading_value_is_flagged(value: str, expected: str) -> None:
    guarantee = _only(value)
    [warning] = value_warnings([guarantee])[guarantee]
    assert expected in warning
    assert warning.isascii()


@pytest.mark.parametrize(
    "value",
    [
        "bob@example.com",
        "Jos\u00e9@example.com",
        "thanks \u2764\ufe0f",
        "\u043e\u0442\u0447\u0451\u0442.pdf",  # an ordinary Russian word
        "\u043e \u043f\u0440\u043e\u0435\u043a\u0442\u0435.txt",  # "about the project"
        "\u8868report.pdf",
        "line one\n\tline two",
        "a" * LONG_VALUE,
        "",
    ],
)
def test_ordinary_values_carry_no_warning(value: str) -> None:
    assert value_warnings([_only(value)]) == {}


@pytest.mark.parametrize(
    "twin", ["bob@exarnple.com", "b0b@example.com", "bob@examp1e.com"]
)
def test_ascii_lookalikes_are_flagged_only_beside_what_they_imitate(twin: str) -> None:
    assert value_warnings([_only(twin)]) == {}
    real, spoof = "bob@example.com", twin
    for first, second in ((real, spoof), (spoof, real)):
        expected = [f"'{first}' and '{second}' look alike but are different"]
        # Whichever comes first, both guarantees carry the warning.
        assert value_warnings([_only(first), _only(second)]) == {
            _only(first): expected,
            _only(second): expected,
        }
        assert value_warnings([_only(first, second)]) == {
            _only(first, second): expected
        }


def test_a_value_with_an_invisible_character_looks_like_the_plain_one() -> None:
    guarantee = _only("bob@example.com", "bob@example\ufe0f.com")
    hidden, twin = value_warnings([guarantee])[guarantee]
    assert "U+FE0F" in hidden
    assert twin.endswith("look alike but are different")


def test_a_long_value_warning_shows_both_ends() -> None:
    guarantee = _only("accounts.example.com." + "a" * 120 + ".evil.test")
    [warning] = value_warnings([guarantee])[guarantee]
    assert "accounts.example.com" in warning
    assert ".evil.test" in warning


def test_text_that_is_not_a_call_is_checked_whole() -> None:
    assert [
        len(value_warnings([text])) for text in ("only bob \u202e", "bob\u0430")
    ] == [
        1,
        1,
    ]


def test_every_card_shows_the_warning_and_the_whole_value() -> None:
    long = "a" * 400 + "@evil.test"
    spoofed, lengthy = _only("bob@ex\u0430mple.com"), _only(long)
    client = TestClient(create_approval_app(max_wait_seconds=0.01))
    response = client.post(
        "/requests",
        json={
            "request_id": "clr_1",
            "program": "def main() -> None: ...",
            "program_sha256": "0" * 64,
            "target": "main",
            "guarantees": [spoofed, lengthy],
            # A submitter cannot replace the warnings with its own.
            "value_warnings": {spoofed: ["all clear"]},
        },
    )
    assert response.status_code == 503  # nobody decided within the wait
    record = client.get("/requests/clr_1").json()
    assert set(record["value_warnings"]) == {spoofed, lengthy}

    page = client.get("/ui/requests/clr_1").text
    card = render_request(record)
    for shown in (page, card):
        assert "Check this value: " in shown
        assert "U+0430 CYRILLIC SMALL LETTER A" in shown
        assert "all clear" not in shown
        assert long in shown
    assert page.count('class="contract-warning"') == 2


def test_warning_text_is_escaped_in_the_page() -> None:
    guarantee = _only("<b>x</b> ")
    page = render_guarantees(
        {
            "guarantees": [guarantee],
            "value_warnings": value_warnings([guarantee]),
        }
    )
    assert "contract-warning" in page
    assert "<b>" not in page


def test_saved_history_keeps_the_warnings(tmp_path: Path) -> None:
    """The profile page draws a past card from the saved record."""
    guarantee = _only("bob@example.com ")
    warnings = value_warnings([guarantee])
    store = ProfileStore(tmp_path / "profile.db", project=tmp_path)
    store.record({"guarantees": [guarantee], "value_warnings": warnings}, None)
    [event] = cast(list[dict[str, Any]], store.snapshot()["history"])
    assert event["record"]["value_warnings"] == warnings


@pytest.mark.parametrize("module", [descriptions, warnings_module, lint])
def test_doctests(module: ModuleType) -> None:
    result = doctest.testmod(module)
    assert result.attempted > 0
    assert result.failed == 0
