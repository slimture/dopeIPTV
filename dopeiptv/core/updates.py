"""Check for a newer dopeIPTV release. No Qt - safe on a worker thread;
the UI marshals the result back itself.

A release is asked of dopeiptv.org first (``releases.json``, written once
every file of the release is mirrored there), and its files are fetched
through the site's download link, under a user agent naming the app and
its version: the site counts updates made from the app apart from
downloads in a browser. GitHub answers when the site does not.

Two channels. Stable follows the releases. Nightly also takes the test
builds made from every change on the testing branch - asked of the
site's unlinked ``nightly.json`` too, and fetched through it, though the
files stay on GitHub: pre-releases tagged ``nightly-<version>``, where the version is the
release's with the build's number after it (1.4.0.123) - newer than 1.4.0,
older than 1.4.1 - so the comparison, the AppImage's name and its
self-check work as for a release.
"""

from __future__ import annotations

import platform
import re
import sys
from typing import Any
from urllib.parse import quote

from .. import VERSION
from . import build_check, usage_count
from ._lazy_requests import requests
from .log import log

GITHUB_REPO = "slimture/dopeIPTV"
SITE = "https://dopeiptv.org"
CHANNELS = ("stable", "nightly")
NIGHTLY_PREFIX = "nightly-"


def user_agent() -> str:
    """``dopeIPTV/1.4.4 (Windows; AMD64)``: what the app is, which version
    it runs and on what - all the app itself tells of an update check or
    an update, and how the site tells them from a browser. What any
    connection shows besides (the address it comes from, when, what it
    asks for) the site's privacy policy says how long it keeps."""
    return f"dopeIPTV/{VERSION} ({platform.system() or sys.platform}; {platform.machine() or '?'})"


def _headers() -> dict:
    return {"Accept": "application/vnd.github+json", "User-Agent": user_agent()}


def site_headers(url: str = SITE) -> dict:
    """A request's headers: the user agent, and to dopeiptv.org which kind
    of build asks (core/build_check.py) - the site serves no modified one."""
    out = {"User-Agent": user_agent()}
    if is_site(url):
        out.update(build_check.headers())
    return out


def is_site(url: str) -> bool:
    """Whether *url* is dopeiptv.org's."""
    from urllib.parse import urlsplit
    host = (urlsplit(str(url or "")).hostname or "").lower()
    return host == "dopeiptv.org" or host.endswith(".dopeiptv.org")


def _release(d: dict, nightly: bool = False) -> dict:
    tag = d.get("tag_name", "") or ""
    if nightly:
        tag = "v" + tag[len(NIGHTLY_PREFIX):]
    return {
        "tag": tag,
        "name": d.get("name", "") or "",
        "body": d.get("body", "") or "",
        "url": d.get("html_url", "") or "",
        "nightly": nightly,
        "assets": [
            {"name": a.get("name", "") or "",
             "url": a.get("browser_download_url", "") or "",
             "size": int(a.get("size") or 0),
             "digest": a.get("digest", "") or ""}
            for a in (d.get("assets") or []) if isinstance(a, dict)],
    }


def _from_site(d: dict, nightly: bool = False) -> dict:
    """dopeiptv.org's ``releases.json`` (or ``nightly.json``) in the shape
    of :func:`_release`; each file fetched through ``/dl.php``, which counts
    it (and sends a test build's on to GitHub)."""
    version = str(d.get("version") or "").strip().lstrip("vV")
    if not re.fullmatch(r"\d+(\.\d+)+", version):
        raise ValueError(f"releases.json names no version ({version!r})")
    assets = []
    for a in d.get("assets") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        name = str(a["name"])
        sha = str(a.get("sha256") or "")
        assets.append({
            "name": name,
            "url": f"{SITE}/dl.php?f={quote(name)}",
            "size": int(a.get("size") or 0),
            "digest": f"sha256:{sha.lower()}" if re.fullmatch(r"[0-9a-fA-F]{64}", sha) else ""})
    # The release's checksum list and its signature by dopeIPTV's key, as
    # GitHub has them (sync-releases.sh): selfupdate.signed_asset checks them.
    return {"tag": "v" + version, "name": f"dopeIPTV {version}",
            "body": str(d.get("notes") or ""), "url": str(d.get("html_url") or ""),
            "nightly": nightly, "assets": assets,
            "sums": str(d.get("sha256sums") or ""), "sums_sig": str(d.get("sha256sums_sig") or "")}


