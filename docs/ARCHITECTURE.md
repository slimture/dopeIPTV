# Architecture

dopeIPTV is a desktop IPTV client built with PyQt6 and a player of its own that
connects to Xtream Codes providers, M3U playlists, Stalker / Ministra
portals, boxes on the home network and Jellyfin, Emby and Plex servers.
The codebase is grouped into layered subpackages inside the
`dopeiptv/` package - `providers/` (data sources), `core/` (storage,
background work, OS glue), `media/` (playback), `services/`
(window-agnostic application services) and `ui/` (everything the user
sees). The player, dopeplayer, is a Rust library beside it, in `player/`:
`src/` is the player, `include/dopeplayer.h` what it offers other programs,
`python/dopeplayer.py` its Python binding.

## Module map

The main modules under `dopeiptv/`, with their role in short;
[`MODULES.md`](MODULES.md) has a row for every module - what each owns, its
rules and its names.

```
dopeiptv.py            Thin launcher (calls dopeiptv.app.main; --server: headless)

dopeiptv/
  __init__.py          Package metadata (APP_NAME, ORG, VERSION)
  app.py               QApplication bootstrap, login flow
  launcher.py          The installed command: app.main, or headless with --server
  headless.py          Server mode without a window (services/home_server.py):
                       QtCore for the settings and its event loop, no widget,
                       nothing that draws; it records what is scheduled
                       (services/server_recorder.py)
  i18n.py              English source strings + set_language / tr()
  locale/              One <code>.json per non-English language (26 files)
  assets/              The Solecraft and TMDB logotypes; flags/, the bundled
                       SVG flags for category names (flag-icons, MIT)
  _*_key.py.example    The shape of the git-ignored keys a release build writes
                       (TMDB, OpenSubtitles, Simkl)

  providers/           Data sources (the network / provider edge)
    __init__.py        The providers layer (no code)
    client.py          XtreamClient, OfflineClient/M3UClient
    links.py           A pasted link or message read into a source's fields
    downloaded.py      DownloadedClient - a source's lists as offline mode shows
                       them: its downloads from their sidecars, nothing asked
    demo.py            DemoClient - the demo: its channels, guide made here,
                       the Blender Foundation's films, logos and posters drawn
    demo_streams.py    The demo's streams in one table (tools/check_demo.py)
    connect_check.py   The first-run guide's connect step: the login and the
                       lists counted, each failure in plain words
    stalker.py         StalkerClient - Stalker / Ministra MAC portals
                       (handshake, links, the archive by programme)
    boxes.py           BoxClient - what the boxes at home share: login,
                       catalogue, stable ids, recordings as films, the box's
                       guide as XMLTV
    enigma2.py         Enigma2 receivers over OpenWebif / the Dreambox
                       WebInterface: channels, signal, screenshot, remote keys,
                       recordings, transcoding, tuner state
    autotimer.py       An Enigma2 box's AutoTimer plugin: its rules read, made,
                       changed, run and previewed
    bouquets.py        An Enigma2 box's channel lists through OpenWebif's
                       bouquet editor, and the editor's backup
    tvheadend.py       Tvheadend: channel tags, stream profiles, XMLTV, DVR
                       recordings, digest login
    hdhomerun.py       HDHomeRun tuners and their emulators: discover/lineup,
                       SiliconDust's guide, UDP discovery
    satip.py           SAT>IP servers: SSDP, tuners per system, the server's
                       lists or an M3U, RTSP over TCP/UDP or HTTP
    dvb.py             A DVB tuner of this computer's own (Linux): its
                       channels as rows, the first login's channel search
    vdr.py             VDR through restfulapi, its streams from
                       streamdev-server
    dvbviewer.py       DVBViewer Media Server's web API (port 8089) and its
                       streams
    nextpvr.py         NextPVR v5+: the session API, channels, guide,
                       recordings
    mythtv.py          MythTV's Services API: channels, guide, recordings (no
                       live TV over HTTP)
    lan_scan.py        "Find on my network": the broadcasts, SSDP and a bounded
                       port sweep of the home network; what can be cast to
                       there
    mediaserver.py     MediaServerClient - what Jellyfin, Emby and Plex share:
                       a token, one device id per install, films / series /
                       channels as the app's rows, reports back on a thread
    jellyfin.py        JellyfinClient / EmbyClient - sign-in, Quick Connect,
                       libraries, Live TV, UDP 7359 discovery
    plex.py            PlexClient - PIN sign-in, servers, libraries, DVR, GDM
    epg.py             XmltvGuide - XMLTV parser with disk cache + index
    epg_index.py       The guide parser as a process of its own (--epg-index)
    epg_texts.py       A guide's programmes with their descriptions on disk a
                       channel at a time (Every source's row picked)
    epg_meta.py        A programme's categories, episode and new / repeat
                       marks from XMLTV, read bounded and packed compactly
    schedules_direct.py Schedules Direct's guide with the person's own account:
                       only what changed asked again, written as XMLTV
    metadata.py        TMDB client, PosterResolver (cover art)
    trakt.py           Trakt.tv sync (watched, watchlist)
    simkl.py           Simkl sync (scrobbles, watched, Plan to watch)
    oauth_loopback.py  Loopback HTTP server for the Trakt OAuth redirect
    diagnostics.py     Plain-language "why won't this stream play?" probe
    opensubtitles.py   OpenSubtitles.com REST client (search, download, hash)
    radio_browser.py   Internet radio from radio-browser.info: servers from
                       its DNS round robin, falling back between them
    podcasts.py        Apple's podcast search and a podcast's RSS feed, read as
                       hostile XML, bounded
    chromecast.py      ChromecastManager (devices by address too)
    castv2.py          The Chromecast's protocol, CASTV2, and its search
    dlna.py            DLNA / UPnP TVs: SSDP discovery, SOAP control, file share
    casting.py         CastHub - Chromecast, DLNA and Kodi behind one object
    cast_devices.py    Devices to cast to added by their address: what was
                       typed, what is there, the ones kept
    kodi.py            Kodi as a cast target over JSON-RPC (HTTP)
    mdns.py            mDNS discovery in plain Python (finds Kodi
                       and Chromecasts)
    cast_bridge.py     Local bridge that remakes what a Chromecast refuses,
                       sound or picture (H.264), so the stream still casts
    cast_feed.py       A cast's archive or rewind buffer in pieces, read into
                       one converter run: one growing playlist on the TV
    airplay_bridge.py  AirPlay: what goes to an Apple TV as it is, the rest
                       as HLS by the app's own player on the LAN (token,
                       cleanup)

  core/                Storage, background work, OS integration
    __init__.py        The core layer (no code)
    stores.py          JSON data stores (playlists, favorites, history, ...)
    workers.py         QThreadPool helpers, LogoLoader, byte-bounded caches
    drawn_art.py       Pictures the app draws itself (drawn: logos, posters)
    profiles.py        Profiles: what is a profile's own (declared once) and
                       the household's; ProfileSettings, the PIN, kids profiles
    local_buffer.py    Seekable window of a live channel's rewind buffer (DVR)
    window_handoff.py  What a window of its own is handed, by its stdin
    window_notes.py    Where it got to, in a file of its own
    dvr_store.py       App-kept rewind buffer: rolling TS segment store
    dvr_ingest.py      Its one provider connection
    dvr_server.py      Its loopback server for the player (token, live TS)
    dvr_session.py     Ingest + store + server for one live channel
    dvr_pool.py        Every channel's buffer this session, one budget
    dvr_record.py      A recording read from a buffer
    restream.py        Server mode's restream: a channel fetched once into a
                       buffer session and read by every viewer; a film or an
                       episode a device reads counted with them (hold)
    strm_export.py     A source's films and series as .strm files for a media
                       server, pointing at server mode; its folder's manifest
    strm_served.py     What the .strm files open: their own key, kept as its hash,
                       and only the titles each export wrote
    hdhr.py            Server mode as an HDHomeRun tuner: discover, lineup,
                       device.xml, the UDP 65001 answer
    server_page.py     Server mode's page in a browser (HTML/CSS/JS in one, a
                       CSP of its own)
    recording.py       RecordingManager - stream copy, timers; with
                       claims, the scheduled jobs shared with the other recorder
    rec_claims.py      Who records a scheduled job - the window or --server:
                       a locked claim per job, the window's presence, the list's
                       lock and stamp, a stop asked of the other
    rec_mp4.py         Recordings as MP4: the remux (stream copy, faststart),
                       the plausibility check, the .ts kept unless it passed
    rec_view.py        Recordings as their place shows them: now and next,
                       a frame and the length found once, watched marks
    rec_extras.py      Nerd for recordings: the file name template, the command
                       after a recording
    downloads.py       Downloads to watch without the network: the queue (one
                       at a time, kept by source + stream id + kind, never its
                       address), Range to carry on, an HLS film through the
                       bridge into MP4, the files and their sidecars, the
                       space; as_row for offline mode
    offline.py         Offline mode: off / by hand / by itself, the system's
                       word settled, the guard every request, connection and
                       stream asks (only this computer and the home network)
    series_rules.py    Series recordings: rules, airings found, the plan, padding;
                       a rule that reminds instead, its reminders' plan
    series_plan.py     From the guide to the recorder's jobs: the look through
                       the guide and the scheduling the window and --server share
    series_view.py     A series as its page shows it: seasons (Specials last),
                       the next episode, the season it opens on and the one kept
    series_continue.py The Series place's Continue row from what the app keeps
                       (the page's cache, resume points, History): no request
    film_view.py       A film as Movies and the detail column show it: year,
                       length, rating, cast, New, Continue
    night_mode.py      Night mode for the sound: one labelled audio filter
    viewing_stats.py   Your statistics: seconds watched per title and hour, the
                       sums (this computer only, never synced)
    updates.py         Update check: dopeiptv.org first (releases.json,
                       nightly.json), GitHub as fallback; none from a modified
                       build
    selfupdate.py      AppImage in-place update: download, verify, test, swap;
                       every update's signed checksum check
    winupdate.py       The same for a copy the Windows installer put there (the
                       next installer)
    macupdate.py       The same for the Mac app (the .dmg, Solecraft AB's and
                       notarised)
    ed25519.py         Ed25519 signatures in plain Python (the release key)
    update_keys.py     The public half of dopeIPTV's release signing key
    build_check.py     Official, modified or from source: the signed build
                       manifest checked once at start; X-dopeIPTV-Build
    donate_rhythm.py   When the app asks for a tip (the sidebar's heart one
                       week a month), pure logic
    report.py          Error reports and feedback: scrubbed, shown in full,
                       sent only on Send; the answers to feedback
    sync.py            Settings sync: the sync code, what syncs, merging, the
                       round trip to dopeiptv.org (end-to-end encrypted)
    sync_devices.py    The devices that sync with each other: what each writes
                       of itself in the synced copy, and the list read of them
    sync_pair.py       Add another computer: a short one-time code that hands
                       the sync code over, sealed, through dopeiptv.org's
                       memory for ten minutes at most
    backup.py          Full backup and restore (one JSON file, encrypted with
                       an optional password; a restore over everything is put
                       in place as the app next starts)
    chacha20poly1305.py ChaCha20-Poly1305 (RFC 8439) in plain Python - what
                       sync, Watch together and a backup's password seal with
    together.py        Watch together: the room code, sealed messages, keeping
                       in step, the relay at dopeiptv.org
    discord_rpc.py     Discord status over Discord's local IPC
    podcasts.py        The podcasts followed and each episode's place
    privacy.py         Private viewing; Clear recent history by time range;
                       the demo's playbacks kept nowhere
    wakelock.py        Screensaver/suspend inhibitor (DBus + caffeinate)
    gcguard.py         Cyclic garbage collection on the GUI thread only
    contest.py         ContestWatch: another device taking the account's connection
    account_use.py     Whether the account seems to play somewhere else (pure)
    cast_watch.py      A running cast watched: the receiver's state as one word,
                       the watchdog for a TV stuck buffering (pure)
    connections.py     Connections to the account: the app's own counted, the
                       limit, a warning before one more would go over it
    tuners.py          An Enigma2 box's and a SAT>IP server's tuners on the
                       same count: free, the last free, or cutting something
                       off
    rtsp.py            A SAT>IP source's RTSP transport for the player and the
                       recorder
    dvb_tuner.py       A DVB stick through the system's dvbv5-scan and
                       dvbv5-zap: the channels file read strictly, the
                       tools by argument list, the rewind buffer's input
    ts_scramble.py     Is a transport stream encrypted? (its first packets)
    ts_analysis.py     Nerd: a simple TR 101 290, read from the rewind buffer
    teletext.py        Teletext in plain Python: TS to pages, a page drawn as
                       cells, the PMT's teletext descriptors
    teletext_subs.py   Teletext and DVB subtitles as subtitle tracks; the page
                       kept per channel
    stream_info.py     Validated stream metadata in a bounded cache; whether
                       the tracks have a real picture
    hls_cap.py         Nerd: the highest quality adaptive (HLS) streams play at
    live_latency.py    Nerd's low latency for live channels from the provider
    nerd.py            Nerd settings into what the player and network do
                       (player options, user agent, proxy, IP version, VPN
                       guard)
    nerd_lists.py      Nerd on a source's lists: a picon folder, a channel's
                       guide picked by hand, udpxy
    guide_match.py     A source's channels matched to the guide's channels:
                       guide id, name, name loosely, logo - an index each
    nerd_check.py      Does a Nerd setting work? Each tried for real
    mirrors.py         Nerd: a source's backup addresses - the next when the
                       one in use is down (never on a refused login)
    conn_test.py       Nerd: test the connection to a source step by step
                       (DNS, TCP, TLS, login, first byte, speed)
    health.py          Nerd's stream health per channel (it only watches)
    channel_prefs.py   Nerd: a channel's own audio/subtitle language,
                       deinterlace, aspect, audio delay (what each sets in the
                       player)
    channel_numbers.py Nerd: channel numbers of the user's own per source
    catchup.py         Nerd: a source's own catch-up address (Kodi's
                       placeholders, the M3U modes)
    url_rewrite.py     Nerd: rewrite rules for a source's stream addresses
    m3u_ids.py         Stable channel ids for M3U sources, and the one-time
                       move of values kept under ids by place
    home_net.py        A home network in parts (VLANs): the other networks at home,
                       who counts as at home, who may use what needs no token
    doh.py             Nerd's own DNS over HTTPS (Cloudflare, Quad9, Google or
                       one's own)
    net_route.py       A source's own way onto the network: its DNS, IP version
                       and pinned certificate
    net_adapter.py     The app's own requests on a source's route (a requests
                       adapter)
    net_bridge.py      The one way out for the app's own player on an internet
                       source's stream (playing, recording, converting):
                       a loopback proxy that judges where each
                       connection lands and hands out aliases that name
                       nothing of an address
    cert_pin.py        Trusting one certificate for one source: read,
                       fingerprinted, pinned, a change noted
    http_login.py      A login in a stream's address answered as the server
                       asks (basic or digest)
    exclusive_bind.py  How the app's own servers bind: another program's port
                       stays its own, an idle client is let go
    remote_api.py      The remote API and the shared lists' HTTP server (a
                       token on every request)
    home_gate.py       The one gate the phone remote, the remote API and
                       server mode ask: who is at home, the Host, a web page,
                       the token in constant time, budgets and lock-outs
    events.py          Nerd: events pushed out - webhooks and MQTT (queue +
                       a thread per receiver; it only watches)
    mqtt.py            A small MQTT 3.1.1 client (standard library only)
    mqtt_control.py    Nerd: Home Assistant's commands over MQTT (topics,
                       parsing, the controls' discovery, TV mode's switch)
    phone_remote.py    The phone remote's server (home network, the key in
                       the address, signed requests; its checks home_gate's)
    phone_page.py      The phone remote's page (HTML/CSS/JS, nothing fetched):
                       the lists, Now playing with seeking, recording, tracks
                       and the sleep timer, and a remote with a touchpad while
                       TV mode is on
    phone_browse.py    The phone remote's lists beyond the channels: built
                       once, paged, opaque ids
    qr.py              QR code encoder (byte mode, level M, versions 1-40)
    ical.py            Reminders and recordings as iCalendar (RFC 5545)
    commands.py        What the app is asked from outside: --play, --channel,
                       dopeiptv:// links
    instance.py        A second start hands its command to the copy running (a
                       local socket of the user's own)
    search_all.py      One search across every source: rows as the lists show
                       them, a guide's week compact, four groups ranked
    every_source.py    One channel list across every source: another source's
                       row (no id of the source in use's), the sections under
                       their headings, another source's guide around now
    genres.py          A programme's broad genre from its guide's categories
    sport.py           What sport is on now and later: the guide's sport
                       airings as events, one per title and start, sections
    mitt.py            Home's content: entries out of the stores, the filter,
                       favourites by habit, the queue's order, History by day,
                       the favourites' folders across every source
    places.py          The app's places (Home, TV, Movies, Series, Guide,
                       Search, Local files, Radio, Recordings, Downloaded):
                       entries, modes, where the app opens, Home's settings
                       retired
    guide_rows.py      The guide's rows read from channel names: a heading
                       "channel", a name's short form
    palette_match.py   The command palette's matching: folded text, word
                       starts, an index for big lists
    local_listing.py   One folder of Local files read in slices, and the order
                       picked for every folder
    nfo.py             Kodi's NFO files beside a person's own videos read as
                       from outside: title, year, plot, an episode's numbers,
                       the TMDB / IMDb ids; what they said kept between runs
    cache_file.py      A cache file of the app's own read and written without
                       following a link or waiting on a pipe, whole
    local_search.py    Local files' search through a folder and its subfolders,
                       bounded and cancelable
    local_watch.py     What Local files watches on disk, when it reads again,
                       what changed between two listings
    shortcut_keys.py   Keyboard shortcuts: the actions, the app's keys, the
                       user's over them, never two on one key
    video_mode.py      How the picture is drawn: on a thread of its own unless
                       turned off, and why when not; on a Mac with
                       Metal or OpenGL
    log.py             Central logging (configure_logging, DOPEIPTV_LOG)
    platform_macos.py  macOS-specific helpers (OpenGL, paths)
    platform_windows.py Windows helpers (OpenGL, wakelock, shortcut)
    player_exec.py     What may be handed to a program the app starts, and how
    host_libs.py       Which dopeplayer library is loaded: the package's own
    own_recorder.py    Recording, downloading and repacking with the app's own
                       player
    own_convert.py     The rest it does beside playing: what a file holds, a
                       picture out of one, a stream made into another form
    own_stream.py      A stream read by it and handed on as MPEG-TS
    own_settings.py    The person's own player settings, as text
    own_script*.py     The person's own scripts: the language, running them,
                       keeping them, their help
    desktop_entry.py   The user's .desktop entry + icons (Wayland reads the
                       window icon from there, not from the app)
    xdg.py             Launch system programs from a frozen bundle without
                       our bundled libraries leaking into them
    tv_input.py        TV mode's input as actions: LIRC (lircd's socket), a
                       game controller (SDL2 if pysdl2 is there, else evdev)
    tv_nav.py          TV mode's focus moves (nearest element, grid step)
    ytdlp.py           yt-dlp for YouTube, Twitch and the like: the system's
                       or the app's own copy (only the release the build
                       pinned, its SHA-256 checked; ytdlp_pin.py, written
                       in the build after yt-dlp's signature is checked)
    dest_guard.py      Where the app's own requests may land: checked on
                       the socket (DNS rebinding) and on every redirect
    audiotags.py       Artist/album/title and cover art from music files
                       (header-only, no dependency)
    _alloc.py          Optional allocator preload for long sessions
    _lazy_requests.py  Lazy stand-in for `requests` (faster cold start)

  media/               Playback
    __init__.py        The media layer (no code)
    embedded.py        EmbeddedPlayer: the in-app player
    player_overlays.py What floats over the picture: centre play/pause, hover
                       scrubber, TIMESHIFT pill, Next episode, fullscreen UI
    control_icons.py   The player's control glyphs, drawn
    audio_effects.py   The visualiser, the equaliser and night mode on the core
    sleep_timer.py     The sleep timer's countdown and the number typed, in
                       the picture's corner
    stats_overlay.py   Stats for nerds over the picture (_StatsLabel)
    tracks.py          Audio and subtitle tracks (the one a stream opens
                       with, the menu's entries), a channel's own settings
    popout_mirror.py   The pop-out's picture: the mirror (raster, GL or the
                       picture's own thread), the docked placeholder
    seek_slider.py     The seek bar slider: click, drag, hover time
    show_thread.py     The picture shown by the player's own thread (the
                       first choice): no Python between two pictures
    video_thread.py    ThreadedVideoSurface (the default): a native window
                       that thread, or a render thread of the app's, draws
                       the player's frames into; the overlays drawn into the picture by the player
    video_metal.py     macOS's first choice: the CAMetalLayer the player's
                       thread shows the picture in with Metal
    video_macos.py     macOS's GL context for that thread where Metal is not
                       used: an NSOpenGLContext
                       put on its view on the main thread, drawn into and
                       flushed on the render thread (PyObjC, CGL); the
                       picture's own NSView, never the mouse's
    video_surface.py   _MpvGLWidget(QOpenGLWidget), the window-thread surface
                       (the fallback); the Linux pop-out's raster mirror
    open_guard.py      Which stream each core was given, and whose it is
    rewind_bar.py      DVR row + timeshift timeline over the video
    dvr_player.py      The player's side of the app-kept buffer
    account_notice.py  "Your account seems to be playing on another device":
                       the card, the strip
    loading_overlay.py The loading indicator over the video: spinner, logo or
                       poster, Still loading, Buffering… 45%
    audio_only.py      Whether the stream that plays is sound alone (for the
                       visualiser)
    stream_info.py     The channel-change technical banner, read from the
                       player's current tracks
    teletext_subs.py   Teletext and DVB subtitles in the player's subtitle menu
    dope_core.py       The app's own player (dopeplayer) behind the names the
                       app uses for a player core: MPV and MpvRenderContext
    own_player.py      The person's own player settings laid on it
    players.py         A window of its own launched, the player found
    subtitle_text.py   Stray right-to-left marks out of subtitle files

  services/            Window-agnostic application services
    __init__.py        The services layer (no code)
    coverart.py        CoverArtService - TMDB resolver lifecycle + the
                       ordered list/detail cover-candidate logic
    reminders.py       ReminderStore - programme reminders (persistence)
    resume.py          ResumeStore - per-playlist resume positions
                       (persistence + keep/drop rule)
    mpris.py           MPRIS media session on the D-Bus session bus (Linux)
    media_session.py   The system's media controls: one host, the session
                       for this system (MPRIS / Now Playing / SMTC), the
                       poll, commands queued onto the GUI thread
    media_macos.py     macOS Now Playing (PyObjC's MediaPlayer)
    media_windows.py   Windows' System Media Transport Controls (PyWinRT)
    airplay_macos.py   AirPlay on macOS: AVPlayer + AVKit's route picker
                       in an NSPanel of its own, a CastHub receiver
                       (PyObjC's AVFoundation, AVKit, AppKit)
    notify.py          Desktop notifications (org.freedesktop.Notifications)
    search_sources.py  The search across sources: each source's client, lists
                       (a portal's only as loaded) and guide from disk, once -
                       Every source's channels and guide around now too
    popular.py         Popular right now: TMDB's chart of the week matched
                       against the provider's catalogue (Movies' and Series' tops)
    failover.py        Failover: a live channel that will not play found in
                       another source (never what its lists hide)
    share.py           Every source's channels as one M3U and the guides as one
                       XMLTV (for the remote API and server mode)
    home_server.py     Server mode: the restream, the HDHomeRun API and
                       discovery, the playlist, the guide, the page and its API
    vod_serve.py       Server mode's films and episodes for .strm files (/vod/):
                       what an export wrote and the source's lists show, one
                       connection each
    guide_keeper.py    Server mode's guides kept fresh, one source at a time
    server_mdns.py     The home server found by name: DNS-SD over mDNS for
                       _dopeiptv._tcp alone while its API runs (no new
                       dependency; UDP 5353 shared with avahi, Bonjour)
    server_recorder.py --server records what is scheduled while no window runs:
                       counted with the restream, a watched channel from its
                       buffer, series rules from the guide on disk
    together.py        Watch together, the catalogue side: what plays here, the
                       same title found in this source

  ui/                  Everything the user sees
    __init__.py        Lazy MainWindow export (PEP 562)
    main_window.py     MainWindow composition root (QMainWindow + mixins)
    mw_build.py        The window built: _build_ui's parts (menus, sidebar,
                       middle pane, columns, timers, keys) in their old order
    mw_build_detail.py The detail column built: the pane, the cast card, the
                       player, the info under it
    mw_lists.py        The lists: a mode switched, the categories, the middle
                       list, the filter
    app_menu.py        The app's menus, one layout on every platform: File,
                       View, History, Help
    mw_settings.py     Settings dialog mixin: the window, its pages in their
                       groups, what their builders share (SettingsContext),
                       what they store (which row is where:
                       docs/SETTINGS_MAP.md)
    settings_ui.py     Settings building blocks: sidebar shell (groups, a
                       group's pages shown only while it is on), pages,
                       cards, rows, link rows, switches, the playlist delegate
    settings_icons.py  The pages' icons, drawn
    settings_inputs.py Number fields: stepper, time offset, size, slider
    qt_i18n.py         Qt's own strings (standard buttons, calendars) and
                       QLocale-formatted dates in the app's language
    source_page.py     A source's own page in Settings: Connection, Network,
                       Streams, Guide, Advanced
    source_nerd.py     A source's own Nerd options, without a layout
    source_net.py      A source's own DNS, IP version and trusted certificate,
                       each with a Test
    source_presets.py  Presets in the source dialog (Fritz!Box, Channels DVR,
                       Threadfin, xTeVe, Dispatcharr, ErsatzTV)
    rewrite_rules.py   The rewrite rules' rows in a source's Nerd options
    cert_trust.py      The window that shows a certificate before it is trusted
    nerd_settings.py   Nerd in Settings: Status, and the five pages beside it
                       while it is on
    set_watch.py       Settings' WATCH pages (Playback, Picture and sound,
                       Guide, Multiview, Recording, Casting), each built the
                       first time it is needed
    set_content.py     Settings' CONTENT pages (Sources, Home, Local files,
                       Posters and info)
    set_services.py    Settings' SERVICES pages (Watch history, Sync,
                       Integrations)
    set_system.py      Settings' SYSTEM pages (General, Appearance, Keyboard
                       shortcuts, Profiles, Parental lock, Advanced)
    about.py           About: the version, the update check, the release notes
                       cut to what is new to the reader
    net_advanced.py    Nerd's Own DNS and Low latency cards
    nerd_check_line.py The ✓ / ! / ✗ line under a Nerd setting, its Test and
                       Details
    box_finder.py      Box and media-server kinds in the add-a-source forms;
                       "Find on my network"
    dvb_fields.py      A DVB tuner's fields: tuner, reception, region's scan
                       file, Search for channels again
    media_signin.py    Signing in to Jellyfin, Emby or Plex in the source
                       dialog and the welcome
    mw_trakt.py        Trakt / watched / watchlist mixin (the sync reads
                       every account signed in: Trakt, Simkl or both)
    mw_simkl.py        Simkl: scrobbles, its Settings card, PIN sign-in
    mw_discord.py      Discord status ("Watching ...") from the player
    mw_sync.py         Settings sync in the window: when a round runs, its page
                       in Settings
    sync_pair_dialog.py Add another computer's window: the code, its time left,
                       whether the other computer took it
    mw_profiles.py     Profiles in the window: a switch with no restart, "Who's
                       watching?", the PIN, kids profiles
    profiles_ui.py     Profiles on screen: the avatar, the picker, the
                       profile's window, Settings > Profiles
    mw_recording.py    Recording mixin (its base: mw_timeshift.py)
    mw_timeshift.py    The provider's archive: catch-up and timeshift
    mw_place_rec.py    The Recordings place where the list was: header, ⋯,
                       recording now and next, the recordings as rows or cards
    rec_place.py       The Recordings place itself, dressed as it paints
    mw_rec_server.py   The paired home server's recordings and jobs: a library
                       of their own beside this computer's, as Music's
    mw_downloads.py    Downloads in the window: Download on the menus, the
                       connection asked and given way, the notices, the
                       Downloaded pill, the detail column's row, a download
                       played as its own title, the Downloaded place
    downloads_place.py The Downloaded place itself, dressed as it paints
    mw_offline.py      Offline mode in the window: Qt's network information,
                       Work offline, the strip, the lists as the downloads,
                       going offline and coming back
    mw_series.py       Series recordings: "Record series…", the rules' check
    autotimer_ui.py    A box's AutoTimer in the window: the rule editor, the
                       preview, the box's rules beside the app's
    mw_portal_archive.py A Stalker portal's archive: by programme, its link
                       asked for off the window's thread
    mw_media.py        Media servers: what plays reported, their resume
                       points and watched marks (media_signin.py: signing in)
    mw_context.py      Right-click context-menu mixin
    mw_favorites.py    Favorites in bulk: multi-row actions, move, drag-and-drop
    mw_detail.py       EPG / detail-panel mixin (a film's plot, cast and
                       Continue)
    mw_search.py       Sidebar category / item search mixin
    mw_sidebar.py      Sidebar chrome (collapse / icon rail / mid-compact)
    mw_shortcuts.py    Keyboard shortcuts: dispatch, the keys in force, live rebind
    mw_nav.py          Nav chrome (focus mode, nav colours/icons, the entry
                       lit, History's Watched filter, the nav's status)
    mw_source_label.py The active source in plain sight: the status line, TV
                       mode's header, the avatar's menu (the label over the
                       categories is kept hidden)
    mw_place_look.py   What the places show: sidebar entries taken out, the
                       fold, rows hidden, Just the list
    mw_pane_follow.py  The middle pane follows what plays
    mw_cast.py         Casting: the cast dialog, the card's controls, archive hand-over
    mw_cast_moment.py  Going back during a live cast: the rewind buffer, else
                       the archive; the strip's timeshift menu, back to live
    mw_cast_watch.py   The cast card's picture, words and state; a stuck cast
                       sent again (twice, then Try again); "On TV" marks
    cast_add_dialogs.py The cast window's Add Kodi… and Add a device by
                       address… windows
    cast_dialog.py     The cast window: the devices found and added, tracks and
                       quality, the TV cast to last first
    cast_card.py       The cast card in the video's place (pure presentation)
    mw_airplay.py      AirPlay (macOS): the receiver added, its own endings
    mw_popout.py       Detached-window ("pop out") player mixin
    mw_multiview.py    Multiview: 2/4/6/9 live streams (own player per cell)
    multiview_cell.py  One multiview cell: its own video surface, title strip,
                       seek bar, focus, mute, pause
    multiview_window.py The multiview grid's own window
    mw_connections.py  Connections to the account: counted, warned about
    mw_mirrors.py      Nerd: a stream whose server is down, on the next address
    conn_test_dialog.py Nerd: Test connection's window
    mw_box.py          The box from the app: zap, wake, standby, record on the
                       box; an Enigma2 box's info, screenshot, remote and lists
    box_tools.py       An Enigma2 box's own windows: info with the live signal,
                       a screenshot, its remote control
    bouquet_editor.py  An Enigma2 box's channel lists edited from the computer,
                       a backup first
    mw_failover.py     Failover in the window; another source's channel played
                       without switching to it
    mw_health.py       Stream health in the window: the hooks, the channel's
                       window, the list's dot
    mw_stream_info.py  Stream information in the window: kept per channel, the
                       list's technical line
    mw_chanprefs.py    A channel's own settings in the window
    mw_ts_analysis.py  Stream analysis in the window (Nerd)
    ts_analysis_dialog.py Stream analysis's window: summary, tiles, indicators,
                       the PID table
    mw_teletext.py     Teletext in the window, read from the channel's rewind
                       buffer
    teletext_view.py   The teletext viewer: the page drawn, three digits, the
                       colour keys, hold, reveal
    mw_busy.py         The notices at the sidebar's foot (notices.py, notice_widgets.py)
    notices.py         The notices' state: jobs, passing notes, messages and
                       decisions (NoticeHub)
    notice_widgets.py  The notices drawn: the activity line, its panel, the
                       decision card
    mw_updates.py      Update-check badge/status wiring, "Update now"
    mw_reminders.py    Programme-reminder UI (set / list / fire)
    mw_calendar.py     Reminders and recordings as a calendar (file, served)
    mw_report.py       Send feedback, the offer of a report after an error, the
                       answers to feedback and replies
    mw_donate.py       A tip from the app: About's link, the heart one
                       week a month
    mw_privacy.py      Private viewing and Clear recent history in the window
    mw_commands.py     Commands from outside carried out: an address, a channel
                       by name, the next channel
    mw_palette.py      The command palette in the window: its rows and what
                       each does
    command_palette.py The command palette's overlay (Ctrl+K / ⌘K)
    mw_remote.py       The remote API and sharing in the window
    mw_server.py       Server mode in the window: on and off, the window as its
                       host, room made for the app's own use
    mw_strm.py         Export as .strm files: a source, a folder, on a worker
    mw_events.py       Events pushed out (webhooks, MQTT) and Home Assistant's
                       commands in the window
    mw_phone.py        The phone remote: on/off, its requests on the window's thread
                       (TV mode's through mw_tv.tv_command, as the remote API's
                       and Home Assistant's)
    mw_phone_browse.py The phone remote's lists beyond the channels: films,
                       series, recent, files, radio, recordings
    mw_phone_rec.py    Recording from the phone remote, and the app's questions
                       asked there
    mw_together.py     Watch together in the window: start, join, leave, kept
                       in step
    together_ui.py     Watch together's dialog and the strip under the video
    mw_mpris.py        The system's media controls (media_session host) +
                       media keys
    mw_stats.py        Your statistics: playback time counted, its window
    stats_window.py    The statistics window: tiles, two column charts, top lists
    mw_follow.py       Follow a series: new-episode checks and news
    mw_subtitles.py    Subtitles from OpenSubtitles; remembered per title
    mw_places.py       The places and the way to each: a place's
                       own page through its hook, else its list under the
                       shared header; the start where the person left off
    mw_mitt.py         Home's own page in the window: the stores read on a
                       worker, everything played through the window's paths;
                       the folders of every source, changed in each - all or none
    mitt_page.py       Home's page itself: tiles, the queue, the timeline,
                       the folders - painted views on media_cards' PlacePage
    mw_popular.py      Popular right now for Movies and Series, matched to
                       the source on a worker
    mw_guide.py        The Guide page in the middle pane, and its pop-out; the
                       guide's data loaded, kept fresh, cleared
    mw_series_page.py  A series' page in the middle pane: opened from anywhere,
                       played through the window's path, Back to the list as it was
    mw_place_films.py  The Movies place: the list's films as posters or rows,
                       Popular right now and Continue over them; a click picks a
                       film for the detail column, a double click plays it
    mw_place_series.py The Series place where the list was: header, Popular right
                       now, Continue, the category's series - drawn from the list
    mw_search_all.py   The Search page in the middle pane: one search across
                       every source, a hit played or opened through the
                       window's path (another source's channel without a switch)
    mw_every_source.py Every source in the TV place: every source's channels in
                       one list, read off the window's thread, another source's
                       played from it without a switch
    search_page.py     The Search page itself: field, chips, grouped results
    series_page.py     The series page itself: header, season chips, the list
    series_cards.py    Its episode cards: model, painted card, keys, lazy pictures
    series_place.py    The Series place itself: header and filter, the rows, the
                       grid whose cards are filled only as they paint
    media_cards.py     The cards every place shares: pills, poster/wide/list cards,
                       channel rows, the sideways Continue row and the shared
                       page form (PlacePage)
    page_header.py     A place's header: title, sort, size, filter, switch
    tv_place.py        The TV place's rows (painted by channel_list's delegate),
                       Recently watched and the header over the list
    mw_place_tv.py     The TV place in the window (_place_tv_show)
    list_place.py      The form a place over the window's list shares: Back,
                       header, filter, Grid / List, rows, cards as they paint
    list_mirror.py     Such a place kept to the list, its source of truth
    mw_local.py        Local files: the folders, the folder view, the search
    mw_local_library.py The library view: its walk, its cache, its pictures
    mw_local_nfo.py    Local files' NFO files: found, read on the pool, put on
                       the rows and the series page, kept
    mw_queue.py        What is dropped on the window; the music queue, the
                       visualiser and the equaliser
    mw_place_local.py  The Local files place where the list was: Back, header,
                       Continue, the folder's rows or the library's posters
    local_place.py     The Local files place itself, dressed as it paints
    mw_local_watch.py  Changes on disk read again by themselves (#34)
    local_watcher.py   The folders watched on a thread of their own
    mw_radio.py        Radio: radio-browser.info's stations, played as music
    mw_place_radio.py  The Radio place where the list was: Back, header, My
                       stations, the stations as rows or tiles, the countries
    radio_place.py     The Radio place itself, dressed as it paints
    own_window.py      A window of its own: the other process, whole
    window_takeover.py What the app plays going on in one, where it is
    mw_own_window.py   What one is told, and where it got to kept here
    mw_own_window_list.py The channels or episodes it steps through
    mw_podcasts.py     Podcasts, a list of the Radio place: search, subscribe,
                       episodes, played as music from where they got to
    mw_webstreams.py   Open address, YouTube/Twitch through yt-dlp, saved
                       addresses
    mw_tv.py           TV mode: on/off, its keys and inputs, the picture with
                       the info bar, zapping (plays through the window's path)
    tv_mode.py         TV mode's page and screens (Home, Channels, Options)
    tv_screens.py      TV mode's guide, Movies/Series and Search screens
    tv_widgets.py      TV mode's tiles, lists, keyboard and info bar
    mw_onboarding.py   The first-run guide in the window: the connect step,
                       the demo kept in memory, the strip while there is no
                       source of one's own; its Bring step (a sync code or a
                       backup)
    mw_sort.py         List sort order
    widgets.py         Small standalone widgets
    nav_widgets.py     A nav entry (selected bar, status), the rail's hairline,
                       the source's avatar at the foot, its name label over the
                       categories (kept hidden)
    category_flags.py  Bundled SVG flags for category names (flag-icons, MIT)
    player_resize.py   Height handle under the docked video
    welcome.py         The first-run guide: welcome, what to watch, the kind's
                       form, connecting, settings from another computer
    channel_list.py    Virtualized list: model, view, painted delegate
    dialogs.py         Playlist editor, content manager
    message_box.py     Every message and question in the app's own look
                       (never QMessageBox / QInputDialog)
    feedback_dialogs.py Send feedback, the offer of a report, the answers to
                       feedback
    backup_dialogs.py  A backup put back: picked, its password asked, shown,
                       staged
    epg_grid.py        The guide (EpgGrid): timeline grid, filter, bar -
                       on the Guide page or in its window (EpgGridDialog)
    genre_colours.py   The guide's calm tint per genre, and "S2 E5 · New"
    sport_list.py      The Guide's Sport view: events under On now, Later
                       today, Tomorrow, painted
    guide_match_dialog.py  The guide channels suggested for a source's channels,
                       ticked, kept
    sd_settings.py     Settings > Guide's Schedules Direct card: sign in, out
    reminders.py       Reminders manager dialog
    calendar_export.py Export to calendar… (an .ics, the subscription addresses)
    phone_remote.py    Phone remote… dialog: the code (QrView), the address
    shortcuts.py       The Keyboard shortcuts card (its own page under System)
    tmdb_match.py      Manual TMDB match dialog
    subtitle_search.py OpenSubtitles search dialog
    theme.py           THEMES (27, six of them light) x ACCENTS
                       (10 + custom), palette dict P, QSS generator
    app_icon.py        The app's icon, plain or with the heart: drawn,
                       set for every window, written to the icon theme
```

