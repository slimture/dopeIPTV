"""Trakt.tv integration: device-code auth, scrobbling, watchlist/history."""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from ..core._lazy_requests import requests
from ..core.log import log
from ..core.stores import KeptValues
from ..i18n import LocalizedError
from PyQt6.QtCore import QSettings

API = "https://api.trakt.tv"
# Every OAuth request - the sign-in page, device codes, the code exchange and
# token refresh - goes to this host since Trakt moved its sign-in in 2026.
# The old https://trakt.tv/oauth/authorize lost the request's parameters on
# the way to the new page, so sign-in ended at "invalid_client: client_id is
# required" (developer.trakt.tv, "Authorize Application").
AUTH = "https://auth.trakt.tv"
API_VERSION = "2"

# Loopback redirect for the browser (authorization-code) sign-in. The port is
# fixed so it can be registered as the Trakt app's redirect URI; the callback
# is served by a one-shot local HTTP server (see providers/oauth_loopback.py).
OAUTH_PORT = 41794
REDIRECT_URI = f"http://127.0.0.1:{OAUTH_PORT}/callback"
# A Trakt app every account can sign in to ("Production") may only redirect
# to an https:// address, so the bundled app's sign-in comes back through this
# address on the project's site, where nginx hands the answer straight on to
# REDIRECT_URI above (website branch: deploy/content-iptv.dope.rs.conf).
# Somebody's own app ("Development": its owner signs in) can use the
# loopback address itself.
WEB_REDIRECT_URI = "https://dopeiptv.org/trakt/callback"
# The device-code sign-in has no redirect; Trakt's out-of-band URI stands in.
OOB_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
# Where the device-code sign-in sends the user when Trakt does not say.
ACTIVATE_URL = "https://trakt.tv/activate"
# Refresh this long before the access token runs out.
REFRESH_MARGIN = 600
# After a failed refresh, wait this long before trying again.
REFRESH_BACKOFF = 300
#: A list is read a page at a time: this many rows asked for in each. The
#: answer's X-Pagination-Page-Count says how many pages there are, by the
#: limit Trakt took; without it the answer is the whole list.
PAGE_ROWS = 100
#: More pages than this (50,000 titles) are not read.
MAX_PAGES = 500
#: The sign-in and what belongs to the account (its favorites list), kept
#: in memory by the client (KeptValues).
TOKEN_KEYS = ("trakt_access_token", "trakt_refresh_token", "trakt_expires_at",
              "trakt_fav_list_slug")
#: The sign-in itself: what a renewal starts from and changes.
SIGN_IN_KEYS = TOKEN_KEYS[:3]

# dopeIPTV's own registered Trakt application, bundled so users get a true
# one-click "Sign in with Trakt" with zero setup. A user who prefers their own
# API app can still override it in Settings (it takes precedence). It has no
# client secret: Trakt issues none since October 2026, and the sign-in proves
# itself with PKCE instead. The app the client id before this one belonged to
# is gone - Trakt answered every sign-in with 401 / "invalid_client".
DEFAULT_CLIENT_ID = "qc-GpnDzfqAgE4ibBEkeliJrTd6E3l3GfrEPXRLr5eM"


class TraktAuthError(LocalizedError):
    """Raised when Trakt authentication fails, times out, or is declined -
    with a string key, or with Trakt's own words."""


