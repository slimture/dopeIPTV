"""The code behind /transparency/ ("Audit us"): what the
page shows of the app's and the site's own code, taken from that code.

    python3 tools/transparency.py --app PATH --ref v1.6.7 [--out site/transparency.json]

PATH is a checkout of the app at --ref (a tag; a commit while the page is
being written - then the version shown names that commit too). The site's own code - donate/ and the few other files
CODE names - is this checkout's, at its commit (--site-ref, HEAD by
default), which must be on GitHub: every excerpt links to its lines there.
Nothing on the page is copied by hand:

  code      each block the page shows: the named functions, classes and
            assignments of a Python file (found with ast, so a moved
            function is still found), or the lines from a pattern in any
            other file - each with the comments right above
            it, the text, its first and last line and the address of those
            lines on GitHub at the pinned version
  examples  the page's before and after, made by running that code here:
            the report cleaned, the sync copy sealed, a message for the
            relay sealed, the update check's headers, a visit as the
            statistics keep it, the headers the front proxy's file adds to
            an answer
  tests     the app's own tests the page names, with their lines
  hosts     every host name the app's code names, each with where - and
            whether the page explains it (HOSTS below): a host the code
            names that HOSTS does not know stops the run, so a new one is
            never left off the page

The page's words are the languages' own (site/transparency/<lang>.html);
the code and the examples are the same in all of them. Run again for a new
version, read the page against it, then commit both.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import time

REPO = "https://github.com/slimture/dopeIPTV"

# What each part of the page shows. A block: (where, path, names) - "app" or
# "site", the file, and the top-level names (or Class.method) to take; or,
# or a pattern from a line to a line for any other file. No server's
# configuration: the page says what the servers keep, not how they are set up.
CODE: dict[str, list[dict]] = {
    "logins": [
        {"id": "stored", "repo": "app", "path": "dopeiptv/core/stores.py", "names": ["PlaylistStore._save"],
         "with": [{"repo": "app", "path": "dopeiptv/core/settings_files.py",
                   "names": ["FILE_MODE", "FOLDER_MODE", "_narrow", "keep_private"]}]},
        {"id": "log", "repo": "app", "path": "dopeiptv/providers/client.py",
         "from": r"^\s+# From here on these two strings are masked", "to": r"^\s+register_secrets\(username, password\)",
         "with": [{"repo": "app", "path": "dopeiptv/core/log.py",
                   "names": ["register_secrets", "redact", "redact_text", "_RedactFilter"]}]},
        # A backup without a password: no login the app knows, anywhere in
        # it, and one put back only into the same account (after 1.7.3).
        {"id": "backup", "repo": "app", "path": "dopeiptv/core/backup.py",
         "names": ["without_logins", "LoginStayed", "same_account"]},
        # Schedules Direct's login (after 1.7.3): the SHA-1 their API takes,
        # kept as a login, and how seldom they are asked.
        {"id": "sd", "repo": "app", "path": "dopeiptv/providers/schedules_direct.py",
         "names": ["HOST", "USER_KEY", "HASH_KEY", "SOURCE_OPTION", "FRESH_S", "RETRY_S", "password_hash"]},
        {"id": "notprivate", "repo": "app", "path": "dopeiptv/core/settings_files.py",
         "names": ["ACCEPTED_KEY", "accepted_mark", "not_private", "accepted_marks", "with_accepted",
                   "waiting", "_theirs"],
         "with": [{"repo": "app", "path": "dopeiptv/ui/mw_settings.py",
                   "names": ["_SettingsMixin._tell_settings_not_private",
                             "_SettingsMixin._ask_settings_open"]}]},
        # Nothing that goes to dopeiptv.org carries a login of yours: the
        # check, and where the one adapter every request takes asks it.
        {"id": "guard", "repo": "app", "path": "dopeiptv/core/site_out.py",
         "names": ["SERVICE_HOST", "HOSTS", "LONG", "ADDRESS_LEAST", "OWN_HEADERS",
                   "SEALED_FOR_S", "SEALED_MAX", "_FIELDS", "_ADDRESSES", "_ADDRESS_OPTIONS",
                   "LoginRefused", "_address_logins", "_header_logins", "logins_of", "_rebuild",
                   "learn", "never", "account_logins", "UNCHECKED", "_fresh", "sealed", "_without_sealed",
                   "_json_values", "_service", "refusal", "check"],
         "with": [{"repo": "app", "path": "dopeiptv/core/_lazy_requests.py",
                   "from": r"^            def send\(self, request",
                   "to": r"^                    raise LoginHeld\("}]},
    ],
    "watching": [
        {"id": "tmdb", "repo": "app", "path": "dopeiptv/providers/metadata.py",
         "names": ["TmdbClient.fetch_details"],
         "with": [{"repo": "app", "path": "dopeiptv/providers/metadata.py", "names": ["bundled_tmdb_key"]},
                  {"repo": "app", "path": "dopeiptv/providers/metadata.py",
                   "from": r"^class TmdbClient:", "to": r"^    BASE = "},
                  {"repo": "app", "path": "dopeiptv/providers/metadata.py",
                   "names": ["PosterResolver.clean_title", "PosterResolver._ensure_fetch", "PosterResolver.get_full"]},
                  # A title's trailer (after 1.7.3): its YouTube id from the
                  # same answer, or asked by the TMDB id when chosen.
                  {"repo": "app", "path": "dopeiptv/providers/metadata.py",
                   "names": ["TRAILER_PAGE", "trailer_of", "trailer_url", "TmdbClient.trailer",
                             "PosterResolver.trailer_for"]},
                  # One of a person's own files whose NFO names its id
                  # (after 1.7.3): the poster asked by that id alone.
                  {"repo": "app", "path": "dopeiptv/providers/metadata.py",
                   "names": ["TmdbClient.poster_by_id", "TmdbClient.match_by_id",
                             "TmdbClient.poster_by_imdb", "TmdbClient.match_by_imdb",
                             "TmdbClient._poster_url"]}]},
        # Podcasts (after 1.7.3): Apple's search, the words typed and the
        # store's country alone.
        {"id": "podcasts", "repo": "app", "path": "dopeiptv/providers/podcasts.py",
         "names": ["SEARCH_HOST", "SEARCH_URL", "QUERY_MAX", "search"],
         "with": [{"repo": "app", "path": "dopeiptv/core/podcasts.py",
                   "names": ["store_code", "chosen_country", "country_for"]}]},
    ],
    "reports": [
        {"id": "scrub", "repo": "app", "path": "dopeiptv/core/report.py",
         "names": ["_IPV4", "_IPV6", "_MAC", "_EMAIL", "_KEYVAL", "_AUTH_LINE",
                   "_BEARER", "_HOST_PATH", "_SAID", "_JWT", "_PREFIXED", "_LONG", "_HOME_DIR",
                   "_PHONE", "_hide_value", "_not_an_address", "scrub", "personal_values",
                   "Secret", "_own_value"],
         "with": [{"repo": "app", "path": "dopeiptv/core/log.py", "names": ["URL_IN_TEXT"]}]},
        {"id": "send", "repo": "app", "path": "dopeiptv/core/report.py",
         "names": ["ENDPOINT", "_over_https", "_post", "send_status"],
         "with": [{"repo": "app", "path": "dopeiptv/core/build_check.py", "names": ["secure"]}]},
        {"id": "ask", "repo": "app", "path": "dopeiptv/ui/mw_report.py",
         "names": ["_ReportMixin.open_report"]},
        {"id": "answers", "repo": "app", "path": "dopeiptv/core/report.py",
         "names": ["REPLIES", "new_code", "code_hash", "fetch_replies"],
         "with": [{"repo": "app", "path": "dopeiptv/ui/mw_report.py",
                   "names": ["_ReportMixin._answers_reply"]}]},
        {"id": "server", "repo": "site", "path": "donate/feedback.py",
         "names": ["_URL", "_IPV4", "_IPV6", "_EMAIL", "_MAC", "_KEYVAL", "_AUTH_LINE", "_BEARER",
                   "_HOST_PATH", "_hide_value", "_BUILD_VERSION", "_kept", "scrub", "accept"]},
        {"id": "limits", "repo": "site", "path": "donate/donate.py",
         "names": ["_forget_quiet", "_forget_loop", "_allowed"],
         # Which window a report's and an answer's ask is held for: the
         # constants, and the two handlers' own lines.
         "with": [{"repo": "site", "path": "donate/donate.py",
                   "from": r"^WINDOW, PER_WINDOW = ", "to": r"^FEEDBACK_PER_WINDOW = "},
                  {"repo": "site", "path": "donate/donate.py",
                   "from": r"^        if not _allowed\(\"fb:\" \+ addr", "to": r"^            return self\._send\(429"},
                  {"repo": "site", "path": "donate/donate.py",
                   "from": r"^        if not _allowed\(\"rp:\" \+ addr", "to": r"^            return self\._send\(429"}]},
    ],
    "sync": [
        {"id": "key", "repo": "app", "path": "dopeiptv/core/sync.py",
         "names": ["format_code", "new_code", "hkdf", "derive", "auth_of", "seal", "unseal"]},
        {"id": "aead", "repo": "app", "path": "dopeiptv/core/chacha20poly1305.py",
         "names": ["_SIGMA", "_LANES", "_ONES", "_IOTA", "_CLAMP", "_quarter", "_keystream", "chacha20", "block",
                   "poly1305", "_pad16", "_tag", "encrypt", "decrypt"]},
        {"id": "stored", "repo": "app", "path": "dopeiptv/core/sync.py", "names": ["K_CODE", "code_of"],
         "with": [{"repo": "app", "path": "dopeiptv/core/settings_files.py",
                   "names": ["keep_private", "protect"]}]},
        {"id": "counter", "repo": "app", "path": "dopeiptv/core/sync.py",
         "names": ["_META", "_COUNTER", "counter", "_counted", "round_trip"]},
        {"id": "send", "repo": "app", "path": "dopeiptv/core/sync.py",
         "names": ["ENDPOINT", "AUTH_HEADER", "SiteCall.__init__", "SiteCall._call", "Remote.__init__",
                   "auth_of", "Remote.of"],
         "with": [{"repo": "app", "path": "dopeiptv/core/build_check.py", "names": ["secure"]}]},
        {"id": "server", "repo": "site", "path": "donate/sync.py",
         "names": ["AUTH", "Refused", "_seal", "_check", "get", "put", "delete"],
         "with": [{"repo": "site", "path": "donate/donate.py", "names": ["Handler._sync"]}]},
        {"id": "pair", "repo": "app", "path": "dopeiptv/core/sync_pair.py",
         "names": ["TTL", "STRETCH", "_SALT", "_AAD", "new_code", "_stretched", "derive", "seal", "unseal",
                   "_Remote.offer", "_Remote.take", "offer", "take"]},
        {"id": "pairs", "repo": "site", "path": "donate/sync_pair.py",
         "names": ["TTL", "MAX_PAIRS", "Pairs._entry", "Pairs.put", "Pairs.take"],
         "with": [{"repo": "site", "path": "donate/donate.py", "names": ["Handler._sync_pair"]}]},
    ],
    # The home server's API (from the release after 1.7.3): pairing by a
    # code, a device's token kept as its hash, the server's own key and TLS,
    # and the gate every request passes.
    "home": [
        {"id": "pair", "repo": "app", "path": "dopeiptv/core/server_pair.py",
         "names": ["SALT", "ROUNDS", "TTL", "WRONG_MAX", "new_code", "keys", "device_proof",
                   "server_proof", "Pairing.take", "answer_ok"]},
        {"id": "tokens", "repo": "app", "path": "dopeiptv/core/server_devices.py",
         "names": ["TOKEN_PREFIX", "TOKEN_BYTES", "new_token", "token_hash", "allows", "DeviceStore.by_token"],
         "with": [{"repo": "app", "path": "dopeiptv/services/server_api.py",
                   "names": ["kids_lineup", "ApiServer.lineup_for"]}]},
        {"id": "tls", "repo": "app", "path": "dopeiptv/core/server_identity.py",
         "names": ["_new_key", "_new_certificate", "pin_of", "server_context"]},
        {"id": "gate", "repo": "app", "path": "dopeiptv/services/server_api.py",
         "names": ["bearer", "_Listener.verify_request", "_Handler._route", "_Handler._device"]},
        # The server's page with no secret in its address: a browser asks,
        # shows a code, and only the one the person allows gets a session -
        # kept per port in the tab, sent in a header, never a cookie.
        {"id": "page", "repo": "app", "path": "dopeiptv/services/home_server.py",
         "names": ["ASK_S", "ASKS_MAX", "GRANT_S", "CODE_ALPHABET", "CODE_LEN", "SESSION_S",
                   "SESSIONS_MAX", "SESSION_HEADER", "REQUEST_HEADER", "new_code", "PageKeys.ask",
                   "PageKeys.decide", "PageKeys.wait", "PageKeys.session_ok", "without_folders"],
         "with": [{"repo": "app", "path": "dopeiptv/services/home_server.py",
                   "from": r"^        def _same_site\(self\)",
                   "to": r'^                self\._json\(200, \{"state": "allowed", "session": got\}\)'},
                  {"repo": "app", "path": "dopeiptv/core/server_page.py",
                   "from": r"^// The session the person allowed this browser", "to": r"^let session = token"},
                  {"repo": "app", "path": "dopeiptv/core/server_page.py",
                   "from": r"^async function api\(path, body\)", "to": r'^  else if \(session\) opts\.headers'}]},
        # Films and series as .strm files: a key of their own, kept as its
        # hash, opening /vod/ alone, and only what the app's own record of
        # an export holds.
        {"id": "strm", "repo": "app", "path": "dopeiptv/core/strm_served.py",
         "names": ["KEYS", "TITLES", "new_key", "key_hash", "key_for", "forget", "Served.wrote"],
         "with": [{"repo": "app", "path": "dopeiptv/core/home_gate.py", "names": ["hashed_token"]},
                  {"repo": "app", "path": "dopeiptv/services/home_server.py",
                   "from": r"^        def _vod\(self", "to": r"^            serve\(self, server, path, method, export\)"},
                  {"repo": "app", "path": "dopeiptv/services/vod_serve.py", "names": ["paged"]}]},
        # The desktop paired with a server at home (after 1.7.3): an address
        # at home alone, the key the code was proved over pinned, every
        # request to that key alone, and its token a login kept nowhere else.
        {"id": "link", "repo": "app", "path": "dopeiptv/core/server_link.py",
         "names": ["K_PAIRED", "K_TOKEN", "K_RECORD", "K_SOURCES", "K_ONE_CONN", "KEYS",
                   "parse_address", "_connect", "_context", "_tls", "pair"],
         "with": [{"repo": "app", "path": "dopeiptv/core/backup.py", "names": ["LOGIN_SETTINGS"]}]},
        # Find on my network: one UDP question, answered to home addresses
        # alone, paced, never larger than the question; none with
        # --no-discovery or on loopback alone.
        {"id": "find", "repo": "app", "path": "dopeiptv/core/server_find.py",
         "names": ["PORT", "DATAGRAM_MAX", "_question", "QUESTION", "RATE", "TOTAL_RATE",
                   "is_question", "answer", "read_answer", "Responder.start", "Responder.one"],
         "with": [{"repo": "app", "path": "dopeiptv/services/server_api.py",
                   "names": ["start_api", "start_finder"]}]},
        # The relay on loopback that plays the server's recordings: a key of
        # its own in every path, the device's token never in the address.
        {"id": "relay", "repo": "app", "path": "dopeiptv/core/server_relay.py",
         "names": ["IDLE_S", "_Handler._one", "_Server.verify_request", "Relay.__init__"]},
        # What a device without admin is shown of the household's recording,
        # and a recording's id that says nothing of its path.
        {"id": "seen", "repo": "app", "path": "dopeiptv/services/server_rec.py",
         "names": ["JOBS_MAX", "RULES_MAX", "RecIds", "Seen"]},
        # The event stream: who is told what, and how many streams.
        {"id": "events", "repo": "app", "path": "dopeiptv/services/server_events.py",
         "names": ["WATCH_EVENTS", "ADMIN_ONLY", "_CONNECTION", "RING", "STREAMS_MAX",
                   "PER_DEVICE", "QUEUE_MAX", "view"],
         "with": [{"repo": "app", "path": "dopeiptv/services/server_api.py",
                   "names": ["_Handler._events"]}]},
        # /metrics: off by default, its own token, counts and ids alone.
        {"id": "metrics", "repo": "app", "path": "dopeiptv/services/server_metrics.py",
         "names": ["label", "rate_of", "text", "serve"],
         "with": [{"repo": "app", "path": "dopeiptv/services/server_api.py",
                   "names": ["_Handler._metrics"]}]},
        # The Xtream-compatible output: a login per player - its name and a
        # short password (from 2.0) - kept as a hash, looked up as one,
        # guesses at a name counted from every address, and its gate.
        {"id": "xtream", "repo": "app", "path": "dopeiptv/core/server_devices.py",
         "names": ["LOGIN_ALPHABET", "SHORT_PASS_LEN", "new_password", "user_of",
                   "login_form", "login_hash", "DeviceStore.by_login"],
         "with": [{"repo": "app", "path": "dopeiptv/services/server_xtream.py",
                   "names": ["Guesses", "_login", "serve"]}]},
        # WireGuard in the server (from 2.0): a device's configuration routes
        # the server alone, and the door takes only dopeiptv-wg's line.
        {"id": "wireguard", "repo": "app", "path": "dopeiptv/core/wireguard.py",
         "names": ["config_text", "pick_port"],
         "with": [{"repo": "app", "path": "dopeiptv/services/wg_keeper.py",
                   "names": ["door_class", "WgKeeper.add_device"]}]},
        # Found by name on the home network (after 1.7.3): mDNS answered for
        # its own names alone, only to this computer's own home networks,
        # the id and the port and nothing of the computer's.
        {"id": "mdns", "repo": "app", "path": "dopeiptv/services/server_mdns.py",
         "names": ["SERVICE", "Names", "Records", "_txt", "plan", "Responder.admits"],
         "with": [{"repo": "app", "path": "dopeiptv/services/server_api.py",
                   "names": ["start_announcer"]}]},
        # The pairing QR beside the code: what it holds.
        {"id": "qr", "repo": "app", "path": "dopeiptv/core/server_pair.py", "names": ["qr_text"]},
        # Start with the computer (after 1.7.3): what starts, and what is
        # trusted before anything is written.
        {"id": "autostart", "repo": "app", "path": "dopeiptv/core/server_autostart.py",
         "names": ["PORTAL_COMMAND", "command", "unit_text", "untrusted"]},
        # The meeting point (after 1.7.3): the slot, the lock and what never
        # reaches us; our side - a slot bound to its credential, the check.
        {"id": "meet", "repo": "app", "path": "dopeiptv/core/meet.py",
         "names": ["_SALT", "_AAD", "slot_of", "seal_key", "write_auth", "_plain", "seal", "unseal",
                   "put", "check", "never_sent"],
         "with": [{"repo": "app", "path": "dopeiptv/services/meet_keeper.py",
                   "names": ["MeetKeeper._may", "MeetKeeper._tick"]},
                  {"repo": "site", "path": "donate/meet.py",
                   "names": ["_seal", "_check_auth", "put", "on_the_internet", "reach"]}]},
    ],
    "together": [
        {"id": "key", "repo": "app", "path": "dopeiptv/core/together.py",
         "names": ["ALPHABET", "CODE_LEN", "OLD_LEN", "STRETCH", "_PAD", "new_code", "is_old_code",
                   "derive", "FORMAT", "_AAD", "MIN_FRAME", "MAX_FRAME", "seal", "_seal_text", "_open_text",
                   "open_frame", "_stretched", "AUTH_HEADER", "auth_of"]},
        {"id": "signed", "repo": "app", "path": "dopeiptv/core/together.py",
         "names": ["Identity", "member_of", "new_identity", "_signed", "encode",
                   "_signature_holds", "open_message"]},
        {"id": "replay", "repo": "app", "path": "dopeiptv/core/together.py",
         "from": r"^    def _make\(", "to": r"^        return msg$",
         "with": [{"repo": "app", "path": "dopeiptv/core/together.py",
                   "names": ["Room._timely", "Room._counted", "remembered", "PROTO", "Room.hello",
                             "Room._prove", "Room._answer", "Room._not_yet"]},
                  {"repo": "app", "path": "dopeiptv/core/together.py",
                   "from": r"^    def receive\(", "to": r"^        if not self\._counted\(msg, now\):"}]},
        {"id": "backlog", "repo": "app", "path": "dopeiptv/core/together.py",
         "names": ["Link._poll_loop"]},
        {"id": "server", "repo": "site", "path": "donate/together.py",
         "names": ["AUTH", "_seal", "Relay._admit", "Relay._paced", "Relay.post"],
         "with": [{"repo": "site", "path": "donate/donate.py", "names": ["Handler._together"]}]},
    ],
    "private": [
        {"id": "switch", "repo": "app", "path": "dopeiptv/core/privacy.py",
         "names": ["set_private", "private", "playback_started", "playback_stopped",
                   "playback_private", "private_key", "for_log"]},
        {"id": "stores", "repo": "app", "path": "dopeiptv/core/stores.py", "names": ["HistoryStore.add"],
         "with": [{"repo": "app", "path": "dopeiptv/services/resume.py", "names": ["ResumeStore.record"]}]},
        {"id": "tellers", "repo": "app", "path": "dopeiptv/ui/mw_trakt.py",
         "names": ["_TraktMixin._watch_accounts_start"]},
        {"id": "memory", "repo": "app", "path": "dopeiptv/core/memory_safe.py",
         "names": ["in_memory", "encrypted_block", "swap_safe", "stays_in_memory", "private_folder"]},
        {"id": "buffer", "repo": "app", "path": "dopeiptv/core/dvr_pool.py",
         "names": ["NoPrivateBuffer", "DvrPool.open", "DvrPool.kept_on_disk_private"]},
        {"id": "reopen", "repo": "app", "path": "dopeiptv/ui/mw_privacy.py",
         "names": ["_PrivacyMixin.set_private_viewing", "_PrivacyMixin._private_ask_kept"],
         "with": [{"repo": "app", "path": "dopeiptv/media/dvr_player.py",
                   "names": ["DvrPlayerMixin.private_reopen_needed"]},
                  {"repo": "app", "path": "dopeiptv/core/dvr_pool.py",
                   "names": ["DvrPool.on_disk_private"]}]},
        {"id": "cast", "repo": "app", "path": "dopeiptv/providers/cast_bridge.py",
         "names": ["private_cast_dir", "private_cap", "folder_bytes", "CastBridge.start",
                   "CastBridge._watch"]},
    ],
    "updates": [
        # The count line (core/usage_count.py) is the app's since the release
        # after 1.7.1: run this at that tag or a later one.
        {"id": "headers", "repo": "app", "path": "dopeiptv/core/updates.py",
         "names": ["user_agent", "site_headers", "_site_get"],
         "with": [{"repo": "app", "path": "dopeiptv/core/build_check.py", "names": ["HEADER", "OFFICIAL", "headers"]},
                  {"repo": "app", "path": "dopeiptv/core/usage_count.py",
                   "names": ["KEY", "HEADER", "PERIODS", "Count", "due"]}]},
        {"id": "signed", "repo": "app", "path": "dopeiptv/core/selfupdate.py",
         "names": ["signed_asset", "_expected_sha256", "download", "_HOPS", "DOWNLOAD_MAX",
                   "_get_https", "_VERIFIED", "verify_again", "_others_in_group", "shared_folder"]},
    ],
    "hosts": [
        {"id": "route", "repo": "app", "path": "dopeiptv/providers/cast_bridge.py", "names": ["lan_address"]},
        # Our own player (2.1.0): whom it asks for keys, and what it follows.
        {"id": "player", "repo": "app", "path": "dopeiptv/media/dope_core.py", "names": ["_key_server"],
         "with": [{"repo": "app", "path": "dopeiptv/core/net_bridge.py", "names": ["follow_schemes"]}]},
    ],
    "builds": [
        {"id": "allowed", "repo": "app", "path": "dopeiptv/core/build_check.py", "names": ["kind", "allowed"]},
        {"id": "older", "repo": "app", "path": "dopeiptv/core/selfupdate.py",
         "names": ["refuse_older", "_get_https"],
         "with": [{"repo": "app", "path": "dopeiptv/core/updates.py", "names": ["offered"]}]},
        {"id": "site", "repo": "site", "path": "sync-releases.sh",
         "from": r"^    # ---- The signed checksum list", "to": r"^    fi$",
         "with": [{"repo": "site", "path": "donate/release_sums.py", "names": ["why_not"]}]},
    ],
    "website": [
        {"id": "visitor", "repo": "site", "path": "donate/stats_collect.py",
         "names": ["MonthKeys", "_hash", "month_id", "SEAL_NONCE", "SEAL_TAG", "_pad", "_tag", "seal", "unseal", "at_rest", "swap_state"],
         # Nothing counted while swap keeps what it is given: the stop, and
         # where a run makes it before any key or line is touched.
         "with": [{"repo": "site", "path": "donate/stats_collect.py", "names": ["SWAP_HELD", "_swap_holds"]},
                  {"repo": "site", "path": "donate/stats_collect.py",
                   "from": r"^def collect\(", "to": r'^    SWAP_HELD\["said"\] = False'},
                  {"repo": "site", "path": "donate/stats_collect.py", "names": ["hosting"]}]},
        {"id": "sketch", "repo": "site", "path": "donate/sketch.py",
         "names": ["BITS", "spots", "add", "has", "count"]},
        {"id": "kept", "repo": "site", "path": "donate/stats_collect.py",
         "from": r"^KEEP_PER_DAY = ", "to": r"^UPDATES_DAYS = ",
         "with": [{"repo": "site", "path": "donate/stats_collect.py",
                   "from": r"^    if ev in \(\"donate\", \"donated\"\):", "to": r"^        return$"}]},
        {"id": "anon", "repo": "site", "path": "donate/stats_collect.py",
         "names": ["sketches_file", "freeze_months", "FUNNEL", "funnel_of", "FOLD", "month_names", "fold_day",
                   "visits_over", "_folds", "_forget_old", "_gone", "left_behind", "sweep_left"]},
        {"id": "apps", "repo": "site", "path": "donate/stats_collect.py",
         "names": ["APP_CHECKS", "app_of", "app_seen", "_app_check"]},
    ],
}

# The app's tests the page names as proof, by function.
TESTS: dict[str, list[tuple[str, str]]] = {
    # Nothing that goes to dopeiptv.org carries a login of yours.
    "logins": [("tests/test_site_out.py", n) for n in (
        "test_a_login_readable_to_the_site_is_refused",
        "test_a_short_login_standing_alone_is_refused",
        "test_the_adapter_sends_nothing_that_holds_a_login",
        "test_a_report_with_a_login_the_scrub_missed_is_not_sent",
        "test_the_adapter_asks_before_every_request",
        "test_only_the_sealing_modules_mark_anything_sealed",
        "test_settings_that_cannot_be_read_send_nothing_to_the_site")],
    "reports": [("tests/test_report.py", n) for n in (
        "test_nothing_that_identifies_a_stream_or_a_person_is_left",
        "test_the_window_offers_scrubs_and_sends_only_on_send",
        "test_only_the_short_answers_go_with_feedback",
        "test_asking_for_answers_sends_only_hashes")],
    # The cipher against RFC 8439's and HKDF against RFC 5869's own vectors.
    "sync": [("tests/test_sync.py", n) for n in (
        "test_rfc_8439_chacha20_block_and_encryption",
        "test_rfc_8439_poly1305_and_its_key",
        "test_rfc_8439_aead",
        "test_hkdf_rfc_5869_case_1",
        "test_slot_and_key_come_from_the_code_alone_and_apart",
        "test_a_sealed_snapshot_opens_with_its_key_only")]
    # The written protocol's own vectors (docs/SYNC_PROTOCOL.md, after 1.7.3).
    + [("tests/test_sync_vectors.py", n) for n in (
        "test_vectors",
        "test_seal_byte_for_byte")],
    # The home server's pairing against its vectors, and its gate.
    "home": [("tests/test_server_pair.py", n) for n in (
        "test_the_vectors",
        "test_someone_in_between_with_their_own_key_cannot_pair",
        "test_three_wrong_proofs_end_the_code",
        "test_a_device_paired_is_found_by_its_token_and_its_token_is_never_stored",
        "test_a_kids_device_is_never_more_than_watch")]
    + [("tests/test_server_api.py", n) for n in (
        "test_an_address_outside_the_home_is_closed_without_a_word",
        "test_a_request_that_says_it_was_forwarded_is_refused",
        "test_a_foreign_host_and_a_web_page_are_refused",
        "test_a_kids_device_takes_its_kids_profile_s_allowed_list",
        "test_paired_adults_see_live_channels_but_never_private_viewing",
        "test_the_page_shows_a_code_only_on_this_computer",
        "test_the_page_opens_with_no_secret_and_a_browser_is_allowed_by_its_code",
        "test_a_denied_or_run_out_browser_is_gone",
        "test_the_window_asks_allow_or_deny_deny_the_default",
        "test_the_session_is_kept_per_port_never_a_cookie",
        "test_a_browser_on_the_network_is_not_told_where_the_app_is_kept")]
    + [("tests/test_server_page_ask.py", n) for n in (
        "test_only_the_first_local_browser_after_the_press_is_asked_about_at_once",)]
    + [("tests/test_strm_export.py", n) for n in (
        "test_the_files_key_opens_the_titles_alone_and_the_playlist_token_none_of_them",
        "test_the_server_opens_only_what_an_export_wrote",
        "test_a_portals_title_is_none_before_anything_is_asked_of_it",
        "test_no_backup_carries_the_files_keys")]
    + [("tests/test_strm_review.py", n) for n in (
        "test_a_manifest_adds_no_title_to_what_the_server_opens",)]
    # The desktop as the server's remote, its search, the event stream,
    # /metrics and the Xtream output (after 1.7.3).
    + [("tests/test_server_link.py", n) for n in (
        "test_pairing_pins_the_server_s_key_and_its_token_opens_the_api",
        "test_a_server_that_shows_another_key_is_never_asked",
        "test_an_answer_that_does_not_prove_the_code_is_never_kept",
        "test_an_address_that_is_not_one_at_home",
        "test_nothing_secret_leaves_by_the_settings_a_backup_or_sync",
        "test_the_relay_hands_on_no_header_of_the_client_s")]
    + [("tests/test_server_api_rec.py", n) for n in (
        "test_the_finder_answers_the_question_alone_and_home_addresses_alone",
        "test_an_unpadded_question_gets_no_larger_answer_and_the_port_is_its_own",
        "test_no_discovery_keeps_the_search_s_port_closed",
        "test_finished_recordings_are_listed_by_ids_that_say_nothing_of_their_path",
        "test_a_device_sees_only_what_is_on_its_own_lineup_and_admin_sees_all")]
    + [("tests/test_server_events.py", n) for n in (
        "test_only_admin_hears_what_others_watch_and_a_private_one_is_named_to_nobody",
        "test_the_stream_says_what_each_may_see_and_watch_hears_the_window_alone",
        "test_revoking_or_a_new_token_ends_the_stream_at_once")]
    + [("tests/test_server_metrics.py", n) for n in (
        "test_metrics_are_off_until_turned_on",
        "test_a_metrics_token_alone_opens_them_on_both_ports",
        "test_they_name_no_title_channel_device_or_address")]
    + [("tests/test_server_xtream.py", n) for n in (
        "test_the_output_is_off_until_turned_on",
        "test_a_login_is_the_player_s_name_and_a_short_password_kept_as_its_hash",
        "test_guesses_at_a_user_name_lock_it_for_every_address_but_its_players",
        "test_player_api_says_the_account_and_wrong_logins_answer_alike",
        "test_the_lineup_is_server_mode_s_and_names_no_provider",
        "test_a_kids_login_gets_the_kids_rules")]
    + [("tests/test_wireguard.py", n) for n in (
        "test_a_devices_configuration_routes_the_server_alone",
        "test_the_doors_line_names_a_device_of_the_tunnel_with_the_runs_secret",
        "test_a_connection_through_the_door_is_the_device_never_this_computer",
        "test_the_program_takes_no_arguments_and_ends_with_its_input")]
    # Found by name, the pairing QR, the demo server and the start with the
    # computer (after 1.7.3).
    + [("tests/test_server_mdns.py", n) for n in (
        "test_the_records_name_the_server_by_its_id_alone",
        "test_only_this_computer_s_own_home_networks_are_answered",
        "test_only_its_own_questions_are_answered",
        "test_the_questions_are_read_as_from_outside",
        "test_it_stays_quiet_while_the_api_does_not_run")]
    + [("tests/test_server_pair.py", n) for n in (
        "test_the_qr_holds_exactly_what_the_design_says",
        "test_a_qr_is_read_as_from_outside")]
    + [("tests/test_server_api.py", n) for n in (
        "test_the_page_shows_the_qr_beside_the_code_only_on_this_computer",)]
    + [("tests/test_demo_server.py", n) for n in (
        "test_a_demo_server_pairs_and_keeps_away_from_this_computer_s_settings",
        "test_a_planted_link_never_leads_the_demo_to_this_computer_s_settings")]
    + [("tests/test_server_autostart.py", n) for n in (
        "test_what_starts_is_this_copy_as_a_plain_server",
        "test_the_unit_says_what_starts_and_nothing_more",
        "test_a_unit_of_our_name_not_ours_is_refused_and_left_as_it_is",
        "test_a_program_another_account_could_change_is_refused",
        "test_what_the_portal_said_is_never_synced_nor_in_a_backup")]
    + [("tests/test_meet.py", n) for n in (
        "test_a_find_secret_gives_the_same_slot_and_key_in_every_version",
        "test_a_blob_opens_with_its_own_key_under_its_own_slot_and_nothing_else",
        "test_what_the_site_gets_is_the_slot_the_credential_and_sealed_bytes",
        "test_the_find_secret_is_never_sent_to_the_site",
        "test_a_revoked_devices_slot_goes_and_turning_it_off_takes_every_slot_away",
        "test_nothing_is_kept_there_offline_or_from_a_modified_build",
        "test_an_older_blob_than_the_server_said_is_not_taken",
        "test_the_check_reaches_the_server_with_a_name_of_its_own_and_nothing_more")],
    "together": [("tests/test_together.py", n) for n in (
        "test_an_unsigned_message_never_speaks_for_anyone",
        "test_an_old_frame_handed_again_after_a_rejoin_is_ignored",
        "test_an_old_frame_handed_again_after_a_restart_is_ignored_whatever_the_relays_clock",
        "test_the_rooms_credential_comes_from_the_stretched_code_and_is_none_of_the_others",
        "test_an_old_code_of_eight_joins_nothing")],
}

# Every host the app's code names - what the page's two searches find
# (site/transparency/<lang>.html, part 4), and quoted IP addresses besides -
# and what it is to the page: "talks" - the
# app connects to it (when, the page says); "link" - only an address shown or
# opened in your browser; "name" - not a place the app goes (an example, a
# site yt-dlp is used for, an XML name). The page's own words explain each
# "talks" and "link" host by its group.
HOSTS: dict[str, tuple[str, str]] = {
    "dopeiptv.org": ("talks", "ours"),
    "api.github.com": ("talks", "github"),
    "github.com": ("talks", "github"),
    "api.themoviedb.org": ("talks", "tmdb"),
    "image.tmdb.org": ("talks", "tmdb"),
    "www.themoviedb.org": ("link", "tmdb"),
    "api.opensubtitles.com": ("talks", "opensubtitles"),
    "www.opensubtitles.com": ("link", "opensubtitles"),
    "api.trakt.tv": ("talks", "trakt"),
    "trakt.tv": ("talks", "trakt"),
    "auth.trakt.tv": ("link", "trakt"),
    "app.trakt.tv": ("link", "trakt"),
    "api.simkl.com": ("talks", "simkl"),
    "simkl.com": ("link", "simkl"),
    "plex.tv": ("talks", "plex"),
    "app.plex.tv": ("link", "plex"),
    "all.api.radio-browser.info": ("talks", "radio"),
    "api.radio-browser.info": ("talks", "radio"),
    "radio-browser.info": ("name", "radio"),
    "api.hdhomerun.com": ("talks", "hdhomerun"),
    "json.schedulesdirect.org": ("talks", "sd"),
    "itunes.apple.com": ("talks", "itunes"),
    "mzstatic.com": ("talks", "itunes"),
    "api.listenbrainz.org": ("talks", "listenbrainz"),
    "huggingface.co": ("talks", "whisper"),
    "cph-p2p-msl.akamaized.net": ("talks", "demo"),
    "demo.unified-streaming.com": ("talks", "demo"),
    "test-streams.mux.dev": ("talks", "demo"),
    "cdn.bitmovin.com": ("talks", "demo"),
    "storage.googleapis.com": ("talks", "demo"),
    "devstreaming-cdn.apple.com": ("talks", "demo"),
    "1.1.1.1": ("talks", "dns"),
    "1.0.0.1": ("talks", "dns"),
    "9.9.9.9": ("talks", "dns"),
    "149.112.112.112": ("talks", "dns"),
    "8.8.8.8": ("talks", "dns"),
    "8.8.4.4": ("talks", "dns"),
    "solecraft.se": ("link", "ours"),
    "www.imdb.com": ("link", "imdb"),
    "www.twitch.tv": ("name", "web"),
    "twitch.tv": ("name", "web"),
    "youtube.com": ("name", "web"),
    "youtube-nocookie.com": ("name", "web"),
    "kick.com": ("name", "web"),
    "vimeo.com": ("name", "web"),
    "rumble.com": ("name", "web"),
    "dailymotion.com": ("name", "web"),
    "bilibili.com": ("name", "web"),
    "www.youtube.com": ("talks", "trailer"),
    "googlevideo.com": ("talks", "youtubelive"),
    "tv4.se": ("name", "example"),
    "svt1.se": ("name", "example"),
    "svt1hd.se": ("name", "example"),
    "www.itunes.com": ("name", "xml"),
    "schemas.xmlsoap.org": ("name", "xml"),
    "purl.org": ("name", "xml"),
    "www.w3.org": ("name", "xml"),
    "subsonic.org": ("name", "xml"),
    "homeassistant.local": ("name", "example"),
    "myhome.duckdns.org": ("name", "example"),
    "ts.net": ("name", "suffix"),
    "bouquets.tv": ("name", "file"),
}
# Hosts that are made up (RFC 2606 examples and the like): left out.
_EXAMPLE = re.compile(r"(^|\.)(example(\.(com|org|net))?|invalid|test|localhost)$")
_HOST_IN = re.compile(
    r"""https?://(\[[0-9a-fA-F:]+\]|[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"""
    r"""|["']\.?([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:org|com|net|info|tv|io|dev|se|app))["']"""
    r"""|["'](?:https?://)?((?:\d{1,3}\.){3}\d{1,3})(?::\d+)?[/"']""")


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _spans(tree: ast.Module, names: list[str], path: str) -> list[tuple[int, int]]:
    """The first and last line of each name: a function or class with its
    decorators and docstring, an assignment, or Class.method."""
    out = []
    for name in names:
        cls, _, attr = name.rpartition(".")
        body = tree.body
        if cls:
            node = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls), None)
            if node is None:
                raise SystemExit(f"{path}: no class {cls}")
            body = node.body
        found = None
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == attr:
                found = n
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                for t in targets:
                    names = t.elts if isinstance(t, ast.Tuple) else [t]
                    if any(isinstance(e, ast.Name) and e.id == attr for e in names):
                        found = n
            if found is not None:
                break
        if found is None:
            raise SystemExit(f"{path}: no {name}")
        first = min([found.lineno] + [d.lineno for d in getattr(found, "decorator_list", [])])
        out.append((first, found.end_lineno or found.lineno))
    return out


