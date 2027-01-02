"""The subtitle files beside a video on this computer, and what their names
say: for the app's own player (media/beside.py) and for a device that plays
the file from the home server (services/server_subtitles.py). No Qt.

In the video's folder, named as it is, then words - its language and kind,
``words_of`` - then one of ``SUB_EXTS``; in a folder of that one video a
``Subs`` or ``Subtitles`` folder's, for an episode ``Subs/<its name>/``.
Each a plain file, never through a link, at most ``FILE_MAX``.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass

from . import library
from .channel_prefs import LANGUAGES

SUB_EXTS = (".srt", ".vtt", ".ass", ".ssa")
FILE_MAX = 4 * 1024 * 1024
#: Entries of a folder looked at for subtitle files.
LISTING_MAX = 5000
SUBS_FOLDERS = ("subs", "subtitles")
NAME_MAX = 60
_OWN = re.compile("[\ue000-\ue005]")
_CONTROL = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029]")


def _one_line(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", _OWN.sub("", text or "")).split())


# -- languages ---------------------------------------------------------------------------------

_TWO = frozenset((
    "aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv "
    "cy da de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr "
    "ht hu hy hz ia id ie ig ii ik io is it iu ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw "
    "ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv "
    "ny oc oj om or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr "
    "ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi "
    "yo za zh zu").split())


def _three_to_two() -> dict[str, str]:
    out: dict[str, str] = {}
    for main, others in LANGUAGES.items():
        two = next((o for o in others if len(o) == 2), "")
        if not two:
            continue
        out[main] = two
        for o in others:
            if len(o) == 3:
                out[o] = two
    out.update(nob="nb", nno="nn", lat="la", cat="ca", glg="gl", baq="eu", eus="eu",
               wel="cy", cym="cy", gle="ga", tgl="tl", fil="tl", afr="af", amh="am",
               aze="az", bel="be", geo="ka", kat="ka", arm="hy", hye="hy", kaz="kk",
               khm="km", lao="lo", mon="mn", nep="ne", sin="si", som="so", tel="te",
               mar="mr", guj="gu", kan="kn", mal="ml", bur="my", mya="my", uzb="uz",
               yor="yo", zul="zu", xho="xh", epo="eo", ltz="lb", fao="fo", mlt="mt",
               tib="bo", bod="bo", yid="yi", tat="tt", sun="su", jav="jv")
    return out


_THREE = _three_to_two()

#: Languages' names in English, as a track without a title is named.
NAMES = {
    "sv": "Swedish", "en": "English", "no": "Norwegian", "nb": "Norwegian Bokmål",
    "nn": "Norwegian Nynorsk", "da": "Danish", "fi": "Finnish", "de": "German", "fr": "French",
    "es": "Spanish", "it": "Italian", "pt": "Portuguese", "pl": "Polish", "ar": "Arabic",
    "tr": "Turkish", "nl": "Dutch", "ru": "Russian", "uk": "Ukrainian", "el": "Greek",
    "he": "Hebrew", "fa": "Persian", "ur": "Urdu", "hi": "Hindi", "bn": "Bengali",
    "pa": "Punjabi", "ta": "Tamil", "zh": "Chinese", "ja": "Japanese", "ko": "Korean",
    "th": "Thai", "vi": "Vietnamese", "id": "Indonesian", "ms": "Malay", "sw": "Swahili",
    "hr": "Croatian", "sr": "Serbian", "bs": "Bosnian", "sl": "Slovenian", "mk": "Macedonian",
    "sq": "Albanian", "ro": "Romanian", "hu": "Hungarian", "cs": "Czech", "sk": "Slovak",
    "bg": "Bulgarian", "et": "Estonian", "lv": "Latvian", "lt": "Lithuanian", "is": "Icelandic",
    "ku": "Kurdish", "la": "Latin", "ca": "Catalan", "eu": "Basque", "gl": "Galician",
    "cy": "Welsh", "ga": "Irish", "tl": "Filipino", "af": "Afrikaans", "ka": "Georgian",
    "hy": "Armenian", "fo": "Faroese", "se": "Northern Sami",
}
#: A language's name as a subtitle file's words may give it: English, and
#: a few as their own speakers write them.
_NAMED = {v.lower(): k for k, v in NAMES.items()}
_NAMED.update({
    "svenska": "sv", "norsk": "no", "dansk": "da", "suomi": "fi", "deutsch": "de",
    "francais": "fr", "français": "fr", "espanol": "es", "español": "es", "italiano": "it",
    "portugues": "pt", "português": "pt", "polski": "pl", "nederlands": "nl", "brazilian": "pt-BR",
    "castilian": "es", "farsi": "fa", "chinese simplified": "zh-Hans",
    "chinese traditional": "zh-Hant", "norwegian bokmal": "nb",
})
_FORCED = frozenset(("forced", "foreign"))
_SDH = frozenset(("sdh", "hi", "cc", "hoh"))
_DEFAULT = frozenset(("default",))
_REGION = re.compile(r"([A-Za-z]{2,3})[-_]([A-Za-z]{2}|[A-Za-z]{4}|\d{3})")


def lang_of(word: str) -> str:
    """*word* as a language code a device reads (BCP 47's short form: "sv",
    "pt-BR"), else "": a two-letter code, a three-letter one of the
    app's languages, or a language's name."""
    w = (word or "").strip()
    if not w or len(w) > 40:
        return ""
    low = w.lower()
    if low in _NAMED:
        return _NAMED[low]
    m = _REGION.fullmatch(w)
    if m:
        base = lang_of(m.group(1))
        if base and "-" not in base:
            tail = m.group(2)
            tail = tail.title() if len(tail) == 4 else tail.upper()
            return f"{base}-{tail}"
        return ""
    if len(low) == 2 and low in _TWO:
        return low
    if len(low) == 3 and low in _THREE:
        return _THREE[low]
    return ""


def spelled_out(path: str) -> str:
    """The language a subtitle file's name ends with as a word ("Film.Thai.ssa",
    "Film (2004) - English.srt"), else "". The short codes are the player's own
    to read (media/dope_core.py); this is also what an old file's letters are
    read by, where nothing in the file says it."""
    words = re.split(r"[._\-\s\[\]()]+", os.path.splitext(os.path.basename(path))[0])
    words = [w for w in words if w and w.lower() not in _FORCED | _SDH | _DEFAULT]
    return _NAMED.get(words[-1].lower(), "") if len(words) > 1 else ""


def name_of(lang: str) -> str:
    """A language's name in English for *lang* ("pt-BR": "Portuguese
    (BR)"), else ""."""
    if not lang:
        return ""
    base, _, tail = lang.partition("-")
    name = NAMES.get(base, "")
    if name and tail:
        return f"{name} ({tail})"
    return name


