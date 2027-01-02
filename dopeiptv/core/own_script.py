"""dopeIPTV scripts: the language. When something happens, if something holds,
do something - in Swedish or in English, the same words either way round.

    när kanalen byts                      when the channel changes
      om klockan är mellan 22:00 och 06:00    if clock is between 22:00 and 06:00
        sätt volymen till 30                    set the volume to 30
        visa "Kvällsvolym"                      show "Night volume"
      slut                                    end
    slut                                  end

``read`` turns a text into a ``Program``, or raises ``ScriptError`` with the
line and column and words to go by. It knows nothing of the app: what a
command does is the window's (ui/own_scripts.py), and when it runs is
own_script_run.py's.

What is safe is so because there is nothing else: the tables below are every
event, value and command there is. None reads a file, reaches the network,
starts a program or says an address, a login or a key. Nothing here is ever
handed to Python to run.

A script is short by rule: its length, its nesting, the parts of a line and
its handlers all have a limit, so reading one takes a moment at most and
running one can be stopped anywhere.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from ..i18n import tr
from . import own_settings, shortcut_keys
from .own_words import did_you_mean, either, lines_of, written

MAX_CODE = 20_000
MAX_NEST = 12
MAX_PARTS = 200             # in one line
MAX_HANDLERS = 50
MAX_NAMES = 100
MAX_TEXT = 1000
LEAST_EVERY = 10.0          # seconds between the runs of "every ..."


class ScriptError(Exception):
    def __init__(self, line: int, column: int, text: str) -> None:
        super().__init__(text)
        self.line, self.column, self.text = line, column, text

    def __str__(self) -> str:
        return tr("own_line_column", line=self.line, column=self.column, text=self.text)


# -- values -------------------------------------------------------------------------

@dataclass(frozen=True)
class Clock:
    """A time of day, in minutes."""
    minutes: int

    def __str__(self) -> str:
        return f"{self.minutes // 60:02d}:{self.minutes % 60:02d}"


@dataclass(frozen=True)
class Term:
    """A word the app says - a weekday, a kind, whose the trouble is - that
    is the same in both languages."""
    id: str

    def __str__(self) -> str:
        return written(*TERMS[self.id][:2])


#: Each word's Swedish and English, then its other forms.
TERMS: dict[str, tuple[str, ...]] = {
    "monday": ("måndag", "monday"), "tuesday": ("tisdag", "tuesday"), "wednesday": ("onsdag", "wednesday"),
    "thursday": ("torsdag", "thursday"), "friday": ("fredag", "friday"), "saturday": ("lördag", "saturday"),
    "sunday": ("söndag", "sunday"),
    "live": ("direktsänt", "live"), "movie": ("film", "movie"), "episode": ("avsnitt", "episode"),
    "local": ("fil", "file"), "radio": ("radio", "radio"),
    "line": ("uppkopplingen", "connection"), "server": ("servern", "server"), "stream": ("strömmen", "stream"),
    "slow": ("datorn", "computer"), "account": ("kontot", "account"),
}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_TERM_OF = {word: id for id, words in TERMS.items() for word in words}

#: What can be read: its words, and whether it says what is watched.
VALUES: dict[str, tuple[tuple[str, ...], bool]] = {
    "channel": (("kanal", "kanalen", "channel"), True),
    "programme": (("program", "programmet", "programme"), True),
    "title": (("titel", "titeln", "title"), True),
    "source": (("källa", "källan", "source"), True),
    "kind": (("sort", "sorten", "kind"), False),
    "volume": (("volym", "volymen", "volume"), False),
    "position": (("position", "positionen", "position"), False),
    "length": (("längd", "längden", "length"), False),
    "clock": (("klockan", "clock"), False),
    "hour": (("timme", "hour"), False),
    "minute": (("minut", "minute"), False),
    "weekday": (("veckodag", "veckodagen", "weekday"), False),
    "fault": (("felet", "fault"), False),
    "playing": (("spelar", "playing"), False),
    "paused": (("pausad", "paused"), False),
    "private": (("privat", "private"), False),
    "fullscreen": (("helskärm", "fullscreen"), False),
    "tv": (("tv-läget", "tv-mode"), False),
    "recording": (("spelar-in", "recording"), False),
}
_VALUE_OF = {word: id for id, (words, _own) in VALUES.items() for word in words}
_FIXED = {**dict.fromkeys(("på", "on", "ja", "yes"), True), **dict.fromkeys(("av", "off", "nej", "no"), False)}


# -- events, commands ---------------------------------------------------------------------

class Phrase(NamedTuple):
    """How something is written: words, ``a|b`` either, ``(a)`` may be left
    out, ``<kind>`` something of the person's."""
    id: str
    given: tuple[Any, ...]
    sv: str
    en: str
    may: str = ""