def _merge(spans: list[tuple[int, int]], lines: list[str]) -> list[tuple[int, int]]:
    """Spans in order, joined where only blank lines and comments lie between."""
    out: list[list[int]] = []
    for a, b in sorted(spans):
        if out:
            gap = lines[out[-1][1]:a - 1]
            if all(not ln.strip() or ln.strip().startswith("#") for ln in gap):
                out[-1][1] = max(out[-1][1], b)
                continue
        out.append([a, b])
    return [(a, b) for a, b in out]


def _comments_above(lines: list[str], a: int) -> int:
    """The line a span starts on, with the comment lines right above it."""
    while a > 1 and lines[a - 2].strip().startswith("#"):
        a -= 1
    return a


def excerpt(root: str, ref: str, block: dict) -> list[dict]:
    path = block["path"]
    with open(os.path.join(root, path), encoding="utf-8") as fh:
        text = fh.read()
    lines = text.splitlines()
    if "names" in block:
        spans = [(_comments_above(lines, a), b)
                 for a, b in _spans(ast.parse(text), block["names"], path)]
        spans = _merge(spans, lines)
    else:
        found = [i for i, ln in enumerate(lines, 1) if re.search(block["from"], ln)]
        # The newest round's, where a file says the same in every round (a runbook).
        start = (found[-1] if block.get("last") else found[0]) if found else None
        if start is None:
            raise SystemExit(f"{path}: nothing matches {block['from']!r}")
        end = next((i for i, ln in enumerate(lines[start:], start + 1) if re.search(block["to"], ln)),
                   None)
        if end is None:
            raise SystemExit(f"{path}: no end for {block['from']!r}")
        spans = [(_comments_above(lines, start), end)]
    return [{"path": path, "start": a, "end": b,
             "url": f"{REPO}/blob/{ref}/{path}#L{a}-L{b}",
             "code": "\n".join(lines[a - 1:b])} for a, b in spans]


