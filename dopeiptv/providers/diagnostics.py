"""Plain-language diagnosis of why a stream won't play.

mpv only ever reports a generic "loading failed", which tells an end user
nothing. When playback gives up, probe the account (Xtream) and the stream URL
and turn the result into one human sentence the UI can show - no debug mode
required. Runs in a worker thread (it does blocking HTTP), so keep it
self-contained and never touch Qt here.
"""
from __future__ import annotations

import re
import time

from ..core._lazy_requests import requests

from ..core.log import log
from ..i18n import tr


def diagnose_stream(url: str, client=None) -> str:
    """Return one human sentence explaining why *url* wouldn't play. Checks the
    provider account first (expiry / connection limit / status), then probes
    the stream URL itself for an HTTP status. A DVB tuner's channel is
    said in its own words (core/dvb_tuner.py) - nothing to ask a server."""
    from ..core import dvb_tuner
    if dvb_tuner.is_tuner(url):
        return dvb_tuner.words(url)
    reason = _account_reason(client)
    if reason:
        return reason
    reason = box_reason(url, client)
    if reason:
        return reason
    return _probe_url(url)


def box_reason(url: str, client=None) -> str | None:
    """A box's channel the box cannot decrypt (no card, CI module or
    rights), told from the first packets of its stream - asked only of a
    client that can tell (an Enigma2 box) and only for its own streams."""
    check = getattr(client, "scrambled", None)
    if not callable(check) or not url:
        return None
    try:
        return tr("diag_scrambled") if check(url) is True else None
    except Exception as e:
        log.debug("encryption check failed: %s: %s", type(e).__name__, e)
        return None


def _account_reason(client) -> str | None:
    try:
        if client is None or not hasattr(client, "account_info"):
            return None
        info = (client.account_info() or {}).get("user_info") or {}
    except Exception:
        return None
    if not info:
        return None
    status = str(info.get("status") or "").strip().lower()
    if status and status != "active":
        return tr("diag_account_status", status=status.capitalize())
    exp = info.get("exp_date")
    try:
        if exp not in (None, "", "0", 0) and int(exp or 0) < time.time():
            return tr("diag_expired")
    except (TypeError, ValueError):
        pass
    try:
        active = int(info.get("active_cons") or 0)
        maxc = int(info.get("max_connections") or 0)
        if maxc > 0 and active >= maxc:
            return tr("diag_conn_limit", active=active, maxc=maxc)
    except (TypeError, ValueError):
        pass
    return None


# HTTP statuses that mean "this stream is definitively not going to play right
# now" (as opposed to a transient blip worth retrying) - so the UI can stop the
# silent-reconnect loop early and surface the reason immediately.
DEFINITIVE_CODES = (401, 403, 404, 407, 458)

#: What HTTP itself names - every status a server may answer with by the
#: book (RFC 9110 and its registry: 418 the one joke kept out). A provider
#: that says something else made it up to say no.
_NAMED = frozenset({
    100, 101, 102, 103,
    200, 201, 202, 203, 204, 205, 206, 207, 208, 226,
    300, 301, 302, 303, 304, 305, 307, 308,
    400, 401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413,
    414, 415, 416, 417, 421, 422, 423, 424, 425, 426, 428, 429, 431, 451,
    500, 501, 502, 503, 504, 505, 506, 507, 508, 510, 511})

#: The statuses a CDN in front of the server says itself (Cloudflare's
#: 520-530): the server behind it is down or slow, nobody turned anyone
#: away.
_CDN = range(520, 531)


def turned_away(code: object) -> bool:
    """Whether *code* is a provider's own way of saying no: a 4xx or 5xx
    status HTTP does not name (458, 512, 456...) and no CDN's - what Xtream
    panels answer an app, a VPN, a network or a country they block with,
    or an account they will not serve now."""
    if type(code) is not int or not 400 <= code <= 599:
        return False
    return code not in _NAMED and code not in _CDN


def definitive(code: object) -> bool:
    """Whether the stream's *code* ends the reconnect at once: one of
    DEFINITIVE_CODES, or a provider's own no (``turned_away``: 455, 512...)
    - asking again only hammers a provider that has said no, and can make
    its block on the account last longer."""
    return code in DEFINITIVE_CODES or turned_away(code)