Import direction is one-way: `ui` may use `services`, `media`, `core`
and `providers`; `services` builds on `providers`/`core` but never
imports `ui`; `media` and `providers` may use `core`; `core` depends on
nothing above it.  (The cross-edges are the player's overlays -
`media.embedded`, `media.loading_overlay`, `media.audio_effects` (the
visualiser), `media.sleep_timer` (the number typed), `media.origin_pill`, `media.account_notice`
(where a stream is from) and
`media.now_playing` (the cover while only sound plays) - -> `ui.theme`
for their colours, and `media.players` and `media.sleep_timer`
-> `ui.message_box` for what they tell or ask (a window that cannot open,
the sleep timer's minutes),
and `media.tracks` -> `ui.file_pick` for a subtitle file picked, which is
why `ui/__init__` exposes `MainWindow` lazily so touching `ui.theme`,
`ui.message_box` or `ui.file_pick` never drags in the window.)

## Data flow

1. **Startup** (`app.py`): creates QApplication, applies theme, runs the
   login loop (PlaylistStore -> the source's client from
   `providers/client.make_client`: `XtreamClient`, `M3UClient`,
   `StalkerClient`, a box's client on `BoxClient` (Enigma2, Tvheadend,
   HDHomeRun, SAT>IP, VDR, DVBViewer, NextPVR, MythTV), a media server's
   (Jellyfin, Emby, Plex), then `authenticate`),
   then builds MainWindow.  A first run - no source yet - builds it with
   `OfflineClient` and shows the first-run guide (`ui/welcome.py`,
   `mw_onboarding.py`): a source tried there is kept, and used with the
   client that logged in, only once it worked; the demo
   (`providers/demo.py`) keeps nothing.

