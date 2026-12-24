"""The addresses a person pastes or drops: an Xtream panel's link, a portal's
with its MAC, a playlist's, a playlist file - read into what a source needs.

Nothing is fetched here, and nothing here is trusted: the text is from
outside, its length bounded (PASTE_MAX).
"""

from __future__ import annotations

import re

#: The pages of an Xtream panel a provider's link names (parse_xtream_url).
_XTREAM_ENDPOINTS = frozenset(("get.php", "player_api.php", "panel_api.php", "xmltv.php"))


def parse_xtream_url(text: str) -> tuple[str, str, str] | None:
    """Pull ``(server, username, password)`` out of a pasted Xtream link.

    Many providers hand out a single ready-made URL rather than three separate
    fields, e.g. ``http://host:port/get.php?username=U&password=P&type=m3u_plus``
    or the API form ``http://host:port/player_api.php?username=U&password=P``.
    Some instead give a direct stream path ``http://host:port/live/U/P/1.ts``
    (or ``/U/P/1.ts``). This teases the three parts out of any of those so the
    onboarding/playlist form can be filled from a single paste, while manual
    server/username/password entry keeps working untouched.

    ``server`` is normalised to ``scheme://host[:port]`` (no trailing path or
    query) - with the path a panel sits under kept when the link names its
    get.php there (``http://host/iptv/get.php?...``: ``http://host/iptv``).
    Returns ``None`` when *text* isn't a URL carrying credentials, so
    the caller can leave a plain hostname or a half-typed value alone.
    """
    from urllib.parse import parse_qs, urlparse

    s = (text or "").strip()
    if not s or "://" not in s:
        return None
    try:
        u = urlparse(s)
    except ValueError:
        return None
    if not u.scheme or not u.netloc:
        return None
    server = f"{u.scheme}://{u.netloc}"

    # Preferred form: credentials in the query string (get.php / player_api.php
    # and most panel exports). parse_qs lower-cases nothing, so accept the exact
    # Xtream keys.
    q = parse_qs(u.query)
    user = (q.get("username") or [""])[0].strip()
    pw = (q.get("password") or [""])[0].strip()
    if user and pw:
        # A panel under a path of its own (http://host/iptv/get.php?...):
        # its API is beside get.php there, not at the host's root.
        head, _, leaf = u.path.rpartition("/")
        if leaf.lower() in _XTREAM_ENDPOINTS and head.strip("/"):
            server += "/" + head.strip("/")
        return server, user, pw

    # Fallback: path-based stream URLs embed the credentials as the first two
    # path segments — /live/USER/PASS/ID.ext, /movie/..., /series/..., the
    # timeshift form /timeshift/USER/PASS/DURATION/START/ID.ext, or the bare
    # /USER/PASS/ID. What makes it a STREAM url is the numeric stream id at
    # the end; without one, any two-segment path read as credentials - an M3U
    # served at http://host:9191/output/m3u (Dispatcharr and friends) became
    # Xtream user "output", password "m3u", and the form flipped to Xtream
    # the moment the link was pasted (issue #17). A path ending in
    # .m3u/.m3u8 is a plain playlist, not an Xtream stream.
    if u.path.lower().endswith((".m3u", ".m3u8")):
        return None
    parts = [p for p in u.path.split("/") if p]
    if parts and parts[0] in ("live", "movie", "series", "timeshift"):
        parts = parts[1:]
    if (len(parts) >= 3 and parts[0] and parts[1]
            and re.fullmatch(r"\d+(\.[A-Za-z0-9]{1,5})?", parts[-1])):
        # As the panel wrote them into its address: a login with a space or
        # an "@" in it comes percent-encoded (pa%20ss is "pa ss").
        from urllib.parse import unquote
        return server, unquote(parts[0]), unquote(parts[1])
    return None


PLAYLIST_FILE_EXTS = (".m3u", ".m3u8")