def code_of(app: str, app_ref: str, site: str, site_ref: str) -> dict:
    out: dict[str, list[dict]] = {}
    for part, blocks in CODE.items():
        out[part] = []
        for block in blocks:
            parts = []
            for b in [block] + block.get("with", []):
                root, ref = (app, app_ref) if b["repo"] == "app" else (site, site_ref)
                parts += [dict(p, repo=b["repo"]) for p in excerpt(root, ref, b)]
            out[part].append({"id": block["id"], "parts": parts})
    return out


def tests_of(app: str, app_ref: str) -> dict:
    out: dict[str, list[dict]] = {}
    for part, names in TESTS.items():
        out[part] = []
        for path, name in names:
            with open(os.path.join(app, path), encoding="utf-8") as fh:
                text = fh.read()
            (a, b), = _spans(ast.parse(text), [name], path)
            out[part].append({"name": name, "path": path, "url": f"{REPO}/blob/{app_ref}/{path}#L{a}-L{b}"})
    return out


def hosts_of(app: str, app_ref: str) -> list[dict]:
    """Every host the app's code names, with its first few places."""
    seen: dict[str, list[tuple[str, int]]] = {}
    for top, _dirs, files in os.walk(os.path.join(app, "dopeiptv")):
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            full = os.path.join(top, f)
            rel = os.path.relpath(full, app)
            with open(full, encoding="utf-8") as fh:
                for no, line in enumerate(fh, 1):
                    for m in _HOST_IN.finditer(line):
                        host = (m.group(1) or m.group(2) or m.group(3) or "").strip("[]").lower()
                        if not host or _EXAMPLE.search(host) or host.startswith("127.") \
                                or re.fullmatch(r"(10|192\.168|169\.254)(\.\d+)*|0\.0\.0\.0|255(\.255)*", host) \
                                or re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host) and host not in HOSTS:
                            continue
                        seen.setdefault(host, []).append((rel, no))
    unknown = sorted(h for h in seen if h not in HOSTS)
    if unknown:
        raise SystemExit("hosts the page does not explain yet (add them to HOSTS and the page): "
                         + ", ".join(unknown))
    out = []
    for host in sorted(seen, key=lambda h: (HOSTS[h][0] != "talks", HOSTS[h][1], h)):
        kind, group = HOSTS[host]
        places = seen[host]
        out.append({"host": host, "kind": kind, "group": group, "count": len(places),
                    "where": [{"path": p, "line": n, "url": f"{REPO}/blob/{app_ref}/{p}#L{n}"}
                              for p, n in places[:3]]})
    return out