#: What may set a script going.
EVENTS = (
    Phrase("start", (), "appen startar", "(the) app starts"),
    Phrase("playing", (), "något börjar spela", "something starts playing"),
    Phrase("channel", (), "kanalen byts", "(the) channel changes"),
    Phrase("paused", (), "spelaren pausas", "(the) player pauses"),
    Phrase("resumed", (), "spelaren fortsätter", "(the) player continues"),
    Phrase("stopped", (), "spelaren stoppas", "(the) player stops"),
    Phrase("ended", (), "det tar slut", "it ends"),
    Phrase("failed", (), "uppspelningen misslyckas", "playback fails"),
    Phrase("weak", (), "strömmen blir svag", "(the) stream gets weak"),
    Phrase("back", (), "strömmen är tillbaka", "(the) stream is back"),
    Phrase("rec_started", (), "inspelningen startar", "(the) recording starts"),
    Phrase("rec_finished", (), "inspelningen blir klar", "(the) recording finishes"),
    Phrase("rec_failed", (), "inspelningen misslyckas", "(the) recording fails"),
    Phrase("tv_on", (), "tv-läget slås på", "tv-mode turns on"),
    Phrase("tv_off", (), "tv-läget stängs|slås av", "tv-mode turns off"),
    Phrase("volume", (), "volymen ändras", "(the) volume changes"),
    Phrase("key", (), "tangenten <key> trycks (ned)", "(the) key <key> is pressed"),
    Phrase("menu", (), "menyvalet <text> väljs", "(the) menu item <text> is chosen"),
)
_DAYS = {"day": WEEKDAYS, "weekday": WEEKDAYS[:5], "weekend": WEEKDAYS[5:]}
#: After "every".
TIMES = (
    Phrase("daily", ("day",), "dag klockan <clock>", "day at <clock>"),
    Phrase("daily", ("weekday",), "vardag klockan <clock>", "weekday at <clock>"),
    Phrase("daily", ("weekend",), "helgdag klockan <clock>", "weekend-day at <clock>"),
    *(Phrase("daily", (day,), f"{TERMS[day][0]} klockan <clock>", f"{day} at <clock>") for day in WEEKDAYS),
    Phrase("every", (1,), "<number> sekund|sekunder", "<number> second|seconds"),
    Phrase("every", (60,), "<number> minut|minuter", "<number> minute|minutes"),
)
#: What a script may do; the last is what the person is told it can (MAY).
COMMANDS = (
    Phrase("show", (), "visa <x>", "show <x>", "show"),
    Phrase("log", (), "logga <x>", "log <x>"),
    Phrase("wait", (1,), "vänta <x> sekund|sekunder", "wait <x> second|seconds"),
    Phrase("wait", (60,), "vänta <x> minut|minuter", "wait <x> minute|minutes"),
    Phrase("let", (), "låt <name> vara <x>", "let <name> be <x>"),
    Phrase("done", (), "sluta här", "stop here"),
    Phrase("channel", (), "byt till kanal <x>", "switch to channel <x>", "channel"),
    Phrase("step", (1,), "nästa kanal", "next channel", "channel"),
    Phrase("step", (-1,), "föregående kanal", "previous channel", "channel"),
    Phrase("last", (), "senaste kanalen", "last channel", "channel"),
    Phrase("volume", (), "sätt volymen till <x>", "set (the) volume to <x>", "sound"),
    Phrase("louder", (1,), "höj volymen med <x>", "raise (the) volume by <x>", "sound"),
    Phrase("louder", (-1,), "sänk volymen med <x>", "lower (the) volume by <x>", "sound"),
    Phrase("mute", (True,), "stäng|slå av ljudet", "turn off (the) sound", "sound"),
    Phrase("mute", (False,), "slå på ljudet", "turn on (the) sound", "sound"),
    Phrase("audio", (), "välj ljudspår <x>", "choose sound <x>", "sound"),
    Phrase("text", (), "välj undertext <x>", "choose subtitles <x>", "text"),
    Phrase("text", ("",), "stäng|slå av undertexter", "turn off subtitles", "text"),
    Phrase("pause", (), "pausa", "pause", "play"),
    Phrase("play", (), "spela", "play", "play"),
    Phrase("stop", (), "stoppa", "stop", "play"),
    Phrase("seek", (1,), "hoppa framåt <x> sekund|sekunder", "skip forward <x> second|seconds", "play"),
    Phrase("seek", (60,), "hoppa framåt <x> minut|minuter", "skip forward <x> minute|minutes", "play"),
    Phrase("seek", (-1,), "hoppa bakåt <x> sekund|sekunder", "skip back <x> second|seconds", "play"),
    Phrase("seek", (-60,), "hoppa bakåt <x> minut|minuter", "skip back <x> minute|minutes", "play"),
    Phrase("fullscreen", (True,), "slå på helskärm", "turn on fullscreen", "view"),
    Phrase("fullscreen", (False,), "stäng|slå av helskärm", "turn off fullscreen", "view"),
    Phrase("tv", (True,), "slå på tv-läget", "turn on tv-mode", "view"),
    Phrase("tv", (False,), "stäng|slå av tv-läget", "turn off tv-mode", "view"),
    Phrase("record", (), "spela in <x> minut|minuter", "record <x> minute|minutes", "record"),
    Phrase("record_stop", (), "stoppa inspelningen", "stop recording", "record"),
    Phrase("sleep", (), "somna om <x> minut|minuter", "sleep in <x> minute|minutes", "sleep"),
    Phrase("sleep", (0.0,), "avbryt insomningen", "cancel sleep", "sleep"),
    Phrase("setting", (), "ställ in <setting> till <x>", "set <setting> to <x>", "setting"),
    Phrase("setting_reset", (), "återställ <setting>", "reset <setting>", "setting"),
)
#: What the person is told a script can do, before it is turned on, in this
#: order: own_may_<id> in i18n.py.
MAY = ("channel", "play", "sound", "text", "view", "record", "sleep", "setting", "show", "watch", "alone", "key", "menu")