def may_come_back(reason: str) -> bool:
    """Whether what *reason* says (diagnose_stream's sentence) may pass by
    itself: a server that does not answer, or is in trouble, or still counts
    a connection just ended. Never a no, an account that ended, or a stream
    that cannot be shown here."""
    if reason in (tr("diag_timeout"), tr("diag_unreachable"), tr("diag_generic"),
                  tr("diag_http_ok_no_play")):
        return True
    if any(reason == reason_for_code(c) for c in (429, 500, 502, 503, 504, *_CDN)):
        return True
    # "2 of 2 connections in use": the numbers are the account's.
    head, tail = tr("diag_conn_limit", active="\0", maxc="\0").split("\0")[::2]
    return bool(head or tail) and reason.startswith(head) and reason.endswith(tail)


def reason_for_code(code: int) -> str:
    """Map an HTTP status from the stream probe to a human sentence."""
    if code == 200:
        return tr("diag_http_ok_no_play")
    if code in (401, 403):
        return tr("diag_forbidden", code=code)
    if code == 404:
        return tr("diag_not_found")
    # 407 is what several panels return for a channel that exists but isn't
    # broadcasting yet (an upcoming/scheduled live event) - phrase it as
    # "not started" rather than the meaningless "HTTP 407".
    if code == 407:
        return tr("diag_not_started")
    # 458, 512 and friends are non-standard codes Xtream panels return to say
    # the stream is *blocked* - anti-VPN/re-stream, a connection limit, a
    # region or device block, or a player User-Agent not on their allow-list.
    if turned_away(code):
        return tr("diag_blocked", code=code)
    return tr("diag_http_error", code=code)


def stream_status(url: str) -> int | None:
    """The HTTP status the stream URL answers with, or None if it couldn't be
    reached. A short timeout so it can run in parallel with the reconnect loop
    without adding latency of its own."""
    return stream_check(url)[0]


def stream_check(url: str) -> tuple[int | None, bool]:
    """(the HTTP status *url* answers with - None when it could not be
    reached -, whether a 403 to dopeIPTV's own user agent let VLC's in:
    its server is sent VLC's from now on, core/agent_fallback.py, and the
    stream is worth starting again)."""
    headers = _headers_for(url)
    try:
        r = requests.get(url, stream=True, timeout=(4, 4), headers=headers)
        code = r.status_code
        try:
            r.close()
        except Exception:
            pass
    except Exception:
        return None, False
    return code, _agent_said(url, headers, code)


def _agent_said(url: str, headers: dict[str, str], code: object) -> bool:
    """What *code* says of the user agent *headers* asked with
    (core/agent_fallback.py): a 403 to the app's own has *url* asked once as
    VLC - True when it was let in -, a 2xx to VLC's on trial keeps it, a 403
    to it ends the trial. Never a user agent the playlist named."""
    from ..core import agent_fallback
    sent = headers.get("User-Agent", "")
    if code == 403 and sent == agent_fallback.DEFAULT:
        return agent_fallback.try_other(url, headers, get=requests.get)
    if code == 403:
        agent_fallback.refused(url, sent)
    elif isinstance(code, int) and 200 <= code < 300:
        agent_fallback.answered(url, sent)
    return False


#: How much of a stream that answers is read to tell why it does not play:
#: a manifest's protection, a transport stream's scrambled packets.
SNIFF_MAX = 256 * 1024
#: The DRM systems by the id a DASH manifest names them with
#: (ContentProtection's schemeIdUri, urn:uuid:...); the W3C's ClearKey is
#: left out - a playlist's keys open it.
DRM_IDS = {
    "edef8ba9-79d6-4ace-a3c8-27dcd51d21ed": "Widevine",
    "9a04f079-9840-4286-ab92-e65be0885f95": "PlayReady",
    "94ce86fb-07ff-4f43-adb8-93d2fa968ca2": "FairPlay",
    "3d5e6d35-9b9a-41e8-b843-dd3c6e72c42c": "WisePlay",
    "5e629af5-38da-4063-8977-97ffbd9902d4": "Marlin",
    "f239e769-efa3-4850-9c16-a903c6932efb": "Primetime",
}
#: HLS's KEYFORMAT for each DRM it names.
HLS_FORMATS = {
    "com.apple.streamingkeydelivery": "FairPlay",
    "com.microsoft.playready": "PlayReady",
    "urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed": "Widevine",
    "urn:uuid:9a04f079-9840-4286-ab92-e65be0885f95": "PlayReady",
}
_SCHEME = re.compile(r'schemeIdUri\s*=\s*["\']urn:uuid:([0-9a-fA-F-]{36})["\']')
_CENC = re.compile(r'urn:mpeg:dash:mp4protection:2011')
_KID = re.compile(r'default_KID\s*=\s*["\']([0-9a-fA-F-]{32,36})["\']')
_KEYFORMAT = re.compile(r'#EXT-X-(?:SESSION-)?KEY:[^\n]{0,2048}?KEYFORMAT="([^"\n]{1,200})"')


