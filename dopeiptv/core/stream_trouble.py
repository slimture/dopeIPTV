"""What is wrong between the app and a provider, as one number: the ones
dopeplayer uses (DOPE_REASON in dopeplayer.h), so that the player can say
whose fault a picture that stands still is, also when it plays from the
app's own rewind buffer and never talks to the provider itself.
"""
from __future__ import annotations

FULL, LOGIN, BLOCKED, MISSING, DOWN, FORMAT, SILENT, UNREACHABLE, INSECURE = range(1, 10)
OTHER = 100
#: Seconds without a byte on an open connection: the provider is silent.
QUIET = 3.0

_BY_STATUS = {429: FULL, 458: FULL, 509: FULL, 401: LOGIN, 403: BLOCKED, 451: BLOCKED,
              404: MISSING, 407: MISSING, 410: MISSING}
#: How the system says that there is no network, or no such name.
_NO_NETWORK = ("NameResolutionError", "Name or service not known", "getaddrinfo", "Temporary failure in name",
               "Network is unreachable", "No route to host", "Network is down", "nodename nor servname")


def of(error: BaseException) -> int:
    """The number for what ended a connection or kept it from opening."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int):
        return _BY_STATUS.get(status, DOWN if status >= 500 else OTHER)
    names = {kind.__name__ for kind in type(error).__mro__}
    if "SSLError" in names:
        return INSECURE
    if names & {"Timeout", "TimeoutError"} or "timed out" in str(error):
        return SILENT
    if any(words in str(error) for words in _NO_NETWORK):
        return UNREACHABLE
    return DOWN
