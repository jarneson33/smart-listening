"""strip_addressed_name: a name that opens an accepted request is not passed on.

"hey jarvis, play X" reaches the target agent as "play X" so automations can match
the command itself; a request about something named like the assistant is untouched.

Run: pytest tests (needs the homeassistant package installed).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.smart_listening.gates import strip_addressed_name  # noqa: E402

NAMES = ("Jarvis",)


def test_name_at_start_is_stripped():
    assert strip_addressed_name("jarvis play Hotel California", NAMES) == "play Hotel California"


def test_hey_and_comma_is_stripped():
    assert strip_addressed_name("hey jarvis, play Hotel California", NAMES) == "play Hotel California"


def test_leading_filler_is_stripped():
    assert strip_addressed_name("okay jarvis play the lights", NAMES) == "play the lights"


def test_hello_filler_is_stripped():
    assert strip_addressed_name("hello jarvis, play Hotel California", NAMES) == "play Hotel California"


def test_misheard_name_is_stripped():
    assert strip_addressed_name("jervis play Bohemian Rhapsody", NAMES) == "play Bohemian Rhapsody"


def test_name_only_is_untouched():
    assert strip_addressed_name("jarvis", NAMES) == "jarvis"


def test_number_before_name_is_not_an_address():
    text = "123 Nova play Hotel California"
    assert strip_addressed_name(text, ("Nova",)) == text


def test_possessive_name_at_start_is_not_an_address():
    names = ("Nova", "Jarvis")
    for text in ("Nova's favorite song", "Nova’s favorite song", "Jarvis's favorite song"):
        assert strip_addressed_name(text, names) == text


def test_name_at_end_is_untouched():
    assert strip_addressed_name("play Jarvis", NAMES) == "play Jarvis"


def test_name_mid_sentence_is_untouched():
    assert strip_addressed_name("tell jarvis to play the lights", NAMES) == "tell jarvis to play the lights"


def test_no_name_is_untouched():
    assert strip_addressed_name("play Hotel California", NAMES) == "play Hotel California"


def test_other_names_configured():
    names = ("Nova", "Alexa")
    assert strip_addressed_name("hey nova play the light", names) == "play the light"
    assert strip_addressed_name("play nova's favorite song", names) == "play nova's favorite song"