def dropped_playlist(sources: list[str]) -> tuple[str, str, str, str] | None:
    """What a drop on the window adds as a playlist, if anything.

    *sources* are the dropped local paths and link addresses. A local
    .m3u/.m3u8 file is an M3U playlist; a link is classified exactly like a
    pasted one (see detect_provider_link). Returns the first that
    qualifies, as ``(kind, server, username, password)``."""
    for src in sources:
        s = (src or "").strip()
        if not s:
            continue
        if "://" not in s:
            if s.lower().endswith(PLAYLIST_FILE_EXTS):
                return ("m3u", s, "", "")
            continue
        if s.lower().startswith(("http://", "https://")):
            found = detect_provider_link(s)
            if found is not None:
                return found
    return None


def detect_provider_link(text: str) -> tuple[str, str, str, str] | None:
    """Classify a pasted provider link for the onboarding/playlist form.

    Returns ``(kind, server, username, password)`` where *kind* is:

    * ``"xtream"`` — the link carried credentials (``get.php`` / ``player_api``
      / a direct stream URL). Xtream is always preferred over M3U because the
      API also serves movies, series and EPG, so even a ``get.php`` *M3U*
      export URL configures an Xtream provider (same host/user/pass drive
      ``player_api.php``). ``username``/``password`` are filled.
    * ``"m3u"`` — a plain playlist URL with no credentials (path ends in
      ``.m3u``/``.m3u8`` or a ``type=m3u`` query). ``username``/``password``
      are empty.
    * ``"stalker"`` — a Stalker / Ministra portal's address (``/c/``,
      ``/stalker_portal/...``, ``portal.php``, ``server/load.php``, from the
      server's root), also within a paste that says more ("Portal: ... MAC:
      ..."); with a MAC in the paste, the server's bare address too, or a
      folder of its own before those (``/portal/c/``). The MAC that came
      with it is ``mac_in``'s to find. ``username``/``password`` are empty.

    Returns ``None`` when *text* isn't a recognisable link (a bare hostname or
    half-typed value), so manually typed server/username/password entry is
    never disturbed.
    """
    s = (text or "").strip()
    local = _playlist_file(s)
    if local:
        return "m3u", local, "", ""
    if "://" not in s:
        return None
    got = _detect_provider_link_once(s)
    if got is not None and _sane_link_netloc(got[1]):
        return got
    portal = _portal_link(s)
    if portal:
        return "stalker", portal, "", ""
    # Pasting a link into a server field that already held text concatenates
    # the old content and the link ("http://old-hosthttp://real-host/get.php?
    # ...", or "my creds: http://real-host/..."), which either "parses" into a
    # garbage host or not at all. The pasted link is the LAST url-shaped run
    # in the text - retry from there (unless that IS the whole text, already
    # tried above), so the paste still auto-fills and the clean server
    # replaces the garbage.
    starts = [m.start() for m in re.finditer(r"https?://", s, re.IGNORECASE)]
    if starts and starts[-1] > 0:
        got = _detect_provider_link_once(s[starts[-1]:])
        if got is not None and _sane_link_netloc(got[1]):
            return got
    return None


def _playlist_file(s: str) -> str:
    """*s* when it names a playlist file on this computer - a path from its
    root (``/home/me/tv.m3u``, ``C:\\Lists\\tv.m3u8``) or a ``file:``
    address of one - else ""."""
    low = s.lower()
    if not low.endswith(PLAYLIST_FILE_EXTS) or "\n" in s:
        return ""
    if low.startswith("file:"):
        return s
    if s.startswith("/") or re.match(r"[A-Za-z]:[\\/]", s) or s.startswith("\\\\"):
        return s
    return ""


