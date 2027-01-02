"""The player's own settings, as text the person writes (Settings > Nerd >
Player settings) - in place of mpv.conf and free mpv options.

    # for everything
    text-size = 1.2

    [film]
    audio-language = eng, swe

    [källa: Min tjänst]        [source: My provider]
    deinterlace = no

    [kanal: SVT1 HD]           [channel: SVT1 HD]
    audio-delay = 0.15

One ``name = value`` a line. ``#`` starts a comment, at the start of a line
or after a space (a colour, ``#FFCC00``, is no comment). Without a heading, or
under ``[allt]`` / ``[all]``, a line is for everything. The others are for a
kind (``KINDS``), a source or a channel by name. The most exact wins: channel,
source, kind, everything; within one of them the last line. An empty value is
the player's usual.

``CHOICES`` is every setting there is; tests/test_own_settings.py compares it
with what the player takes. What touches
an address, a login, a key, the proxy or the certificate checks is not among
them (``NOT_HERE``) and cannot be set from here.

Nothing wrong is left unsaid: ``parse`` gives a ``Problem`` with its line for
each. ``translate`` turns mpv options into ours and says why for the rest.
"""
from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from ..i18n import tr
from .channel_prefs import all_spellings
from .own_words import did_you_mean, either, lines_of, written

#: Where the text is kept.
KEY = "own_settings"
MAX_TEXT = 64 * 1024
MAX_LINES = 2000

#: The player's own names that are not the person's to set here, and why.
_NET, _KEYS, _APP = "own_no_net", "own_no_keys", "own_no_app"
NOT_HERE: dict[str, str] = {
    "user-agent": _NET, "proxy": _NET, "tls-verify": _NET, "tls-ca-file": _NET, "header:": _NET,
    "clearkey": _KEYS, "license": _KEYS, "widevine": _KEYS, "memory": _APP, "relay": _APP, "relay-reason": _APP,
    "audio-address": _APP, "timeshift-folder": _APP, "start": _APP, "follow-schemes": _NET,
    "message-language": _APP,        # the app knows its messages by the English words
    "simulate": "own_no_simulate", "reconnect": "own_no_reconnect",
}


def _reason(key: str) -> str:
    """Why something is not set here, with the names of where it is."""
    return tr(key, page=f"{tr('nerd_page')} › {tr('nerd_pg_net')}", menu=tr("sim_menu"), setting=tr("setting_auto_reconnect"))


#: The kinds of playback a heading may name: ours, then how it is written.
KINDS: dict[str, tuple[str, ...]] = {
    "live": ("direktsänt", "live", "tv"),
    "movie": ("film", "movie"),
    "episode": ("avsnitt", "episode", "serie", "series"),
    "local": ("lokal fil", "local file", "lokal", "local", "fil", "file"),
    "radio": ("radio",),
}
#: The app's own words for what it plays, as one of those.
_KIND_OF = {"live": "live", "virtual": "live", "movie": "movie", "vod": "movie", "web": "movie",
            "episode": "episode", "recording": "local", "local": "local", "radio": "radio", "podcast": "radio"}
_ALL = ("allt", "all", "alla", "everything")
_NAMED = re.compile(r"(källa|kalla|source|kanal|channel)\s*(?::|\s)\s*(.+)", re.I)
_NUMBER = re.compile(r"[+-]?\d{1,9}(?:[.,]\d{1,9})?")


# -- what a value may be ------------------------------------------------------

Check = Callable[[str], str]


def _short(number: float) -> str:
    return f"{number:.6f}".rstrip("0").rstrip(".") if number % 1 else str(int(number))


class _Must(ValueError):
    """What a value must be: ``checked`` puts the setting's name in."""

    def __init__(self, key: str, near: str = "", **of: str) -> None:
        super().__init__(key)
        self.key, self.near, self.of = key, near, of


def _number(least: float, most: float, whole: bool = False) -> Check:
    def check(text: str) -> str:
        number = float(text.replace(",", ".")) if _NUMBER.fullmatch(text) else math.nan
        if not least <= number <= most or (whole and number % 1):
            raise _Must("own_must_whole" if whole else "own_must_number", least=_short(least), most=_short(most))
        return _short(number)
    return check