def manifest_drm(text: str) -> str:
    """The DRM a DASH or HLS manifest says its stream needs - "" for none
    the app cannot open (none at all, ClearKey, AES-128)."""
    for m in _SCHEME.finditer(text):
        name = DRM_IDS.get(m.group(1).lower())
        if name:
            return name
    for m in _KEYFORMAT.finditer(text):
        name = HLS_FORMATS.get(m.group(1).strip().lower())
        if name:
            return name
    return ""


def manifest_key_ids(text: str) -> list[str]:
    """The key ids a DASH manifest names (cenc:default_KID), lower-case hex."""
    out: list[str] = []
    for m in _KID.finditer(text):
        kid = m.group(1).replace("-", "").lower()
        if len(kid) == 32 and kid not in out:
            out.append(kid)
    return out


def body_reason(url: str, data: bytes) -> str | None:
    """Why a stream that answers does not play, told from its first bytes:
    a transport stream's picture scrambled, a manifest that needs a DRM the
    app cannot use, a ClearKey stream with no key or one that does not fit
    (what the playlist gave, core/stream_extras.py). None when they tell
    nothing."""
    from ..core import stream_extras, ts_scramble
    if ts_scramble.sync_offset(data) >= 0:
        return tr("diag_scrambled_stream") if ts_scramble.verdict(data) is True else None
    text = data.decode("utf-8", "replace")
    from ..core import media_check
    if media_check.web_page(data):
        return tr("diag_web_page")
    if "<MPD" in text and media_check.player_reads("dash") is False:
        return tr("diag_no_dash")
    keys = stream_extras.keys_for(url)
    extras = stream_extras.of(url)
    drm = manifest_drm(text)
    # A manifest that names another DRM beside ClearKey: the playlist's
    # word that it is ClearKey decides.
    if drm and not keys and not (extras is not None and extras.clearkey):
        return tr("diag_protected", drm=drm)
    if _CENC.search(text) or extras is not None and extras.clearkey:
        kids = manifest_key_ids(text)
        if not keys:
            return tr("diag_no_key") if kids or (extras is not None and extras.clearkey) else None
        if kids and stream_extras.missing_kids(keys, kids):
            return tr("diag_key_mismatch")
    return None


def _headers_for(url: str) -> dict[str, str]:
    """What the probe sends: what the playlist says the channel's server
    wants (core/stream_extras.py), the app's own user agent else - VLC's
    for a server that let it in where it refused the app's
    (core/agent_fallback.py)."""
    from ..core import agent_fallback, stream_extras
    extras = stream_extras.of(url, use=True)
    hdrs = extras.header_dict() if extras is not None else {}
    return {"User-Agent": agent_fallback.agent(url), **hdrs}


def _probe_url(url: str) -> str:
    headers = _headers_for(url)
    try:
        r = requests.get(url, stream=True, timeout=(8, 8), headers=headers)
        code = r.status_code
        data = b""
        if code == 200:
            try:
                for chunk in r.iter_content(16384):
                    data += chunk
                    if len(data) >= SNIFF_MAX:
                        break
            except Exception:
                pass
        try:
            r.close()
        except Exception:
            pass
    except requests.Timeout:
        return tr("diag_timeout")
    except requests.exceptions.SSLError:
        # Its certificate does not check out (expired, self-signed, made
        # for another name): the player, which checks an internet stream's
        # as this request does, played nothing (core/nerd.checks_certificate).
        return tr("diag_certificate")
    except requests.ConnectionError:
        return tr("diag_unreachable")
    except Exception as e:
        log.debug("stream probe failed: %s: %s", type(e).__name__, e)
        return tr("diag_generic")
    log.info("stream probe: HTTP %s", code)
    # Refused as dopeIPTV: asked once as VLC. Let in, the window plays it
    # again (it looks whether the server was learnt meanwhile).
    _agent_said(url, headers, code)
    if data:
        why = body_reason(url, data[:SNIFF_MAX])
        if why:
            return why
    return reason_for_code(code)


def account_reason(client) -> str | None:
    """Why the account itself would stop a stream - expired, disabled, or
    every connection in use - or None when it says nothing of the kind."""
    return _account_reason(client)