_WHEN, _EVERY, _IF = ("när", "when"), ("varje", "var", "every"), ("om", "if")
_DO, _ELSE, _END = ("gör", "så", "do", "then"), ("annars", "else"), ("slut", "end")
_REPEAT, _TIMES_WORD = ("upprepa", "repeat"), ("gånger", "gång", "times")
_AND, _OR, _NOT = ("och", "and"), ("eller", "or"), ("inte", "not")
_IS = ("är", "is")
_KEYWORDS = frozenset((*_WHEN, *_EVERY, *_IF, *_DO, *_ELSE, *_END, *_REPEAT, *_TIMES_WORD, *_AND, *_OR, *_NOT, *_IS,
                       "till", "to", "med", "by", "vara", "be", "innehåller", "contains", "börjar", "starts"))
#: Comparisons in words, the longer first.
_COMPARE = (
    (">", ("är", "större", "än")), (">", ("is", "more", "than")), ("<", ("är", "mindre", "än")), ("<", ("is", "less", "than")),
    (">=", ("är", "minst")), (">=", ("is", "at", "least")), ("<=", ("är", "högst")), ("<=", ("is", "at", "most")),
    ("between", ("är", "mellan")), ("between", ("is", "between")), ("!=", ("är", "inte")), ("!=", ("is", "not")),
    ("=", ("är",)), ("=", ("is",)), ("contains", ("innehåller",)), ("contains", ("contains",)),
    ("begins", ("börjar", "med")), ("begins", ("starts", "with")),
)