_YES = {"yes": "yes", "ja": "yes", "på": "yes", "on": "yes", "true": "yes",
        "no": "no", "nej": "no", "av": "no", "off": "no", "false": "no"}


def _words(*known: str) -> Check:
    def check(text: str) -> str:
        word = text.lower()
        word = word if word in known else _YES.get(word, word)
        if word not in known:
            raise _Must("own_must_words", did_you_mean(word, known), words=either(known))
        return word
    return check


def _colour(text: str) -> str:
    if not re.fullmatch(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{8})", text):
        raise _Must("own_must_colour", colour="#FFCC00", clear="#80FFCC00", part="80")
    return text.upper()


def _languages(text: str) -> str:
    codes = [c.strip().lower() for c in text.split(",") if c.strip()]
    if not codes or len(codes) > 20 or not all(re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,8})?", c) for c in codes):
        raise _Must("own_must_languages", example="swe, eng")
    return ",".join(all_spellings(codes))


_FORMATS = ("ac3", "eac3", "dts", "dts-hd", "truehd")


def _untouched(text: str) -> str:
    kinds = [k.strip().lower() for k in text.split(",") if k.strip()]
    if not kinds or not set(kinds) <= set(_FORMATS):
        raise _Must("own_must_list", words=", ".join(_FORMATS))
    return ",".join(kinds)


def _bands(text: str) -> str:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 10 or not all(_NUMBER.fullmatch(p) and -12 <= float(p) <= 12 for p in parts):
        raise _Must("own_must_bands", least="-12", most="12")
    return ",".join(_short(float(p)) for p in parts)


def _aspect(text: str) -> str:
    word = {"sträck": "stretch"}.get(text.lower(), text.lower()).replace(" ", "")
    if word == "stretch":
        return word
    parts = [_NUMBER.fullmatch(p) and float(p.replace(",", ".")) for p in word.split(":")]
    if len(parts) not in (1, 2) or not all(p and 0.001 <= p <= 100_000 for p in parts):
        raise _Must("own_must_aspect", word="stretch")
    return ":".join(_short(float(p or 0)) for p in parts)


def _zoom(text: str) -> str:
    if text.lower() in ("fill", "fyll"):
        return "fill"
    try:
        return _number(0.1, 10)(text)
    except _Must as e:
        raise _Must("own_must_zoom", word="fill", **e.of) from None


def _crop(text: str) -> str:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 4 or not all(re.fullmatch(r"\d{1,5}", p) for p in parts) or "0" in {p.lstrip("0") or "0" for p in parts[2:]}:
        raise _Must("own_must_crop", example="0, 60, 1920, 960")
    return ",".join(str(int(p)) for p in parts)


#: An output as ALSA's own list names one: a name, its card and device by
#: number or by key, or a Bluetooth address. What is not here is refused, not
#: looked through for what is known to be bad.
_ALSA_OUTPUT = re.compile(
    r"(?!(?:file|tee) *(?::|$))[a-z0-9_-][a-z0-9_ -]*"
    r"(?::ARG(?:,ARG){0,7})?".replace(
        "ARG", r"(?:[a-z0-9_-]+|(?:CARD|DEV|SUBDEV|PROFILE|AES[0-3])=[a-z0-9_-]+"
               r"|DEV=[0-9a-f]{2}(?::[0-9a-f]{2}){5})"), re.IGNORECASE)


def _only_an_output(name: str) -> bool:
    """Whether ALSA reads *name* as the name of an output and nothing more.
    ``file:'|sh ...'`` starts a program, ``file:``, ``tee:`` and
    ``pcm.file:`` write a file, ``SERVER=`` sends the sound to another
    computer, and a quote ends the sound server's DEVICE='...' (player/src/
    audio/alsa.rs) - and a script from somebody else may set this."""
    if name.startswith("pulse:"):
        return not re.search(r"""["'\\]""", name)
    return not name or _ALSA_OUTPUT.fullmatch(name) is not None


def _output(text: str) -> str:
    text = text.removeprefix("alsa/")
    if not text.isprintable() or len(text) > 255 or len(text.encode(errors="replace")) > 255:
        raise _Must("own_must_output")
    if sys.platform not in ("win32", "darwin") and not _only_an_output(text):
        raise _Must("own_must_output")
    return text


