"""Fuzzing what whisper-cli writes and what is read back of it
(core/whisper.py): its progress, the language it found, the times of a
line of words and its version are read from lines a program prints - each
reader takes anything, answers only in range, and in linear time."""
from __future__ import annotations

import random

from dopeiptv.core import whisper
from tests import fuzz_util as fz

SEEDS = [
    "whisper_print_progress_callback: progress =  45%",
    "progress = 100%",
    "whisper_full_with_state: auto-detected language: sv (p = 0.981234)",
    "[00:01:02.000 --> 00:01:05.500]   Hej och välkommen",
    "[123:59:59,999 --> 123:59:59,999]",
    "whisper.cpp version: 1.9.6-dev",
    "main: processing 'sound.wav' (1234 samples, 0.1 sec), 4 threads, 1 processors",
    "",
]


def _parse(text: str) -> None:
    p = whisper.parse_progress(text)
    assert p is None or (isinstance(p, int) and 0 <= p <= 100)
    lang = whisper.parse_language(text)
    assert lang is None or (2 <= len(lang) <= 3 and lang.isascii() and lang.isalpha())
    end = whisper.parse_segment_end(text)
    assert end is None or 0 <= end < 1000 * 3600
    v = whisper.parse_version(text)
    assert v == "" or all(part.isdigit() for part in v.split("."))
    whisper.language_ok(text)


TOKENS = ("progress =", "%", "-->", "[", "]", ":", ".", ",", "auto-detected language:",
          "version:", " v", "\t", "999", "\u0669")


def _make(rng: random.Random) -> str:
    return fz.mutate_text(rng, rng.choice(SEEDS), tokens=TOKENS, others=SEEDS)


def test_fuzz_whisper_output():
    fz.fuzz("whisper-output", _parse, _make, seeds=SEEDS)


def test_fuzz_whisper_output_bytes():
    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, rng.choice(SEEDS).encode("utf-8"))

    def run(data: bytes) -> None:
        for read in (whisper.parse_progress, whisper.parse_language,
                     whisper.parse_segment_end, whisper.parse_version):
            read(data)
    fz.fuzz("whisper-output-bytes", run, make)


def test_whisper_output_is_read_in_linear_time():
    # Runs of what the patterns look for, never ending as they want.
    for unit in ("progress = ", " ", "[0:00:00.000 --> ", "auto-detected language: ",
                 "version: 1.", "-->", "9"):
        fz.linear(lambda text: _parse(text), lambda n, u=unit: u * n, 2000)


def test_a_line_is_never_read_past_its_cap():
    long = "x" * (whisper.LINE_MAX * 4) + "progress = 50%"
    assert whisper.parse_progress(long) is None