# -- the tokens ---------------------------------------------------------------------------------

class Token(NamedTuple):
    kind: str               # word, text, number, clock, sign, end
    value: Any
    line: int
    column: int
    raw: str


_TOKEN = re.compile(r"""
      (?P<space>[ \t\u00a0]+) | (?P<comment>\#.*)
    | (?P<text>["”“][^"”“]*["”“])
    | (?P<clock>\d{1,2}:\d{2}(?!\d))
    | (?P<number>\d{1,12}(?:[.,]\d{1,6})?)
    | (?P<word>[^\W\d_]\w*(?:-[^\W\d_]\w*)*)
    | (?P<sign><=|>=|!=|[-+*/()=<>,:])
""", re.X)


def _tokens(code: str) -> list[Token]:
    out: list[Token] = []
    for number, line in enumerate(lines_of(code), 1):
        at = parts = 0
        while at < len(line):
            m = _TOKEN.match(line, at)
            if m is None:
                if line[at] in "\"”“":
                    raise ScriptError(number, at + 1, tr("own_e_quote"))
                raise ScriptError(number, at + 1, tr("own_e_sign", word=line[at]))
            kind, raw = str(m.lastgroup), m[0]
            value: Any = raw
            if kind == "text":
                value = raw[1:-1]
                if len(value) > MAX_TEXT:
                    raise ScriptError(number, at + 1, tr("own_e_text_long"))
            elif kind == "clock":
                hour, minute = map(int, raw.split(":"))
                if hour > 23 or minute > 59:
                    raise ScriptError(number, at + 1, tr("own_e_clock", word=raw))
                value = Clock(hour * 60 + minute)
            elif kind == "number":
                value = float(raw.replace(",", "."))
            elif kind == "word":
                value = raw.lower()
            if kind not in ("space", "comment"):
                out.append(Token(kind, value, number, at + 1, raw))
                parts += 1
                if parts > MAX_PARTS:
                    raise ScriptError(number, at + 1, tr("own_e_line_long"))
            at = m.end()
        out.append(Token("end", "", number, len(line) + 1, ""))
    return out


# -- the program ---------------------------------------------------------------------------------------

class Expr(NamedTuple):
    """fixed (value) | value (id) | name (name) | sum, product, all, any
    ([(sign, expr), ...]) | not, minus (expr) | a comparison (its parts)."""
    op: str
    of: Any
    line: int
    column: int


class Step(NamedTuple):
    """if ([(expr, steps), ...], steps) | repeat (expr, steps) | a command
    (what it was given, an Expr for each <x>)."""
    op: str
    of: tuple[Any, ...]
    line: int
    column: int


@dataclass
class Handler:
    event: str
    of: tuple[Any, ...]
    only_if: Expr | None
    steps: list[Step]
    line: int


@dataclass
class Program:
    start: list[Step] = field(default_factory=list)
    handlers: list[Handler] = field(default_factory=list)
    may: set[str] = field(default_factory=set)
    #: It asks how the stream is: the window then looks.
    asks_stream: bool = False

    def abilities(self) -> list[str]:
        """What it can do, in words, for the question before it is on."""
        out = [tr(f"own_may_{id}") for id in MAY if id in self.may]
        for h in self.handlers:
            if h.event in ("key", "menu"):
                out.append(f'{tr(f"own_may_{h.event}")}: "{h.of[0]}"')
        return out