def _site_get(name: str, count: usage_count.Count | None = None) -> Any:
    """dopeiptv.org's *name*: https to the site itself (build_check.secure)
    and no redirect followed - one is an error, and GitHub is asked. With
    *count*, its words go along (core/usage_count.py: which periods this is
    the first check of, never an id) and it is marked answered once the
    site sent any answer - the site has seen the request then."""
    url = f"{SITE}/{name}"
    if not build_check.secure(url):
        raise ValueError(f"{name}: not dopeiptv.org over https")
    headers = site_headers(url)
    if count is not None and count.header:
        headers[usage_count.HEADER] = count.header
    r = requests.get(url, headers=headers, timeout=15, allow_redirects=False)
    if count is not None:
        count.answered = True
    if getattr(r, "is_redirect", False):
        raise ValueError(f"{name}: dopeiptv.org sent it elsewhere")
    r.raise_for_status()
    return r


def _github_get(url: str, **kw: Any) -> Any:
    """GitHub's *url*, its redirects followed by hand, each https
    (selfupdate._get_https) - a moved repository's too."""
    from .selfupdate import _get_https
    r = _get_https(url, headers=lambda _url: _headers(), get=requests.get, timeout=15, **kw)
    r.raise_for_status()
    return r


def fetch_site_release(count: usage_count.Count | None = None) -> dict:
    """The release dopeiptv.org offers. Raises on network/HTTP error, and
    when it names a test build: those are signed with the same key, so only
    the version keeps one off Releases (GitHub is asked then). *count*: the
    automatic check's words (core/usage_count.py), to this request alone."""
    r = _site_get("releases.json", count)
    rel = _from_site(r.json() or {})
    if is_nightly(rel["tag"]):
        raise ValueError(f"releases.json names a test build ({rel['tag']}), not a release")
    return rel


def fetch_github_release(repo: str = GITHUB_REPO) -> dict:
    """The newest published release on GitHub. Raises on network/HTTP
    error."""
    r = _github_get(f"https://api.github.com/repos/{repo}/releases/latest")
    return _release(r.json() or {})


def fetch_latest_release(repo: str = GITHUB_REPO, count: usage_count.Count | None = None) -> dict:
    """Return the newest published release as
    ``{"tag", "name", "body", "url", "nightly", "assets"}``, each asset as
    ``{"name", "url", "size", "digest"}`` (digest ``sha256:<hex>``, absent
    on old releases): dopeiptv.org's, or GitHub's when the site cannot be
    asked. Pre-releases - the nightly builds - never come back from this.
    Raises on network/HTTP error. *count* goes to dopeiptv.org alone, never
    to GitHub."""
    try:
        return fetch_site_release(count)
    except Exception as e:
        log.info("update: dopeiptv.org did not answer (%s); asking GitHub", e)
    return fetch_github_release(repo)


def fetch_site_nightly() -> dict:
    """The test build dopeiptv.org knows of (its unlinked ``nightly.json``).
    Raises on network/HTTP error, and when the site has none - GitHub is
    asked then, so a site not yet writing the file loses no test build."""
    r = _site_get("nightly.json")
    rel = _from_site(r.json() or {}, nightly=True)
    if not is_nightly(rel["tag"]):
        raise ValueError(f"nightly.json names no test build ({rel['tag']})")
    return rel


def fetch_latest_nightly(repo: str = GITHUB_REPO) -> dict | None:
    """The newest nightly build, with its tag as a version tag ("v1.4.0.123");
    None when there is none: dopeiptv.org's, or GitHub's when the site
    cannot be asked. Raises on network/HTTP error."""
    try:
        return fetch_site_nightly()
    except Exception as e:
        log.info("update: dopeiptv.org did not answer for test builds (%s); asking GitHub", e)
    return fetch_github_nightly(repo)