# -- the examples: the code above, run here ---------------------------------------

_REPORT = r'''
import json, sys
from dopeiptv.core import report
sources = [{"name": "My IPTV", "server": "http://line.example-tv.net:8080",
            "username": "kalle77", "password": "secret123"}]
personal = report.personal_values(sources, channels=["SVT1 HD"], titles=["The Bridge S02E03"])
log = """12:04:31 INFO player: opening http://line.example-tv.net:8080/live/kalle77/secret123/4711.ts
12:04:33 WARNING player: SVT1 HD dropped, reconnecting from 192.168.1.20 (aa:bb:cc:dd:ee:ff)
12:05:10 INFO history: The Bridge S02E03 resumed at 31:20
12:05:12 ERROR epg: token=abc123def failed for kalle.anka@example.com in /home/kalle/.config/dopeiptv
12:05:14 INFO source: My IPTV logged in as kalle77"""
print(json.dumps({"before": log, "after": report.scrub(log, personal)}))
'''

# Where a login is kept, and what the log makes of it: the settings folder
# and file as the app leaves them, and a few lines through the log's own
# filter - with Kalle's user name and password registered, as the client
# registers them when it is made.
_LOGINS = r'''
import json, logging, os, stat, tempfile
from dopeiptv.core import log, settings_files
folder = os.path.join(tempfile.mkdtemp(), ".config", "dopeIPTV")
path = os.path.join(folder, "dopeIPTV.conf")
settings_files.keep_private(path)
files = "\n".join(stat.filemode(os.stat(p).st_mode) + "  " + n
                  for p, n in ((folder, "~/.config/dopeIPTV/"), (path, "~/.config/dopeIPTV/dopeIPTV.conf")))
log.register_secrets("kalle77", "secret123")
lines = [("player: opening %s", ("http://line.example-tv.net:8080/live/kalle77/secret123/4711.ts",)),
         ("client: GET %s", ("http://line.example-tv.net:8080/player_api.php?username=kalle77"
                             "&password=secret123&action=get_live_categories",)),
         ("mpv: %s", ("Failed to open http://line.example-tv.net:8080/live/kalle77/secret123/4712.ts",)),
         ("source: logged in as %s", ("kalle77",))]
before, after = [], []
for msg, args in lines:
    rec = logging.LogRecord("dopeiptv", logging.INFO, "", 0, msg, args, None)
    before.append(rec.getMessage())
    log._RedactFilter().filter(rec)
    after.append(rec.getMessage())
print(json.dumps({"files": files, "before": "\n".join(before), "after": "\n".join(after)}))
'''

