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
from dataclasses import dataclass, field
from typing import Any, Callable

from .channel_prefs import all_spellings
from .own_words import did_you_mean, say

#: Where the text is kept.
KEY = "own_settings"
MAX_TEXT = 64 * 1024
MAX_LINES = 2000

#: The player's own names that are not the person's to set here, and why
#: (Swedish, English).
_NET = ("Det ställs in under Nerd › Nätverk, där adresser och skydd hålls ihop.",
        "It is set under Nerd › Network, where addresses and protection are kept together.")
_KEYS = ("Nycklar hör till kanalen i spellistan och kan inte skrivas här.",
         "Keys belong to the channel in the playlist and cannot be written here.")
_APP = ("Appen sköter det själv.", "The app looks after it by itself.")
NOT_HERE: dict[str, tuple[str, str]] = {
    "user-agent": _NET, "proxy": _NET, "tls-verify": _NET, "tls-ca-file": _NET, "header:": _NET,
    "clearkey": _KEYS, "memory": _APP, "relay": _APP, "relay-reason": _APP,
    "audio-address": _APP, "timeshift-folder": _APP, "start": _APP, "follow-schemes": _NET,
    "simulate": ("Det väljs i menyn Simulera, i testversionen.", "It is chosen in the menu Simulate, in the test version."),
    "reconnect": ("Det ställs in med Återanslut live-streamar automatiskt.", "It is set with Reconnect live streams automatically."),
}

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


def _number(least: float, most: float, whole: bool = False) -> Check:
    def check(text: str) -> str:
        number = float(text.replace(",", ".")) if _NUMBER.fullmatch(text) else math.nan
        if not least <= number <= most or (whole and number % 1):
            kind = say("ett heltal", "a whole number") if whole else say("ett tal", "a number")
            raise ValueError(say(f"ska vara {kind} från {_short(least)} till {_short(most)}",
                                 f"must be {kind} from {_short(least)} to {_short(most)}"))
        return _short(number)
    return check


_YES = {"yes": "yes", "ja": "yes", "på": "yes", "on": "yes", "true": "yes",
        "no": "no", "nej": "no", "av": "no", "off": "no", "false": "no"}


def _words(*known: str) -> Check:
    def check(text: str) -> str:
        word = text.lower()
        word = word if word in known else _YES.get(word, word)
        if word not in known:
            raise ValueError(say("ska vara ", "must be ") + say(" eller ", " or ").join(known)
                             + "." + did_you_mean(word, known))
        return word
    return check


def _colour(text: str) -> str:
    if not re.fullmatch(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{8})", text):
        raise ValueError(say("ska vara en färg som #FFCC00, eller #80FFCC00 där 80 är hur mycket den täcker",
                             "must be a colour such as #FFCC00, or #80FFCC00 where 80 is how much it covers"))
    return text.upper()


def _languages(text: str) -> str:
    codes = [c.strip().lower() for c in text.split(",") if c.strip()]
    if not codes or len(codes) > 20 or not all(re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,8})?", c) for c in codes):
        raise ValueError(say("ska vara språkkoder med komma mellan, till exempel swe, eng",
                             "must be language codes with commas between, such as swe, eng"))
    return ",".join(all_spellings(codes))


def _untouched(text: str) -> str:
    kinds = [k.strip().lower() for k in text.split(",") if k.strip()]
    if not kinds or not set(kinds) <= {"ac3", "eac3", "dts", "dts-hd", "truehd"}:
        raise ValueError(say("ska vara ac3, eac3, dts, dts-hd eller truehd, med komma mellan",
                             "must be ac3, eac3, dts, dts-hd or truehd, with commas between"))
    return ",".join(kinds)


def _bands(text: str) -> str:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 10 or not all(_NUMBER.fullmatch(p) and -12 <= float(p) <= 12 for p in parts):
        raise ValueError(say("ska vara tio tal från -12 till 12 med komma mellan, för 31 till 16000 Hz",
                             "must be ten numbers from -12 to 12 with commas between, for 31 to 16000 Hz"))
    return ",".join(_short(float(p)) for p in parts)


def _aspect(text: str) -> str:
    word = {"sträck": "stretch"}.get(text.lower(), text.lower()).replace(" ", "")
    if word == "stretch":
        return word
    parts = [_NUMBER.fullmatch(p) and float(p.replace(",", ".")) for p in word.split(":")]
    if len(parts) not in (1, 2) or not all(p and 0.001 <= p <= 100_000 for p in parts):
        raise ValueError(say("ska vara en form som 16:9, ett tal eller stretch",
                             "must be a shape such as 16:9, a number or stretch"))
    return ":".join(_short(float(p or 0)) for p in parts)


