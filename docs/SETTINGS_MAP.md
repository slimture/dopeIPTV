# Settings map

Where every row of the Settings window is: group → page (`page key`) →
section → the QSettings key it stores. One setting, one place; a page that
needs a setting kept elsewhere has a link row to it ("→ Nerd › Player").
The rules for placing a new one are in [`AGENTS.md`](../AGENTS.md), "Where
a setting goes"; `tests/test_settings_map.py` checks that every page is in
one group, every row on one page, that the search finds them, and that
this file names every page.

The pages are built one module per group - `ui/set_watch.py`,
`ui/set_content.py`, `ui/set_services.py` and `ui/set_system.py`, each
page's `build_<page>` - and put together in `ui/mw_settings.py`
(`open_settings`, from its tables `PAGES`, `GROUPS` and `NERD_PAGES`); Nerd's in `ui/nerd_settings.py` (with
`ui/net_advanced.py`), the shortcuts in `ui/shortcuts.py`, Simkl in
`ui/mw_simkl.py`, sync in `ui/mw_sync.py`, Discord in `ui/mw_discord.py`, ListenBrainz in `ui/mw_listenbrainz.py`. A row without a key is an action or a
status. "(inverted)" is stored the other way round from what the row says.
A source's own options are on its own page, under Sources (below).
"(this profile's)" is a profile's own (`core/profiles.py`): kept under
`profiles/<id>/` and marked "This profile's" on the row while the household
has two profiles or more.

The Settings search matches page, section and row names in the current
language and in English, plus common terms such as GPU, subs and timeshift.
It also finds source types such as M3U and Xtream before setup.
Search includes every available tab. Enter takes the first focusable
match on a tab to the control itself, without activating it. Clearing
the search instead brings back the tab you were using. The command
palette includes the tab in the path. For a setting hidden by a switch,
a search can lead to that switch without changing it.

A page with tabs opens on its first topic. The same row can be found
through search, a link and the command palette. `SettingsPage.sections`
numbers tabs from 1. Section 0 is reserved for shared rows such as the
local server status. Short pages have no tabs.

## WATCH

**Playback** (`playback`)

**Controls** includes playback controls and autoplay. **Streaming** holds
reconnection, source switching, buffering and web streams. **Rewind live
TV** has the rewind limits and storage location.

- Controls and autoplay: `show_stream_info`, `autoplay_preview`, `autoplay_next_episode`, `nextup_lead_secs`,
  `skip_intro_show` (Skip intro over a marked intro, recap or credits; on),
  `seek_step` (the arrow keys and the wheel over the picture),
  `hide_upcoming_prompt` (inverted)