# What The Movie Database is asked for a poster: the request caught before
# it goes, from the app's own client.
_WATCHING = r'''
import json
from dopeiptv.providers import metadata
asked = {}
class Caught(Exception):
    pass
class Requests:
    def get(self, url, params=None, timeout=None):
        asked.update(url=url, params=dict(params or {}))
        raise Caught()
metadata.requests = Requests()
try:
    metadata.TmdbClient("<the app's key>").fetch_details("The Bridge", "series", 2011)
except Caught:
    pass
print(json.dumps({"tmdb": "GET " + asked["url"] + "\n" + json.dumps(asked["params"], ensure_ascii=False, indent=1)}))
'''

_SYNC = r'''
import base64, json
from dopeiptv.core import sync
code = sync.new_code()
slot, key = sync.derive(sync.parse_code(code))
doc = {"v": 1, "c": {"favorites": {"chan|SVT1 HD": {"t": 1763550000, "v": {"name": "SVT1 HD"}}},
                     "settings": {"theme": {"t": 1763550000, "v": "midnight"}}}}
doc = sync._counted(doc, 3)        # the third upload: its counter, locked with the rest
blob = base64.b64encode(sync.seal(key, doc)).decode("ascii")
print(json.dumps({"code": code, "inside": json.dumps(doc, ensure_ascii=False, indent=1),
                  "request": "PUT " + sync.ENDPOINT + slot,
                  "body": json.dumps({"version_seen": 0, "blob": blob})}))
'''