# -- the settings ---------------------------------------------------------------

#: Words of a table: as they are, or a key of i18n.py's and what goes in it.
Words = str | tuple[str, dict[str, str]]


def _say(key: str, **of: str) -> Words:
    return key, of


def said(words: Words) -> str:
    return words if isinstance(words, str) else words[1].get("before", "") + tr(words[0], **words[1])


#: Values named where a setting is described: the same in every language.
_NAMED_VALUES = {word: word for word in ("no", "always", "stereo", "surround", "stretch", "fill", "auto")} | {"rate": "display-rate"}


@dataclass(frozen=True)
class Choice:
    """One setting: how its value is checked, what may be written (for the
    list), the player's usual, a value to show and try, and whether it takes
    while something plays. What it does is own_set_<name> in i18n.py."""

    name: str
    check: Check
    values: Words
    usual: Words
    example: str
    now: bool = True

    @property
    def key(self) -> str:
        return f"own_set_{self.name.replace('-', '_')}"

    @property
    def about(self) -> str:
        return tr(self.key, **_NAMED_VALUES)


def _peak(text: str) -> str:
    return "auto" if text.lower() == "auto" else _number(50, 2000)(text)


def _rate(text: str) -> str:
    return "0" if text.lower() in ("0", "no", "nej", "av", "off") else _number(10, 1000)(text)


_YES_NO = _words("yes", "no")
_LEVEL = _number(-100, 100)
CHOICES: dict[str, Choice] = {c.name: c for c in (
    Choice("speed", _number(0.25, 4), _say("own_val_range", least="0.25", most="4"), "1", "1.25"),
    Choice("audio-delay", _number(-10, 10), _say("own_val_seconds", least="-10", most="10"), "0", "0.15"),
    Choice("audio-language", _languages, _say("own_val_languages"), _say("own_usual_app"), "swe, eng"),
    Choice("audio-output", _output, _say("own_val_output"), _say("own_usual_system"), "default"),
    Choice("audio-channels", _words("auto", "stereo", "surround"), "auto, stereo, surround", "auto", "stereo"),
    Choice("loudness", _YES_NO, "yes, no", "no", "yes"),
    Choice("audio-compression", _YES_NO, "yes, no", _say("own_usual_dolby"), "yes"),
    Choice("passthrough", _untouched, "ac3, eac3, dts, dts-hd, truehd", _say("own_usual_none"), "ac3, eac3"),
    Choice("equalizer", _bands, _say("own_val_bands", least="-12", most="12"), _say("own_usual_off"), "6, 5, 4, 2, 0, 0, 0, 0, 0, 0"),
    Choice("night-mode", _YES_NO, "yes, no", "no", "yes"),
    Choice("replaygain", _words("no", "track", "album"), "no, track, album", "no", "track"),
    Choice("video", _YES_NO, "yes, no", "yes", "no", now=False),
    Choice("text-language", _languages, _say("own_val_languages"), _say("own_usual_app"), "swe, eng"),
    Choice("text-forced", _YES_NO, "yes, no", "no", "yes"),
    Choice("text-delay", _number(-60, 60), _say("own_val_seconds", least="-60", most="60"), "0", "0.5"),
    Choice("text-size", _number(0.25, 4), _say("own_val_times", least="0.25", most="4"), "1", "1.2"),
    Choice("text-position", _number(0, 100), _say("own_val_position"), "100", "90"),
    Choice("text-color", _colour, _say("own_val_colour"), _say("own_usual_text"), "#FFFF00"),
    Choice("text-background", _colour, _say("own_val_colour"), _say("own_usual_text"), "#80000000"),
    Choice("deinterlace", _words("yes", "always", "no"), "yes, always, no", "yes", "always"),
    Choice("sharpen", _number(0, 3), _say("own_val_range", least="0", most="3"), "0", "1"),
    Choice("tone-mapping", _words("auto", "bt.2390", "clip", "mobius", "reinhard", "hable"), "auto, bt.2390, clip, mobius, reinhard, hable",
           "auto", "hable"),
    Choice("target-peak", _peak, _say("own_val_range", before="auto, ", least="50", most="2000 cd/m²"), "auto", "300"),
    Choice("display-rate", _rate, _say("own_val_rate", least="10", most="1000"), "0", "60"),
    Choice("display-adapt", _YES_NO, "yes, no", "no", "yes"),
    Choice("visualizer", _words("no", "bars", "freqs", "wave", "spectrum", "scope"), "no, bars, freqs, wave, spectrum, scope", "no", "bars"),
    Choice("visualizer-color", _colour, _say("own_val_colour"), "#4DA3FF", "#FFCC00"),
    Choice("aspect", _aspect, _say("own_val_aspect", word="stretch"), _say("own_usual_picture"), "16:9"),
    Choice("zoom", _zoom, _say("own_val_range", least="0.1", most="10, fill"), "1", "1.1"),
    Choice("crop", _crop, _say("own_val_crop"), _say("own_usual_whole"), "0, 60, 1920, 960"),
    Choice("rotate", _words("0", "90", "180", "270"), "0, 90, 180, 270", "0", "90"),
    *(Choice(name, _LEVEL, _say("own_val_range", least="-100", most="100"), "0", "10") for name in ("brightness", "contrast", "saturation", "gamma")),
    Choice("max-behind", _number(0, 30), _say("own_val_seconds", least="0", most="30"), "30", "5"),
    Choice("hwdec", _words("no", "auto", "yes", "direct"), "no, auto, yes, direct", _say("own_usual_app"), "auto", now=False),
    Choice("video-memory", _number(64, 65_536, whole=True), _say("own_val_range", least="64", most="65536 MB"), "3072", "1024", now=False),
    Choice("max-bitrate", _number(1000, 999_999_999, whole=True), _say("own_val_bits"), _say("own_usual_limit"),
           "4000000", now=False),
    Choice("max-height", _number(1, 99_999, whole=True), _say("own_val_lines"), _say("own_usual_limit"), "720", now=False),
    Choice("rtsp-transport", _words("auto", "tcp", "udp"), "auto, tcp, udp", "auto", "tcp", now=False),
    Choice("timeshift-minutes", _number(1, 100_000), _say("own_val_minutes", least="1", most="100000"), _say("own_usual_limit"), "30", now=False),
    Choice("timeshift", _number(0, 8192, whole=True), _say("own_val_range", least="0", most="8192 MB"), "0", "200", now=False),
)}


