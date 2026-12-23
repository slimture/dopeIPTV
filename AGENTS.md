# AI Agent Guide

This document helps any AI coding assistant - whichever model or tool it
is (Claude Code, Codex, Gemini CLI, Copilot, Cursor, Aider, a local
model, ...) - and any new human contributor work effectively with the
dopeIPTV codebase.  It is the single source of these instructions:
`CLAUDE.md`, `GEMINI.md` and `.github/copilot-instructions.md` only point
here.  It is kept short, since every session loads it whole: what one
module does belongs in [`docs/MODULES.md`](docs/MODULES.md), not here.

**Start here:**

1. This file - the rules, the conventions, the quality gate; what each
   module owns is looked up in [`docs/MODULES.md`](docs/MODULES.md).
2. [`docs/MAINTAINING.md`](docs/MAINTAINING.md) - branches, CI, how a
   release is cut, the website, keys and accounts, open work.
3. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and
   [`docs/DEVELOPER_NOTES.md`](docs/DEVELOPER_NOTES.md) - how the parts
   fit together and why.

**Four rules above all others:** stability first - never break video
playback; Linux is the primary platform and a change for macOS or
Windows must not make Linux worse; one connection - assume the account
allows one connection to the provider (nearly every account does), so
nothing may open a second one by itself: a feature that needs one is off
until the person turns it on knowing what it costs, and asks first when
the limit is full or unknown; run the quality gate yourself before you
say something works.

**Playback is changed only with the maintainer's yes, asked for first.**
That holds for every change that can reach the picture or the sound, even
one meant for something else: `dopeiptv/media/`, `ui/multiview_cell.py`,
`ui/mw_popout.py`, the playback path in `ui/main_window.py`, the rewind
buffer (`core/dvr_*.py`), what a stream is opened with (`core/nerd.py`,
`net_bridge.py`, `manifest_pick.py`, `decrypt_here.py`, `hwdec.py`,
`host_libs.py`, `video_mode.py`) and the bundled player
(`packaging/linux-media/`). Say what it touches and what could go wrong,
and wait. Before it is pushed, compare it with the last stable release in
the mini player, full screen and the pop-out, on Wayland too, and say what
was measured; `tests/test_fullscreen_wayland.py` plays in full screen on a
real compositor. A problem elsewhere - a server's answer, a list - is
solved there, never by holding back the picture: a frame that is not drawn
is a frozen picture for somebody.

**And a fifth, as binding: security and privacy.** dopeIPTV is to be
known for being open, private and very hard to attack. Every change and
every new feature follows [the security and privacy rules](#security-and-privacy-rules)
below; a change that cannot follow one stops and asks.

## Security and privacy rules

They hold for every change, however small, and for every new feature.
Each one names where it is already done right - copy that, do not invent
a new way. The threat model behind them (who could attack, what stops
them, what is honestly left) is [`docs/SECURITY.md`](docs/SECURITY.md).

1. **Nothing leaves without a reason the person can see.** Every outbound
   connection is something the person did (opened, sent, turned on), or
   an automatic one the transparency page lists (the update check). A new
   host or a new kind of data sent is added, in the same change, to the
   transparency page's hosts (`tools/transparency.py` `HOSTS`,
   `site/transparency/*.html` on the `website` branch), to the privacy
   policy if dopeiptv.org keeps anything of it, and to `docs/FEATURES.md`.
