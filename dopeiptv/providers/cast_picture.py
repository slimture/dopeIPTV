"""The one place where a cast's PICTURE is made into another.

The app's own player copies a picture where the TV takes it (cast_player.py).
What the TV does not take is made H.264 by the same player: a format it has
no decoder for, a picture larger or faster than it takes, half pictures an
older receiver shows with combs, a subtitle that is itself a picture and has
to be drawn into the video.

``ready`` asks the player's library whether it can: one from before the
encoder cannot, and then the cast is refused with words that say so
(``refusal``) - before a running one is stopped (``check``). ``ask`` sets
the player's options from the ``Picture`` it is handed. Every way here goes
through them (the Chromecast's and the Apple TV's, a film, a channel, the
pieces of an archive or the rewind buffer).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..core import own_convert
from ..i18n import LocalizedError

#: Subtitles that are pictures: drawn into the video or not shown at all.
#: As the player names them and as FFmpeg does (a list the app was given).
BITMAP_SUBS = frozenset({"dvb", "dvb_subtitle", "dvd_subtitle", "hdmv_pgs_subtitle", "pgs", "vobsub", "xsub"})
#: What a picture made here is at most: more is beyond what an older TV
#: decodes, and beyond what a computer makes while somebody watches.
MOST_LINES, MOST_RATE = 1080, 60


@dataclass(frozen=True)
class Picture:
    """What the picture has to become: H.264, at most *height* lines and
    *fps* frames a second (0: as it is, within ``MOST_LINES`` and
    ``MOST_RATE``), its interlaced frames made whole, subtitle number *burn*
    (counted among all the stream's) drawn in."""

    codec: str = ""             # what it is, when that is the reason
    height: int = 0
    fps: int = 0
    burn: int | None = None

    @property
    def always(self) -> bool:
        """It is to be made over whatever it turns out to be - else only
        where it is not plain H.264 within the size and rate asked for."""
        return bool(self.codec) or self.burn is not None


def ready() -> bool:
    """Whether the player can encode a picture - this library of it."""
    return own_convert.makes_pictures()


def ask(player: Any, picture: Picture | None, live: bool | None = None) -> None:
    """Have *player* (dopeplayer.Player) make *picture* of the video in the
    conversion about to start; None: copied, and nothing left of what a run
    before on the same player was asked for. *live*: whether pictures
    are skipped rather than falling behind - a broadcast's, never a film's,
    which the TV waits for; None: as the player finds the stream."""
    if picture is None:
        options = own_convert.picture_options()
    else:
        check(picture)
        options = own_convert.picture_options(
            own_convert.PICTURE_CODER[1] if picture.always else own_convert.WHERE_NEEDED,
            min(picture.height or MOST_LINES, MOST_LINES), min(picture.fps or MOST_RATE, MOST_RATE),
            burn=picture.burn, live=live)
    for name, value in options.items():
        player.set(name, value)


def refusal(picture: Picture) -> LocalizedError:
    """Why *picture* cannot be made here, in the person's words."""
    if picture.burn is not None:
        return LocalizedError("cast_err_picture_subs")
    if picture.codec:
        return LocalizedError("cast_err_picture_codec", codec=picture.codec.upper())
    return LocalizedError("cast_err_picture_size",
                          size=f"{picture.height or ''}p{picture.fps or ''}")


def check(picture: Picture | None) -> None:
    """Raise ``refusal`` for a picture nothing here can make - before a
    running cast is stopped for one that cannot start."""
    if picture is not None and not ready():
        raise refusal(picture)
