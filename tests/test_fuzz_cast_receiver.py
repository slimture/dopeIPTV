"""Fuzzing what cast to this computer reads from a device at home
(core/cast_receiver.py, tests/fuzz_util.py): a SOAP request - an action
and its arguments, bounded, or a Fault -, an SSDP search, a device's name
from its headers, a seek's target, and the devices let in as the settings
keep them."""
from __future__ import annotations

import random

from dopeiptv.core import cast_receiver as cr
from tests import fuzz_util as fz

AVT = "urn:schemas-upnp-org:service:AVTransport:1"


def _soap(action: str, service: str = AVT, **args: str) -> bytes:
    inner = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    return (f'<?xml version="1.0" encoding="utf-8"?><s:Envelope '
            f'xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
            f'<u:{action} xmlns:u="{service}">{inner}</u:{action}></s:Body></s:Envelope>').encode()


BODIES = [_soap("SetAVTransportURI", InstanceID="0", CurrentURI="http://192.168.1.5/a.mp4",
                CurrentURIMetaData="&lt;DIDL-Lite&gt;&lt;item/&gt;&lt;/DIDL-Lite&gt;"),
          _soap("Play", InstanceID="0", Speed="1"), _soap("Seek", InstanceID="0", Unit="REL_TIME",
                                                           Target="0:01:30"),
          _soap("SetVolume", "urn:schemas-upnp-org:service:RenderingControl:1", InstanceID="0",
                Channel="Master", DesiredVolume="40")]
VOCAB = ["Envelope", "Body", "Play", "SetAVTransportURI", "CurrentURI", "InstanceID", "Seek",
         "Target", "s:", "u:", "xmlns", "http://192.168.1.5/a.mp4", "file:///etc/passwd"]
SEARCHES = [b'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
            b"MX: 2\r\nST: ssdp:all\r\nUSER-AGENT: Android/13 UPnP/1.0 BubbleUPnP/4\r\n\r\n",
            b'M-SEARCH * HTTP/1.1\nMAN: ssdp:discover\nST: urn:schemas-upnp-org:device:'
            b"MediaRenderer:1\n\n"]
TIMES = ["0:01:30", "12:00:00.500", "+0:00:01", "99:59:59", "0:60:00", ":::", "1:2:3"]
ALLOWED = ['[{"address": "192.168.1.20", "name": "Phone"}]', '[{"address": "fd00::5"}]']


def test_fuzz_soap():
    """Any body: an action of the service with its arguments - each within
    its size - or a Fault; never anything else."""
    services = list(cr.SERVICES)

    def make(rng: random.Random) -> tuple[bytes, str, str]:
        body = rng.choice(BODIES)
        body = fz.mutate_xml(rng, body, VOCAB) if rng.random() < 0.6 else \
            fz.mutate_bytes(rng, body, tokens=[b"<", b">", b"&", b"xmlns"], others=BODIES)
        header = fz.mutate_text(rng, f'"{AVT}#Play"', tokens=["#", '"'])
        return body, header, rng.choice(services)

    def run(data: tuple[bytes, str, str]) -> tuple[str, dict[str, str]]:
        return cr.read_soap(*data)

    def check(data: tuple[bytes, str, str], out: tuple[str, dict[str, str]]) -> str | None:
        action, args = out
        if action not in cr.ACTIONS[data[2]] or len(args) > cr.ARGS_MAX:
            return f"not an action of {data[2]}: {action!r} {len(args)}"
        if any(len(v) > cr.META_MAX for v in args.values()):
            return "an argument past its size"
        return None
    fz.fuzz("cast-rx-soap", run, make, allowed=(cr.Fault,), check=check,
            seeds=[(b, "", "AVTransport") for b in BODIES] + [(b"", "", "ConnectionManager")])
    fz.linear(lambda b: _try(cr.read_soap, b, "", "AVTransport"),
              lambda n: _soap("Play", InstanceID="0" * n), 2000)


def _try(fn, *args):
    try:
        return fn(*args)
    except cr.Fault:
        return None


