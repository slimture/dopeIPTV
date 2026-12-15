"""A file of the paired home server's library downloaded to this computer,
no Qt: core/downloads.py's ``Server`` for its jobs (``source`` a
``downloads.server_source``, the stream id the file's library id). The
original bytes - never converted - of one file by its id, on server_link's
own way over the pinned key (``open_library_file``: the token in its
Authorization header alone, never in an address, never logged), HTTP Range
to carry on a cut; the file's words and its posters for the sidecar.

Only the server this computer is paired with, while the pairing may watch
and is no kids one - at home or from away, as the server lets it: a job of
another server, or one the server says this computer may no longer have
(unpaired, no right to watch, not shared or not shown to it now),
``downloads.Refused`` - the job fails at once, never tried again; the
server ends a read itself as the pairing goes (services/server_library.py's
``still_yours``)."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from . import server_link as sl
from .downloads import WHY_CERT, WHY_SERVER, Job, Refused, server_of, server_source

#: The server's words that end a job: unpaired, no right, nothing there.
_ENDS = (sl.GONE, sl.SCOPE, sl.KIDS, sl.NOT_FOUND)
_NOT_IT = (sl.WRONG_KEY, sl.WRONG_SERVER)
#: Answers to a file that end a job (revoked, no right, not there, gone).
_NO = (401, 403, 404, 410)


def may(paired: sl.Paired | None) -> bool:
    """Whether this computer may download from *paired*'s library."""
    return paired is not None and not paired.kids and paired.may("watch")


def source_of(paired: sl.Paired) -> str:
    """The downloads' source a file of *paired*'s library is of."""
    return server_source(paired.sid)


def _refused(e: sl.LinkError) -> Exception:
    if e.code in _ENDS:
        return Refused(WHY_SERVER)
    if e.code in _NOT_IT:
        return Refused(WHY_CERT)
    return ConnectionError(e.code)


class _Headers(dict):
    def get(self, key: Any, default: Any = None) -> Any:
        return super().get(str(key).lower(), default)


class Answer:
    """server_link's answer as core/downloads reads one: its status, its
    headers by any case, its body in chunks; ``close`` cuts the connection
    at once, so a pause is heard while a read waits."""

    def __init__(self, status: int, headers: dict[str, str], resp: Any, conn: Any) -> None:
        self.status_code = int(status)
        self.headers = _Headers({str(k).lower(): v for k, v in headers.items()})
        self._resp, self._conn = resp, conn

    def iter_content(self, n: int) -> Iterator[bytes]:
        while True:
            chunk = self._resp.read(n)
            if not chunk:
                return
            yield chunk

    def close(self) -> None:
        for step in (self._conn.cut, self._conn.close):
            try:
                step()
            except Exception:
                pass


class Library:
    """The paired server's library for the downloads' worker. *paired_now*
    gives the pairing as the window last read it (None: none); *check*
    takes a poster's bytes as a picture from outside, or None."""

    def __init__(self, paired_now: Callable[[], sl.Paired | None],
                 check: Callable[[bytes], bytes | None] | None = None) -> None:
        self._paired_now = paired_now
        self._check = check

    def _paired(self, job: Job) -> sl.Paired:
        paired = self._paired_now()
        if paired is None or not may(paired) or server_of(job.source) != paired.sid:
            raise Refused(WHY_SERVER)
        return paired

    def open(self, job: Job, range_header: str) -> Answer:
        paired = self._paired(job)
        try:
            status, headers, resp, conn = sl.open_library_file(paired, job.stream_id,
                                                               range_header)
        except sl.LinkError as e:
            raise _refused(e) from None
        answer = Answer(status, headers, resp, conn)
        if status in _NO:
            answer.close()
            raise Refused(WHY_SERVER)
        return answer

    def about(self, job: Job) -> dict:
        paired = self._paired(job)
        try:
            got = sl.library_about(paired, job.stream_id)
        except sl.LinkError as e:
            raise _refused(e) from None
        return {k: v for k, v in got.items() if v}

    def picture(self, job: Job, which: str) -> bytes | None:
        """The file's poster ("items") or its series' ("series"), checked."""
        paired = self._paired(job)
        ident = job.stream_id if which == "items" else \
            str(job.meta.get("series_id") or "") if which == "series" else ""
        try:
            data = sl.library_poster(paired, which, ident)
        except sl.LinkError:
            return None
        if not data:
            return None
        return self._check(data) if self._check is not None else data
