"""Low latency for live (Nerd): one switch for live channels the player takes
straight from the provider - it stays ``BEHIND_S`` seconds behind the channel
at most. Never for the rewind buffer (the player then plays the app's own
copy), catch-up and timeshift, recordings or films: it is said before such a
live stream opens and taken back before the next stream that is not one.
"""

from __future__ import annotations

from typing import Any, Callable

from . import nerd
from .log import log

KEY = "nerd_low_latency"
OPTION, BEHIND_S = "max-behind", "2"


def apply(mpv: Any, live: bool) -> bool:
    """Before a stream opens: whether it is a channel from the provider
    (*live*) with the switch on, and the player told so."""
    n = nerd.current()
    want = bool(live and n.on and n.flag(KEY))
    value = BEHIND_S if want else ""
    try:
        if mpv[OPTION] != value:
            mpv[OPTION] = value
            if want:
                log.info("nerd: low latency for this live channel")
    except Exception as e:
        log.debug("low latency: not set: %s", e)
    return want


def check(make_mpv: Callable[[], Any] | None) -> Any:
    """Set on a throwaway core: does this player take it."""
    from .nerd_check import OK, Check, check_options
    result = check_options([(OPTION, BEHIND_S)], make_mpv=make_mpv)
    if result.state == OK:
        return Check(OK, "nerd_ck_latency_ok", {"n": 1}, result.detail)
    return result