def fetch_github_nightly(repo: str = GITHUB_REPO) -> dict | None:
    """The newest nightly build on GitHub. Raises on network/HTTP error."""
    r = _github_get(f"https://api.github.com/repos/{repo}/releases", params={"per_page": 30})
    best: dict | None = None
    for d in r.json() or []:
        if not isinstance(d, dict) or d.get("draft") \
                or not d.get("prerelease"):
            continue
        if not str(d.get("tag_name") or "").startswith(NIGHTLY_PREFIX):
            continue
        rel = _release(d, nightly=True)
        if best is None or is_newer(rel["tag"], best["tag"]):
            best = rel
    return best


def fetch_update(repo: str = GITHUB_REPO, channel: str = "stable",
                 count: usage_count.Count | None = None) -> dict:
    """What *channel* offers: the newest release - or, on nightly, the
    newest nightly build when that is newer still. A modified build asks
    nobody (build_check.NotOfficial): updates come from the official app.
    *count*: the automatic check's words, on releases.json alone (once a
    check, whatever the channel)."""
    build_check.refuse("updates")
    stable = fetch_latest_release(repo, count)
    if channel != "nightly":
        if is_nightly(stable.get("tag", "")):
            # Releases never install a test build (and a Mac's would skip
            # the notarisation check), whoever names one.
            raise ValueError(f"the release named is a test build ({stable.get('tag')})")
        return stable
    try:
        nightly = fetch_latest_nightly(repo)
    except Exception:
        nightly = None
    if nightly is not None and is_newer(nightly["tag"], stable.get("tag", "")):
        return nightly
    return stable


def _parse(version: str) -> tuple[int, ...]:
    """Turn '0.5.0' / 'v0.5.0' into (0, 5, 0) for comparison; non-numeric
    parts count as 0 so odd tags never crash the compare. A nightly's fourth
    part sorts it after its release and before the next."""
    out: list[int] = []
    for part in version.lstrip("vV").strip().split("."):
        digits = "".join(ch for ch in part if ch.isdecimal())[:18]
        out.append(int(digits) if digits else 0)
    return tuple(out)


def is_newer(latest_tag: str, current: str) -> bool:
    """True when *latest_tag* is a strictly newer version than *current*."""
    return _parse(latest_tag) > _parse(current)


def same_release(a: str, b: str) -> bool:
    """Whether *a* and *b* are the same release (a test build counts as the
    release it carries the number of: 1.4.2.7 and v1.4.2)."""
    return _parse(a)[:3] == _parse(b)[:3]


def is_nightly(version: str) -> bool:
    """A test build's version has a fourth part: 1.4.0.123."""
    return len(_parse(version)) > 3


#: The test build the person left for Releases (Settings > General >
#: Update channel), as the window found it: the version running then
#: (``leave_nightly``). The one exception to "strictly newer" holds only
#: while that very build runs.
_LEFT = [""]


def leave_nightly(version: str) -> None:
    """The window says the person switched from Test builds to Releases
    while *version* ran (a test build's), or "" for no such switch."""
    _LEFT[0] = str(version or "").strip().lstrip("vV")


def left_nightly(current: str) -> bool:
    """Whether the person left Test builds for Releases while *current*, a
    test build, runs (leave_nightly)."""
    bare = str(current or "").strip().lstrip("vV")
    return bool(_LEFT[0]) and _LEFT[0] == bare and is_nightly(bare)


def offered(latest_tag: str, current: str, channel: str = "stable",
            left: bool | None = None) -> bool:
    """Whether *latest_tag* is an update for *current* on *channel*: it is
    strictly newer - monotonic, whoever offers it and on either channel.

    One exception, explicit: the person left Test builds for Releases while
    this test build runs (*left*; None asks left_nightly) - then the release
    the build carries the number of is offered too, 1.4.0 over 1.4.0.12,
    which sorts above it, so the channel means releases again. Never as an
    offer made by itself: a test build on Releases that was never switched
    there waits for the next release."""
    if not latest_tag:
        return False
    if is_newer(latest_tag, current):
        return True
    if left is None:
        left = left_nightly(current)
    return (channel != "nightly" and left and is_nightly(current) and not is_nightly(latest_tag)
            and _parse(latest_tag)[:3] == _parse(current)[:3])
