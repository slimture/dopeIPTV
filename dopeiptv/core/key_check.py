"""A ClearKey stream played with a key that does not fit, told from its
decoding, no Qt (media/key_watch.py feeds it mpv's messages).

CENC has no check of its own that a key is right: a stream decrypted with
a wrong one - its key id right, the key not - is refused nowhere, it
decodes into garbage, the picture a mess of blocks and the sound noise.
Where a key id does not match the manifest the diagnosis says so before
anything plays (providers/diagnostics.body_reason); this is the rest.

The decoders say it themselves, at mpv's error level, for nearly every
frame. ``Watch`` counts what the video and audio decoders (``DECODERS``)
say at that level once the stream plays (``begin``: mpv's
playback-restart, the first picture shown) - from ``SETTLE_S`` after it,
since a stream picked up between two key frames says a few such words in
its first moment and a right key none after it - for ``WINDOW_S``. At
least ``LEAST`` of them, in at least ``SECONDS`` different seconds - a
moment of a bad network says many at once, then nothing - is a key that
does not fit.
"""
from __future__ import annotations

#: How long after the first picture the decoders are listened to.
WINDOW_S = 12.0
#: What they say before this, after the first picture, is not counted.
SETTLE_S = 2.0
#: How many errors say the key does not fit ...
LEAST = 40
#: ... spread over at least this many different seconds.
SECONDS = 4
#: mpv's names for FFmpeg's video and audio decoders (common/av_log.c).
DECODERS = frozenset({"ffmpeg/video", "ffmpeg/audio"})
#: mpv's levels that count.
LEVELS = frozenset({"error", "fatal"})

#: The app's own player checks the keys itself, and says so in these words.
OWN, OWN_WORDS = "dopeplayer", "nyckeln passar inte"


def said_outright(prefix: str, text: str) -> bool:
    """The player's own word that the key does not fit: nothing to count."""
    return prefix == OWN and OWN_WORDS in text


class Watch:
    """One stream's first seconds (*gen*: which play() it is). ``begin`` once
    it shows a picture, then ``feed`` each message; ``feed`` is True once,
    the moment the errors say the key does not fit. Only ever touched from
    mpv's event thread, after it is made."""

    def __init__(self, gen: int) -> None:
        self.gen = gen
        self.started: float | None = None
        self.count = 0
        self.seconds: set[int] = set()
        self.said = False

    def begin(self, now: float) -> None:
        """The first picture: the window starts (later restarts - a seek, the
        buffer opened again - are not a new start)."""
        if self.started is None:
            self.started = now

    def past(self, now: float) -> bool:
        """True once, the first time it is asked after the window went by
        with no verdict: the core need say nothing more."""
        if self.said or self.started is None or now - self.started <= WINDOW_S:
            return False
        self.said = True
        return True

    def feed(self, level: str, prefix: str, now: float) -> bool:
        """What mpv said at *level* from *prefix* at *now* (monotonic)."""
        if self.said or self.started is None:
            return False
        age = now - self.started
        if age < SETTLE_S or age > WINDOW_S:
            return False
        if level not in LEVELS or prefix not in DECODERS:
            return False
        self.count += 1
        self.seconds.add(int(age))
        if self.count >= LEAST and len(self.seconds) >= SECONDS:
            self.said = True
            return True
        return False
