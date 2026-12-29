"""What played when the app went down, in technical words alone, no Qt.

A crash outside Python - in the player, a graphics driver, Qt's own
threads - is told at the next start from the file the native crash handler
wrote (core/report's crash file, 0600 in a 0700 folder), and that told
nothing of what played: the run that went down kept its log in memory alone
(2.0.1.538's report of a segmentation fault on Fedora). So while something
plays, that file holds a few lines of it, ahead of what the handler writes:

- what kind of thing plays (a live channel, a film, an episode, a recording,
  a file of this computer, a station, a web page's stream, the home
  server's) and how it comes to the player (the rewind buffer on this
  computer, a server on this computer, the app's bridge or another proxy,
  straight from its server, a file) - ``kind_words``, ``ROUTES``;
- its container, its video and sound codecs and the picture's size;
- the hardware decoding asked of the player and what decodes the picture now;
- where the picture is drawn and the window system;
- what plays beside it (the music core, multiview's cells).

Never its name, its address, its source, the account or anything of the
person: every word the player says is cut to a word of its own kind (``word``:
letters, digits and a few signs, no ":" or "@" - an address cannot pass),
and the window hands nothing while what plays is private or the demo keeps
nothing (ui/mw_crash_note.py). ``Note`` writes the lines only when they
change, empties them when nothing plays, and says the window was closing
(``closing``): a crash in a teardown is told as one.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Sequence

#: What the lists call a group (ui/mw_pane_follow's NowPlaying.group), in
#: words.
KINDS = {"live": "a live channel", "vod": "a film", "movie": "a film",
         "episode": "an episode", "rec": "a recording", "recording": "a recording",
         "local": "a file of this computer", "radio": "a radio station",
         "web": "a web page's stream", "server": "the home server's stream",
         "music": "music"}
#: How the stream comes to the player.
ROUTES = {"buffer": "from the rewind buffer on this computer",
          "local": "from a server on this computer",
          "bridge": "through the app's bridge",
          "proxy": "through a proxy",
          "direct": "straight from its server",
          "file": "from a file"}
#: The longest word the player's say is cut to.
WORD_MAX = 48
_WORD = re.compile(r"[^A-Za-z0-9 ,._+()\-]")


def word(value: Any, most: int = WORD_MAX) -> str:
    """A word the player said - a codec, a container, a decoder - as the note may
    hold it: only letters, digits, spaces and , . _ + ( ) -, at most
    *most* characters; "" for nothing, a boolean or a number's absence."""
    if value is None or isinstance(value, bool):
        return ""
    return " ".join(_WORD.sub("", str(value)).split())[:most]


def kind_words(group: str) -> str:
    return KINDS.get(str(group or ""), "something")


def size_words(width: Any, height: Any) -> str:
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        return ""
    return f"{w}x{h}" if 0 < w <= 16384 and 0 < h <= 16384 else ""


def words(*, group: str, route: str = "", container: Any = "", video: Any = "",
          width: Any = 0, height: Any = 0, audio: Any = "", asked: Any = "",
          decoding: Any = "", picture: Any = "", platform: Any = "",
          beside: Iterable[str] = ()) -> list[str]:
    """The note's lines for what plays: its kind and way, its stream, its
    decoding, its picture, what plays beside it - each line only with
    something to say."""
    out = [" ".join(p for p in ("Playing:", kind_words(group) + ("," if route in ROUTES else ""),
                                ROUTES.get(route, "")) if p)]
    stream = [p for p in (word(container) and f"container {word(container)}",
                          word(video) and " ".join(p for p in (f"video {word(video)}",
                                                                size_words(width, height)) if p),
                          word(audio) and f"sound {word(audio)}") if p]
    if stream:
        out.append("Stream: " + "; ".join(stream))
    decode = [p for p in (word(asked) and f"asked for {word(asked)}",
                          word(decoding, 80) and f"now {word(decoding, 80)}") if p]
    if decode:
        out.append("Hardware decoding: " + "; ".join(decode))
    shown = [p for p in (word(picture, 80), word(platform) and f"Qt platform {word(platform)}") if p]
    if shown:
        out.append("Picture: " + "; ".join(shown))
    return out + beside_words(beside)


def beside_words(beside: Iterable[str]) -> list[str]:
    """The note's line for what plays beside the player (the music core,
    multiview's cells), or none."""
    others = [word(b, 80) for b in beside if word(b, 80)]
    return ["Beside it: " + "; ".join(others)] if others else []


#: The line a teardown adds above the last note.
CLOSING = "The window was closing (the app's teardown)."


class Note:
    """The note as it stands in the crash file: written through *write*
    (core/report.note_playing) only when its lines change."""

    def __init__(self, write: Callable[[Sequence[str]], bool]) -> None:
        self._write = write
        self.lines: list[str] = []

    def update(self, lines: Sequence[str]) -> bool:
        """*lines* as the note - nothing written when they are the note
        already. Whether the file changed."""
        lines = list(lines)
        if lines == self.lines:
            return False
        self.lines = lines
        return bool(self._write(lines))

    def clear(self) -> bool:
        return self.update([])

    def closing(self) -> bool:
        """The window is closing: said above what played last."""
        if self.lines[:1] == [CLOSING]:
            return False
        return self.update([CLOSING, *self.lines])
