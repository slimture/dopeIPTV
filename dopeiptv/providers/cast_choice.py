"""Which subtitle and which sound a cast begins with, when nobody has picked
one for the title: the person's languages.

A cast begins with the subtitle in it: one turned on later is the stream made
anew, and the TV waits for it. The languages are Settings > Playback's own
(``sub_mode``, ``sub_lang``, ``sub_lang2``, ``audio_lang``) and, first, the
one last picked on a TV (``cast_sub_lang``) - forgotten when a cast's
subtitles are turned off. A subtitle that is a picture is never chosen here:
it is drawn into the video, which costs the whole picture made anew.
"""
from __future__ import annotations

import re
from typing import Any

from ..core import channel_prefs
from .cast_picture import BITMAP_SUBS

KEY = "cast_sub_lang"
#: Words in a track's name that say it is not the ordinary subtitle.
_SIGNS = re.compile(r"\b(forced|signs?|songs?|tvingad|commentary)\b", re.I)
_HEARING = re.compile(r"\b(sdh|cc|hearing|hoh)\b|h[öo]rselskad", re.I)
_NO_LANGUAGE = frozenset({"", "und", "unknown", "mul", "zxx"})


def _in(track: dict[str, Any], codes: list[str]) -> bool:
    """By its tag, or its name when that alone is a language's code."""
    return channel_prefs.same_language(track.get("lang") or track.get("title"), codes)


def languages(settings: Any) -> list[str]:
    """The languages a cast's subtitles are wanted in, the first first."""
    last = str(settings.value(KEY, "") or "")
    if str(settings.value("sub_mode", "auto") or "auto") not in ("auto", "lang"):
        return [last] if last else []
    out = [last, *(str(settings.value(k, "") or "") for k in ("sub_lang", "sub_lang2"))]
    return [code for n, code in enumerate(out) if code and code not in out[:n]]


def subtitle(settings: Any, tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one of *tracks* a film begins with on the TV, or None."""
    texts = [t for t in tracks if str(t.get("codec") or "").lower() not in BITMAP_SUBS
             and not _SIGNS.search(str(t.get("title") or "")) and not t.get("forced")]
    for code in languages(settings):
        mine = [t for t in texts if _in(t, [code])]
        if mine:
            return next((t for t in mine if not _HEARING.search(str(t.get("title") or ""))), mine[0])
    return None


def sound(settings: Any, tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The sound in the person's language - None where the stream's own first
    one is it already, or there is none in it."""
    code = str(settings.value("audio_lang", "") or "")
    if not code or not tracks or _in(tracks[0], [code]):
        return None
    return next((t for t in tracks if _in(t, [code]) and not t.get("described")), None)


def remember(settings: Any, track: dict[str, Any] | None) -> None:
    """*track* was picked on a TV by hand - None: its subtitles turned off.
    Never asked during private viewing."""
    if track is None:
        settings.setValue(KEY, "")
        return
    code = str(track.get("lang") or "").strip().lower()
    if code not in _NO_LANGUAGE:
        settings.setValue(KEY, code)