def _zoom(text: str) -> str:
    if text.lower() in ("fill", "fyll"):
        return "fill"
    try:
        return _number(0.1, 10)(text)
    except ValueError as e:
        raise ValueError(f"{e}{say(', eller fill', ', or fill')}") from None


def _crop(text: str) -> str:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 4 or not all(re.fullmatch(r"\d{1,5}", p) for p in parts) or "0" in {p.lstrip("0") or "0" for p in parts[2:]}:
        raise ValueError(say("ska vara vänster, överkant, bredd, höjd i bildpunkter, till exempel 0, 60, 1920, 960",
                             "must be left, top, width, height in pixels, such as 0, 60, 1920, 960"))
    return ",".join(str(int(p)) for p in parts)


def _output(text: str) -> str:
    text = text.removeprefix("alsa/")
    if not text.isprintable() or len(text) > 255 or len(text.encode()) > 255:
        raise ValueError(say("ska vara en ljudutgångs id", "must be a sound output's id"))
    return text


# -- the settings ---------------------------------------------------------------

@dataclass(frozen=True)
class Choice:
    """One setting: how its value is checked, what may be written (for the
    list), the player's usual, whether it takes while something plays, a
    value to show and try, and what it does."""

    name: str
    check: Check
    values: tuple[str, str]
    usual: tuple[str, str]
    now: bool
    example: str
    sv: str
    en: str

    @property
    def about(self) -> str:
        return say(self.sv, self.en)


def _one(name: str, check: Check, values: str | tuple[str, str], usual: str | tuple[str, str],
         example: str, sv: str, en: str, now: bool = True) -> Choice:
    def both(x: str | tuple[str, str]) -> tuple[str, str]:
        return (x, x) if isinstance(x, str) else x
    return Choice(name, check, both(values), both(usual), now, example, sv, en)


def _peak(text: str) -> str:
    return "auto" if text.lower() == "auto" else _number(50, 2000)(text)


def _rate(text: str) -> str:
    return "0" if text.lower() in ("0", "no", "nej", "av", "off") else _number(10, 1000)(text)