@dataclass(frozen=True)
class Words:
    """What a subtitle file's name says beyond the video's: its language,
    kind and any other words (a title)."""
    lang: str = ""
    forced: bool = False
    sdh: bool = False
    default: bool = False
    title: str = ""


def words_of(words: list[str]) -> Words:
    """The words between a video's name and a subtitle file's extension
    ("sv", "en.forced", "English.sdh") read: a language, its kind, the rest
    a title. "hi" is the hearing impaired where another word gives the
    language, else Hindi."""
    lang = ""
    forced = sdh = default = False
    rest: list[str] = []
    flags = [w.lower() for w in words]
    for w, low in zip(words, flags, strict=True):
        if low in _FORCED:
            forced = True
        elif low in _DEFAULT:
            default = True
        elif low in _SDH and not (low == "hi" and len(words) == 1):
            sdh = True
        elif not lang and lang_of(w):
            lang = lang_of(w)
        elif w.strip():
            rest.append(w.strip())
    title = _one_line(" ".join(rest))[:NAME_MAX]
    return Words(lang, forced, sdh, default, title)


# -- the files ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Found:
    path: str
    kind: str
    words: Words
    key: str


def _subtitle_kind(name: str) -> str:
    low = name.lower()
    for ext in SUB_EXTS:
        if low.endswith(ext):
            return "ass" if ext == ".ssa" else ext[1:]
    return ""


def _entries(folder: str) -> list[os.DirEntry[str]]:
    """A folder's first LISTING_MAX entries, [] when it cannot be read."""
    out: list[os.DirEntry[str]] = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                out.append(entry)
                if len(out) >= LISTING_MAX:
                    break
    except OSError:
        return []
    return out


def _plain_file(entry: os.DirEntry[str]) -> bool:
    try:
        if not entry.is_file(follow_symlinks=False):
            return False
        size = entry.stat(follow_symlinks=False).st_size
    except OSError:
        return False
    return 0 < size <= FILE_MAX