def test_fuzz_renderer():
    """Any arguments to any action, from any device: an answer or a Fault,
    the play handed on only for the address the device set."""
    played: list[str] = []
    r = cr.Renderer(lambda who, name, uri: played.append(uri), lambda *a: None,
                    lambda uri: "" if uri.startswith("http") else "no")

    def make(rng: random.Random) -> tuple[str, str, dict[str, str], str]:
        service = rng.choice(list(cr.ACTIONS))
        action = rng.choice(list(cr.ACTIONS[service]))
        names = cr.ACTIONS[service][action][0]
        args = {n: fz.mutate_text(rng, rng.choice(["0", "1", "REL_TIME", "0:00:10",
                                                   "http://192.168.1.5/a"]))
                for n in names if rng.random() < 0.9}
        return service, action, args, rng.choice(["192.168.1.20", "192.168.1.30"])

    def run(data: tuple[str, str, dict[str, str], str]) -> dict[str, str]:
        service, action, args, who = data
        out = r.control(service, action, args, who)
        if r.asking:
            r.answered(r.asking, r.uri, False)
        return out

    def check(_data: object, out: dict[str, str]) -> str | None:
        if not isinstance(out, dict) or any(not isinstance(v, str) for v in out.values()):
            return f"not an answer: {out!r}"
        if any(not u.startswith("http") for u in played):
            return "played what was refused"
        return None
    fz.fuzz("cast-rx-renderer", run, make, allowed=(cr.Fault,), check=check)


def test_fuzz_msearch():
    """Any datagram: a search's ST and user agent, each one printable line
    of their size - or None; never an exception."""
    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, rng.choice(SEARCHES), tokens=[b"\r\n", b":", b"ST", b"MAN"],
                               others=SEARCHES)

    def check(_data: bytes, out: object) -> str | None:
        if out is None:
            return None
        st, agent = out  # type: ignore[misc]
        if not st or len(st) > cr.ST_MAX or not st.isprintable() or len(agent) > cr.ST_MAX:
            return f"not a search: {out!r}"
        return None
    fz.fuzz("cast-rx-msearch", cr.read_msearch, make, check=check, seeds=SEARCHES + [b""])
    fz.linear(cr.read_msearch, lambda n: b"M-SEARCH * HTTP/1.1\r\n" + b"a" * n, 400)


def test_fuzz_device_name():
    """Any headers: one line of DEVICE_NAME_MAX at most, nothing invisible."""
    def make(rng: random.Random) -> dict[str, str]:
        return {k: fz.mutate_text(rng, v) for k, v in (
            ("FriendlyName.DLNA.ORG", "Anna's phone"),
            ("X-AV-Client-Info", 'av=5.0; cn="Samsung"; mn="Galaxy"'),
            ("User-Agent", "Dalvik/2.1.0 (Linux; U; Android 13) BubbleUPnP/4.0")) if rng.random() < 0.7}

    def check(_data: object, out: str) -> str | None:
        if len(out) > cr.DEVICE_NAME_MAX or any(not c.isprintable() for c in out):
            return f"not a plain name: {out!r}"
        return None
    fz.fuzz("cast-rx-device-name", cr.device_name, make, check=check, seeds=[{}])
    fz.linear(cr.device_name, lambda n: {"User-Agent": "(" * n}, 60)


def test_fuzz_time_and_allowed():
    def time_make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice(TIMES), tokens=[":", ".", "+"], others=TIMES)

    fz.fuzz("cast-rx-time", cr.parse_time, time_make, allowed=(cr.Fault,), seeds=TIMES,
            check=lambda _d, out: None if 0 <= out < 4e9 else f"out of range: {out}")

    def allowed_make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice(ALLOWED), tokens=['"', "{", "[", ","],
                              others=ALLOWED) if rng.random() < 0.7 else fz.deep_json(rng)

    def check(_d: object, out: list[cr.Device]) -> str | None:
        if len(out) > cr.ALLOWED_MAX or any(len(d.name) > cr.DEVICE_NAME_MAX for d in out):
            return f"too much: {out!r}"
        return None
    fz.fuzz("cast-rx-allowed", cr.read_allowed, allowed_make, check=check, seeds=ALLOWED + [None])