def new_pkce_pair() -> tuple[str, str]:
    """A fresh PKCE (verifier, S256 challenge) for one sign-in.

    The verifier is 64 characters from the RFC 7636 alphabet (token_urlsafe
    uses A-Z a-z 0-9 - _), the challenge the base64url SHA-256 of it without
    padding - the only method Trakt accepts."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _titled(entry: Any, node: str) -> tuple[int | None, str]:
    """(TMDB id, "Title (year)") of a row's *node* ("movie", "show") - no
    id for a title Trakt has none for. ValueError for a row that is not
    made as one, so which title it is for is not known."""
    x = entry.get(node) if isinstance(entry, dict) else None
    ids = x.get("ids") if isinstance(x, dict) else None
    if not isinstance(x, dict) or not isinstance(ids, dict | None):
        raise ValueError("not a title")
    tid = (ids or {}).get("tmdb")
    if tid is not None and (isinstance(tid, bool) or not isinstance(tid, int)):
        raise ValueError("not an id")
    name, year = x.get("title"), x.get("year")
    if not isinstance(name, str) or not name:
        return tid, ""
    return tid, f"{name} ({year})" if year else name


def _episodes(entry: dict) -> tuple[list[list[int]], bool]:
    """A watched show's [season, episode] pairs, and whether all of them
    could be read (one without a number is none)."""
    out: list[list[int]] = []
    whole = True
    seasons = entry.get("seasons") or []
    for season in seasons if isinstance(seasons, list) else [None]:
        eps = (season.get("episodes") or []) if isinstance(season, dict) else None
        if not isinstance(eps, list):
            whole = False
            continue
        for ep in eps:
            snum = season.get("number")
            enum = ep.get("number") if isinstance(ep, dict) else ""
            if isinstance(snum, int) and isinstance(enum, int):
                out.append([snum, enum])
            elif snum is not None and enum is not None:
                whole = False
    return out, whole


def _showable(entry: Any) -> bool:
    """Whether a watchlist or history row can be shown."""
    return isinstance(entry, dict) and all(
        isinstance(entry.get(k), dict | None) for k in ("movie", "show", "episode"))


def _paging(r: Any, name: str) -> int | None:
    """An answer's X-Pagination-*name*, None without one."""
    raw = r.headers.get(f"X-Pagination-{name}")
    return int(raw) if raw is not None else None


def _oauth_error_code(r) -> str:
    try:
        data = r.json()
    except Exception:
        return ""
    return str(data.get("error") or "") if isinstance(data, dict) else ""


def _oauth_error(r) -> str:
    """': <error> - <description>' from an OAuth error body, or ''."""
    try:
        data = r.json()
    except Exception:
        return ""
    if not isinstance(data, dict) or not data.get("error"):
        return ""
    desc = data.get("error_description")
    return f": {data['error']}" + (f" - {desc}" if desc else "")