def _detect_provider_link_once(s: str) -> tuple[str, str, str, str] | None:
    """One classification pass over exactly the given text (no substring
    rescue) - see detect_provider_link for the semantics."""
    parsed = parse_xtream_url(s)
    if parsed:
        return ("xtream", *parsed)
    from urllib.parse import urlparse

    try:
        u = urlparse(s)
    except ValueError:
        return None
    if u.scheme and u.netloc and (
            u.path.lower().endswith((".m3u", ".m3u8"))
            or "type=m3u" in u.query.lower()):
        return "m3u", s, "", ""
    return None


#: How much of a paste the link and MAC are looked for in: a provider's
#: message, not a book.
PASTE_MAX = 4096
_LINK_RUN = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_LINK_START = re.compile(r"https?://", re.IGNORECASE)
# A portal's address as a box opens it (/c/, /c/index.html), its root under
# /stalker_portal or the API's own endpoint - providers hand out each. From
# the server's root alone: any address may end in "/c".
_PORTAL_PATH = re.compile(
    r"(?:/stalker_portal)?(?:/c(?:/index\.html?)?|/portal\.php|/server/load\.php)/?"
    r"|/stalker_portal/?", re.IGNORECASE)
_MAC_RUN = re.compile(
    r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])")
# With a MAC written beside it an address is a portal's from any folder:
# only a box's portal comes with one. The server's bare address too - what
# many providers send ("Portal: http://host:8080  MAC: 00:1A:79:...").
_PORTAL_TAILS = ("/c", "/c/index.html", "/c/index.htm", "/portal.php",
                 "/server/load.php", "/stalker_portal")


def _portal_link(text: str) -> str:
    """The last Stalker portal address in *text* (a whole paste: "Portal:
    http://host:8080/c/ MAC: 00:1A:79:..."), else "". With a MAC in *text*
    the server's bare address is one too, and a portal's under a folder of
    its own (``_PORTAL_TAILS``); without, only from the server's root
    (``_PORTAL_PATH``) - a bare address may be any server's. An address with
    a login in its query is Xtream's, never a portal's."""
    from urllib.parse import parse_qs, urlparse

    with_mac = bool(mac_in(text))
    found = ""
    for run in _LINK_RUN.finditer(text[:PASTE_MAX]):
        link = run.group()
        # Pasted onto what the field held ("http://oldhttp://portal/c/"):
        # the last address in the run is the one meant.
        starts = [m.start() for m in _LINK_START.finditer(link)]
        link = link[starts[-1]:].rstrip(".,;:!?)]}")
        try:
            u = urlparse(link)
        except ValueError:
            continue
        if not (u.netloc and _sane_link_netloc(link) and _portal_path(u.path, with_mac)):
            continue
        q = parse_qs(u.query)
        if q.get("username") or q.get("password"):
            continue
        found = link
    return found


def _portal_path(path: str, with_mac: bool) -> bool:
    """Whether *path* is a portal's: from the server's root, or - a MAC
    beside the address - the server's bare address or any folder's."""
    if _PORTAL_PATH.fullmatch(path):
        return True
    if not with_mac:
        return False
    tail = path.rstrip("/").lower()
    return not tail or tail.endswith(_PORTAL_TAILS)


def mac_in(text: str) -> str:
    """The first MAC address written in *text* - six pairs of hex digits
    between colons or dashes, as a provider sends a portal's - as
    00:1A:79:12:34:56, else "". A run of bare hex is no MAC here: a token
    looks the same."""
    m = _MAC_RUN.search((text or "")[:PASTE_MAX])
    if not m:
        return ""
    digits = re.sub(r"[^0-9A-Fa-f]", "", m.group())
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2)).upper()


def _sane_link_netloc(url: str) -> bool:
    """False for the host artifact of a paste-into-prefilled-field concat: a
    netloc with a second scheme inside ("old-server:1234http:") is never a
    real host, so the caller should retry from the last url start instead."""
    from urllib.parse import urlparse

    try:
        n = urlparse(url).netloc.lower()
    except ValueError:
        return False
    return bool(n) and "http:" not in n and "https:" not in n