#: Setting, and value where only that is: newer than the first players the
#: app was tried with. One of those refuses them, which is said and not hidden.
NEWER = frozenset(("sharpen", "tone-mapping", "target-peak", "display-rate", "display-adapt", "deinterlace always",
                   "text-forced", "visualizer", "visualizer-color", "passthrough",
                   "max-height", "rtsp-transport", "timeshift-minutes", "video-memory",
                   "equalizer", "night-mode", "replaygain", "video"))


def checked(name: str, value: str) -> tuple[str, str]:
    """*name* and *value* as the player takes them, or ValueError in words."""
    name = name.strip().lower().replace("_", "-")
    choice = CHOICES.get(name)
    if choice is None:
        base = "header:" if name.startswith("header:") else name
        if base in NOT_HERE:
            raise ValueError(tr("own_not_here", name=base.rstrip(":"), why=_reason(NOT_HERE[base])))
        if name in _FROM_MPV and _FROM_MPV[name][0]:
            raise ValueError(tr("own_mpv_name", name=name, ours=_FROM_MPV[name][0]))
        raise ValueError(tr("own_no_setting", name=name[:60]) + did_you_mean(name, CHOICES))
    value = value.strip()
    if len(value) > 500:
        raise ValueError(tr("own_value_long", name=name))
    try:
        return name, choice.check(value) if value else ""
    except _Must as e:
        raise ValueError(tr(e.key, name=name, **e.of) + e.near) from None


# -- the text ---------------------------------------------------------------------

@dataclass(frozen=True)
class Problem:
    line: int
    text: str
    #: Only worth knowing: the line counts all the same.
    mild: bool = False

    def __str__(self) -> str:
        return tr("own_line", line=self.line, text=self.text)


@dataclass(frozen=True)
class Playing:
    """What is about to play: our kind (KINDS), its source, and its channel
    by the names it has (the provider's, the person's own)."""

    kind: str = ""
    source: str = ""
    channels: tuple[str, ...] = ()