class TraktClient:
    """Trakt API client: device auth, token storage, scrobbling, lookups."""

    def __init__(self, settings: QSettings) -> None:
        self.settings = settings
        # The sign-in, read here (the window's thread): renewed in memory
        # on a worker, written to the settings on the window's thread
        # (KeptValues) - never a QSettings write from a worker. Kept once
        # for the profile, by every client made for it: one a worker still
        # holds after a profile switch renews for the client made since.
        self._kept = KeptValues(settings, TOKEN_KEYS)
        # A refresh token is single-use: two workers refreshing at once would
        # leave one of them holding a token Trakt has already retired - the
        # profile's other clients' workers too.
        self._refresh_lock: threading.Lock = self._kept.renewal
        self._refresh_retry_at = 0.0
        #: Per reading ("watched_movies", ...): how many rows of its last
        #: answer could not be read. Any, and what it lacks may still be
        #: on the account.
        self.left_out: dict[str, int] = {}

    # -- credentials / tokens (persisted via QSettings) ---------------------

    @property
    def client_id(self) -> str:
        # A user-supplied app id wins; otherwise fall back to the bundled one.
        return self.settings.value("trakt_client_id", "") or DEFAULT_CLIENT_ID

    @property
    def client_secret(self) -> str:
        """The secret of the user's own Trakt app, or "" when it has none.

        Optional since Trakt's 2026 sign-in change: apps created from
        October 2026 get no secret at all, the bundled one included, and
        the browser sign-in uses PKCE instead. A secret only ever goes with
        the user's own client id - sent with another app's id, Trakt
        rejects the request."""
        if not self.settings.value("trakt_client_id", ""):
            return ""
        return self.settings.value("trakt_client_secret", "") or ""

    @property
    def redirect_uri(self) -> str:
        """Where the browser sign-in comes back to: through the project's
        site for the bundled app (see WEB_REDIRECT_URI), straight to the
        loopback address for the user's own."""
        if self.client_id == DEFAULT_CLIENT_ID:
            return WEB_REDIRECT_URI
        return REDIRECT_URI

    @property
    def access_token(self) -> str:
        return str(self._kept.value("trakt_access_token", "") or "")

    @property
    def refresh_token(self) -> str:
        return str(self._kept.value("trakt_refresh_token", "") or "")

    def is_connected(self) -> bool:
        return bool(self.access_token and self.client_id)

    def disconnect(self) -> None:
        # The favorites list belongs to the account: signing in to another
        # one must not go on writing to a list slug that is not theirs.
        self._kept.drop(*TOKEN_KEYS)

    def _store_tokens(self, data: dict, since: dict[str, int] | None = None) -> bool:
        """A token answer kept - a renewal's (*since*: its snapshot's
        stamp) only if the sign-in did not change meanwhile."""
        return self._kept.put({
            "trakt_access_token": data.get("access_token", ""),
            "trakt_refresh_token": data.get("refresh_token", ""),
            "trakt_expires_at": int(time.time()) + int(data.get("expires_in", 0))},
            since=since)

    # -- device-code OAuth flow ----------------------------------------------

    def start_device_auth(self) -> dict:
        """Step 1: request a device+user code. Returns the API response."""
        r = requests.post(
            f"{AUTH}/oauth/device/code",
            json={"client_id": self.client_id}, timeout=10)
        r.raise_for_status()
        return r.json()

    def poll_device_token(self, device_code: str) -> dict | None:
        """Step 2: poll for the token. None while pending, dict on success.

        Raises TraktAuthError on denial/expiry. The auth host answers the
        RFC 8628 way too - a 400 carrying an error code - and being asked to
        slow down (slow_down, or a 429) means waiting longer, never giving
        up: that used to abort the sign-in with an HTTP error.
        """
        body = {"code": device_code, "client_id": self.client_id}
        if self.client_secret:
            body["client_secret"] = self.client_secret
        r = requests.post(f"{AUTH}/oauth/device/token", json=body, timeout=10)
        if r.status_code == 200:
            data = r.json()
            self._store_tokens(data)
            return data
        error = (_oauth_error_code(r)
                 if r.status_code in (400, 401, 403) else "")
        if error == "access_denied" or r.status_code == 418:
            raise TraktAuthError("trakt_denied")
        if error == "expired_token" or r.status_code == 410:
            raise TraktAuthError("trakt_code_expired")
        if r.status_code == 404:
            raise TraktAuthError("trakt_code_invalid")
        if r.status_code == 409:
            raise TraktAuthError("trakt_code_used")
        if error == "slow_down" or r.status_code == 429:
            # RFC 8628: add five seconds to the interval. This runs on a
            # worker, so the wait here is that extra time.
            time.sleep(5)
            return None
        if r.status_code == 400 and error in ("", "authorization_pending"):
            return None
        if error:                   # invalid_client and the like
            raise TraktAuthError(_oauth_error(r).lstrip(": "))
        r.raise_for_status()
        return None

    # -- browser (authorization-code) OAuth flow -----------------------------

    def authorize_url(self, state: str, code_challenge: str,
                      redirect_uri: str | None = None) -> str:
        """The Trakt page to open in the browser. If the user is already
        signed in on the web they only click 'Yes' (or are bounced straight
        through if they've authorised the app before) - no password typing.

        *code_challenge* is the PKCE challenge from new_pkce_pair(); the
        matching verifier goes to exchange_code()."""
        from urllib.parse import urlencode
        q = urlencode({
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri or self.redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        })
        return f"{AUTH}/oauth/authorize?{q}"

    def exchange_code(self, code: str, code_verifier: str,
                      redirect_uri: str | None = None) -> dict:
        """Trade the authorization code from the redirect for access/refresh
        tokens and store them. Raises TraktAuthError on failure.

        PKCE: the verifier proves this is the app that asked, and replaces
        the client secret, which Trakt says a desktop app must not send."""
        r = requests.post(
            f"{AUTH}/oauth/token",
            json={"code": code, "client_id": self.client_id,
                  "redirect_uri": redirect_uri or self.redirect_uri,
                  "grant_type": "authorization_code",
                  "code_verifier": code_verifier},
            timeout=15)
        if r.status_code in (200, 201):
            data = r.json()
            self._store_tokens(data)
            return data
        raise TraktAuthError("trakt_rejected", code=r.status_code,
                             detail=_oauth_error(r))

    # -- token refresh --------------------------------------------------------

    def _expires_at(self) -> int:
        try:
            return int(self._kept.value("trakt_expires_at", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _token_due(self) -> bool:
        exp = self._expires_at()
        return bool(self.refresh_token and exp
                    and time.time() >= exp - REFRESH_MARGIN)

    def refresh_tokens(self) -> bool:
        """Trade the refresh token for a new access token and store both.

        Without this the app never renewed anything: the stored refresh
        token and expiry went unread, and when the access token ran out
        every Trakt call failed quietly until the user signed in again.

        The answer lands only on the sign-in it renewed: after a sign-out,
        a new sign-in or another client's renewal of this profile while the
        request was out, it is let go (False) - it must neither bring the
        tokens back nor overwrite newer ones, nor a refusal sign out what
        was renewed meanwhile."""
        tried: list[str] = []
        grants_refused = 0
        held, since = self._kept.snapshot(*SIGN_IN_KEYS)
        refresh_token = str(held.get("trakt_refresh_token") or "")
        for uri in (self.redirect_uri, OOB_REDIRECT_URI):
            body = {"refresh_token": refresh_token,
                    "client_id": self.client_id,
                    "redirect_uri": uri,
                    "grant_type": "refresh_token"}
            if self.client_secret:
                body["client_secret"] = self.client_secret
            try:
                r = requests.post(f"{AUTH}/oauth/token", json=body,
                                  timeout=15)
            except requests.RequestException as e:
                log.warning("trakt: token refresh failed - %s",
                            type(e).__name__)
                self._refresh_retry_at = time.monotonic() + REFRESH_BACKOFF
                return False
            if r.status_code in (200, 201):
                if not self._store_tokens(r.json(), since=since):
                    log.info("trakt: a renewal answered after the sign-in "
                             "changed - not kept")
                    return False
                log.info("trakt: access token refreshed")
                return True
            tried.append(f"{r.status_code}{_oauth_error(r)}")
            if r.status_code == 400 and _oauth_error_code(r) == "invalid_grant":
                grants_refused += 1
        if grants_refused == 2:
            # Trakt's 2026 sign-in move retired every refresh token issued
            # before it ("invalid_grant: session not found"). Keeping the dead
            # token only made every Trakt call fail quietly while Settings
            # still said "Connected"; dropping it says what is true and puts
            # the Connect button back - the favorites list with it, as
            # disconnect() does. Not a sign-in renewed meanwhile.
            if not self._kept.drop(*TOKEN_KEYS, since=since):
                log.info("trakt: a renewal refused after the sign-in changed "
                         "- left as it is")
                return False
            log.warning("trakt: the saved sign-in can no longer be renewed "
                        "(%s) - connect to Trakt again", "; ".join(tried))
            return False
        log.warning("trakt: token refresh refused (HTTP %s) - sign in to "
                    "Trakt again", "/".join(tried))
        self._refresh_retry_at = time.monotonic() + REFRESH_BACKOFF
        return False

    def _ensure_fresh_token(self) -> None:
        if not self._token_due():
            return
        with self._refresh_lock:
            if (not self._token_due()
                    or time.monotonic() < self._refresh_retry_at):
                return
            self.refresh_tokens()

    # -- headers --------------------------------------------------------------

    def _headers(self) -> dict:
        self._ensure_fresh_token()
        return {
            "Content-Type": "application/json",
            "trakt-api-version": API_VERSION,
            "trakt-api-key": self.client_id,
            "Authorization": f"Bearer {self.access_token}",
        }

    # -- id resolution (best-effort title search) ----------------------------

    def find_movie(self, title: str) -> dict | None:
        r = requests.get(f"{API}/search/movie",
                         params={"query": title, "limit": "1"},
                         headers=self._headers(), timeout=10)
        r.raise_for_status()
        results = r.json() or []
        return results[0]["movie"] if results else None

    def find_episode(self, show_title: str, season: int,
                     episode: int) -> dict | None:
        """Resolve a show by title, then fetch the episode's own ids.

        Returns the episode dict (with its own "ids") - Trakt's scrobble
        endpoint only needs {"episode": {...}}, it infers the show.
        """
        r = requests.get(f"{API}/search/show",
                         params={"query": show_title, "limit": "1"},
                         headers=self._headers(), timeout=10)
        r.raise_for_status()
        results = r.json() or []
        if not results:
            return None
        show_id = results[0]["show"]["ids"]["trakt"]
        r2 = requests.get(
            f"{API}/shows/{show_id}/seasons/{season}/episodes/{episode}",
            headers=self._headers(), timeout=10)
        if r2.status_code != 200:
            return None
        return r2.json()

    # -- scrobbling -----------------------------------------------------------

    def _scrobble(self, action: str, payload: dict) -> None:
        requests.post(f"{API}/scrobble/{action}", json=payload,
                      headers=self._headers(), timeout=10)

    def scrobble_start(self, item_payload: dict, progress: float = 0.0) -> None:
        self._scrobble("start", {**item_payload, "progress": progress})

    def scrobble_stop(self, item_payload: dict, progress: float = 0.0) -> None:
        self._scrobble("stop", {**item_payload, "progress": progress})

    # -- lists read back ------------------------------------------------------

    @staticmethod
    def _rows(r: Any) -> list[Any]:
        """An answer's rows. One that is no list says nothing of what the
        account holds: an error, never an empty list."""
        r.raise_for_status()
        rows = r.json()
        if not isinstance(rows, list):
            raise ValueError("Trakt's answer is not a list")
        return rows

    def _all_rows(self, path: str, timeout: float, may_be_gone: bool = False) -> list[Any]:
        """Every row of a list, page after page. All of it or an error: a
        page that fails, or a list that changed while it was read (a row
        moved to a page read already), never makes it look shorter. *may_be_gone*: a list deleted
        there (404) holds nothing."""
        rows: list[Any] = []
        size: tuple[int | None, int | None] = (None, None)
        page = pages = 1
        while page <= pages:
            r = requests.get(f"{API}{path}", params={"page": page, "limit": PAGE_ROWS},
                             headers=self._headers(), timeout=timeout)
            if may_be_gone and page == 1 and r.status_code == 404:
                return []
            got = self._rows(r)
            told = (_paging(r, "Page-Count"), _paging(r, "Item-Count"))
            if page == 1:
                size, pages = told, told[0] or 1
                if pages > MAX_PAGES:
                    raise ValueError(f"Trakt's list is too long ({pages} pages)")
            elif told != size or not got:
                raise ValueError("Trakt's list changed while it was read")
            rows += got
            page += 1
        return rows

    def _each(self, what: str, rows: list[Any], take: Callable[[Any], None]) -> None:
        """*take* every row; one that is malformed (ValueError) is left out
        and counted (left_out[*what*]), the rest used."""
        bad = 0
        for entry in rows:
            try:
                take(entry)
            except ValueError:
                bad += 1
        self.left_out[what] = bad
        if bad:
            log.warning("trakt: %d row(s) of %s could not be read - left out", bad, what)

    def _ids(self, what: str, rows: list[Any], node: str) -> list[int]:
        out: list[int] = []

        def take(entry: Any) -> None:
            tid, _name = _titled(entry, node)
            if tid is not None:
                out.append(tid)
        self._each(what, rows, take)
        return out

    # -- watchlist / history --------------------------------------------------

    def watchlist(self) -> list[dict]:
        return [e for e in self._all_rows("/sync/watchlist", 15) if _showable(e)]

    def history(self, limit: int = 50) -> list[dict]:
        r = requests.get(f"{API}/sync/history",
                         params={"limit": limit},
                         headers=self._headers(), timeout=15)
        return [e for e in self._rows(r) if _showable(e)]

    # -- watched (for cross-device sync into the "already seen" indicator) ----

    def watched_movies(self, titles: dict[int, str] | None = None) -> list[int]:
        """Every movie the user has marked watched on any device.
        Returns the list of TMDB ids - dopeIPTV keys its local titles on
        TMDB via the poster-resolver, so imdb ids aren't needed. If a
        *titles* dict is passed it's filled with tmdb id -> 'Title (year)',
        so the Watched list can name rows even without a TMDB key."""
        out: list[int] = []

        def take(entry: Any) -> None:
            tid, name = _titled(entry, "movie")
            if tid is None:
                return
            out.append(tid)
            if titles is not None and name:
                titles[tid] = name
        self._each("watched_movies", self._all_rows("/sync/watched/movies", 30), take)
        return out

    # -- add/remove history (mark-as-watched from the app) -------------------

    @staticmethod
    def _movie_payload(tmdb_id: int) -> dict:
        return {"movies": [{"ids": {"tmdb": int(tmdb_id)}}]}

    @staticmethod
    def _episode_payload(show_tmdb_id: int, season: int,
                         episode: int) -> dict:
        return {"shows": [{
            "ids": {"tmdb": int(show_tmdb_id)},
            "seasons": [{
                "number": int(season),
                "episodes": [{"number": int(episode)}],
            }],
        }]}

    def add_movie_history(self, tmdb_id: int) -> None:
        r = requests.post(f"{API}/sync/history",
                          json=self._movie_payload(tmdb_id),
                          headers=self._headers(), timeout=15)
        r.raise_for_status()

    def remove_movie_history(self, tmdb_id: int) -> None:
        r = requests.post(f"{API}/sync/history/remove",
                          json=self._movie_payload(tmdb_id),
                          headers=self._headers(), timeout=15)
        r.raise_for_status()

    def add_show_history(self, show_tmdb_id: int) -> None:
        """Mark an entire show watched. A show payload with no seasons
        tells Trakt to add every aired episode to the history - the
        closest thing to a 'seen the whole series' primitive."""
        r = requests.post(
            f"{API}/sync/history",
            json={"shows": [{"ids": {"tmdb": int(show_tmdb_id)}}]},
            headers=self._headers(), timeout=15)
        r.raise_for_status()

    def remove_show_history(self, show_tmdb_id: int) -> None:
        r = requests.post(
            f"{API}/sync/history/remove",
            json={"shows": [{"ids": {"tmdb": int(show_tmdb_id)}}]},
            headers=self._headers(), timeout=15)
        r.raise_for_status()

    def add_episode_history(self, show_tmdb_id: int, season: int,
                            episode: int) -> None:
        r = requests.post(
            f"{API}/sync/history",
            json=self._episode_payload(show_tmdb_id, season, episode),
            headers=self._headers(), timeout=15)
        r.raise_for_status()

    def remove_episode_history(self, show_tmdb_id: int, season: int,
                               episode: int) -> None:
        r = requests.post(
            f"{API}/sync/history/remove",
            json=self._episode_payload(show_tmdb_id, season, episode),
            headers=self._headers(), timeout=15)
        r.raise_for_status()

    # -- watchlist (add-to-watch-later) --------------------------------------

    def add_movie_watchlist(self, tmdb_id: int) -> None:
        r = requests.post(f"{API}/sync/watchlist",
                          json=self._movie_payload(tmdb_id),
                          headers=self._headers(), timeout=15)
        r.raise_for_status()

    def remove_movie_watchlist(self, tmdb_id: int) -> None:
        r = requests.post(f"{API}/sync/watchlist/remove",
                          json=self._movie_payload(tmdb_id),
                          headers=self._headers(), timeout=15)
        r.raise_for_status()

    def add_show_watchlist(self, tmdb_id: int) -> None:
        r = requests.post(f"{API}/sync/watchlist",
                          json={"shows": [{"ids": {"tmdb": int(tmdb_id)}}]},
                          headers=self._headers(), timeout=15)
        r.raise_for_status()

    def remove_show_watchlist(self, tmdb_id: int) -> None:
        r = requests.post(f"{API}/sync/watchlist/remove",
                          json={"shows": [{"ids": {"tmdb": int(tmdb_id)}}]},
                          headers=self._headers(), timeout=15)
        r.raise_for_status()

    def watchlist_movies(self) -> list[int]:
        """TMDB ids of every movie on the user's Trakt watchlist."""
        return self._ids("watchlist_movies", self._all_rows("/sync/watchlist/movies", 30), "movie")

    def watchlist_shows(self) -> list[int]:
        """TMDB ids of every show on the user's Trakt watchlist."""
        return self._ids("watchlist_shows", self._all_rows("/sync/watchlist/shows", 30), "show")

    # -- favorites (mirrored to a personal Trakt list) -----------------------

    FAV_LIST_NAME = "dopeIPTV Favorites"

    def _ensure_fav_list(self) -> str | None:
        """Return the slug of the personal 'dopeIPTV Favorites' list,
        creating it (and caching the slug) on first use."""
        slug = str(self._kept.value("trakt_fav_list_slug", "") or "")
        if slug:
            return slug
        try:
            unread = False
            for lst in self._all_rows("/users/me/lists", 15):
                ids = lst.get("ids") if isinstance(lst, dict) else None
                if not isinstance(ids, dict):
                    unread = True
                elif lst.get("name") == self.FAV_LIST_NAME:
                    slug = str(ids.get("slug") or "")
                    if slug:
                        self._kept.put({"trakt_fav_list_slug": slug})
                        return slug
            if unread:
                return None         # it may be that one: never a second list
            r = requests.post(
                f"{API}/users/me/lists",
                json={"name": self.FAV_LIST_NAME,
                      "description": "Favorites from dopeIPTV.",
                      "privacy": "private"},
                headers=self._headers(), timeout=15)
            r.raise_for_status()
            slug = (r.json().get("ids") or {}).get("slug") or ""
            if slug:
                self._kept.put({"trakt_fav_list_slug": slug})
            return slug or None
        except Exception:
            return None

    def _fav_items(self, tmdb_id: int, kind: str) -> dict:
        key = "movies" if kind == "vod" else "shows"
        return {key: [{"ids": {"tmdb": int(tmdb_id)}}]}

    def add_favorite(self, tmdb_id: int, kind: str) -> None:
        for again in (False, True):
            slug = self._ensure_fav_list()
            if not slug:
                return
            r = requests.post(f"{API}/users/me/lists/{slug}/items",
                              json=self._fav_items(tmdb_id, kind),
                              headers=self._headers(), timeout=15)
            if again or r.status_code != 404:
                break
            # The list was deleted at Trakt: looked for, and made, anew.
            if self._kept.value("trakt_fav_list_slug", "") == slug:
                self._kept.put({"trakt_fav_list_slug": ""})
        r.raise_for_status()

    def remove_favorite(self, tmdb_id: int, kind: str) -> None:
        slug = self._ensure_fav_list()
        if not slug:
            return
        r = requests.post(f"{API}/users/me/lists/{slug}/items/remove",
                          json=self._fav_items(tmdb_id, kind),
                          headers=self._headers(), timeout=15)
        r.raise_for_status()

    def _fav_list_ids(self, kind: str) -> list[int]:
        slug = self._ensure_fav_list()
        if not slug:
            raise ValueError("the favourites list was not found")
        endpoint = "movies" if kind == "vod" else "shows"
        node = "movie" if kind == "vod" else "show"
        rows = self._all_rows(f"/users/me/lists/{slug}/items/{endpoint}", 30, may_be_gone=True)
        return self._ids(f"favorite_{endpoint}", rows, node)

    def favorite_movies(self) -> list[int]:
        return self._fav_list_ids("vod")

    def favorite_shows(self) -> list[int]:
        return self._fav_list_ids("series")

    def watched_shows(self, titles: dict[int, str] | None = None
                      ) -> dict[int, list[list[int]]]:
        """Every episode the user has marked watched on any device.
        Returns a mapping show_tmdb_id -> [[season, episode], ...] with each
        watched episode listed once. Trakt returns the full nested seasons
        structure by default; we flatten it so the local WatchedStore can
        answer 'is S03E05 seen?' with a single set lookup. If a *titles* dict
        is passed it's filled with show tmdb id -> 'Title (year)'."""
        out: dict[int, list[list[int]]] = {}

        def take(entry: Any) -> None:
            tid, name = _titled(entry, "show")
            if tid is None:
                return
            eps, whole = _episodes(entry)
            if titles is not None and name:
                titles[tid] = name
            if eps:
                out[tid] = eps
            if not whole:
                raise ValueError("not all of its episodes")
        self._each("watched_shows", self._all_rows("/sync/watched/shows", 45), take)
        return out