2. **MainWindow** loads categories and channels from the provider via
   `run_async()` workers (every client offers the same calls, so the
   window does not care which kind it has).  Results populate `ChannelListModel`; the
   `ChannelDelegate` custom-paints each row (list mode) or cell (grid).

3. **EPG** is fetched in a background worker into `XmltvGuide`, which
   caches parsed XML to disk (per-playlist, 6h TTL, stale-first).

4. **Playback** goes through `EmbeddedPlayer` and the app's own player,
   dopeplayer (`player/`, a Rust library; `media/dope_core.py` is the app's
   side of it): it opens the stream, decodes it, plays the sound and draws the
   picture with OpenGL (Direct3D 11 on Windows, Metal on a Mac), on a thread
   of its own into a native window - or,
   where that cannot start, inside a QOpenGLWidget on the window's
   thread - in the app, or in a window of its own: the same program in a
   process of its own (`players.launch_window`, `ui/own_window.py`), which
   takes over what the app plays (`ui/window_takeover.py`) and writes where
   it got to in a note the app reads (`core/window_notes.py`).

5. **Rewind / DVR**: `DvrPool` runs a `DvrSession` per live channel
   (`local_buffer.own_buffer`; with Nerd's switch the player keeps the channel
   in its own memory instead): `dvr_ingest` holds the one provider connection, `dvr_store`
   keeps rolling TS segments on disk within the space budget, and
   `dvr_server` serves them to the player over loopback - so pausing never stalls
   the download and LIVE never reconnects.  Only a stream is kept: a
   connection that brings a few kilobytes and ends is a failed try, and an
   answer that is plainly no stream (a web page, JSON, a playlist) is given
   up at once - the pool then plays that channel without the buffer for a
   while.  An address opened by hand (Open address…) never gets the
   buffer: the player opens it.  `media/dvr_player.py` is the player's side of
   it, `media/rewind_bar.py` the bar over the video.