_TOGETHER = r'''
import base64, json
from dopeiptv.core import together
code = "K7PQM-2XDH9"
room, key = together.derive(code)
me = together.new_identity()
here = together.Room(code, me.id, "Kalle", together.Clock())
media = together.Media(kind="episode", name="The Bridge S02E03", title="the bridge",
                       year=2011, season=2, episode=3)
msg = here.publish(media, True, 1880.0)
frame = together.seal(key, room, msg, me)
inside = together.encode(msg, room, me).decode("utf-8")
print(json.dumps({"code": code, "inside": inside,
                  "request": "POST " + together.ENDPOINT + room,
                  "member": together.MEMBER_HEADER + ": " + me.id,
                  # The room's credential, from 1.6.11 (an older app sends none).
                  "auth": together.AUTH_HEADER + ": " + together.auth_of(code)
                          if hasattr(together, "auth_of") else "",
                  "size": len(frame), "body": base64.b64encode(frame).decode("ascii")}))
'''

_PRIVATE = r'''
import json
from dopeiptv.core import privacy
privacy.set_private(False)
off = "playing: " + str(privacy.for_log("The Bridge S02E03"))
privacy.set_private(True)
on = "playing: " + str(privacy.for_log("The Bridge S02E03"))
print(json.dumps({"off": off, "on": on}))
'''