- When live TV stops: `auto_reconnect_live`
- **Switch source if live TV stops** (`_channel_variants_every_retry`, this
  profile's, off by default) requires `auto_reconnect_live`. After
  reconnects fail and the old stream has closed, the player can try one
  matching channel from an already loaded Xtream or M3U list. Open
  **TV → Every source** to load the lists. The one switch for
  it: it stands on too where Nerd's failover (`nerd_failover`) was turned on
  while that had a switch of its own, which goes on as it did until this one
  is turned off. See [matching rules and limits](FEATURES.md#switch-source-if-live-tv-stops).
- Stream and buffer: `stream_format`; link → Nerd › Player
  (HLS, low latency)
- YouTube, Twitch and similar sites: Highest picture quality
  (`ytdlp_height`: 720, 1080 - the default -, 1440 or 2160); `ytdlp_managed`; which yt-dlp is used,
  Download / Update now (`ytdlp_checked`: the last look for a newer one)
- Rewind live TV: `live_rewind_minutes`, `live_rewind_space_gb`; where the
  buffer is (Open folder) - dopeIPTV's own buffer on disk is everyone's (its
  switch `live_rewind_kept` and the player's disk cache `live_rewind_disk` were here
  up to 1.7.1); the space and the folder hidden while Nerd › Player keeps
  live channels in the player's memory
- (only without the embedded player) why it is not there

**Picture & sound** (`audio`)

The tabs are **Subtitles** (languages, appearance and transcription),
**Sound** (audio and music) and **Picture** (decoding and video).
- Audio & subtitles: `audio_lang`, `night_mode` (night mode for the sound;
  it was on Playback), `channel_volume_on` (the volume per channel and radio station: each
  channel's offsets are `channel_volume`, no row, core/channel_volume.py).
  This profile's `sub_mode` controls subtitles. Off hides the language
  choices (`sub_lang`, `sub_lang2`) and live TV switch (`sub_live`) but keeps
  their values. The language also picks a teletext subtitle page, and the
  subtitle a film cast to a TV begins with, after the one last picked on a TV
  (`cast_sub_lang`, no row; providers/cast_choice.py). The
  player's menu stores per-channel choices in `teletext_pages` (no row).
- How subtitles look: `sub_scale`, `sub_color`, `sub_background`
- Subtitles from the sound: `whisper_model` (the speech model whisper.cpp
  writes subtitles with - Fast, Balanced (the default), Most accurate; this
  computer's, never synced or backed up), each model downloaded with its
  size and Remove, or Download (ui/mw_whisper.py, core/whisper.py); only
  where this copy has whisper-cli
- Music: `music_replaygain` (Even loudness for music - one's own songs at
  their ReplayGain level from their tags, on by default; never a station or
  a film), `sound_beside_video` (Music or radio with a video - Ask each time,
  the default, Play both, or One at a time: with both the video is muted until
  its sound is turned on; core/beside.py, ui/mw_side_music.py; an older app's
  `music_with_video` written along with it), `music_cover` (the cover, the song and its lyrics where the
  picture would be, for music and radio; off, the player's options menu
  offers a visualiser - choosing one there turns this off; ui/mw_now_playing.py)
- (no row) `volume_music`, `volume_radio`: music's and the radio's own volume,
  television's `volume` until they are set (core/channel_volume.LEVEL_KEYS;
  this computer's, never synced)
- (no row) `audio_device`: the sound output picked in the player's menu
  (core/sound_output.py; this computer's, never synced or backed up)
- Decoding (before Video): `hwdec_mode` - Off (the processor), On - safe,
  On - direct; under it what decodes the picture now (the processor, the
  graphics card copying back, or directly, with its way named; no row of its
  own). `hwdec_suggested` (no row): the one-time suggestion to turn it on
  where the processor did not keep up was made (ui/mw_hwdec_hint.py; this
  computer's, never synced or backed up)
- Video: `mac_picture` (macOS alone: Metal - the default - or OpenGL, taken at
  once; core/video_mode.py; this computer's, never synced or backed up),
  `aspect_mode`, `video_deinterlace` (Deinterlace: Automatic - the
  default -, Always, Off; written "auto", "true", "false" - the old switch's
  "true" reads as Always, "false" as Off; also in the player's Video menu,
  and a channel's own in Nerd's Channel settings), `video_sharpen`,
  `hdr_screen` (HDR on HDR screens: on by default on a Mac, off elsewhere, taken at once;
  core/video_mode.py; this computer's, never synced or backed up),
  `video_tonemapping`;
  link → Nerd › Player (passthrough, video sync, interpolation, audio delay
  per channel)

**Guide** (`guide`)
- (untitled): `epg_upcoming_count`, `guide_now_line`, `guide_genre_colours` (the guide's
  cards tinted by genre where it names categories - on by default, stored once turned
  off; its switch and legend also in the guide's own menu), `guide_only_with_epg` (off by
  default, shared across profiles; also in the guide menu. Hide channels without a
  programme in the board's time range, except the channel playing, and empty headings)
- Time offsets: `replay_delay_min`, `epg_delay_min`
- Guide data: Refresh guide, Clear guide cache
- The Guide's filter searches channel names and programme titles in the
  current guide. `Enter` in the field cycles through programme matches
  without playing them. It visits live programmes first, then the next
  seven days, then earlier broadcasts. Sport has a separate search.
- Schedules Direct: `sd_username`, `sd_password_sha1` (the SHA-1 its API takes, never the
  password; stored once Sign in has been answered, gone with Sign out; never synced, not in a
  backup without a password); turned on per source on its page, Guide (`sd_guide`)

**Multiview** (`multiview`)
- Window: `mv_frameless` (inverted), `mv_on_top`, `mv_remember_geo`, `mv_cells` (the
  layout: 2, 4, 6 or 9 in a grid, or "1+3" / "1+5" - one big cell and three or five
  small ones; core/mv_layout.py)
- (no row) `mv_sets`: multiview's saved sets, made and opened from a cell's menu
  (this profile's; synced as the other multiview settings)
- Behavior: `mv_stop_docked`, `mv_new_unmuted`, `mv_conflict_mode`
- Controls: `mv_autohide_secs`, `mv_seek_step_min`, show the tips again (`mv_info_seen`)
- **Synchronise windows** is in the pane menu (right-click or `Shift`+`F10`).
  **Sync multiview** under Appearance → Tools (`optional_tool_multiview`)
  controls its visibility. **Keep current timing in sync** and **Match live
  delays and keep in sync** start off. The choice lasts only for the current
  group and is never saved in `mv_sets`. Uncheck the active mode to stop it.

**Recording** (`recording`)

The tabs are **Storage**, **Scheduling** (including margins and series
rules) and **Downloads**. Guide links to Scheduling and to Rewind live TV.
The **Scheduled recordings** manager holds the per-profile conflict choices
`rec_auto_showing`, `rec_auto_source` and `rec_auto_archive`. All start off.
The **My TV channels** window has a separate sharing choice per channel.
These permissions stay on this computer and outside sync and backups.
- Folder: `recordings_dir`, `rec_save_mp4`, `rec_mp4_keep_subs` (only while saving as MP4),
  `rec_comskip` (Find the adverts in recordings: comskip, where it is installed - its
  presence said on the row - looks through a finished recording for "Skip ad"; off by
  default; core/comskip.py, the marks in the cache); link → Nerd › Remote and
  automation (file names, what runs after)
- Limits: `rec_max_value` + `rec_max_unit`, `rec_total_value` + `rec_total_unit`
- Downloads: `downloads_dir` (the folder; by default one in the videos
  folder), `downloads_cap_gb` (the space they may take, 50 GB by default, 0
  none - never below 1 GB free on the disk), `downloads_full_speed` (Download
  at full speed: off by default - a calm pace and a few minutes' rest between
  downloads), what they take now and how they behave; the queue `downloads_queue`, the Downloaded place's
  `downloads_view` and `downloads_sort` (no row). This computer's: never
  synced, never in a backup
- Padding: `rec_pad_before_min`, `rec_pad_after_min`
- Series recordings: the rules (`series_rules_<source id>`), add a word, Edit… (a
  recording rule's priority - `priority` in the rule, core/rec_priority.py: which
  records when the account holds one of two - and how many of its recordings it
  keeps - `keep` in the rule, every one by default, core/rec_retention.py; both
  also in "Record series…"), delete;
  on an Enigma2 box with AutoTimer also the box's own rules (kept on the box,
  no key here) - new, edit, on/off, preview, run now - each row saying who
  records it
- (untitled): `rec_wake` (Wake the computer for recordings: a few minutes before the
  next scheduled recording, off by default; Windows through Task Scheduler, Linux only
  where allowed without a password - what this computer allows said under it, that the
  wake is taken away as dopeIPTV closes unless its server keeps running, and
  Windows' "Allow wake timers" read, never changed; not on macOS or in the Flatpak;
  core/rec_wake.py). `rec_wake_set` (no row): the wake this computer set. Both this
  computer's: never synced, never in a backup
- (untitled): which recorder is used, how to record

**Casting** (`casting`) - AirPlay's rows join it, and Chromecast, DLNA and
Kodi rows belong here
- Chromecast: `cast_pause_gb`
- (untitled): keep the rewind buffer while casting (`cast_keep_buffer`, off
  by default - one more connection to the provider; asked first over a full
  or unknown limit)
- Devices added by address: the Chromecasts and TVs added in the cast
  window ("Add a device by address…", `cast_added_devices`) and the Kodis
  added by hand (`kodi_devices`), each with Remove (adding is in the cast
  window, where the device is tried); link → Nerd › Network (other networks)
- Cast to this computer: let devices at home cast to this computer
  (`cast_receiver`, off by default - a UPnP renderer on the home network,
  asked the first time each device sends something; ui/mw_cast_rx.py), the
  name on the network (`cast_receiver_name`: after "dopeIPTV on", plain
  text, at most 40 characters; empty, "Computer" and four letters of its
  own id), the devices always allowed with Forget them
  (`cast_receiver_allowed`). `cast_receiver_uuid` (no row): the receiver's
  own id. All four this computer's: never synced, never in a backup

**TV mode and remotes** (`tv`; "TV mode" in the sidebar) - TV mode was a
section of General, the phone remote only in the View menu
- TV mode: Open TV mode, `tv_mode_start`, `tv_inputs` (game controllers and
  LIRC), the remotes and controllers found; TV mode's posters' size
  (`tv_poster_size`: Smaller, Normal, Larger, the household's) is chosen on
  TV mode's own Options with the remote, beside Start in TV mode - not here
- TV mode → Options → Source appears with two or more saved sources. The
  remote changes the same active source as the desktop source menu.
- Phone remote: its window (turned on there, the code, a new address - its
  own keys `phone_remote`, `phone_remote_token`, no row), `phone_rec_ask`
  (the phone asks before it records; its "Don't show this again" writes the
  same key, the household's); link → Nerd › Remote and automation (remote
  API, webhooks, MQTT, server for the home)

## CONTENT

**Sources** (`playlists`)

Before the first source, the page offers setup help for Xtream and M3U
and links to Home server and Local files. The list identifies the source
in use once connected.
- (untitled): the sources (`playlists`, `active_playlist`): add (the quick
  form - presets, Find on my network, a media server's sign-in - then on to
  the new source's page), open its page (its ›, a double click, Edit),
  remove, use, drag to reorder; a search finds a source by name, kind or
  host
- Selected playlist: its account (expiry, connections), Refresh
- (untitled): link → Nerd › Network (identity, proxy, connection, own DNS,
  VPN guard, other networks); link → Nerd › Boxes and lists (boxes, picons, udpxy, failover,
  channel numbers)

**A source's own page** - not in the sidebar: opened in place of Sources
(or of Nerd › Boxes and lists, from a box's Options), with a way back, and
from the source menu's "Settings for this source…". Built in
`ui/source_page.py` from the fields of `ui/dialogs.py` (`SourceFields`) and
the Nerd options of `ui/source_nerd.py` and `ui/source_net.py`. Stored in
the source's entry in `playlists`, its own options under `options`; a
change a moment after it is made, the source in use connected again once
the page is left. A row with a shared setting says "Own for this source"
or "Shared" and where the shared one lives. Nerd's rows only while it is on.
- Header: initials, name, kind and account (expiry, connections); Test
  connection (Nerd)
- Connection: `name`, `kind`, `server` (Find on my network for a box or
  media server; a bare host gets the kind's port - VDR 8002, DVBViewer 8089,
  NextPVR 8866, MythTV 6544), `username` + `password` (NextPVR: `password`
  alone, named PIN), a media server's sign-in (`token`, options `user_id`,
  `server_id`, `connections`), `mac` (Stalker); a SAT>IP server's channel
  lists, option `m3u` (empty: the server's own), and where Find on my
  network found its description, option `description` (not shown); a DVB
  tuner of this computer's (Linux): `server` its tuner (picked, never
  typed), options `dvb_system` (antenna, cable or dish), `dvb_scan` (the
  region's scan file) and `dvb_scan_id` (new with Search for channels
  again, or another reception or region: the channels searched for anew),
  `conn_limit` 1 (one channel at a time, not shown); how many
  connections at once (Xtream, M3U, Stalker), option `conn_limit`: left out
  for Automatic (what the provider says), 1-10 (a higher one set elsewhere is kept), or `none` for no limit -
  the person's word wins over the provider's; Recordings may use another
  connection, option `rec_more` (`false`, left out when on - the default),
  shown only while the limit is above 1: off, a scheduled recording opens no
  connection of its own while dopeIPTV already uses one
- Connection, Load (Xtream and Stalker alone): TV, Movies and Series as
  chips, one always on; option `load_off`, the kinds turned off
  (core/source_load.py) - none stored while all three load
- Network (Nerd, the whole tab): options `user_agent`, `referer`, `headers`,
  `proxy` (shared: Nerd › Network), `dns` + `dns_url`, `ip_family`,
  `backup_servers`, `cert_pin` + `cert_pin_for` (shared: the system's); the
  latest connection test this session (Copy)
- Streams: stream format → Playback (shared: `stream_format`); Nerd:
  `udpxy` (shared: Nerd › Boxes and lists), `catchup_mode`,
  `catchup_template`, `rewrite`; each kind's: `stream_port`, `transcode`,
  `transcode_more`, `stream_login`, `iptv_direct` (Enigma2), `profile`
  (Tvheadend), `transcode` (HDHomeRun), `streamdev_port` (VDR),
  `stream_port` (DVBViewer), `ms_quality` (media servers); a SAT>IP
  server's, for everyone: `transport` (RTSP over TCP - the default, not
  stored -, UDP or HTTP), `http_port` (with HTTP), `tuners` (0: as the
  server says)
- The Guide tab stores the URL in `epg_url`. The `sd_guide` switch adds
  Schedules Direct after sign-in on the Guide settings page.
  **Guide file on this computer** → **Choose a file…** selects local XMLTV
  (`.xml`, `.xmltv` or `.gz`) for this source on the desktop. **Clear** restores
  the URL choice. Only the file picker can set a path. `epg_local_files`
  stays out of sync, backups and playlist exports. The desktop uses a
  separate guide cache so the home server keeps its own guide.
  Nerd: `epg_shift` (on top of Guide's shared
  `epg_delay_min`), `picons` (Enigma2), `cloud_guide` (HDHomeRun); picons →
  Nerd › Boxes and lists (shared: `nerd_picon_dir`); channel numbers
  (`nerd_chno_<source id>`) → Nerd › Boxes and lists; a channel's guide by hand
- Advanced: `refresh`, with Refresh now and when the lists were last read and are read
  again - the source in use alone, in memory, nothing stored; `tls_unchecked` (its streams play without their
  certificate checked - the answer when one did not check out, asked once;
  off); Nerd: `radio`, `recordings` (Enigma2, Tvheadend),
  `show_drm`, `hd_group` (HDHomeRun), `radio`, `recordings` (VDR, NextPVR),
  `favourites`, `recordings` (DVBViewer), `recordings` (MythTV);
  `home_addresses` (a list on the internet may name devices at home; off)

**Home** (`mine`) - the place that holds favourites, Watch later and
history (the settings of the Home from before 1.6.2 were carried over once
by `core/places.retire_home` - "Open Home at startup" became `start_place`
= mitt, a popular shelf switched off stays off - and taken away)
- Followed series: `follow_notify`; the followed series, stop following

**Local files** (`local`)
- Folders: `local_dirs` (Add…, Add a network share… - the shares the system
  has mounted and Local files does not have yet, added with a click; no
  sign-in or password of dopeIPTV's own - and Remove)
- Music: `music_art_online`
- (no row) the Music place reads its songs from these folders alone;
  `music_section` (Albums, Artists, Songs or Queue) and `music_view` (Grid /
  List) are its own switches, the household's (ui/mw_music.py)

**Posters & info** (`metadata`)
- (untitled): `metadata_source` (`tmdb` built-in key, `custom` own key,
  `playlist` the provider's artwork - TMDB still asked for Trakt's ids -,
  `off` the provider's artwork and nothing asked of TMDB), `tmdb_api_key` (Test), `tvmaze_series` (on; hidden and
  nothing asked while the source is `off`: TVmaze asked about a shared series
  TMDB lacks something of)
- Popular right now (TMDB's chart, what the source has), at the top of:
  `popular_movies` (Movies), `popular_series` (Series) - "Hide this row" on
  its heading writes these same keys
- Cast: `detail_cast` (`photos`, the default; `names`, a line under the
  director; `off`) - the cast under a film or a series in the column under
  the video

## SERVICES

**Watch history** (`history`)
- Trakt: account (this profile's: `trakt_access_token` and its kin; connect
  in the browser, disconnect), watchlist and history
- Simkl (only in a build with its client id): account (this profile's:
  `simkl_access_token`; PIN sign-in), lists
- Watched history: last sync, Sync now - one store, Trakt's and Simkl's

**Sync between computers** (`sync`) - "Sync" in the sidebar, for everyone
- (untitled): start or join (Join takes the sync code or a short one-time
  code from Add another computer), what syncs (`sync_cats`), the code, Add
  another computer (an action while sync is on: a ten-character code for the
  next computer, once, for ten minutes - ui/sync_pair_dialog.py), Sync now,
  connection settings from sync waiting to be reviewed (an action, shown
  only while any wait), a new code (the old one's copy deleted; the other
  computers join again), stop
- Your devices (only while sync is on): the devices that sync, this computer's
  name among them (`sync_device_name`, Rename…; this computer's, never in a
  backup, in the encrypted copy as its entry), Remove… for another one
- Encrypted, and nothing about you: what dopeiptv.org gets, in plain words

**Integrations** (`integrations`)
- OpenSubtitles.com: `os_api_key` (Test), `os_username` + `os_password`
- Discord (only in a build with its application id): `discord_presence`,
  `discord_presence_detail`
- ListenBrainz (this profile's): `listenbrainz_on` (off by default),
  `listenbrainz_token` (a login: never synced, in a backup only with a
  password), Check token (an action; the user name it found kept as
  `listenbrainz_user`), what is sent (a note)
- radio-browser.info: `radio_report_clicks`

**Home server** (`home_server`) - a dopeIPTV server at home: this computer
as the server, this app as another one's remote, or both (2.0's page:
ui/set_services.build_home_server builds its parts in turn and
`set_home_run.Hooks` is what they tell each other; tiles from
ui/home_tiles.py, the windows to connect from ui/home_connect.py;
docs/design/server-api.md, steps 2 and 3)

When this computer serves, its name and status stay above **Devices**,
**Shared files**, **Remote access** and **Advanced**. Advanced contains
the router and trusted networks, the link to server settings in Nerd when
enabled, and the other server if paired to one. The initial role choice
and client-only view stay on one page.
- The way in (`set_home_run.choice_card`; shown while this computer is
  neither paired with a server nor one itself): two tiles - Make this
  computer the server (Turn on…: `nerd_server`, asked first as its
  switch is; never for a kids profile) and Use a server you already have
  (Connect…: the pairing form in a window of its own). Each offered again
  in one line at the page's end once the other is set up
  (`set_home_run.other_cards`: Use a server you already have under Server
  at home while this computer serves; Make this computer a server too under
  This computer as the server while it is paired - never for a kids profile)
- Server at home (ui/mw_home_server.py): the pairing form, in its window
  (Connect… and Pair again) - Find on my network (an action: the search of
  core/server_find.py, run as the window first opens with no address, and
  again as pressed), Address, Pairing code (where the server shows it
  named), This computer's name there, Pair (actions; the code is never
  kept; the window closes once paired); once paired - its head: the server,
  how it answers, its key and what this computer may there, Pair again and
  Forget (actions; the pairing kept as `home_server` and `home_server_token` -
  the token a secret, in the settings file alone, never synced or in a
  backup), `home_server_record` (Record on the server: a served source's
  scheduled recordings and series rules made on the server; on by default,
  only for a pairing that may record; this computer's, never synced or in a
  backup), `home_server_watch` (Watch through the server: a served source's
  live channels play through the server's sessions, everything else of it
  told as a direct hold - ui/mw_home_watch.py, step 4; on by default, only
  for a pairing that may watch; off, channels play here directly too and
  the counts and direct holds go on, as its hint says; this computer's,
  never synced or in a backup), You on the server (`home_server_viewer`:
  which of the household's profiles this profile is on the server - its
  music playlists and favorite songs there; "<server id>:<profile id>",
  never a PIN; This profile's, shown where the server shares music with
  this computer once it said who; Choose who you are… opens the profiles
  to pick from - ui/mw_music_viewer.py; this computer's, never synced or
  in a backup); `home_server_sources` (no row: the server's sources as last asked);
  `home_server_wake` (no row: what wakes the server - its network card as
  learnt at home, core/server_wake.py; this computer's, never synced or in
  a backup, forgotten with Forget)
- Status shows channels in use, what records and comes next and the server's disk.
  Where the server does not answer it says whether this computer can wake it,
  and Wake the server (an action, ui/mw_home_wake.py: a Wake-on-LAN packet to
  the home network the server is on, then the server asked for two minutes at
  most; also in Home → Home server while it does not answer).
  Watching now lists active live channels and device names for paired adults
  while the page is open. The idle video area shows current broadcasts,
  also available from Home → Home server. Join shares a
  visible channel of the active source and follows changes on that broadcast.
  May change the channel on the computer grants remote control of the
  hosting window when creating a pairing code. Admin includes this permission.
- Paired devices: the server's devices (only for a pairing that may run the
  server), each in words - what it is, what it may, a child's, when it was
  last used - with Remove… (an action: asked first, No the default; never
  this computer's own device - Forget is the way to leave; ui/mw_home_admin.py,
  step 5, drawn by ui/home_devices.py); under a device that watches and is no child's, May record on the
  server, May see recordings, May download (a child's too) and May control what
  plays on the server computer - a switch each, the server's own record of that
  device (`PATCH /api/v1/devices/<id>`), nothing kept on this computer
- Browsers asking to watch (only for a pairing that may run the server,
  while a browser asks in the web player; under Paired devices): each by
  its code, address and what it says it is, with Allow, Allow for a child…
  and Deny - actions, the server's answer (`/api/v1/web_requests`), nothing
  kept anywhere
- The server's settings (only for a pairing that may run the server; step 5,
  ui/mw_home_admin.py over core/server_admin.py): each row the server's own
  setting, kept on the server, not on this computer: tuners (server mode's `nerd_server_tuners`, 0 what the accounts
  allow), the sources served (`nerd_server_sources`; a source's categories
  stay as the server serves them), channels for adults (`nerd_server_adult`),
  the recordings' padding (`rec_pad_before_min`, `rec_pad_after_min`), the
  tuner's door and its devices (`nerd_server_open`, `nerd_server_open_hosts`),
  the Xtream output, the web player and `/metrics` (`nerd_server_xtream`,
  `nerd_server_web`, `nerd_server_metrics`), its port (`nerd_server_port`); its name
  (`nerd_server_name`: set on the server's page in a browser alone, by its
  admin - no paired device renames it), the API's port and its other
  networks said as facts, changed where it runs; Save (an
  action: only what changed is sent; a wider door, channels for adults, the
  Xtream output, the web player or `/metrics` turned on each asked first; a port of the
  app's other servers or one in use there refused - the port it has never,
  and the port stored tried again where the server still listens on the
  old one). Who opened the door through the API is the server's
  `nerd_server_open_by` (no row: the window's card names the device; never
  synced or in a backup, nor `nerd_server_open_told` in a backup); a door a
  backup put back opened to every device is `nerd_server_open_restored`
  (no row: the card says it was a backup's; never synced or in a backup)
- Sources from sync: Send the sync code… (an action, only where the server can
  join and this computer syncs: asked first; the code is read from this
  computer's settings, never typed or shown)
- This computer as the server - its head (ui/set_home_run.py; never for a
  kids profile: not built, and Settings' commit refuses the key from one):
  `nerd_server`, its switch at the head's end with how it stands - on (who
  watches through it and the account's connections in one line), starting,
  could not start (its port taken, an error) - and The server's page (an
  action: the server's page on loopback, no secret in its address); shown
  while it is on, its way on the way in above. Server mode: this computer
  serves its channels to the home network - Plex, Jellyfin, Emby, VLC,
  Kodi, other dopeIPTVs; the household's; under Nerd up to 1.7.3, where it
  ran only while Nerd was on too - the first start since reads it once as
  it ran, `nerd_server_moved`, no row: one left on while Nerd was off turned
  off, so an upgrade starts nothing; kept with the switch in a backup, never
  synced; asked before it is turned on, what it does and what it costs in
  the question - one more connection to the provider for each channel a
  device watches, one this computer plays itself shared; this computer works
  as a server -, No the default. Turned on with no door stored, the tuner's
  door is stored with it - nobody without the token. A link to the server's
  details under Nerd > Remote and automation (shown while Nerd is on)
- Connect a device (tiles, shown while server mode is on): the dopeIPTV app
  (New code…: what the device may - watch, record, run the server -, A
  child's device with its kids profile, Also from away where the server
  offers it, Let it control this computer; the code with its QR and its
  time left, ended as the window closes unless a device took it), A web
  browser (Show how: Turn on the web player turns `nerd_server_web` on
  where it is off; the address with Copy, Open on this computer and a QR
  code - while WireGuard runs, the tunnel's address for a device away too -, and each browser asking with its code - Deny, Allow for a child…,
  Allow), Other IPTV apps (Make a login…: the player's name, A child's device; turns
  `nerd_server_xtream` on first where it is off; the login shown once with
  Copy, and the playlist's link to copy - never kept), Plex · Jellyfin ·
  Emby (How…: what to type in each, the token never on screen - Copy copies
  the whole). Nothing of them stored here: the server keeps its devices
- Paired devices (ui/set_home_devices.py, under Connect a device; shown while
  server mode runs on this computer): every device the server keeps - the
  dopeIPTV apps, the web browsers, then the logins for other apps and
  Prometheus -, each in words: what it is, what it may, a child's, when it
  was last used; Remove… (an action: asked first, No the default; what it
  watches or follows on the server ends within seconds); under one that
  watches and is no child's, May record on the server, May see recordings
  (on and held where it records), May download (an app's alone, a child's
  too, off there from the start) and May change the channel on the computer
  - a switch each, the server's own record of that device. Nothing stored here
  but the server's devices themselves
- Away from home (shown while server mode is on): Watch on your phone away
  from home (Set up…, wherever `dopeiptv-wg` is part of the build - the
  guide of ui/away_guide.py: one question turns on `nerd_server`,
  `nerd_server_wg` and `nerd_server_xtream`, never `nerd_server_remote`;
  then how each stands, the phone's name, its WireGuard code and Xtream
  login shown once; the switches on this page then show what it turned
  on), WireGuard's state beside it in a word, and More settings (folded; a
  search that names one of its rows shows it) - the rows below
- Reach from away (ui/set_home_run.py, under More settings; never for a kids
  profile): `nerd_server_remote` (paired devices reach
  the server's API from the internet, only under their hidden name -
  docs/design/remote-access.md; asked before it is turned on; this computer's
  alone: never synced, never in a backup; dopeiptv.org's meeting point
  said in its question), how it stands from the internet in one line -
  reached, not reached, not checked yet - with Check now (an action, only as
  pressed: dopeiptv.org connects back once), and under Advanced (folded; a
  search that names one of its rows shows it) what it is reached at (IPv6,
  else what a forward needs), Port on your router:
  `nerd_server_remote_port` (the router's outside port forwarded to the API;
  0: the API's own), and Open the port on my router: `nerd_server_remote_router`
  (shown while Reach from away is on; asked first; the router asked by PCP,
  NAT-PMP or UPnP to forward that port and let it in over IPv6, how it
  answered said under it; this computer's alone: never synced, never in a
  backup, never from a kids profile). What the router opened is kept in
  `nerd_server_remote_router_kept`, no row. The find master
  `nerd_server_find` beside them, no row. WireGuard (ui/set_wireguard.py;
  under More settings while server mode is on - Reach from away or not,
  since 8 December 2026 - and only where `dopeiptv-wg` is part of the build -
  docs/design/remote-access.md, section 8): `nerd_server_wg`
  (asked before it is turned on), what it runs as (its UDP port and the
  address a device is told; what it is said in its question), Name of your
  own under Advanced: `nerd_server_wg_host` (a
  name on the internet that points at this computer; a home name or an
  address is not kept), and WireGuard devices (Devices…: an action, the
  window of ui/wg_devices.py - add a device, its configuration shown once
  as a QR code or saved as a file, never kept; take one out, asked first).
  The server's key, port and tunnel network and the devices' public keys
  are `nerd_server_wg_key`, `nerd_server_wg_port`, `nerd_server_wg_net`,
  `nerd_server_wg_peers`, no row; what the router opened for its UDP
  port `nerd_server_wg_router_kept`, no row (3675 answers inside the
  tunnel always - `nerd_server_wg_plain` of before is read by nothing).
  Every one this computer's alone: never synced, never in a backup
- Your files (ui/set_library.py; shown while server mode's switch is on;
  never for a kids profile): `nerd_server_library` (Share my files - the
  devices paired with the server play the videos in the folders chosen,
  sorted as Local files sorts them; asked before it is turned on), what the
  server found (films, series, other videos - or that it is reading them),
  the shared folders: `nerd_server_library_folders` (a JSON list, each a
  folder here - never a disk's root - with Also for kids, off; a kids device
  sees only those; Add folder… and Remove are actions),
  `nerd_server_library_downloads` (Share what you have downloaded, off: the
  titles under Downloaded as a folder of their own) and
  `nerd_server_library_downloads_kids` (its Also for kids, off). All this
  computer's alone: never synced, never in a backup. `nerd_server_dlna`
  (Share with TVs by DLNA, shown while sharing: the shared folders as a DLNA
  media server for the devices let use the tuner without its token - the
  door is Nerd > Remote and automation's `nerd_server_open`, never a copy
  here; asked before it is turned on; its line says whom it answers now),
  and the device's UDN `nerd_server_dlna_uuid` (no row, made once it is
  on); both this computer's alone: never synced, never in a backup
- Other networks (VLANs) (ui/set_home_nets.py; never for a kids profile):
  `nerd_other_networks` (the key's name from when it was Nerd's; the parts
  of a home split in VLANs - a guest or a gadget network - that count as
  home whether Nerd is on or not: devices there may use the web player and
  the tuner, and "Find on my network" and the cast window ask each address
  there by unicast; a network, a range or an address per line, home
  addresses only, a /22 at most each, 2048 in all, a bad line refused with
  its reason); Search now. A browser on another part of the home that is
  not listed is told by the web player which network to add here. The
  household's; never synced (no `nerd_` key is), in a backup - named before
  a restore puts it back

## SYSTEM

**General** (`general`)
- Missing on this computer: what a copy built from source on Linux lacks, one
  command that installs it and a button to the TMDB key (Posters and info) -
  no key; not there when nothing is missing (`missing_told`, no row: what the
  notice has told of)
- Language: `language`
- Start: `start_place` (where you left off - each profile's own
  `last_place` / `last_list_place`, no row - or always on Home);
  `start_last_channel` (Start on the last channel: the profile's last live
  channel of the source in use plays as the app opens; off by default; this
  profile's, not synced - ui/mw_start_channel.py)
- Updates: `check_updates`, `update_channel`
- This computer: `desktop_entry` (Linux), the Start-menu shortcut (Windows,
  an action; it was under Advanced › Maintenance), `mpris` (the system's
  media controls) - one section: there were two called "System"
- Feedback and tips: feedback and its answers, ask for a tip now and then (`donate_ask`; the
  household's - its rhythm and snooze are `donate_until`, `donate_period`,
  `donate_first_seen`, not settings)
- (no heading) About dopeIPTV with the version, a link row that opens About
  over Settings (no key; found as "about", "version", "update")

**Privacy and data** (`privacy`) - both sections were General's
- Privacy: private viewing (until the app closes, not stored), clear recent history
- Backup: back up, restore; a password for the backup and its repeat
  (optional, never stored - emptied once the file is written; with one the
  file is encrypted, and a restore asks for it); link → Services › Sync

**Appearance** (`appearance`)

**Colors and text** opens first. **Lists** also includes What the places
show. **Sidebar**, **Tools** and **App icon** have their own tabs.

- Theme: `theme`, `accent` (+ `accent_custom`), `theme_follow_system`,
  `theme_light` (these four this profile's), `corner_style`, `ui_scale`
  (the theme tiles folded: five in a row, the one chosen first, "All themes (N)" under them)
- App icon: `app_icon` (one of `ui/app_icon.LOOKS`; the household's, the
  blue one when never picked; on a Mac kept on the app itself too - what was
  put there noted in `_bundle_icon`, this computer's)
- Lists: `view_density`, `sort_order`, `category_order` (Sort categories by: Provider's order, A to Z, Z to A - the provider's categories alone, the app's own rows above them and Uncategorized last; also the category column's right-click Sort categories), `list_channel_numbers` (Show channel numbers, off by default), `grid_on_now` (Show what is on in the grid - TV's grid and Home's favorite folders; on by default), `category_flags` (Show flags in the categories - the column, TV's header and the channel card; on by default; off, each named as the provider writes it), `list_show_protected` (Show protected channels - a channel only a DRM the app cannot use opens, with a lock; on by default)
- Chosen in the places' own headers, not on a page here (core/view_size.py; each
  this profile's and synced): `tv_size` (TV's size - Small, Medium, Large,
  Extra large; the old Compact / Airy, `tv_density`, read once as Medium /
  Large and never written again) and `poster_size` (the one size Movies,
  Series and Home's favourite folders share); Grid / List as before
  (`films_view`, `place_series_view`; Home's favourite folders'
  `mitt_folders_view`, the household's and synced); a favourites folder's
  order, the lists' own choices, one for TV's, Movies' and Series' ★ folder
  and Home's Favorite folders alike (`sort::folder::'<name>'`, the
  household's, not synced - as every list's own order)
- The favourite folders' own order, chosen by dragging a folder (Home's
  Favorite folders tab) or a folder's Move up / Move down, wherever folders
  are listed (`fav_folder_order`, this profile's, synced); each folder's
  icon and colour in its Edit folder… window, kept with the folder in the
  favourites' own `*_colors` (synced and backed up with the folders)
- What the places show (all of it this profile's; core/places.py,
  ui/mw_place_look.py): `just_the_list` (Just the list: no rows over TV,
  Movies, Series and Local files, compact headers, Movies and Series as
  rows and TV compact - never stored over `films_view`, `place_series_view`,
  `tv_size`); the rows over the lists as chips (`place_row_tv_favs`,
  `place_row_films_favs`, `place_row_series_favs` - Favorites first in TV,
  Movies and Series, off by default: ★ Favorites in the categories has
  them -, `place_row_tv_recent`,
  `place_row_films_continue`, `place_row_series_continue`,
  `place_row_local_continue`, `place_row_music_stations` (My stations over
  Music), `place_row_radio_favs`, `place_row_rec_now` -
  also hidden from a row's heading, "Hide this row"); link → Posters & info
  (Popular right now, one setting, one place)
- Sidebar entries (`places_hidden`, this profile's) cover Guide, Search,
  Local files, Music, Radio, Recordings and Downloaded. The chevron under
  the places also controls `places_folded`.
- Tools → Optional tools (`ui/settings_appearance.py`, `core/optional_tools.py`).
  The count shows how many tools this profile displays. **Reset tools**
  shows all eight. If this would resume saved Sport reminders or recording
  rules, the app asks first. The keys are `optional_tool_sport`, `optional_tool_channels`,
  `optional_tool_subtitles`, `optional_tool_recording`, `optional_tool_folders`,
  `optional_tool_tips`, `optional_tool_virtual` and `optional_tool_multiview`.
  Automatic grouping, Sport bookings and alternative airings each need
  a separate choice. Hiding Sport pauses new bookings and keeps existing
  ones. Hiding Alternative airings leaves enabled series rules active.
  Edit the rule in Recording to turn off `try_another`.

**Keyboard shortcuts** (`shortcuts`)

**Playback**, **TV** and **Window** share one set of bindings. Search
by action or key across the three tabs. Conflicts are checked across
all three.
- `keyboard_shortcuts` stores the key assigned to each rebindable action.
  **Modified** temporarily shows only changed shortcuts. Search includes
  all shortcuts and their key combinations. Clearing it restores the filter.

**Profiles** (`profiles`) - one per person in the household, a service of
its own (`ui/profiles_ui.py`, `ui/mw_profiles.py`)
- Profiles: the household's (`profiles_list`: name, avatar colour or emoji,
  PIN, kids), each one's Edit (its window) and Remove (asked first, never
  the one in use); add a profile (up to 8)
- At start: `profile_ask_start` (ask who's watching; off: the profile used
  last, `profile_active` - one with a PIN asks anyway)
- What a profile keeps: its own and the household's, in words (no key)

**Parental lock** (`parental`)
- PIN: `parental_pin_hash` + `parental_salt` (set, remove), lock now

**Advanced** (`advanced`)
- Maintenance: reset broken .ts streams;
  link → Nerd › Diagnostics (log detail, log file, stats for nerds, stream health)
- Caches: the image cache, the local files' caches
- Linux: `force_x11`
- Reset: reset all settings

## NERD

Status and Diagnostics stay as single lists. Network, Boxes and lists,
Player and Remote and automation group related controls into tabs. Links
from other pages open the corresponding tab. The Nerd switch still
controls access to those pages and links.

Status is always there (it holds the switch); the other seven pages only
while Nerd is on, and so are the link rows that lead to them.

**Status** (`nerd`)
- (untitled): `nerd_enabled`
- What's in Nerd: its pages, what is changed on each
- How Nerd works

**Network** (`nerd_net`)
- Who the app says it is: `nerd_user_agent`, `nerd_referer`, `nerd_headers`
- Proxy: `nerd_proxy`, `nerd_proxy_player`
- Connection: `nerd_ip_family`, `nerd_net_timeout` and `nerd_reconnect_max` (both
  locked: the player decides),
  `nerd_tls_strict` (check a server at home's certificate too - every
  internet stream's is checked already)
- Own DNS: `nerd_dns`, `nerd_dns_url`, `nerd_dns_fallback`
- VPN guard: `nerd_vpn_guard`, `nerd_vpn_iface`, `nerd_vpn_lan`
- Other networks (VLANs): a link to Settings > Home server, where the list
  is kept since 2.0.1 - Nerd on or off

**Boxes and lists** (`nerd_boxes`)
- Boxes and servers: each box source's options (its dialog), add a box
- Channel logos (picons): `nerd_picon_dir`, `nerd_picon_override`
- Multicast (udpxy): `nerd_udpxy`
- Failover: a link to Playback › Streaming, where its switch is; which sources there are to
  switch to
- Guide: how to give a source several guides, a channel its guide by hand (`nerd_epg_map_<source
  id>`, only while Nerd is on); Match channels to the guide… (the source in use's channels the
  guide finds no programmes for; what is kept applies for everyone, Nerd on or off:
  `guide_match_<source id>`)
- For Jellyfin, Emby and Kodi: Export as .strm files… (a source, Movies and the series
  categories to tick, a folder; the folder keeps its own `.dopeiptv-strm.json`, with the
  round of series under way; the files' key kept as its hash in `nerd_server_strm_keys`,
  the note before the first export `nerd_strm_told`, an export the app was closed during
  `nerd_strm_pending` - this computer's)
- Channel numbers: `nerd_numbers_keep`; number all, clear (`nerd_chno_<source id>`)

**Player** (`nerd_player`)
- Picture and sound: `nerd_spdif`, `nerd_video_sync`, `nerd_interpolation`
  (locked: not in the player yet);
  `nerd_refresh_match` (the screen's refresh rate follows a video that fills it;
  off; Linux under X11 and Windows - core/refresh_rate.py)
- Channel start and buffer: `nerd_probe` and `nerd_demux_max_mb` (both locked: the
  player decides), `nerd_adelay_per_channel`,
  `nerd_rewind_player` (live channels rewound in the player's memory, at most
  10 minutes, instead of dopeIPTV's own buffer on disk - for a provider whose
  streams that buffer does not suit; `core/local_buffer.own_buffer`)
- Low latency: `nerd_low_latency`
- Adaptive streams (HLS): `nerd_hls_quality`, `nerd_hls_max_kbps`

**Remote and automation** (`nerd_serve`)
- Remote control: `nerd_remote`
- Share with other players: `nerd_share`; copy the playlist and guide addresses
  (they carry the shared lists' own token, `nerd_share_token`, made when needed;
  New playlist address renews it alone, New token the remote control's alone)
- Who can reach it: `nerd_remote_lan`, `nerd_remote_port`, `nerd_remote_token`
- Server for the home (server mode, `services/home_server.py`): server mode
  itself (`nerd_server`) is Settings > Home server's - a link row to it here,
  where its switch was -, Start with the computer (`ui/nerd_autostart.py`: the system's own entry -
  a systemd user unit, a LaunchAgent or the Run key, written by
  `core/server_autostart.py` - not a setting; in the Flatpak what the
  desktop's Background portal last said, `nerd_server_autostart`, this
  computer's alone: never synced, never in a backup; the line under it says
  when it starts),
  `nerd_server_tuners` (0: the account's limit), `nerd_server_port`,
  `nerd_server_sources` (the sources as chips; the categories in each are
  chosen on the server's page in a browser, which also changes the port, the
  tuners, channels for adults and the switches below, and alone names the
  server - `nerd_server_name`, no row here: what devices call it, "dopeIPTV"
  when empty, kept in a backup, never synced), `nerd_server_adult` (channels for adults
  in the lineup and the shared playlist; off), `nerd_server_xtream` (the
  Xtream output for third-party players, live channels; off),
  `nerd_server_web` (the web player at `/web/`: a web browser allowed when
  it asks to watch, or paired with a pairing code, watches there, on this
  computer's own networks and through WireGuard; off), `nerd_server_metrics`
  (`/metrics` for Prometheus; off) - a browser asking to watch is allowed on
  a card in the window, a paired admin computer or with `dopeiptvctl web`,
  or pairs with a code made where devices are paired, the players'
  logins and the tokens are made on the server's page or with
  `dopeiptvctl xtream` / `metrics`, all kept in `nerd_server_devices` -, `nerd_server_open` (who uses
  the tuner without its token: nobody - the address carries it -, the
  devices in `nerd_server_open_hosts`, or every device on this computer's
  networks; nobody for a new install); open the page, copy the tuner's and the playlist's
  addresses, how it stands. Not shown: `nerd_server_token` (the playlist's,
  guide's and streams'), `nerd_server_admin_token` (the page's and its
  `api/`; opened from here with no secret, the browser allowed in the window), `nerd_server_device_id` (made once, never in a
  backup). What a paired admin, the server's page or the port-in-use note
  changes while Settings is open shows here where that control was left
  alone, and the card writes back only what was changed on it; the door
  (`nerd_server_open`, `nerd_server_open_hosts`) is written whole once
  either part is changed here, and with server mode on (as stored) when no
  door was stored yet - devices typed while hidden choose no mode: a mode
  changed behind the card stays, the devices alone written
- Forget the .strm files' key (`nerd_server_strm_keys` emptied: every file
  exported for Jellyfin, Emby and Kodi stops playing until the next export;
  also on the server's page)
- Webhooks: `nerd_hooks`, `nerd_hooks_urls`, `nerd_hooks_header`
- MQTT: `nerd_mqtt`, `nerd_mqtt_host`, `nerd_mqtt_port`, `nerd_mqtt_tls`,
  `nerd_mqtt_user` + `nerd_mqtt_pass`, `nerd_mqtt_client`, `nerd_mqtt_prefix`,
  `nerd_mqtt_commands`, `nerd_mqtt_ha`
- Recording file names: `nerd_rec_template`
- Recording folder: a check of the folder set under Recording
- When a recording is done: `nerd_rec_post`

**Diagnostics** (`nerd_diag`)
- (untitled): `nerd_log_level`, `nerd_log_file`, the log folder, the
  diagnostics to copy, how the video is drawn (own thread, or the window's
  and why; no key), Test connection, Stream analysis (opens its window
  over the player; Settings closes)
- Stats for nerds: `nerd_overlay_more`
- Stream health: `nerd_health`; the worst channels, clear
- In use now (read-only, no key): the account's connections and each box
  source's tuners, what each is used for

**Player settings** (`own_settings`)
- Your settings: the text itself, `own_settings` (docs/SCRIPTS.md), checked
  as it is written
- Everything that can be set: each setting, searchable; add one to the text
- From mpv: options pasted or from an mpv.conf, translated into the text
- How to write

**Scripts** (`own_scripts`)
- Your scripts: `own_scripts`, and which are on (`own_scripts_on`, never in
  a backup); new, from an example, delete
- Write: a script's name and text, what it can do, try one part of it
- Log (in memory only), The language