6. **Recording** uses `RecordingManager`: a player of its own that shows
   nothing for standalone recordings (`own_recorder.py`), the playing one's
   own stream for in-player capture, or `BufferRecorder` (`dvr_record.py`)
   reading from the app's own buffer when that is on - never re-encoded, the
   last two over no extra connection, and whole while the
   player is paused. With "Save recordings as MP4" on, a finished .ts is
   remuxed into an MP4 off the window's thread (`rec_mp4.py`) and the .ts
   deleted only once the MP4 is plausibly whole.

## Key patterns

- **QSettings** stores all persistent state (playlists, favorites,
  history, category overrides, parental PIN, theme, recording prefs).
  The JSON stores in `stores.py` wrap QSettings keys.

- **Virtualized list** via QAbstractListModel + QStyledItemDelegate
  handles 10k+ channel lists without lag.

- **Logo loading** is lazy and async: `LogoLoader` fetches images in a
  thread pool and updates the viewport on completion.

- **Theme** is a palette dict `P` plus a `build_style()` function that
  generates the full QSS at startup or on theme change.

## External dependencies

- PyQt6 (widgets, OpenGL, core)
- requests (HTTP)
- none for the picture and the sound: the player is the app's own
  (`player/`, Rust with its standard library alone, built by
  `packaging/own_player.py`). From the system it takes TLS (OpenSSL on Linux,
  Schannel on Windows, Network.framework on macOS), sound (ALSA, with
  PulseAudio's library beside it; WASAPI; Core Audio), OpenGL, Direct3D 11
  or Metal, and hardware decoding (Vulkan Video or VA-API on Linux,
  Direct3D 11 or Vulkan Video on Windows, VideoToolbox on macOS)
- PyObjC's MediaPlayer wrapper on macOS and PyWinRT's Windows.Media packages
  on Windows (the system's media controls; installed and bundled only on
  their own system - the app runs without them); PyObjC's AVFoundation and
  AVKit on macOS for AirPlay, the same way

Everything else (DLNA, Kodi and mDNS, MPRIS over D-Bus, Discord's IPC,
OpenSubtitles, TMDB, Trakt, Simkl, the Stalker portal protocol, the boxes'
and media servers' APIs, SAT>IP's SSDP, MQTT, the sync and update crypto,
teletext, music tags) is written against the standard library and
`requests`.