_UPDATES = r'''
import json
from datetime import datetime, timezone
from dopeiptv.core import updates, build_check
out = {"agent": "User-Agent: " + updates.user_agent(),
       "build": build_check.HEADER + ": " + " | ".join(
           (build_check.OFFICIAL, build_check.SOURCE, build_check.MODIFIED))}
try:                                    # since the release after 1.7.1
    from dopeiptv.core import usage_count
except ImportError:
    usage_count = None
if usage_count is not None:
    # A copy's first check ever, first started in June 2026.
    at = datetime(2026, 11, 30, 20, tzinfo=timezone.utc).timestamp()
    first = datetime(2026, 6, 14, 9, tzinfo=timezone.utc).timestamp()
    out["count"] = usage_count.HEADER + ": " + usage_count.due("", at, first).header
print(json.dumps(out))
'''

_SITE = r'''
import json, sys
sys.path.insert(0, "donate")
import stats_collect as s
from datetime import date
s.secrets.token_bytes = lambda n: bytes(range(1, n + 1))      # the seal's nonce, made up too
s.counted = lambda addr: True                                   # a documentation address, counted as a public one
state = {"_keys": s.MonthKeys(date(2026, 11, 19), keys={"2026-11": "0" * 64})}
ip, ua = "203.0.113.7", "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
line = {"ip": ip, "t": "2026-11-19T21:04:31+01:00", "m": "POST",
        "u": "/hit?p=%2Fhelp%2F&ev=view&t=&x=&n=&s=&l=sv&bl=sv-SE&w=1920&h=1080&hl=&r=https%3A%2F%2Fduckduckgo.com%2F",
        "s": 204, "a": ua, "l": "sv"}
class Geo:
    def country(self, addr): return "SE"
visits = s.Visits({}, state)
s._page_line({"days": {}}, state, line, Geo(), visits)
leave = dict(line, t="2026-11-19T21:05:19+01:00",
             u="/hit?p=%2Fhelp%2F&ev=leave&t=48&x=&n=&s=&l=sv&bl=&w=&h=&hl=&r=")
s._page_line({"days": {}}, state, leave, Geo(), visits)
(visit,) = visits.day("2026-11-19")
kept = s.at_rest(visit, "2026-11-19", state)
print(json.dumps({"log": json.dumps(line), "visit": json.dumps(kept, ensure_ascii=False),
                  "anon": json.dumps(s.funnel_of([kept]), ensure_ascii=False)}))
'''