_YES_NO = _words("yes", "no")
_LEVEL = _number(-100, 100)
CHOICES: dict[str, Choice] = {c.name: c for c in (
    _one("speed", _number(0.25, 4), ("0.25 till 4", "0.25 to 4"), "1", "1.25",
         "Hur fort det spelas, med samma tonhöjd.", "How fast it plays, at the same pitch."),
    _one("audio-delay", _number(-10, 10), ("-10 till 10 sekunder", "-10 to 10 seconds"), "0", "0.15",
         "Ljudet så många sekunder senare. Under noll är tidigare.", "The sound this many seconds later. Below zero is earlier."),
    _one("audio-language", _languages, ("språkkoder", "language codes"), ("appens val", "the app's choice"), "swe, eng",
         "Språk på ljudet, det du helst vill ha först.", "The sound's language, the one you want most first."),
    _one("audio-output", _output, ("en utgångs id", "an output's id"), ("systemets", "the system's"), "default",
         "Vilken ljudutgång som används.", "Which sound output is used."),
    _one("audio-channels", _words("auto", "stereo", "surround"), "auto, stereo, surround", "auto", "stereo",
         "Hur många högtalare ljudet är för. Stereo blandar ned, surround skickar 5.1 eller 7.1.",
         "How many speakers the sound is for. Stereo mixes down, surround sends 5.1 or 7.1."),
    _one("loudness", _YES_NO, "yes, no", "no", "yes",
         "Gör kanaler lika starka med det sändaren säger om sitt ljud.",
         "Makes channels equally loud by what the broadcaster says of its sound."),
    _one("audio-compression", _YES_NO, "yes, no", ("på i Dolby", "on in Dolby"), "yes",
         "Sändarens egen utjämning av starkt och svagt.", "The broadcaster's own evening out of loud and quiet."),
    _one("passthrough", _untouched, "ac3, eac3, dts, dts-hd, truehd", ("inget", "none"), "ac3, eac3",
         "Ljud som skickas orört till en förstärkare. Kan utgången inte ta emot det avkodas ljudet som vanligt.",
         "Sound sent untouched to an amplifier. When the output cannot take it, it is decoded as usual."),
    _one("equalizer", _bands, ("tio tal, -12 till 12 dB", "ten numbers, -12 to 12 dB"), ("av", "off"), "6, 5, 4, 2, 0, 0, 0, 0, 0, 0",
         "Höjer och sänker 31, 62, 125, 250, 500, 1000, 2000, 4000, 8000 och 16000 Hz. Rör inte ljud som skickas orört.",
         "Raises and lowers 31, 62, 125, 250, 500, 1000, 2000, 4000, 8000 and 16000 Hz. Sound sent untouched is left alone."),
    _one("night-mode", _YES_NO, "yes, no", "no", "yes",
         "Sänker det som är starkt, så att det går att lyssna lågt. Rör inte ljud som skickas orört.",
         "Brings down what is loud, to listen quietly. Sound sent untouched is left alone."),
    _one("replaygain", _words("no", "track", "album"), "no, track, album", "no", "track",
         "Gör låtar eller hela album lika starka med det som står i filerna. Rör inte ljud som skickas orört.",
         "Makes songs or whole albums equally loud by what their files say. Sound sent untouched is left alone."),
    _one("video", _YES_NO, "yes, no", "yes", "no", "no spelar bara ljudet, och bilden avkodas inte.",
         "no plays the sound alone, and the picture is not decoded.", now=False),
    _one("text-language", _languages, ("språkkoder", "language codes"), ("appens val", "the app's choice"), "swe, eng",
         "Språk på undertexter, det du helst vill ha först.", "The subtitles' language, the one you want most first."),
    _one("text-forced", _YES_NO, "yes, no", "no", "yes",
         "Väljer av sig själv bara undertexter som är märkta som nödvändiga.", "Chooses only subtitles marked as needed by itself."),
    _one("text-delay", _number(-60, 60), ("-60 till 60 sekunder", "-60 to 60 seconds"), "0", "0.5",
         "Undertexter så många sekunder senare. Under noll är tidigare.", "Subtitles this many seconds later. Below zero is earlier."),
    _one("text-size", _number(0.25, 4), ("0.25 till 4 gånger", "0.25 to 4 times"), "1", "1.2",
         "Undertexternas storlek.", "The subtitles' size."),
    _one("text-position", _number(0, 100), ("0 (överst) till 100 (underst)", "0 (top) to 100 (bottom)"), "100", "90",
         "Var undertexter står, när de inte har en egen plats.", "Where subtitles are, when they have no place of their own."),
    _one("text-color", _colour, ("en färg", "a colour"), ("textens egen", "the text's own"), "#FFFF00",
         "Undertexternas färg, när de inte har en egen.", "The subtitles' colour, when they have none of their own."),
    _one("text-background", _colour, ("en färg", "a colour"), ("textens egen", "the text's own"), "#80000000",
         "Färgen bakom undertexter.", "The colour behind subtitles."),
    _one("deinterlace", _words("yes", "always", "no"), "yes, always, no", "yes", "always",
         "Gör sammanflätad bild till hela bilder. always gör det också när kanalen säger att bilden redan är hel.",
         "Makes whole pictures of an interlaced one. always does so too when the channel says the picture is whole already."),
    _one("sharpen", _number(0, 3), ("0 till 3", "0 to 3"), "0", "1", "Skärpa. 1 är måttligt.", "Sharpness. 1 is moderate."),
    _one("tone-mapping", _words("auto", "bt.2390", "clip", "mobius", "reinhard", "hable"), "auto, bt.2390, clip, mobius, reinhard, hable",
         "auto", "hable", "Hur HDR trycks ihop på en vanlig skärm.", "How HDR is pressed together for an ordinary screen."),
    _one("target-peak", _peak, ("auto, 50 till 2000 cd/m²", "auto, 50 to 2000 cd/m²"), "auto", "300",
         "Hur ljust skärmens vita är, när HDR visas på en vanlig skärm.", "How bright the screen's white is, when HDR is shown on an ordinary one."),
    _one("display-rate", _rate, ("0 (av), 10 till 1000 Hz", "0 (off), 10 to 1000 Hz"), "0", "60",
         "Skärmens bildfrekvens. Bilderna läggs då efter skärmens byten.", "The screen's refresh rate. Pictures are then timed to its changes."),
    _one("display-adapt", _YES_NO, "yes, no", "no", "yes",
         "Låter farten ändras upp till 0,2 % så att bilden går jämnt upp i display-rate.",
         "Lets the speed change by up to 0.2 % so that pictures fit display-rate evenly."),
    _one("visualizer", _words("no", "bars", "freqs", "wave", "spectrum", "scope"), "no, bars, freqs, wave, spectrum, scope", "no", "bars",
         "Ritar musiken när det inte finns någon bild.", "Draws the music when there is no picture."),
    _one("visualizer-color", _colour, ("en färg", "a colour"), "#4DA3FF", "#FFCC00", "Färgen på den ritade musiken.", "The colour of the drawn music."),
    _one("aspect", _aspect, ("16:9, ett tal, stretch", "16:9, a number, stretch"), ("bildens egen", "the picture's own"), "16:9",
         "Bildens form. stretch fyller fönstret.", "The picture's shape. stretch fills the window."),
    _one("zoom", _zoom, ("0.1 till 10, fill", "0.1 to 10, fill"), "1", "1.1",
         "Förstorar bilden. fill tar bort det svarta runt om.", "Enlarges the picture. fill removes the black around it."),
    _one("crop", _crop, ("vänster, överkant, bredd, höjd", "left, top, width, height"), ("hela bilden", "the whole picture"),
         "0, 60, 1920, 960", "Visar bara en del av bilden.", "Shows only a part of the picture."),
    _one("rotate", _words("0", "90", "180", "270"), "0, 90, 180, 270", "0", "90",
         "Vrider bilden medurs.", "Turns the picture clockwise."),
    *(_one(name, _LEVEL, ("-100 till 100", "-100 to 100"), "0", "10", sv, en) for name, sv, en in (
        ("brightness", "Ljusstyrka.", "Brightness."), ("contrast", "Kontrast.", "Contrast."),
        ("saturation", "Hur starka färgerna är.", "How strong the colours are."),
        ("gamma", "Hur ljusa de mörka delarna är.", "How light the dark parts are."))),
    _one("max-behind", _number(0, 30), ("0 till 30 sekunder", "0 to 30 seconds"), "30", "5",
         "Hur långt efter sändningen spelaren högst får ligga.", "How far behind the broadcast the player may be at most."),
    _one("hwdec", _words("no", "auto", "yes", "direct"), "no, auto, yes, direct", ("appens val", "the app's choice"), "auto",
         "Låter grafikkortet avkoda bilden när det går. Programvaran tar alltid över.",
         "Lets the graphics card decode the picture when it can. The processor always takes over.", now=False),
    _one("video-memory", _number(64, 65_536, whole=True), ("64 till 65536 MB", "64 to 65536 MB"), "3072", "1024",
         "Så mycket minne programvaran får ta till bilder. Räcker det inte till en mycket stor bild sägs det, och ljudet spelar vidare.",
         "How much memory the processor's decoding may take for pictures. If a very large picture does not fit it is said, and the sound plays on.",
         now=False),
    _one("max-bitrate", _number(1000, 999_999_999, whole=True), ("bitar per sekund", "bits a second"), ("inget tak", "no limit"),
         "4000000", "Högsta kvaliteten som hämtas, när kanalen har flera.",
         "The highest quality fetched, when the channel has several.", now=False),
    _one("max-height", _number(1, 99_999, whole=True), ("antal rader", "a number of lines"), ("inget tak", "no limit"), "720",
         "Högsta bilden som hämtas, när kanalen har flera storlekar.",
         "The tallest picture fetched, when the channel has several.", now=False),
    _one("rtsp-transport", _words("auto", "tcp", "udp"), "auto, tcp, udp", "auto", "tcp",
         "Hur en RTSP-ström skickas. auto är TCP, och UDP när servern inte kan det.",
         "How an RTSP stream is sent. auto is TCP, and UDP when the server cannot.", now=False),
    _one("timeshift-minutes", _number(1, 100_000), ("1 till 100000 minuter", "1 to 100000 minutes"), ("ingen gräns", "no limit"), "30",
         "Så många minuter som mest av det timeshift sparar.", "So many minutes at most of what timeshift keeps.", now=False),
    _one("timeshift", _number(0, 8192, whole=True), ("0 till 8192 MB", "0 to 8192 MB"), "0", "200",
         "Så mycket av en sändning som sparas i minnet, för att pausa och spola. Utöver appens eget.",
         "How much of a broadcast is kept in memory, to pause and go back. Beside the app's own.", now=False),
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
            raise ValueError(f'"{base.rstrip(":")}" ' + say("går inte att sätta här. ", "cannot be set here. ") + say(*NOT_HERE[base]))
        if name in _FROM_MPV and _FROM_MPV[name][0]:
            ours = _FROM_MPV[name][0]
            raise ValueError(say(f'"{name}" är mpv:s namn. Här heter det "{ours}".', f'"{name}" is mpv\'s name. Here it is "{ours}".'))
        raise ValueError(say(f'Det finns ingen inställning som heter "{name[:60]}".', f'There is no setting called "{name[:60]}".')
                         + did_you_mean(name, CHOICES))
    value = value.strip()
    if len(value) > 500:
        raise ValueError(say(f"{name} är för långt.", f"{name} is too long."))
    try:
        return name, choice.check(value) if value else ""
    except ValueError as e:
        text = f"{name} {e}"
        raise ValueError(text if text.endswith((".", "?")) else text + ".") from None


# -- the text ---------------------------------------------------------------------

@dataclass(frozen=True)
class Problem:
    line: int
    text: str
    #: Only worth knowing: the line counts all the same.
    mild: bool = False

    def __str__(self) -> str:
        return say(f"Rad {self.line}: {self.text}", f"Line {self.line}: {self.text}")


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
    raise ValueError(say(f"[{inner[:60]}] är ingen rubrik. Skriv [allt], [direktsänt], [film], [avsnitt], [lokal fil], "
                         "[radio], [källa: namn] eller [kanal: namn].",
                         f"[{inner[:60]}] is no heading. Write [all], [live], [movie], [episode], [local file], "
                         "[radio], [source: name] or [channel: name].") + did_you_mean(low, known))


def _uncommented(line: str) -> str:
    """The line without its comment. A colour begins with # too."""
    if line.lstrip().startswith("#"):
        return ""
    return re.sub(r"\s#(?!([0-9a-fA-F]{6}|[0-9a-fA-F]{8})(?=\s|$)).*", "", line).strip()


def parse(text: str) -> Settings:
    out = Settings()
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
        out.problems.append(Problem(text.count("\n") + 1, say("Texten är för lång. Resten räknas inte.", "The text is too long. The rest does not count.")))
    here: dict[str, str] | None = out.sections.setdefault(("", ""), {})
    seen: dict[tuple[int, str], int] = {}
    lines = text.splitlines()
    if len(lines) > MAX_LINES:
        out.problems.append(Problem(MAX_LINES, say("För många rader. Resten räknas inte.", "Too many lines. The rest do not count.")))
    for at, raw in enumerate(lines[:MAX_LINES], 1):
        line = _uncommented(raw)
        if not line:
            continue
        try:
            if line.startswith("["):
                here = None                 # what follows a heading nobody can read is for nothing
                if not line.endswith("]"):
                    raise ValueError(say("Rubriken saknar ] på slutet.", "The heading has no ] at its end."))
                here = out.sections.setdefault(_heading(line[1:-1]), {})
                continue
            name, sign, value = line.partition("=")
            if not sign:
                raise ValueError(say("Skriv namn = värde.", "Write name = value.") + did_you_mean(line.split()[0], CHOICES))
            name, value = checked(name, value)
            if here is None:
                out.problems.append(Problem(at, say("Räknas inte, för rubriken ovanför är fel.", "Does not count: the heading above it is wrong.")))
                continue
            before = seen.get((id(here), name))
            if before:
                out.problems.append(Problem(at, say(f"{name} står redan på rad {before}. Den här gäller.",
                                                    f"{name} is on line {before} already. This one counts."), mild=True))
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
#: Why the others have no counterpart, by how they begin (Swedish, English).
_LEFT: tuple[tuple[tuple[str, ...], tuple[str, str]], ...] = (
    (("user-agent", "referrer", "http-", "tls-", "cookies", "proxy", "ytdl", "stream-lavf-o", "rtsp-", "network-"), _NET),
    (("script", "load-scripts", "osc", "osd-", "input-", "no-input"),
     ("Skriv ett eget skript i stället: Inställningar › Nerd › Skript.", "Write a script of your own instead: Settings › Nerd › Scripts.")),
    (("glsl-shader", "vf", "scale", "cscale", "dscale", "deband", "dither", "tone-mapping-", "target-", "hdr-", "icc-",
      "interpolation", "tscale", "video-sync", "correct-downscaling", "linear-", "sigmoid", "hue"),
     ("Vår spelare ritar bilden själv och har inte det här valet.", "Our player draws the picture itself and does not have this choice.")),
    (("volume", "mute", "replaygain", "gapless", "af", "audio-exclusive"),
     ("Det ställs in med appens egna reglage för ljudet.", "It is set with the app's own controls for the sound.")),
    (("vo", "wid", "gpu-", "force-window", "fullscreen", "fs", "border", "ontop", "geometry", "autofit", "window", "screen", "title",
      "keep-open", "idle", "terminal", "msg-", "log-file", "config", "include", "profile", "save-position", "player-operation", "cursor-"),
     ("Fönstret och starten är appens.", "The window and the start are the app's.")),
    (("cache", "demuxer", "vd-", "ad-", "stream-", "framedrop", "opengl", "vulkan", "ao", "audio-buffer", "untimed"),
     ("Vår spelare sköter det själv och har inget sådant val.", "Our player looks after it by itself and has no such choice.")),
    (("sub-", "secondary-"),
     ("Vår spelare har inte det valet för undertexter.", "Our player does not have that choice for subtitles.")),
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
            out += ["", "# " + say("Följde inte med:", "Did not come along:"),
                    *(f"# {each.name}: {each.why}" for each in self.left)]
        return "\n".join(out)


def _why(name: str) -> str:
    for starts, why in _LEFT:
        if any(name == s or (name.startswith(s) and (s.endswith("-") or len(s) > 3)) for s in starts):
            return say(*why)
    return say("Vi känner inte till det valet.", "We do not know that option.")


def translate(text: str) -> Translated:
    """mpv options, pasted or from an mpv.conf, as ours. Never what they
    were set to for the ones left out: it may be a login."""
    out = Translated()
    found: dict[str, str] = {}
    profile = False
    for at, raw in enumerate(text[:MAX_TEXT].splitlines()[:MAX_LINES], 1):
        line = re.sub(r"(^|\s)#(?![0-9a-fA-F]{6}).*", "", raw).strip()
        if not line:
            continue
        if line.startswith("["):
            name = line.strip("[] ").lower()
            profile = name != "default"
            if profile:
                out.left.append(Left(at, f"[{name[:60]}]", say("Profiler finns inte. Använd en rubrik för källa, kanal eller sort.",
                                                               "There are no profiles. Use a heading for a source, a channel or a kind.")))
            continue
        if profile:
            continue
        name, sign, value = line.partition("=")
        name = name.strip().lstrip("-").lower().replace("_", "-")
        value = value.strip() if sign else "yes"
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", name):
            out.left.append(Left(at, say(f"rad {at}", f"line {at}"), say("Raden går inte att läsa.", "The line cannot be read.")))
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
            out.left.append(Left(at, name, say("Värdet har ingen motsvarighet.", "The value has no counterpart.")))
            continue
        # The languages as they were written, not each spelling of them.
        found[ours] = ", ".join(value.replace(",", " ").split()) if ours.endswith("-language") else good
    out.lines = [f"{name} = {value}" for name, value in found.items()]
    return out


# -- the help ----------------------------------------------------------------------------

def help_text() -> str:
    return say("""Skriv en inställning per rad: namn = värde. Allt efter # är en kommentar.

Rader utan rubrik gäller allt. Under en rubrik gäller de bara det rubriken säger:
  [direktsänt]  [film]  [avsnitt]  [lokal fil]  [radio]
  [källa: Min tjänst]
  [kanal: SVT1 HD]

Den mest precisa vinner: kanal, sedan källa, sedan sort, sedan allt.
Ett tomt värde betyder som vanligt: text-size =

Ändrar du något i spelaren medan det spelar gäller det tills nästa kanal eller film.
Adresser, inloggning, nycklar och proxy går inte att sätta här.""",
               """Write one setting a line: name = value. Everything after # is a comment.

Lines without a heading are for everything. Under a heading they are only for what it says:
  [live]  [movie]  [episode]  [local file]  [radio]
  [source: My provider]
  [channel: SVT1 HD]

The most exact wins: channel, then source, then kind, then everything.
An empty value is the usual one: text-size =

What you change in the player while it plays counts until the next channel or film.
Addresses, logins, keys and the proxy cannot be set here.""")