2. **dopeiptv.org's services** go through `build_check.secure` (https to
   dopeiptv.org itself), `allow_redirects=False`, never carry a login of
   the person's readable (`core/site_out.py`, checked in the one adapter
   every request takes), never from a modified
   build (`build_check.allowed`), and carry nothing that says who asks: no
   account, name, title or address. A value the server
   could use to tell people apart is a hash or a code from the person's
   own secret (`report.py`'s answer codes, `sync.auth_of`), never an id
   the app makes up and keeps. What the server keeps, and how long, its
   docstring and the privacy policy say - and only that is kept.
3. **Third parties** (TMDB, Trakt, Simkl, OpenSubtitles, radio-browser,
   Plex.tv, GitHub...): https with certificate checks (never
   `verify=False`; `core/cert_pin.py` reading a certificate before pinning
   it is the one exception), the least the service needs, and nothing
   about a private playback unless the person asks for it right then.
4. **Private viewing.** Anything that keeps or sends what plays asks
   `privacy.playback_private(kind, key)` (or `private_key`) for that very
   playback - never the switch alone - and keeps and sends nothing. A
   title, channel, programme or address in a log goes through
   `privacy.for_log`.
5. **Everything from outside is hostile**: providers, guides, boxes and
   servers on the network, files, subtitles, images, web services, the
   phone remote's and server mode's clients, a backup being restored. It
   is size-limited while it is read (`epg.read_capped`), parsed with the
   safe helpers (no XML entities or DTDs - `epg.refuse_entities` -,
   bounded nesting, no regex that can run away), numbers range-checked,
   never shown as markup (`Qt.TextFormat.PlainText`, `ui/widgets.plain_text`;
   a message or a question through `ui/message_box.py`, plain text by
   itself - never QMessageBox or QInputDialog: `tests/test_security_rules.py`),
   never an address the app then fetches unless it is one the app should
   (no `file:`, no internal address an outsider chose), never a path
   outside the folder it belongs in, and never unpickled: no pickle in the
   app (`tests/test_security_rules.py`). A source on the internet's stream,
   picture and guide addresses never name this computer or a link-local
   host (`core/stream_address.py`; AceStream's engine on port 6878 the one
   exception), and the app's own requests never land there nor follow a
   redirect inward, whatever a name resolves to (`core/dest_guard.py`: a
   new way to make requests goes through `core/_lazy_requests.py`'s
   session or `core/net_adapter.py`, never around them); what a program
   the app starts on a stream fetches itself - an HLS list's segments, its
   keys, its redirects - goes through the bridge, which judges each
   connection the same way (`core/net_bridge.py`: `guard_for`, `Policy`).
6. **Secrets** - logins, tokens, the sync and room codes, keys - stay in
   the settings files (0600 in a 0700 folder, `core/settings_files.py`).
   Never in a log (`core/log.py`'s filter is the net, not the plan: do not
   log them), a report (`core/report.py` scrubs, with the person's own
   values), a URL that is logged, a crash file, a cache, or a backup the
   person did not choose to keep them in. Tokens are compared with
   `hmac.compare_digest`; anything random that guards something comes from
   `secrets`.
7. **Servers on this computer or the network** bind only where they must
   (loopback unless the feature is for the network), take a token of 128
   bits or more on every request (the HDHomeRun protocol's endpoints, for
   the devices the person lets in without it, are the exception - see
   `home_server.open_to`; by default they take the token in their own
   address; the Xtream output's logins - a player's name and 8 characters,
   typed with a TV's remote, at home and in the tunnel alone, guesses
   counted per user name - another, `core/server_devices`,
   `server_xtream.Guesses`; the shared folders over DLNA a third - a TV's
   own media app carries no token, so only the devices that tuner's door
   lets in, never through WireGuard's door: `services/server_dlna.py`),
   check the Host header against DNS rebinding and
   the Origin / Sec-Fetch-Site so a web page cannot use them, limit sizes,
   headers and time, never serve a file outside their folder, and give
   their pages a CSP of their own hashes (`core/phone_page.py`). One
   server alone may answer the internet - the home server's API
   (`services/server_api.py`), only while the person turned *Reach from
   away* on: TLS, a paired device's token and its hidden name, which a
   connection from outside asks for before a certificate is sent
   (`core/tls_hello.py`, `core/remote_find.py`), on a budget of its own,
   never pairing nor `/metrics`; nothing else answers a public address
   (`tests/test_security_rules.py`).
8. **Programs the app starts** get an argument list, never a shell; text
   from outside goes where it cannot be read as an option; a source's
   address never in their arguments, which every account on a Linux
   computer reads - the app's own pipe (`recording.Feed`), an alias through
   the bridge with the bridge in their environment (`net_bridge.Bridge.alias`,
   `child_env`), or a private file (`player_exec.private_file`); ffmpeg reads
   only the protocols the job needs; the command after a recording runs as
   the person wrote it, never with outside text spliced into its words
   (`core/rec_extras.py`).
9. **Cryptography** only from what is here - `core/chacha20poly1305.py`,
   `core/ed25519.py`, HKDF in `core/sync.py`, `hashlib`, `hmac`,
   `secrets` - used the way it is already used. A new scheme needs a
   written design, test vectors and a line on the transparency page.
10. **Updates and builds**: only what the signed checksum list names is
    installed (`selfupdate.signed_asset`), and nothing the app downloads to
    run is trusted by a list downloaded beside it (`core/ytdlp_pin.py`: the
    build checks the signature); the update key signs only in its own step,
    the build jobs have the build key alone; downloads follow redirects only
    over https (`selfupdate._get_https`); a new dependency needs a reason
    in its commit and a pinned version; workflows keep least privilege and
    pinned actions.
11. **Transparency**: a change to anything the transparency page shows
    updates the page's words and its code excerpts (`tools/transparency.py`)
    in the same round, and the page never claims more than the code does.
    Honest limits are written down, not left out.
12. **Tests**: every rule a change touches has a test that fails when the
    rule is broken; `tests/test_security_rules.py` holds the ones that read
    the whole code base, and a new exception there needs its reason beside
    it.
13. **Reviews**: every round of work is reviewed for these rules before it
    is pushed, and the round recorded in `docs/SECURITY_REVIEWS.md`. An
    independent AI's look through the review kit (`tools/review_kit.py
    --app <checkout> --ref testing` on the `website` branch, its `ALL.txt`)
    is optional - offered when the maintainer asks for it, never a
    requirement before a release.

## Modules

The code is in five layers under `dopeiptv/`: `core/` (settings, stores,
background work, no window), `providers/` (sources and services asked over the
network), `media/` (the player), `services/` (what runs without a window: the
home server, sharing) and `ui/` (everything on screen). Imports go one way:
`ui` may use all of them, `services` builds on `providers` and `core`, `media`
and `providers` use `core`, and `core` depends on nothing above it
(`docs/ARCHITECTURE.md` has the map).

**What each module owns is in [`docs/MODULES.md`](docs/MODULES.md), a row per
module. Read the rows of the modules you change before you change them** -
they hold the rules a module keeps and why - and only those: the file is far
too long to load whole.

```bash
grep -F '`core/recording.py`' docs/MODULES.md | grep '^| '   # one module's row
grep -n 'rewind buffer' docs/MODULES.md | cut -c1-200       # which modules own something
```

What a change does to a module's job goes into its row in the same commit; a
new module gets a row (`tests/test_modules_doc.py`).

`ui/main_window.py` is a thin composition root: the real behaviour lives in
the `mw_*` mixins beside it, listed by what they do under "The window's
mixins" in the same file. The playback path and the window's close stay in
`main_window.py` - keep them there.

When making changes:

- **UI changes**: find the method by name across `ui/main_window.py` and
  the `mw_*` mixins (e.g. `open_settings` lives in `mw_settings.py`; the
  window's widgets are made in `mw_build.py` and `mw_build_detail.py`).
  A mixin method resolves on `MainWindow` via MRO, so a pure move between
  them never changes behaviour.
- **Playback**: `media/embedded.py` for the in-app player (its DVR row
  and timeshift timeline in `media/rewind_bar.py`; its tracks, overlays,
  pop-out mirror, sound effects, sleep timer and stats in the mixins
  beside it - each has its row in `docs/MODULES.md`), `media/players.py` for external
  players.
- **Theme/style**: `ui/theme.py` contains `THEMES`, `ACCENTS`, palette
  dict `P`, and `build_style()`.
- **Data/API**: `providers/client.py` for HTTP calls, `core/stores.py`
  for persistence, `providers/epg.py` for programme data.
- **Recording**: `core/recording.py` is self-contained; the
  `mw_recording` mixin calls its public API, and `dopeiptv --server`
  drives the same manager without a window (`services/server_recorder.py`).
  Both may run at once: `core/rec_claims.py` makes sure one of them alone
  records each scheduled job - a change to when or how a job starts keeps
  its claim (`_claim` before `may_open`, `_claims_settle` after).

## Conventions

- Python 3.11+, `from __future__ import annotations` in every file
- PyQt6 (not PyQt5) - all Qt imports use the PyQt6 namespace
- No comments unless the "why" is non-obvious
- Type hints on public method signatures
- UI strings, comments, docstrings, and commits in English
- Every control has words a screen reader can say (`ui/a11y.py`): an icon
  or a glyph alone gets an accessible name - the tooltip's words without its
  key, an existing string -, a field its label's, a painted list's model an
  `AccessibleTextRole` with what its row shows (never more than the screen
  shows: private viewing reads out nothing the picture does not); Tab reaches
  it in a sensible order and its focus shows; nothing opens a window because
  the keyboard came to rest on it, and nothing keeps Tab in.
- `P` dict from `ui/theme.py` for all colors (never hardcode hex)
- `ACCENT` string from `ui/theme.py` for the user's chosen accent color
- A file or a folder the person picks goes through `ui/file_pick.py`
  (`folder`, `open_file`, `open_files`, `save_file`), never QFileDialog's
  static functions
- A message or a question to the person goes through `ui/message_box.py`
  (`information`, `warning`, `error`, `confirm`, `choose`, `get_text`,
  `get_item`, `get_int`, or a `MessageDialog` of its own), never
  QMessageBox or QInputDialog - its words as they are, never through
  `plain_text` (it shows them as words by itself)

## Common tasks

**Add a new dialog**: create a class in `ui/dialogs.py` - or, for a
feature with windows of its own, in a module beside it as
`ui/feedback_dialogs.py` and `ui/backup_dialogs.py` are - import it where
it is used, wire it to a menu action.

**Add a new setting**: add the QSettings key read/write in the builder of
the page it belongs to - `build_<page>(ctx)` in its group's module
(`ui/set_watch.py`, `ui/set_content.py`, `ui/set_services.py`,
`ui/set_system.py`; Nerd's in `ui/nerd_settings.py`): a `card.row()` or
`card.toggle()`, run the first time the page is shown or searched - never
as the window opens - and the write-back in that page's
`commit_<page>(put, changed, final)` beside it. What the builders share
(`own()`, `nerd_link()`, `soon`...) is `SettingsContext` in
`ui/mw_settings.py`. Rows are found by the Settings search automatically.
Typing builds the remaining groups in steps. The command palette can
also build them without showing them. Defer provider lookups to a real
page visit (`SettingsPage.on_visit`) or an explicit user action. Keep the
first visit working after a search and after indexing the commands.
Never show a widget before it is in a row (`setVisible(True)` on one with
no parent is a window of its own: on GNOME the pointer spins for seconds);
`tests/test_settings_lazy.py` fails on one. A number takes a `Stepper` (not a bare `QSpinBox`), a
time offset a `DurationSpin` and a size a `SizeSpin`, each in a `Stepper`;
a set of on/off choices of one kind takes `Chip`s in a `ChipGroups` rather
than a column of switches. Settings apply as they change (`commit()` in
`open_settings`, debounced, plus once on Close): write the new key there
with `put()`, which stores only what changed. A section is a borderless
surface with hairlines between rows, and controls are filled, not
outlined - don't add borders back, and don't drop the surface either: with
neither, the rows ran together.

**Where a setting goes - decide it before you write it.** Settings are
grouped by what a person is doing: WATCH (Playback, Picture and sound,
Guide, Multiview, Recording, Casting, TV mode and remotes), CONTENT (Sources, Home, Local
files, Posters and info), SERVICES (watch history -
Trakt, Simkl -, Sync, Integrations, Home server), SYSTEM (General, Privacy and data, Appearance, Keyboard
shortcuts, Profiles, Parental lock, Advanced) and NERD (Status, Network, Boxes and lists, Player, Remote
and automation, Diagnostics). Every row there is today, page by page and
section by section with the key it stores, is in
[`docs/SETTINGS_MAP.md`](docs/SETTINGS_MAP.md) - look there first, and add
the new row to it (`tests/test_settings_map.py` checks every page is in one
group, every row on one page, and that the map names every page).

- Put it where someone would look for it, not where the code that reads
  it lives.
- One setting, one place: another page that needs it links to it, never a
  second copy.
- A feature with a few settings gets a section on the page it belongs to,
  not a page of its own; a new page only for a service of its own.
- A source's own option goes in that source's page (`ui/source_page.py`,
  on the tab it belongs to, with an `Origin` mark), marked as its own,
  with the shared one shown as shared.
- A profile's own setting (`core/profiles.py` declares which) stays on the
  page it belongs to, marked "This profile's" (`own()` in `open_settings`,
  shown with two profiles or more); a new one is added to the declared
  split, or it is the household's.
- A Nerd-only option goes under NERD, and the everyday page it belongs
  beside gets one link row to it ("4 Nerd settings for ... -> Nerd >
  Player"): `nerd_link()` in `open_settings`, shown only while Nerd is on.
- If no page fits, stop and ask rather than add a page or a stray row.

**Add a theme**: a palette in `THEMES` (`ui/theme.py`) with every key the
others have, `"light": True` for a light one and `"accent"` for its own
accent colour, plus `theme_<key>` in `i18n.py` and every `locale/*.json`.
`tests/test_theme.py` checks the keys and that the text stays readable.

**Add a new data store**: add a class to `core/stores.py` following the
pattern of `FavoriteStore` or `HistoryStore`.

**Change the channel list appearance**: modify `ChannelDelegate` paint
methods in `ui/channel_list.py`.

## Quality gate

CI (`.github/workflows/ci.yml`) runs on every push/PR - the suite in six
jobs at once, each running four parts of it at once (`tools/test_parts.py`,
`tests/shard.py`; "Lint + tests" the check that sums them up) - reproduce
it locally before committing:

```bash
ruff check dopeiptv tests     # lint (pyflakes + bugbear + comprehensions)
mypy                          # types - scoped to the logic modules today
QT_QPA_PLATFORM=offscreen python3 tools/test_parts.py   # the suite, 4 parts at once
```

`pytest -q` runs it all in one process, as before; the parts are the same
tests in about a third of the time on four processors.

- Prefer `print()` never; log through the shared logger:
  `from ..core.log import log` then `log.info/warning/error/debug(...)`.
  `DOPEIPTV_LOG=debug` shows debug traces; `DOPEIPTV_LOG_FILE=/path` tees
  to a rotating file.
- `mypy` type-checks the pure-logic layer — `providers/` (client, epg,
  epg_index, epg_texts, metadata, diagnostics, oauth_loopback, opensubtitles, dlna,
  cast_feed, stalker, boxes, enigma2, autotimer, bouquets, tvheadend,
  hdhomerun, vdr, dvbviewer, nextpvr, mythtv, satip, dvb, lan_scan,
  cast_devices, radio_browser, airplay_bridge, mediaserver, jellyfin, plex,
  kodi, mdns, simkl, listenbrainz, device_urls, demo, demo_streams, connect_check, downloaded, epg_meta, schedules_direct, podcasts, port_map), `core/` (stores, local_buffer, stream_info,
  dvr_store/ingest/server/session/pool/record, dvr_clip, agent_fallback, updates, log, player_exec, host_libs,
  wakelock, selfupdate, winupdate, macupdate, ed25519, update_keys,
  build_check, gcguard, settings_files, hwdec, player_info, mem_report, contest, account_use, connections, tuners,
  rtsp, dvb_tuner, mirrors, conn_test, health, home_net, nerd, nerd_lists,
  channel_numbers, memory_safe, video_mode, shortcut_keys, palette_match, search_all,
  guide_rows, every_source, genres, sport, sport_watch, channel_variants, optional_tools,
  smart_folders, local_tips, virtual_channels, rec_conflicts, guide_match, podcasts, channel_prefs, http_login, commands, local_search,
  local_art, local_art_cache, nfo, cache_file, local_listing, local_watch, net_shares, m3u_ids, places, cast_watch, cast_receiver, instance,
  nerd_check, privacy, rec_extras, rec_priority, rec_retention, comskip, rec_wake, wake_timer, series_rules, series_plan, rec_claims, rec_close, standby, snap, server_autostart, power_off, start_channel,
  series_view, film_view,
  night_mode, deinterlace, play_speed, snapshot, sound_output, channel_volume, chapters, skip_marks, trickplay, mv_layout, refresh_rate, rec_mp4, viewing_stats, donate_rhythm, profiles, catchup,
  series_continue, mitt, rec_view, music, lyrics, audiotags, url_rewrite, hls_cap, ts_scramble,
  teletext, teletext_subs, ts_analysis, remote_api, exclusive_bind,
  events, mqtt, mqtt_control, multicast, phone_remote, home_gate, expiry, phone_page, web_page, web_page_js, web_page_hls, phone_browse, qr,
  ical, num, names, safe_json, report, review, review_ask, sync, sync_pair, chacha20poly1305, discord_rpc, together, downloads, offline,
  backup, reset, doh, cert_pin, server_identity, tls_hello, remote_find, server_devices, server_pair, server_find, demo_folder, app_folders, server_link, server_download, server_wake, server_admin, server_relay, server_songs, server_viewer, server_watch, library, net_route, net_adapter, net_bridge, live_latency,
  ytdlp, ytdlp_pin, whisper, media_check, usage_count, strm_export, dest_guard, disk_look, tv_input, tv_nav, tv_library, restream, hdhr, server_page, stream_address,
  picture_files, svg_safe, _lazy_requests, pins, safe_xml, tagless, site_out,
  source_files, source_load, category_order, drawn_art, view_size, fav_look, manifest_pick, decrypt_here, key_check, hls_rewrite, dash_rewrite, meet, wireguard, crash_note, player_said) and `services/`
  (failover, fav_carry, search_sources, together, share, home_server, vod_serve, server_api,
  server_events, server_mdns, server_metrics, server_xtream, server_xtream_vod, server_xtream_lib, server_subsonic, server_rec, server_sessions, server_host, server_settings, server_lineup, server_vod, server_continue, server_library, server_dlna, server_transcode, server_subtitles, guide_keeper,
  server_recorder, cast_receiver, server_sync, meet_keeper, wg_keeper, web_player, web_asks, web_play, web_live, web_lists,
  resume, coverart, reminders, mpris, media_session, media_macos, media_windows,
  airplay_macos, notify, background_portal, popular), `media/open_guard.py`, `media/subtitle_text.py`,
  `media/side_music.py`,
  `media/video_macos.py`, `headless.py`, `terminal.py`, `ctl.py`
  and `launcher.py`; see `[tool.mypy] files` in `pyproject.toml`. The Qt
  UI is deliberately out of
  scope (the `mw_*` mixins reference shared `self.<attr>` across classes,
  which mypy reads in isolation as false `attr-defined` errors). Grow the list
  as more non-UI modules gain type hints.
- Bump the version in **both** `dopeiptv/__init__.py` and `pyproject.toml`
  on a release, and add a `<release>` at the top of
  `packaging/io.github.slimture.dopeIPTV.metainfo.xml` (software catalogs
  read the version there) - `tests/test_version.py` fails the build if any
  of them drift.
- **Before deleting, moving or renaming a file under `packaging/`, `docs/`
  or any other committed asset, grep for it INCLUDING hidden directories.**
  Plain `grep -r` and ripgrep both skip `.github/`, so a reference from a
  workflow step is invisible to the obvious check - which is exactly how
  `packaging/io.github.slimture.dopeIPTV.png` was removed while the
  Windows job still built its `.ico` from it, and the release build went
  red. Use `grep -r --include=... . .github` explicitly, or `rg --hidden`.
  `tests/test_packaging_icons.py` now fails on any repo path a workflow
  names that does not exist, so this cannot reach CI again - but the habit
  is cheaper than the test.
- **Replacing a view never drops what the old one did.** Before a view, a
  place or a dialog is replaced, list everything the old one let a person
  do - its controls, what it drives elsewhere (the detail column, the
  player, the phone remote), its keys and menus - and give the new one a
  test for each before the old one goes. Anything left out on purpose is
  asked about first. Issue #75 is why: Home's new Favorite folders in 1.7.3
  lost the A–Z sort, the detail column following what is picked, and the
  channels' wide logos.
- **Branches: app work goes on `testing`, releases go `testing` → `main`,
  the website lives on `website`. No other branches, not even for a CI
  experiment.** A scratch branch pushed to GitHub runs workflows, leaves
  commits and artifacts behind, and confuses the history - and it happened,
  while probing a Windows runner for issue #19. To exercise the Windows
  release job without tagging, run `release.yml` by hand (`workflow_dispatch`)
  on `testing`; the "Attach to release" steps only fire on a tag.
- **Everything read from outside is fuzzed** (`tests/test_fuzz_*.py`,
  the fuzzer `tests/fuzz_util.py`, standard library only): a reader holds
  to the exceptions it documents, never hangs, never grows faster than its
  input. Each target has a short budget on CI; `DOPEIPTV_FUZZ_SECONDS=60`
  gives each a minute, `DOPEIPTV_FUZZ_SEED=<n>` another series of inputs.
  A new reader of outside data gets a target there, and what a fuzz run
  finds a plain test with the smallest input in `tests/test_fuzz_found.py`.
- **No test reaches the internet** (`tests/no_internet.py`): a connection to a
  global address is refused at once in the test process and in every program a
  test starts (`tests/netguard/sitecustomize.py`, first on their PYTHONPATH; it
  runs the next sitecustomize after it). A test that needs a server starts one
  on this computer. Python's sockets alone - libmpv's and Qt's own are not seen.
- **A test may only import what CI installs**, which is `requirements.txt`
  plus ruff, mypy and pytest - see `.github/workflows/ci.yml`. A green run
  locally proves nothing about a module that happens to be on this machine
  and not on the runner: PyYAML was imported by one test, passed here, and
  failed CI with `ModuleNotFoundError`. Prefer reading a file as text over
  adding a dependency to the whole suite for one assertion.
