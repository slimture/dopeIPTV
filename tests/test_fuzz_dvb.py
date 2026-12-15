"""Fuzzing a DVB tuner's channels file (core/dvb_tuner.py,
tests/fuzz_util.py): what dvbv5-scan wrote - or a file left in the app's
folder by anything else - is read as from outside: channels whose every
field is of its kind and within its bounds, never an exception, a hang,
nor time that grows faster than the file; and what is written back for the
tools holds only what the reader let through, read again the same."""
from __future__ import annotations

import random

from dopeiptv.core import dvb_tuner
from tests import fuzz_util as fz

FILE = """[SVT1 HD]
\tSERVICE_ID = 1010
\tVIDEO_PID = 1011
\tAUDIO_PID = 1012 1013
\tFREQUENCY = 538000000
\tMODULATION = QAM/256
\tBANDWIDTH_HZ = 8000000
\tSTREAM_ID = 0
\tVCHANNEL = 1.1
\tDELIVERY_SYSTEM = DVBT2

[Das Erste HD]
\tSERVICE_ID = 10301
\tVIDEO_PID = 5101
\tAUDIO_PID = 5102 5103
\tFREQUENCY = 11493750
\tPOLARIZATION = HORIZONTAL
\tSYMBOL_RATE = 22000000
\tINNER_FEC = 2/3
\tMODULATION = PSK/8
\tSAT_NUMBER = 0
\tLNB = UNIVERSAL
\tDELIVERY_SYSTEM = DVBS2

[Radio]
\tSERVICE_ID = 2001
\tAUDIO_PID = 2002
\tFREQUENCY = 330000000
\tSYMBOL_RATE = 6900000
\tMODULATION = QAM/256
\tDELIVERY_SYSTEM = DVBC/ANNEX_A
"""
VOCAB = ("[", "]", "=", " = ", "\n", "\t", "#", "SERVICE_ID", "FREQUENCY", "DELIVERY_SYSTEM",
         "VIDEO_PID", "AUDIO_PID", "POLARIZATION", "STREAM_ID", "SAT_NUMBER", "VCHANNEL", "DVBT",
         "DVBT2", "DVBS", "DVBS2", "DVBC/ANNEX_A", "ATSC", "65535", "65536", "0", "1.1")


def _held(out: object) -> str | None:
    if not isinstance(out, list) or len(out) > dvb_tuner.MAX_CHANNELS:
        return f"not a bounded list: {type(out)}"
    keys = set()
    for ch in out:
        if not isinstance(ch, dvb_tuner.Channel):
            return f"not a Channel: {type(ch)}"
        if not (ch.name and len(ch.name) <= dvb_tuner.NAME_MAX and ch.name.isprintable()):
            return f"name {ch.name!r}"
        if ch.family not in dvb_tuner.FAMILIES or ch.key in keys:
            return f"family or key {ch.family!r} {ch.key!r}"
        keys.add(ch.key)
        if not (len(ch.props) <= dvb_tuner.MAX_KEYS and 0 <= ch.number <= 99999):
            return "too many keys, or a number out of range"
        for k, v in ch.props:
            if not (dvb_tuner._KEY.fullmatch(k) and dvb_tuner._VALUE.fullmatch(v)):
                return f"a line the tools would read otherwise: {k!r} = {v!r}"
        if dvb_tuner.where(dvb_tuner.stream_url(dvb_tuner.server_of(0, 0), "0" * 16, ch.key)) is None:
            return f"a key no address carries: {ch.key!r}"
    if out and dvb_tuner.parse_channels(dvb_tuner.channels_text(out)) != out:
        return "not read back as it was written"
    return None


def _make(rng: random.Random) -> bytes | str:
    k = rng.random()
    if k < 0.6:
        return fz.mutate_text(rng, FILE, tokens=VOCAB)
    if k < 0.9:
        return fz.mutate_bytes(rng, FILE.encode(), tokens=VOCAB)
    return fz.odd_encoding(rng, FILE)


def test_fuzz_dvb_channels_file():
    fz.fuzz("dvb-channels", dvb_tuner.parse_channels, _make,
            check=lambda _d, out: _held(out), seeds=[FILE, FILE.encode(), b"", "[x]"])


def test_dvb_channels_file_time_grows_with_it():
    block = FILE.split("\n\n")[0] + "\n\n"
    fz.linear(dvb_tuner.parse_channels,
              lambda n: "".join(block.replace("1010", str(i % 65535 + 1)) for i in range(n)), 200)