def _folder(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


_RELEASE_NUMBER = re.compile(r"\d{1,3}_")


def _in_subs(folder: str) -> list[Found]:
    """The subtitle files of a Subs folder: their names' words, a release's
    number in front ("2_English") left out."""
    out: list[Found] = []
    for entry in _entries(folder):
        kind = _subtitle_kind(entry.name)
        if not kind or not _plain_file(entry):
            continue
        base = entry.name[:-len(os.path.splitext(entry.name)[1])]
        m = _RELEASE_NUMBER.match(base)
        if m is not None:
            base = base[m.end():]
        words = [w for w in re.split(r"[._ ]", base) if w][:12]
        out.append(Found(entry.path, kind, words_of(words), entry.name.casefold()))
    return out


def _stems(entries: list[os.DirEntry[str]]) -> list[str]:
    """The names of a folder's videos, folded, without what they end with."""
    return [os.path.splitext(e.name)[0].casefold() for e in entries if e.name.lower().endswith(library.VIDEO_EXTS)]


def _named_as(base: str, stem: str) -> bool:
    """Whether a subtitle file's name begins with a video's (both folded)."""
    return base == stem or base.startswith(stem + ".")


def beside(video: str) -> list[Found]:
    """The subtitle files beside *video* (the module's docstring), by name;
    [] when its folder cannot be read. One that fits two videos' names is the
    longer one's: "Film.2.sv.srt" is "Film.2.mkv"'s, never "Film.mkv"'s too."""
    folder, name = os.path.split(video)
    stem = os.path.splitext(name)[0]
    if not stem:
        return []
    low_stem = stem.casefold()
    found: list[Found] = []
    subs: list[os.DirEntry[str]] = []
    videos = 0
    entries = _entries(folder)
    longer = [s for s in _stems(entries) if s.startswith(low_stem + ".")]
    for entry in entries:
        low = entry.name.lower()
        if low.endswith(library.VIDEO_EXTS):
            try:
                if entry.is_file(follow_symlinks=False):
                    videos += 1
            except OSError:
                pass
            continue
        if low in SUBS_FOLDERS:
            if _folder(entry):
                subs.append(entry)
            continue
        kind = _subtitle_kind(entry.name)
        if not kind or not entry.name.casefold().startswith(low_stem):
            continue
        rest = entry.name[len(stem):-len(os.path.splitext(entry.name)[1])]
        if rest and not rest.startswith("."):
            continue
        if longer and any(_named_as(os.path.splitext(entry.name)[0].casefold(), s) for s in longer):
            continue
        if not _plain_file(entry):
            continue
        words = [w for w in rest.split(".") if w][:12]
        found.append(Found(entry.path, kind, words_of(words), entry.name.casefold()))
    found.sort(key=lambda f: f.key)
    for sub in subs:
        extra: list[Found] = []
        if videos == 1:
            extra += _in_subs(sub.path)
        for entry in _entries(sub.path):
            if entry.name.casefold() == low_stem and _folder(entry):
                extra += _in_subs(entry.path)
                break
        extra.sort(key=lambda f: f.key)
        found += extra
    return found


# -- of the same title, named otherwise ----------------------------------------------------------

_LAST_WORD = re.compile(r"^(.+?)[._\-\s\[(]+([^._\-\s\[\]()]+)[\])]*$", re.S)
_BRACKETS = re.compile(r"(?<=\S)\s*[\[(][^\[\]()]*[\])]")


def _film(stem: str) -> tuple[str, str]:
    """The film a file's name says, as two names are compared: its title's
    letters and digits, and its year ("" for none)."""
    title, year = library.clean_title(stem)
    title = _BRACKETS.sub("", title)
    title = unicodedata.normalize("NFC", title).casefold()
    return " ".join(re.sub(r"[\W_]+", " ", title).split()), year


def _names_film(base: str, title: str, year: str) -> Words | None:
    """What the words after the film say, where *base* (a subtitle file's
    name) is of the film *title*, *year*; None where it is of another."""
    words: list[str] = []
    while True:
        its, when = _film(base)
        if its == title and (not when or not year or when == year):
            return words_of(words)
        m = _LAST_WORD.match(base)
        if m is None or len(words) >= 4:
            return None
        low = m.group(2).lower()
        if not (low in _FORCED | _SDH | _DEFAULT or lang_of(low)):
            return None
        base = m.group(1)
        words.insert(0, m.group(2))


def akin(video: str) -> list[Found]:
    """The subtitle files in *video*'s folder of the same film, but not named
    as the file is ("Film.Thai.ssa" beside "Film (2004).mkv"), by name. They
    may be made for another cut of it, so they are for a person to pick, never
    for the app. None for an episode, and none another video's name begins."""
    folder, name = os.path.split(video)
    stem = os.path.splitext(name)[0]
    title, year = _film(stem)
    if not title or library.episode_info(stem):
        return []
    entries = _entries(folder)
    stems = _stems(entries) + [stem.casefold()]
    found: list[Found] = []
    for entry in entries:
        kind = _subtitle_kind(entry.name)
        if not kind:
            continue
        base = os.path.splitext(entry.name)[0]
        words = _names_film(base, title, year)
        if words is None or library.episode_info(base):
            continue
        low = base.casefold()
        if not any(_named_as(low, s) for s in stems) and _plain_file(entry):
            found.append(Found(entry.path, kind, words, entry.name.casefold()))
    found.sort(key=lambda f: f.key)
    return found