def kind_of(kind: str) -> str:
    """The app's word for a kind as one of ours, or ""."""
    return _KIND_OF.get(kind, "")


def playing(kind: str, source: str = "", *channels: str) -> Playing:
    """Of the app's own words for it."""
    return Playing(kind_of(kind), _fold(source), tuple(dict.fromkeys(_fold(c) for c in channels)))


@dataclass
class Settings:
    """A text as read: {(what, name): {setting: value}}, *what* one of "",
    "kind", "source" and "channel", and what was wrong with it."""

    sections: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)

    def text_of(self, now: Playing | None) -> str:
        """What counts for *now* and nothing else, as a text for everything:
        for a player in a process of its own."""
        return "\n".join(f"{name} = {value}" for name, value in self.of(now).items())

    def of(self, now: Playing | None) -> dict[str, str]:
        """What counts for *now*; None is a player whose stream is unknown."""
        out = dict(self.sections.get(("", ""), {}))
        if now is not None:
            for what, name in (("kind", now.kind), ("source", now.source), *(("channel", c) for c in now.channels)):
                if name:
                    out.update(self.sections.get((what, name), {}))
        return out


def _fold(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()[:200]


def _heading(text: str) -> tuple[str, str]:
    inner = " ".join(text.split())
    low = inner.casefold()
    if low in _ALL:
        return "", ""
    for kind, names in KINDS.items():
        if low in names:
            return "kind", kind
    named = _NAMED.fullmatch(inner)
    if named:
        name = _fold(named[2].strip().strip("\"'”“"))
        if name:
            return ("source" if named[1].lower() in ("källa", "kalla", "source") else "channel"), name
    known = [n for names in KINDS.values() for n in names[:2]]
    headings = written("[allt], [direktsänt], [film], [avsnitt], [lokal fil], [radio], [källa: namn], [kanal: namn]",
                       "[all], [live], [movie], [episode], [local file], [radio], [source: name], [channel: name]")
    raise ValueError(tr("own_no_heading", heading=f"[{inner[:60]}]", headings=headings) + did_you_mean(low, known))


def _uncommented(line: str) -> str:
    """The line without its comment. A colour begins with # too."""
    if line.lstrip().startswith("#"):
        return ""
    return re.sub(r"\s#(?!([0-9a-fA-F]{6}|[0-9a-fA-F]{8})(?=\s|$)).*", "", line).strip()


def parse(text: str) -> Settings:
    out = Settings()
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
        out.problems.append(Problem(text.count("\n") + 1, tr("own_text_long")))
    here: dict[str, str] | None = out.sections.setdefault(("", ""), {})
    seen: dict[tuple[int, str], int] = {}
    lines = lines_of(text)
    if len(lines) > MAX_LINES:
        out.problems.append(Problem(MAX_LINES, tr("own_lines_many")))
    for at, raw in enumerate(lines[:MAX_LINES], 1):
        line = _uncommented(raw)
        if not line:
            continue
        try:
            if line.startswith("["):
                here = None                 # what follows a heading nobody can read is for nothing
                if not line.endswith("]"):
                    raise ValueError(tr("own_no_bracket"))
                here = out.sections.setdefault(_heading(line[1:-1]), {})
                continue
            name, sign, value = line.partition("=")
            if not sign:
                raise ValueError(tr("own_write_pair") + did_you_mean(line.split()[0], CHOICES))
            name, value = checked(name, value)
            if here is None:
                out.problems.append(Problem(at, tr("own_bad_heading")))
                continue
            before = seen.get((id(here), name))
            if before:
                out.problems.append(Problem(at, tr("own_twice", name=name, line=before), mild=True))
            seen[id(here), name] = at
            here[name] = value
        except ValueError as e:
            out.problems.append(Problem(at, str(e)))
    return out


# -- from mpv -------------------------------------------------------------------------

Turn = Callable[[str], str]


class _Usual(Exception):
    """The value is what the player does anyway."""


def _same(value: str) -> str:
    return value


def _mpv_colour(value: str) -> str:
    parts = value.split("/")
    if len(parts) in (3, 4):
        r, g, b, a = [min(255, max(0, round(float(p) * 255))) for p in [*parts, "1"][:4]]
        return f"#{a:02X}{r:02X}{g:02X}{b:02X}"
    return value


def _mpv_hwdec(value: str) -> str:
    first = value.split(",")[0].strip()
    return "no" if first == "no" else "auto" if "copy" in first else "direct"


def _mpv_shape(value: str) -> str:
    if value in ("-1", "no", "0"):
        raise _Usual
    return value


def _mpv_keep(value: str) -> str:
    if value != "no":
        raise _Usual
    return "stretch"


def _mpv_channels(value: str) -> str:
    return "auto" if value.startswith("auto") else "stereo" if value in ("stereo", "mono") else "surround"


def _mpv_crop(value: str) -> str:
    m = re.fullmatch(r"(\d+)x(\d+)\+(\d+)\+(\d+)", value)
    if m is None:
        raise ValueError
    return f"{m[3]}, {m[4]}, {m[1]}, {m[2]}"


def _mpv_bytes(value: str) -> str:
    m = re.fullmatch(r"(\d+)\s*([KMGT]?)(i?B)?", value, re.I)
    if m is None:
        raise ValueError
    return str(int(m[1]) * 1024 ** " KMGT".index(m[2].upper() or " ") >> 20)


def _mpv_bitrate(value: str) -> str:
    if value in ("max", "no"):
        raise _Usual
    return value


def _mpv_panscan(value: str) -> str:
    if float(value) == 0:
        raise _Usual
    if float(value) < 1:
        raise ValueError
    return "fill"


def _mpv_device(value: str) -> str:
    if value == "auto":
        raise _Usual
    if not value.startswith("alsa/"):
        raise ValueError
    return value.removeprefix("alsa/")


def _mpv_drc(value: str) -> str:
    return "yes" if float(value) > 0 else "no"


def _mpv_deint(value: str) -> str:
    return "no" if value == "no" else "yes"


#: mpv's option: ours, and its value as ours. An empty name: see _LEFT.
_FROM_MPV: dict[str, tuple[str, Turn]] = {
    **{name: (name, _same) for name in ("speed", "audio-delay", "brightness", "contrast", "saturation", "gamma")},
    "sub-delay": ("text-delay", _same), "sub-scale": ("text-size", _same),
    "sub-pos": ("text-position", lambda v: str(min(100.0, float(v)))),
    "sub-color": ("text-color", _mpv_colour), "sub-back-color": ("text-background", _mpv_colour),
    "alang": ("audio-language", _same), "slang": ("text-language", _same),
    "sharpen": ("sharpen", _same), "tone-mapping": ("tone-mapping", _same), "target-peak": ("target-peak", _same),
    "sub-forced-events-only": ("text-forced", _same), "sub-forced-only": ("text-forced", _same),
    "deinterlace": ("deinterlace", _mpv_deint), "hwdec": ("hwdec", _mpv_hwdec),
    "audio-channels": ("audio-channels", _mpv_channels), "audio-device": ("audio-output", _mpv_device),
    "audio-spdif": ("passthrough", _same), "replaygain": ("replaygain", _same),
    "ad-lavc-ac3drc": ("audio-compression", _mpv_drc),
    "video-aspect-override": ("aspect", _mpv_shape), "video-aspect": ("aspect", _mpv_shape),
    "keepaspect": ("aspect", _mpv_keep), "video-zoom": ("zoom", lambda v: f"{2 ** max(-4.0, min(4.0, float(v))):.4f}"),
    "panscan": ("zoom", _mpv_panscan), "video-rotate": ("rotate", lambda v: "0" if v == "no" else v),
    "video-crop": ("crop", _mpv_crop), "hls-bitrate": ("max-bitrate", _mpv_bitrate),
    "demuxer-max-back-bytes": ("timeshift", _mpv_bytes),
}
#: Why the others have no counterpart, by how they begin.
_LEFT: tuple[tuple[tuple[str, ...], str], ...] = (
    (("user-agent", "referrer", "http-", "tls-", "cookies", "proxy", "ytdl", "stream-lavf-o", "rtsp-", "network-"), _NET),
    (("script", "load-scripts", "osc", "osd-", "input-", "no-input"),
     "own_left_script"),
    (("glsl-shader", "vf", "scale", "cscale", "dscale", "deband", "dither", "tone-mapping-", "target-", "hdr-", "icc-",
      "interpolation", "tscale", "video-sync", "correct-downscaling", "linear-", "sigmoid", "hue"),
     "own_left_picture"),
    (("volume", "mute", "replaygain", "gapless", "af", "audio-exclusive"),
     "own_left_sound"),
    (("vo", "wid", "gpu-", "force-window", "fullscreen", "fs", "border", "ontop", "geometry", "autofit", "window", "screen", "title",
      "keep-open", "idle", "terminal", "msg-", "log-file", "config", "include", "profile", "save-position", "player-operation", "cursor-"),
     "own_left_window"),
    (("cache", "demuxer", "vd-", "ad-", "stream-", "framedrop", "opengl", "vulkan", "ao", "audio-buffer", "untimed"),
     "own_left_player"),
    (("sub-", "secondary-"),
     "own_left_subtitles"),
)


@dataclass(frozen=True)
class Left:
    line: int
    name: str
    why: str


@dataclass
class Translated:
    lines: list[str] = field(default_factory=list)
    left: list[Left] = field(default_factory=list)

    @property
    def text(self) -> str:
        """Ours, and what did not come along as comments."""
        out = list(self.lines)
        if self.left:
            out += ["", "# " + tr("own_left_title"),
                    *(f"# {each.name}: {each.why}" for each in self.left)]
        return "\n".join(out)


def _why(name: str) -> str:
    for starts, why in _LEFT:
        if any(name == s or (name.startswith(s) and (s.endswith("-") or len(s) > 3)) for s in starts):
            if why == "own_left_script":
                return tr(why, page=f"{tr('settings_title')} › {tr('nerd_page')} › {tr('own_p_scripts')}")
            return _reason(why)
    return tr("own_left_unknown")


def translate(text: str) -> Translated:
    """mpv options, pasted or from an mpv.conf, as ours. Never what they
    were set to for the ones left out: it may be a login."""
    out = Translated()
    found: dict[str, str] = {}
    profile = False
    for at, raw in enumerate(lines_of(text[:MAX_TEXT])[:MAX_LINES], 1):
        line = re.sub(r"(^|\s)#(?![0-9a-fA-F]{6}).*", "", raw).strip()
        if not line:
            continue
        if line.startswith("["):
            name = line.strip("[] ").lower()
            profile = name != "default"
            if profile:
                out.left.append(Left(at, f"[{name[:60]}]", tr("own_left_profiles")))
            continue
        if profile:
            continue
        name, sign, value = line.partition("=")
        name = name.strip().lstrip("-").lower().replace("_", "-")
        value = value.strip() if sign else "yes"
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", name):
            out.left.append(Left(at, tr("own_left_line", line=at), tr("own_left_unread")))
            continue
        if not sign and name.startswith("no-") and name[3:] in _FROM_MPV:
            name, value = name[3:], "no"
        ours, turn = _FROM_MPV.get(name, ("", _same))
        if not ours:
            out.left.append(Left(at, name, _why(name)))
            continue
        try:
            _, good = checked(ours, turn(value))
        except _Usual:
            continue
        except (ValueError, OverflowError):
            out.left.append(Left(at, name, tr("own_left_value")))
            continue
        # The languages as they were written, not each spelling of them.
        found[ours] = ", ".join(value.replace(",", " ").split()) if ours.endswith("-language") else good
    out.lines = [f"{name} = {value}" for name, value in found.items()]
    return out


# -- the help ----------------------------------------------------------------------------

def help_text() -> str:
    provider = tr("own_help_provider")
    return "\n".join([
        tr("own_help_line"), "",
        tr("own_help_headings"),
        "  " + written("[direktsänt]  [film]  [avsnitt]  [lokal fil]  [radio]", "[live]  [movie]  [episode]  [local file]  [radio]"),
        "  " + written(f"[källa: {provider}]", f"[source: {provider}]"),
        "  " + written("[kanal: SVT1 HD]", "[channel: SVT1 HD]"), "",
        tr("own_help_exact"),
        tr("own_help_empty", example="text-size ="), "",
        tr("own_help_while"),
        tr("own_help_never"),
    ])