class _No(Exception):
    def __init__(self, at: int, wanted: str, why: str = "") -> None:
        self.at, self.wanted, self.why = at, wanted, why


def _pattern(text: str) -> list[tuple[str, Any, bool]]:
    out: list[tuple[str, Any, bool]] = []
    for part in text.split():
        optional = part.startswith("(")
        part = part.strip("()")
        out.append(("slot", part[1:-1], False) if part.startswith("<") else ("word", tuple(part.split("|")), optional))
    return out


def _plain(text: str) -> str:
    """A phrase as shown to a person."""
    text = re.sub(r"\((\w+)\)", r"\1", text)
    text = re.sub(r"(\w+)\|(\w+)", r"\2", text)
    names = {"x": "…", "number": "5", "clock": "20:00", "key": '"Ctrl+J"', "text": '"…"', "name": written("namn", "name"),
             "setting": written("inställning", "setting")}
    return re.sub(r"<(\w+)>", lambda m: names[m[1]], text)


_PATTERNS = {id(table): [(p, _pattern(text)) for p in table for text in (p.sv, p.en)] for table in (EVENTS, TIMES, COMMANDS)}


class _Reader:
    def __init__(self, code: str) -> None:
        self.tokens = _tokens(code)
        self.tokens.append(Token("stop", "", self.tokens[-1].line if self.tokens else 1, 1, ""))
        self.at = 0
        self.nest = 0
        self.program = Program()
        self.names: set[str] = set()
        self.read: list[Token] = []

    # -- the small steps ----------------------------------------------------------

    @property
    def token(self) -> Token:
        return self.tokens[self.at]

    def error(self, text: str, token: Token | None = None) -> ScriptError:
        token = token or self.token
        return ScriptError(token.line, token.column, text)

    def is_(self, words: tuple[str, ...]) -> bool:
        return self.token.kind == "word" and self.token.value in words

    def take(self, words: tuple[str, ...]) -> bool:
        if self.is_(words):
            self.at += 1
            return True
        return False

    def sign(self, *signs: str) -> str:
        if self.token.kind == "sign" and self.token.value in signs:
            self.at += 1
            return str(self.tokens[self.at - 1].value)
        return ""

    def ended(self) -> bool:
        return self.token.kind in ("end", "stop")

    def end_line(self) -> None:
        if not self.ended():
            raise self.error(tr("own_e_line_end", word=self.token.raw))
        while self.token.kind == "end":
            self.at += 1

    def deeper(self) -> None:
        self.nest += 1
        if self.nest > MAX_NEST:
            raise self.error(tr("own_e_nested"))

    # -- phrases -------------------------------------------------------------------

    def phrase(self, table: tuple[Phrase, ...], what: str) -> tuple[Phrase, list[Any]]:
        """The one of *table* written here, and what it was given."""
        first, best = self.at, _No(-1, "")
        deep: tuple[int, ScriptError] | None = None     # something of the person's that is wrong in itself
        for phrase, pattern in _PATTERNS[id(table)]:
            self.at = first
            read = len(self.read)
            try:
                given = self._match(pattern)
                if self._follows():
                    return phrase, given
                raise _No(self.at, "")
            except _No as no:
                if no.at > best.at:
                    best = no
            except ScriptError as e:
                if deep is None or self.at > deep[0]:
                    deep = self.at, e
            del self.read[read:]
        if deep is not None and deep[0] >= best.at:
            raise deep[1]
        self.at = first
        token = self.token
        rest = []
        while not self.ended():
            rest.append(self.token.raw)
            self.at += 1
        at, self.at = self.at, first
        known = {_plain(written(p.sv, p.en)): p for p in table}
        known.update({_plain(p.en): p for p in table})
        known.update({_plain(p.sv): p for p in table})
        if best.at > first and best.wanted:
            where = self.tokens[min(best.at, at)]
            before = " ".join(t.raw for t in self.tokens[first:best.at])
            if best.why or where.kind in ("end", "stop"):
                said = tr("own_e_after", before=before, wanted=best.wanted)
            else:
                said = tr("own_e_after_not", before=before, wanted=best.wanted, found=where.raw)
            raise self.error(f"{said} {best.why}".rstrip(), where)
        if best.at > first:
            where = self.tokens[min(best.at, at)]
            raise self.error(tr("own_e_word", word=where.raw)
                             + did_you_mean(" ".join(rest), known), where)
        words = " ".join(rest)[:60]
        raise self.error(tr("own_e_here", word=words, wanted=what)
                         + did_you_mean(words, known), token)

    def _follows(self) -> bool:
        """What may come after a phrase: the line's end, or how it goes on."""
        return self.ended() or self.is_((*_IF, *_DO, *_ELSE)) or (self.token.kind == "sign" and self.token.value == ",")

    def _match(self, pattern: list[tuple[str, Any, bool]]) -> list[Any]:
        given = []
        for kind, what, optional in pattern:
            if kind == "word":
                if not self.take(what) and not optional:
                    raise _No(self.at, either(f'"{w}"' for w in what))
            else:
                given.append(self._slot(what))
        return given

    def _slot(self, kind: str) -> Any:
        token = self.token
        if kind == "x":
            if self.ended():
                raise _No(self.at, tr("own_w_value"))
            return self.sum()
        if kind == "number" and token.kind == "number":
            self.at += 1
            return token.value
        if kind == "clock" and token.kind == "clock":
            self.at += 1
            return token.value
        if kind in ("key", "text") and token.kind == "text" and token.value.strip():
            self.at += 1
            return self._key(token) if kind == "key" else token.value.strip()[:60]
        if kind == "name" and token.kind == "word":
            if token.value in _KEYWORDS or token.value in _VALUE_OF or token.value in _TERM_OF or token.value in _FIXED:
                raise self.error(tr("own_e_taken", word=token.raw))
            self.at += 1
            self.names.add(token.value)
            if len(self.names) > MAX_NAMES:
                raise self.error(tr("own_e_names"), token)
            return token.value
        if kind == "setting" and token.kind == "word" and token.value not in _VALUE_OF:
            choice = own_settings.CHOICES.get(token.value)
            if choice is None:
                try:
                    own_settings.checked(token.value, "")
                except ValueError as e:
                    # "set the volume ..." fits here too: only a guess.
                    raise _No(self.at, tr("own_w_setting"), str(e)) from None
            elif not choice.now:
                raise self.error(tr("own_e_next", name=choice.name))
            self.at += 1
            return token.value
        raise _No(self.at, tr(f"own_w_{kind}", example={"clock": "20:00", "key": '"Ctrl+J"'}.get(kind, "")))

    def _key(self, token: Token) -> str:
        key = shortcut_keys.canon(token.value)
        if not key or ", " in key:
            raise self.error(tr("own_e_key", word=token.value), token)
        if shortcut_keys.blocked(key):
            raise self.error(tr("own_e_key_app", word=key), token)
        return key

    # -- expressions ------------------------------------------------------------------

    def condition(self) -> Expr:
        self.deeper()
        out = self._chain("any", _OR, lambda: self._chain("all", _AND, self._not))
        self.nest -= 1
        return out

    def _chain(self, op: str, words: tuple[str, ...], part: Any) -> Expr:
        first = part()
        parts = [("", first)]
        while self.take(words):
            parts.append(("", part()))
        return first if len(parts) == 1 else Expr(op, parts, first.line, first.column)

    def _not(self) -> Expr:
        token = self.token
        turned = False
        while self.take(_NOT):
            turned = not turned
        out = self._compared()
        return Expr("not", out, token.line, token.column) if turned else out

    def _compared(self) -> Expr:
        left = self.sum()
        token = self.token
        op = {"=": "=", "!=": "!=", "<": "<", ">": ">", "<=": "<=", ">=": ">="}.get(self.sign("=", "!=", "<", ">", "<=", ">="), "")
        if not op:
            for name, words in _COMPARE:
                here = self.tokens[self.at:self.at + len(words)]
                if tuple(t.value for t in here if t.kind == "word") == words:
                    op, self.at = name, self.at + len(words)
                    break
        if not op:
            return left
        parts = [left, self.sum()]
        if op == "between":
            if not self.take(_AND):
                raise self.error(tr("own_e_write", example=written("är mellan … och …", "is between … and …")))
            parts.append(self.sum())
        return Expr(op, parts, token.line, token.column)

    def sum(self) -> Expr:
        return self._signs("sum", ("+", "-"), lambda: self._signs("product", ("*", "/"), self._one))

    def _signs(self, op: str, signs: tuple[str, ...], part: Any) -> Expr:
        first = part()
        parts = [("", first)]
        while sign := self.sign(*signs):
            parts.append((sign, part()))
        return first if len(parts) == 1 else Expr(op, parts, first.line, first.column)

    def _one(self) -> Expr:
        token = self.token
        turned = False
        while self.sign("-"):
            turned = not turned
        if self.sign("("):
            out = self.condition()
            if not self.sign(")"):
                raise self.error(tr("own_e_bracket"))
        else:
            out = self._word_or_value()
        return Expr("minus", out, token.line, token.column) if turned else out

    def _word_or_value(self) -> Expr:
        token = self.token
        if token.kind in ("text", "number", "clock"):
            self.at += 1
            return Expr("fixed", token.value, token.line, token.column)
        word = token.value
        if token.kind != "word" or word in _KEYWORDS:
            raise self.error(tr("own_e_value_not", found=token.raw) if token.raw else tr("own_e_value"))
        self.at += 1
        if word in _VALUE_OF:
            id = _VALUE_OF[word]
            if VALUES[id][1]:
                self.program.may.add("watch")
            self.program.asks_stream |= id == "fault"
            return Expr("value", id, token.line, token.column)
        if word in _TERM_OF:
            return Expr("fixed", Term(_TERM_OF[word]), token.line, token.column)
        if word in _FIXED:
            return Expr("fixed", _FIXED[word], token.line, token.column)
        self.read.append(token)
        return Expr("name", word, token.line, token.column)

    # -- steps -----------------------------------------------------------------------------

    def steps(self, until: tuple[str, ...]) -> list[Step]:
        """The lines of a block, up to a word of *until* (not taken)."""
        out: list[Step] = []
        while self.token.kind != "stop" and not self.is_(until):
            out += self.line_()
            self.end_line()
        return out

    def line_(self) -> list[Step]:
        """What one line does: commands with commas between, or an if."""
        out = [self.step()]
        while self.sign(","):
            out.append(self.step())
        return out

    def step(self) -> Step:
        token = self.token
        self.deeper()
        try:
            if self.take(_IF):
                return self._if(token)
            if self.take(_REPEAT):
                times = self.sum()
                if not self.take(_TIMES_WORD):
                    raise self.error(tr("own_e_write", example=written("upprepa 3 gånger", "repeat 3 times")))
                self.end_line()
                body = self.steps((*_END, *_ELSE, *_WHEN))
                self._closed(token)
                return Step("repeat", (times, body), token.line, token.column)
            if self.is_((*_ELSE, *_END, *_WHEN)):
                if self.is_(_WHEN):
                    raise self.error(tr("own_e_new_line", word=written(*_WHEN)))
                raise self.error(tr("own_e_alone", one=written(*_IF), other=written(*_WHEN), word=token.raw))
            phrase, given = self.phrase(COMMANDS, tr("own_w_command"))
            if phrase.may:
                self.program.may.add(phrase.may)
            return Step(phrase.id, (*phrase.given, *given), token.line, token.column)
        finally:
            self.nest -= 1

    def _closed(self, opened: Token) -> None:
        if not self.take(_END):
            raise self.error(tr("own_e_no_end", word=opened.raw, line=opened.line, end=written(*_END)), opened)

    def _if(self, token: Token) -> Step:
        condition = self.condition()
        self.sign(",")
        self.take(_DO)
        if not self.ended():                    # all of it on one line
            then = self.line_()
            other: list[Step] = []
            if self.take(_ELSE):
                self.take(_DO)
                other = self.line_()
            return Step("if", ([(condition, then)], other), token.line, token.column)
        self.end_line()
        stop = (*_END, *_ELSE, *_WHEN)
        cases, other = [(condition, self.steps(stop))], []
        while self.take(_ELSE):
            if self.take(_IF):
                condition = self.condition()
                self.take(_DO)
                self.end_line()
                cases.append((condition, self.steps(stop)))
                continue
            self.take(_DO)
            if self.ended():
                self.end_line()
            other = self.steps((*_END, *_WHEN))
            break
        self._closed(token)
        return Step("if", (cases, other), token.line, token.column)

    # -- the whole -----------------------------------------------------------------------------

    def all(self) -> Program:
        out = self.program
        while self.token.kind == "end":
            self.at += 1
        while self.token.kind != "stop":
            token = self.token
            if self.take(_WHEN) or self.take(_EVERY):
                out.handlers.append(self._handler(token))
                if len(out.handlers) > MAX_HANDLERS:
                    raise self.error(tr("own_e_many", word=written(*_WHEN)), token)
            else:
                step = self.step() if self.is_(("låt", "let")) else None
                if step is None:
                    raise self.error(tr("own_e_begin", word=written(*_WHEN), example=written("när kanalen byts", "when the channel changes"), found=token.raw)
                                     + did_you_mean(str(token.value), ("när", "varje", "låt", "when", "every", "let")))
                out.start.append(step)
                self.end_line()
        if not out.handlers:
            raise ScriptError(1, 1, tr("own_e_never", word=written(*_WHEN)))
        for token in self.read:
            if token.value not in self.names:
                raise self.error(tr("own_e_unknown", word=token.raw, example=written(f"låt {token.raw} vara 0", f"let {token.raw} be 0"))
                                 + did_you_mean(str(token.value), (*self.names, *_VALUE_OF, *_TERM_OF)), token)
        return out

    def _handler(self, token: Token) -> Handler:
        every = token.value in _EVERY
        wanted = (tr("own_w_time", example=written("dag klockan 20:00", "day at 20:00")) if every
                  else tr("own_w_event", example=written("kanalen byts", "the channel changes")))
        phrase, given = self.phrase(TIMES if every else EVENTS, wanted)
        of: tuple[Any, ...] = tuple(given)
        if phrase.id == "daily":
            day = phrase.given[0]
            of = (_DAYS.get(day, (day,)), given[0].minutes)
        elif phrase.id == "every":
            seconds = given[0] * phrase.given[0]
            if not LEAST_EVERY <= seconds <= 86_400:
                raise self.error(tr("own_e_every", seconds=f"{LEAST_EVERY:.0f}"), token)
            of = (seconds,)
        if phrase.id in ("daily", "every"):
            self.program.may.add("alone")
        self.program.asks_stream |= phrase.id in ("weak", "back")
        self.sign(",")
        only_if = self.condition() if self.take(_IF) else None
        self.sign(",")
        self.take(_DO)
        if not self.ended():
            steps = self.line_()
            self.end_line()
        else:
            self.end_line()
            steps = self.steps((*_END, *_WHEN, *_EVERY, *_ELSE))
            if self.is_(_ELSE):
                raise self.error(tr("own_e_alone_if", one=written(*_IF), word=self.token.raw))
            if self.take(_END):
                self.end_line()
        return Handler(phrase.id, of, only_if, steps, token.line)


def read(code: str) -> Program:
    if len(code) > MAX_CODE:
        raise ScriptError(1, 1, tr("own_e_script_long"))
    return _Reader(code).all()