def shorten(text: str, keep: int = 44) -> str:
    """A long value as its start and its end - the same in every language."""
    return text if len(text) <= 2 * keep + 1 else text[:keep] + "…" + text[-keep // 2:]


def run(root: str, script: str, env: dict | None = None) -> dict:
    """*script* run with *root* first on the path, as a fresh interpreter."""
    full = {**os.environ, **(env or {})}
    head = f"import sys; sys.path.insert(0, {root!r})\n"
    out = subprocess.run([sys.executable, "-I", "-c", head + script], cwd=root, env=full,
                         check=True, capture_output=True, text=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def examples_of(app: str, site: str) -> dict:
    # A person's computer as the example has it: the home folder and the user
    # name the report's cleaning takes out are Kalle's.
    kalle = {"HOME": "/home/kalle", "USER": "kalle", "LOGNAME": "kalle", "USERNAME": "kalle"}
    rep, syn, tog = run(app, _REPORT, kalle), run(app, _SYNC), run(app, _TOGETHER)
    pri, upd, web = run(app, _PRIVATE), run(app, _UPDATES), run(site, _SITE)
    lgn, wat = run(app, _LOGINS), run(app, _WATCHING)
    blob = json.loads(syn["body"])["blob"]

    def pretty(text: str) -> str:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=1)
    # Each as the page shows it (site/transparency/<lang>.html: <!--tp:ex PART KEY-->).
    return {
        "logins": {"files": lgn["files"], "before": lgn["before"], "after": lgn["after"]},
        "watching": {"tmdb": wat["tmdb"]},
        "reports": {"before": rep["before"], "after": rep["after"]},
        "sync": {"inside": syn["inside"],
                 "request": syn["request"] + "\n" + json.dumps({"version_seen": 0, "blob": shorten(blob)})},
        "together": {"inside": tog["inside"],
                     "request": "\n".join(x for x in (tog["request"], tog["member"], tog["auth"]) if x)
                     + "\n\n" + shorten(tog["body"])},
        "private": {"lines": pri["off"] + "\n" + pri["on"]},
        "updates": {"lines": "\n".join(x for x in (upd["agent"], upd["build"], upd.get("count")) if x)},
        "website": {"log": web["log"], "visit": pretty(web["visit"]), "anon": pretty(web["anon"])},
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--app", required=True, help="a checkout of the app at --ref")
    ap.add_argument("--ref", required=True, help="the app's version: a tag, or a commit")
    ap.add_argument("--site-ref", default="", help="this checkout's commit on GitHub (HEAD)")
    ap.add_argument("--out", default="site/transparency.json")
    a = ap.parse_args(argv)
    site = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app = os.path.abspath(a.app)
    commit = git(app, "rev-parse", "HEAD")
    tagged = git(app, "rev-parse", a.ref + "^{commit}")
    if commit != tagged:
        raise SystemExit(f"{app} is at {commit[:12]}, not at {a.ref} ({tagged[:12]})")
    site_ref = a.site_ref or git(site, "rev-parse", "HEAD")
    shown = sorted({b["path"] for blocks in CODE.values() for blk in blocks
                    for b in [blk] + blk.get("with", []) if b["repo"] == "site"})
    if git(site, "status", "--porcelain", "--", "donate", *shown):
        raise SystemExit("donate/ or a file the page shows has changes not committed: "
                         "the links would not match")
    with open(os.path.join(app, "dopeiptv/__init__.py"), encoding="utf-8") as fh:
        found = re.search(r'__version__ = "([^"]+)"', fh.read())
    version = found.group(1) if found else ""
    # Written between two releases, from a commit past the last tag: the page
    # says which, as the app's own BUILD_VERSION does from a checkout
    # ("1.7.3 (v1.7.3-95-g1354fad)"), never the release's number alone.
    try:
        released = git(app, "rev-parse", f"v{version}^{{commit}}") if version else ""
    except subprocess.CalledProcessError:
        released = ""
    if version and released != commit:
        try:
            version += f" ({git(app, 'describe', '--tags', '--match', 'v[0-9]*', '--always', commit)})"
        except subprocess.CalledProcessError:
            version += f" ({commit[:12]})"
    data = {"ref": a.ref, "commit": commit, "version": version,
            "site_ref": site_ref, "made": time.strftime("%Y-%m-%d"),
            "code": code_of(app, a.ref, site, site_ref),
            "tests": tests_of(app, a.ref),
            "hosts": hosts_of(app, a.ref),
            "examples": examples_of(app, site)}
    with open(os.path.join(site, a.out), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    n = sum(len(p["parts"]) for blocks in data["code"].values() for p in blocks)
    print(f"{a.out}: {n} excerpts, {len(data['hosts'])} hosts, app {a.ref} ({commit[:12]}), "
          f"site {site_ref[:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
