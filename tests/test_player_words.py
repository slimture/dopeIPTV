"""What the app knows the player's messages by is what the player says: a text
changed there alone would leave the app deaf to it without a word."""
from __future__ import annotations

import os
import re

import pytest

from dopeiptv.core import key_check, own_convert, rec_mp4

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(*path: str) -> str:
    with open(os.path.join(ROOT, *path), encoding="utf-8") as fh:
        return fh.read()


@pytest.mark.parametrize("words", [
    key_check.OWN_WORDS, rec_mp4._EMPTY, "Audio device: {error}",
    "the sound can't be played: {format} is not supported", "{:?} can't be saved in {}",
    "the picture is decoded on the GPU, {name}", "the picture is decoded in software: {}",
    "the picture is shown straight from the GPU", "the picture goes through the computer's memory: {why}",
    "sends {kind} untouched to the audio output", "does not send {kind} untouched: {why}"])
def test_the_player_says_it_in_these_words(words):
    said = re.findall(r'^ {4}\("((?:[^"\\]|\\.)*)",', _read("player", "src", "swedish.rs"), re.M)
    assert words in said


def test_a_film_cut_short_has_the_players_number():
    assert f"#define DOPE_REASON_CUT {own_convert.CUT} " in _read("player", "include", "dopeplayer.h")
