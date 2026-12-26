# Threat model

What dopeIPTV protects, who could attack it, what stops them and what is
honestly left. The rules every change follows are in
[`AGENTS.md`](../AGENTS.md#security-and-privacy-rules); every review round
and what came of it is in [`SECURITY_REVIEWS.md`](SECURITY_REVIEWS.md); how
to report a problem is in [`SECURITY.md`](../SECURITY.md). The transparency
page, <https://dopeiptv.org/transparency/>, shows the code behind what the
app sends out.

This describes the code it is committed with. Each claim names the module
or function that makes it true. Where a sentence here and the code
disagree, the code is what runs and the sentence is a bug: report it.

## What is protected

- **Logins and tokens.** A source's login - an Xtream user name and
  password, an M3U address with a token in it, a portal's MAC, a box's or
  a media server's login or token -, Trakt's and Simkl's sign-ins,
  ListenBrainz's user token, OpenSubtitles' login, the sync code, a Watch together room's code, the
  tokens of the app's own servers. They stay in the
  settings files (`core/settings_files.py`), and out of the log
  (`core/log.py`: each value the app holds masked wherever it appears -
  as written, percent-encoded in either case of hex, JSON-escaped, and a
  user name with its password as HTTP Basic's base64, padded or not, or any
  base64 that reads as text holding one (`encoded_forms`, `basic_forms`,
  `base64_masked`) -, one of three characters or fewer as a word of its
  own, so a short password is masked without every "abc" in the log; a line
  that could not be masked is withheld, never written as it was), error
  reports (`core/report.py`, the same forms) and any address that is
  logged. A download is kept by its source's id, its stream id and its
  kind - never by its address, which for Xtream holds the login - and
  nothing it writes beside its file names one
  ([below](#downloaded-films-and-episodes-are-files-on-the-disk)).
- **What a person watches.** History, resume points, watched marks and
  the viewing statistics stay on the computer (`core/viewing_stats.py`
  is never synced), and dopeiptv.org never learns them: sync carries watch
  history only when it is turned on, and only encrypted. What plays goes only to
  what the person turned on - Trakt, Simkl, ListenBrainz (music alone),
  their own media server, Discord, a Watch together room. With private viewing, a playback that
  began private keeps and sends nothing to its end, whatever is switched
  meanwhile (`core/privacy.py`, `playback_private`, `for_log`) - and writes
  no media of it to a disk: a rewind buffer, a cast's converted stream, a
  fetched subtitle only in memory that swap cannot carry to a disk
  (`core/memory_safe.py`), or not at all; a recording only once asked
  ([below](#private-viewing-writes-nothing-to-a-disk)). The remote API's
  status and the phone remote's state then say only that something plays
  (`private: true`) - no title, channel, programme, episode, nor a track's
  own name in the phone's sheet of tracks (`ui/mw_remote._remote_status`,
  `ui/mw_phone._phone_state_parts`, `_phone_tracks`); what records then is
  not named on the phone either, and one begun then to its end
  (`ui/mw_phone_rec._phone_rec_private`). What a channel's
  archive teaches while it plays privately - that it failed, how far back
  it reaches - is kept in memory for the run alone, never in the settings
  (`ui/mw_timeshift._ts_held`).
- **The household's settings and its sync copy.** On disk the settings
  files are this user's alone. The sync copy on dopeiptv.org is encrypted
  on the computer with a key the site never sees (`core/sync.py`). Anyone
  with the sync code can read the entire copy. The desktop reads it in
  memory to merge changes. Its local sync file omits known categories
  switched off here, including when it next loads an older file.
  Playlists and history already in the app remain there. A
  backup shows what it holds before anything of it is put back
  (`core/backup.py`, `ui/backup_dialogs.py`), and with a password it is
  encrypted ([A backup's password](#a-backups-password)).
- **The computer itself.** Nothing from outside runs code here: no stream
  address, playlist line, picture, guide, link or answer from the network
  becomes a program, an option, a file read or a file written that the
  person did not ask for.
- **The home network.** The app's servers for it - the phone remote, the
  remote API, server mode and its API - are off until turned on, and a
  cast's run only while it does. They answer home addresses only, take a
  long token on every request but server mode's tuner's, and do not let a
  web page or a stranger use them as a way in or out. Server mode's API
  (port 3676, `services/server_api.py`; not on an Intel Mac, where the
  package that makes its key has no build) is TLS alone, with a key of the
  server's own that a paired device pins, and a token per device
  ([below](#the-servers-api-what-pairing-and-its-key-leave)) Only that API
  may answer the internet, and only while the person turned *Reach from
  away* on ([below](#someone-on-the-internet-reach-from-away)).
- **The update path.** Only what dopeIPTV's release key signed is
  installed, only a signed file that names the release offered - an
  older release's file under a newer tag is refused, since the
  signature covers the file and not the tag - and only a version strictly
  newer than the one running (`core/selfupdate.py`, `signed_asset`,
  `names_version`, `refuse_older`; the one exception
  [below](#a-test-build-left-for-releases)).

Outside the model: a program that runs as the person (it can read what
they can), an administrator of the computer, someone at the unlocked
computer, and the provider's knowledge of what it serves - a stream
cannot be hidden from the server it comes from.

## Who could attack

### A provider or a playlist's author

**What they control.** Everything a source sends: the names of channels,
titles and categories, stream addresses, picture addresses, the guide
(XMLTV) and its size, the API's JSON, a portal's answers, redirects and
status codes, and the bytes of the streams themselves. A box or a media
server added as a source is in the same place, and so is whoever can
change a playlist file on its web server.

| They could try | What stops it |
|---|---|
| A channel address that is no stream: `av://lavfi` (a filter graph can write a file of the sender's choice), `edl://`, `memory://`, `gopher://` to a port of this computer, `fd`, a line that starts with `-` | `core/stream_address.py`: an address from the network plays only over a network media protocol (`NETWORK`), never one of `NEVER`, the `lavfi` device, an option or a control character; checked where a client hands its addresses out (`providers/client.py`, `providers/stalker.py`) and once more in the docked player and each multiview cell (`media/embedded.py`, `ui/multiview_cell.py`) |
| From a source on the internet: an `smb://` address (on Windows a sign-in there with the person's account), raw `tcp://` or `tls://` to any service, ftp, WebDAV, a gateway - or an address on this computer or a link-local one (the printer's page, a local engine, a cloud's metadata service) | `core/stream_address.py`: a source whose own address is on the internet (`on_internet`, its backup addresses too) hands out only the media protocols (`MEDIA`), never a host on this computer or link-local in any spelling (`host_refusal`: 127.1, 2130706433, `::ffff:127.0.0.1`, localhost, this computer's name, 0.0.0.0, 169.254/16, fe80::/10, and no host at all - `http://:8080/`, `http:///x`, which FFmpeg opens here: `empty_host`); a private address of the home network stays. An address with no host is no address from any source, but a socket listening here (`udp://@:1234`, `_LISTEN`) from a playlist file or the home network. A home network's source and a playlist file as before, but a network share - `smb://`, a Windows network path, `file://host/` - only on a host at home (`share_refusal`: on Windows opening one signs in there with the person's account); the source's own word is judged as the source's always, also when the person's rewrite rule changes it (`client._nerd_lists`' `handed`), and what a rule made of it at the source's level too - but for where a rule's replace text sends it - a host the person typed there with its port fixed, by naming it or its scheme, and a media protocol (their proxy or relay at home, the engine here: `_rule_hosts`, `theirs_place`; a bare host hands on no port or protocol of the source's choosing) -, and a rule that replaces the address's scheme and host, or its start with a folder of theirs, wholly by their own (an `acestream://` link on the engine, a copy on their disk: `persons_own`) - so a rule that changes a character never lets the source's host past; their udpxy in front of a multicast group is the home network's |
| From a source on the internet: a logo or poster on this computer or a link-local host, so the app itself sends requests there | `providers/client._pictures_kept`: such a picture is taken out of that source's lists and pages by the same rule (`stream_address.picture_refusal`) |
| A public name whose DNS answer is this computer or a link-local host (DNS rebinding), or a redirect from the internet to this computer, a link-local host or the home network - for the app's own requests (guides, pictures, the APIs, the rewind buffer, a cast's address) | `core/dest_guard.py`: every request through `core/_lazy_requests.py` and `core/net_adapter.py` is checked on its socket after it connects and before a byte is sent (`check_peer`: this computer only for a name that says so, link-local only for a link-local or home name, a cloud's metadata service only by its address); every redirect requests follows, and each one the cast follows by hand, judged by its target as written and as it resolves (`redirect_refusal`: http(s) only, never from the internet inward, the same host again allowed); a request through a proxy - whose connection is the proxy's - has its name looked up here first and judged the same way before anything is sent (`proxied_refusal`, `DestinationRefused`): best effort, the proxy's own lookup is the proxy's |
| An HLS playlist whose segments, keys or redirects send the player or a program the app starts (FFmpeg, mpv) to this computer's services, a link-local or metadata host or a device at home - by an address, or by a public name that resolves there | `core/net_bridge.py`: the in-app player (the docked one and each multiview cell) for every http(s) stream of a source on the internet, Nerd on or off (`player_proxy`), and every program the app starts on such a stream - the recorder, a cast's converter and its probe, the pieces of a cast's archive, AirPlay's converter, server mode's HLS copy (`hand_over`) - go out only through the app's bridge, which judges every connection it opens - each segment, key and redirect hop, CONNECT or plain http - by its host as written and then on its socket, before a byte is sent (`Policy`, `written`, `landed`): a source on the internet's never this computer, link-local, a metadata service or the home network, but the stream's own server (`entry`: AceStream's engine, udpxy at home, what `home_addresses` lets in), the person's own names and `.plex.direct`; a home source's by `dest_guard`'s rule. A refusal is a 502, said once per host and reason ([below](#what-the-in-app-player-opens-itself)) |
| A line read as an option of the recorder (`--log-file=`, `--include=`) | The address after `--`, and nothing but a stream's address or a file's path handed over (`core/recording.py`); a window of its own gets none on its command line (`core/window_handoff.py`) |
| ffmpeg reading `concat:`, `subfile:`, `unix:` or a local file behind an address | `core/player_exec.ffmpeg_protocols`: `-protocol_whitelist` with a stream's protocols wherever ffmpeg or ffprobe is started for a stream |
| A picture that names a file: `/dev/zero`, or `\\host\share\x.png` (on Windows a login at that host) | `core/picture_files.py`: a file is read as a picture only inside the app's own picture folders, only a plain file, at most 64 MB |
| An SVG logo that makes Qt open a file or read a stylesheet | `core/svg_safe.screened`: the picture written out again without what it names |
| An NFO file beside a video (a share a media manager writes to, a folder copied from anywhere) that is huge, a link, a pipe, nested deep, declares entities, names pictures or addresses, or carries markup, control characters or odd numbers | `core/nfo.py`: at most 256 KiB, a plain file alone, never through a link nor a pipe waited on (`nfo.look`); one replaced by a link or grown past the most is nothing any more and what it said forgotten, one on a share that does not answer keeps it - waited for 15 s at most before its row goes on without it (`ui/mw_local_nfo.NFO_WAIT_S`); XML only after `safe_xml.refuse_dtd`, at most 16 levels and 5000 elements, only its root's own fields read, each element's text cut while it is read; numbers through `core/num.py` in range, ids by strict patterns (TMDB's digits, IMDb's `tt` and 7 to 10 digits), Kodi's URL NFO by a whole-line pattern of TMDB's and IMDb's addresses within its first 32 lines, a TMDB address kept to its kind - a film's never taken for a show's file nor the reverse; titles one plain line, plots plain (`core/tagless.py`), both cut, without the marks that turn text right to left, shown as plain text; nothing it names ever fetched; one that is none of that is nothing and the file name's guess stands; what it said kept in the app's cache - read on the pool, never through a link, written whole into a file of its own beside it, opened without following a link or waiting on a pipe (`core/cache_file.py`) - read back through the same checks (`nfo.parse_cache`, `from_dict`), the library's cache keeping only where each NFO lies - beside its video, a show's under its library - and never what it said (`ui/mw_local_nfo.from_cache_row`, `nfo_map`); fuzzed (`tests/test_fuzz_nfo.py`) |
| An answer that never ends, or JSON nested past what Python reads | `core/_lazy_requests.py`: `RESPONSE_MAX` (32 MiB), a source's lists `LIST_MAX` (512 MiB), then `ResponseTooLarge`; too deep is no JSON |
| A guide with a DTD or entities, an endless download, a gzip bomb | `providers/epg.py`: `refuse_entities`, `read_capped`, `gunzip_gently` (`GUIDE_DOWNLOAD_MAX`, `GUIDE_UNPACKED_MAX`: 2 GiB); the index is built in a process of its own (`providers/epg_index.py`) |
| A name shown as markup | `Qt.TextFormat.PlainText` and `ui/widgets.plain_text`, the text over the picture too; a message or a question in `ui/message_box.py`, plain text by itself |
| A title spliced into the command after a recording, or into its file name | `core/rec_extras.py`: no shell, placeholders filled per argument, a batch file on Windows given text only (`through_cmd`); an argument the person wrote as none never made an option by what was filled in (`--script=...`, `/s` on Windows): a space before it, `./` before a file's name (`_not_an_option`) - a command the person writes as `sh -c '... {title}'` hands the title to their own shell, which the setting's hint says; a name without control characters or device names, a folder never outside the recordings folder (`core/recording.py`) |
| A film's or an episode's title made into a download's file name (`../../.bashrc`, `CON`, a NUL), a link left on the way, a page or an error message instead of the video, an answer longer than it said, a download that fills the disk | `core/downloads.py`: the name through recording's `safe_filename`, every folder on the way checked as `_stays_inside` does (no link that leads out of the downloads folder), the `.part` and the sidecar opened without following a link (`O_NOFOLLOW`); the first bytes refused as the rewind buffer refuses a page (`dvr_ingest.not_a_stream`, a `text/html` answer too); Content-Length matched; the downloads' space limit and recording's `DISK_FLOOR` of free space looked at before and while it writes; renamed from `.part` only once whole |
| A download's address or an HLS film's segments sending the app to this computer, a link-local host or the home network | The bytes through `core/dvr_ingest.open_for` (the app's guarded request path, `core/dest_guard.py`); an HLS film through `core/restream.ffmpeg_opener` - ffmpeg reads an alias through the bridge, whose `Policy` judges every segment, key and redirect; no address, login or token in ffmpeg's arguments |
| A sidecar in the downloads folder that names a poster elsewhere, or is not one | `core/downloads.read_sidecar`: at most 64 KB, JSON of a kind and source this app writes, only the fields a sidecar keeps (`clean_meta`), its numbers through `core/num.py` in range or left out, a poster by its own name beside it - never a path, a hidden file or one going up; the folder read without following a link, bounded in depth and number |
| A recording's sidecar (`<file>.info.json`) that is not one - huge, nested past what Python reads, of other types, a link - or that names a picture somewhere; a channel's logo with a token in it (a Plex picture's X-Plex-Token, an M3U logo's user:password@) written beside a recording on a share | `core/recording.read_info`: at most 64 KB, never through a link, `safe_json`, title, description and channel as bounded plain text, its start through `core/num.py`, a logo only an http(s) address with no login, a picture the app draws or one of this computer's (read only from the app's own folders); `kept_icon` keeps a logo with a login out of the file as it is written, and one an older release wrote is written again without it as the folder is read |

**What is left.**

- The provider sees what it serves, private viewing or not.
- The ceilings are far above any real answer, so a hostile source can still
  make the app read and work up to them.
- A list chooses where its pictures come from: [below](#a-list-chooses-where-its-pictures-come-from).
- What a TV that fetches a stream itself, a source at home's stream and a web page through yt-dlp open: [below](#what-the-in-app-player-opens-itself).
- A provider on plain http: [below](#a-provider-on-plain-http).
- A stream's own bytes are decoded by FFmpeg and libmpv: [below](#bugs-in-the-media-libraries-are-theirs).

### A device on the home network

**What they control.** What they answer to the app's searches (SSDP,
mDNS, the HDHomeRun, Jellyfin/Emby and Plex broadcasts, "Find on my
network"'s probes), what they say about themselves as a place to cast to
(a Chromecast, a Kodi, a DLNA description), a SAT>IP server's
description and lists, and - when one of the app's servers is on - the
requests they send it.

| They could try | What stops it |
|---|---|
| A device description that sends the app's requests, and the stream's address with them, somewhere else | `providers/dlna.py`: the control address on the description's own host (`same_host`), no redirect followed, sizes capped, no DTD or entity (`_parse_xml`); Kodi's and the probes' requests follow no redirect (`providers/kodi.py`, `providers/lan_scan.py`) |
| Reading a Kodi's login on its way: HTTP's basic login is the password in the clear | `providers/kodi.py`: a login over plain http goes to a Kodi only once the person said so for that Kodi, asked before anything is sent - in the cast window, and on the phone or in TV mode when a cast is run from there (`asks_first`, `KodiPlainLogin`, `ui/mw_cast._kodi_plain_ask`); "Use HTTPS" asks that Kodi over https first, its certificate checked, and keeps it so once it answers (`use_https`); the answer is kept with that Kodi (`plain_ok`), never logged |
| A large or looping mDNS answer | `providers/mdns.py`: `MAX_PACKET`, `MAX_PACKETS`, `_MAX_JUMPS` |
| Taking a known TV's name to get the next cast | `providers/casting.py`: a device known by its kind, its own id and its address (`ident`); one answering to the name as another is not cast to until it is picked, its address in sight |
| A box's XML with a DOCTYPE | `providers/boxes.parse_xml` drops it; a SAT>IP description with an entity is refused (`providers/satip.parse_description`) |
| A stream address in a box's list | The same `core/stream_address.py` rules as a provider's |
| Guessing a token of the app's servers | 192 bits from `secrets` for the phone remote, the remote API and server mode, compared with `hmac.compare_digest` in one place for all three (`core/home_gate.token_ok`); a token bucket per address and a lock-out after wrong tries, never this computer's nor a web page's (`core/home_gate.RateLimiter`, `wrong_token`) |
| Taking the phone remote or the remote API down from address after address, each with a fresh bucket | A budget for every address together beside each one's own (`RateLimiter`'s *total_rate*: 60 requests a second, 360 at once; a list's pictures 120 and 900), 429 once it is spent; lock-outs stay per address, and this computer is neither shut out nor counted (`this_computer`) |
| A web page in a browser at home slowing the phone remote or the remote API with requests they refuse anyway | `core/home_gate.front`: after who asks and the Host, a web page's request - by the browser's own headers, `cross_site` - is refused before anything is counted (`CROSS_SITE`), so it uses up no budget; the phone remote still shows its page opened from a link elsewhere, which opens nothing (`phone_remote.from_another_site`) |
| Sending the player, through the remote API, to a service on this computer or to a link-local host (a router's page, a cloud's metadata service) | `core/remote_api.play_refusal`, on the server's thread: an address that names this computer - loopback in any spelling, localhost, 0.0.0.0, an IPv4 address inside IPv6, an empty host - or a link-local or metadata host, or whose name resolves to one now, is refused with the reason (400); AceStream's engine at `127.0.0.1:6878/ace/` and the home network stay, and a script on this computer, which reaches them itself, plays as before (`remote_api.asker`) |
| Opening connections by the thousand, or holding them open | `core/exclusive_bind.py`: 256 at once, 64 per address (`ConnectionLimitMixin`), a client that says nothing let go (`IdleTimeoutMixin`) |
| Casting to this computer: a server with no token (core/cast_receiver.py, `services/cast_receiver.py`) | Off until turned on (Settings → Casting). A device's "Play to" has no token to give, so what guards it is the home and the person: only a device on one of this computer's own networks - or among the other networks at home listed under Settings → Home server - is answered (`home_net.LocalNetworks`, as server mode's tuner - never a public address, a VPN's peer or a neighbour's network), its SSDP answered and announced there alone; never a web page (`home_gate.cross_site`, and SOAPAction needs a CORS preflight it never answers), a Host that is no name of the home (DNS rebinding) or a proxied request; a budget per address and in all; a body read to 64 KiB within 10 s, parsed with `core/safe_xml.py`. Nothing plays before the person answers the question in the window (`ui/mw_cast_rx.py`: Refuse is what Enter and Escape answer; it closes after a minute), and the address sent passes a link's rules and the remote API's - a stream's address, never a file, this computer, a link-local host or a web page for yt-dlp, looked up off the window's thread (`cast_receiver.uri_refusal`); it plays as an address opened by hand from outside (no source's login or headers, no History). Only the device whose cast plays pauses, seeks or stops it, and only it is told the address. A kids profile plays nothing sent |
| Reaching the app's servers from the internet | `core/home_net.is_home_client`: loopback, the private ranges, link-local and IPv6 ULA, never a public address |
| Making a playlist's addresses name a host of its choosing, so the token goes there | `home_net.host_for_addresses` (`core/remote_api.py`, `services/home_server.py`) |
| A cast's own server (a file for a DLNA TV, the converter, the AirPlay bridge) | A 144-bit token in the path, compared in constant time, one stream, stopped with the cast (`providers/dlna.py`, `providers/cast_bridge.py`, `providers/airplay_bridge.py`) |
| Guessing a paired device's token or the pairing code of server mode's API | A token is 32 bytes from `secrets`, kept on the server only as its SHA-256 and compared in constant time with every device's (`core/server_devices.py`: `token_hash`, `DeviceStore.by_token`) - a stolen device list opens nothing; taken only from `Authorization: Bearer`, never a query or a cookie (`services/server_api.bearer`). The code: one at a time, ten characters (about 49.5 bits), ten minutes, gone after three wrong proofs, and every wrong proof and token counts towards the address's lock-out, with a budget per address, per device and for every address together (`core/server_pair.Pairing`, `server_api._route`) |
| Putting a key of their own in at pairing, in between the device and the server | `core/server_pair.py`: the device's proof and the server's are bound to the key on that TLS connection (F, the pin of its SubjectPublicKeyInfo) and the device as sent; the code is never sent, and someone in between can neither pair nor answer. The server's page - plain http - shows a code only to a request from loopback, never by the computer's own network address (`home_server._pair`, `_here`) - and never to a request a proxy says it forwarded (`home_gate.forwarded`: behind a reverse proxy on that computer every device asks from loopback) -, never over the network, where a code read on its way would let them pair in the device's place |
| Driving server mode's API from behind a reverse proxy, so the internet looks like the home network | `core/home_gate.forwarded` (`services/server_api.forwarded`): a request with `Forwarded`, `Via`, `X-Forwarded-*`, `X-Real-IP` is refused (`403 proxied`) whatever it carries (the maintainer's decision 13) |
| Learning through a full account who watches what | `services/server_sessions.Sessions.holders`: a device without `record` hears only `{"device": "the server"}` for the server's own connections - never a recording's title nor the word; without `admin` only `{"taken": true}` per connection; `admin` also the channel, its source and stream, to join it; a private playback `{"device": "…", "private": true}` for every scope. `info` names no events, recordings or rules to a device without `record`, and `status` no recordings or disk |
| Another device's session, or a stream with a guessed key | A session is its device's (`find`: another's is a 404, `admin` may end it); its stream opens with that device's token or the session's own key alone (`by_key`: 128 bits, its hash compared in constant time, a wrong key counted towards the address's lock-out); never a token in the address; a device holds at most the server's tuners in sessions |
| A device listing or playing a film or series its lists hide, or opening two connections with seeks | `services/server_vod.Catalogues.shown`: the source's lists as shown (share.kept_out with the host's filters, Uncategorized when hidden), a kids device's rules and its profile's `allowed_for` on top, a portal's nothing - the list, a title's details, its pictures and a file session alike (`playable`); a file session holds one counted connection from its POST (`Restreamer.hold`, a full account `409 connection_limit` by scope), its reads one at a time (`serve_file`: `file_opening`, the answer read now closed before a newer opens); tests/test_server_vod.py |
| A device reading or changing another profile's resume points, or guessing a profile's PIN | `services/server_continue.choose`: a profile with a PIN only with it or the parental PIN, counted with the app's wrong tries (`core/pins.Tries`), one check at a time and none while the wait runs (`_PIN_LOCK`, 429 `pin_wait`); the choice kept with the PIN's stamp (`stamp`) and gone once it changes (`viewer`); a kids device its own profile alone; a point kept only for the device's own file session, never a private one (`report`); tests/test_server_continue.py |
| Someone at this computer becoming another profile of the server's, with its playlists and favorite songs, without its PIN | `core/server_viewer.pick` (ui/mw_music_viewer.py): a profile of this computer's is chosen on the server without a question only when the profile has no PIN there - the one it chose before, its namesake, the household's only grown-up one; one with a PIN is never chosen that way, not even the one remembered, and its PIN is asked for each time it has to be chosen again (another profile of this computer's chose in between); the PIN is sent once over the pinned link and never kept - `home_server_viewer` keeps which profile alone, the profile's own, never synced or in a backup; the server counts wrong tries as above; tests/test_server_viewer.py, tests/test_music_viewer_window.py |
| A paired `watch` or kids device seeing or changing more | A scope on every endpoint (`core/server_devices.allows`: watch within record within admin); paired adults see active live channels and device display names in status, private playback stays anonymous and kids receive no channel list (`server_api.ApiServer.status`). Only admins get other devices' sessions, files and direct holds. Joining requires a current, non-private broadcast and a channel in the device's lineup. Controlling the hosting window requires `control` or `admin`; a kids device is never more than `watch`, never gets a channel for adults - whatever `nerd_server_adult` says - nor one of no category or of a category its source does not list (a source whose categories cannot be read gives it nothing), and no recordings (`server_api.kids_lineup`, `home_server.LineupChannel.listed`); it belongs to a kids profile, whose "Only what a grown-up allows" it takes too, and gets nothing once that profile is gone (`lineup_for`, `kids_profile`); a category is for adults by the provider's name or the one given in the app ("News" renamed "XXX"), the hosts handing the server both (`category_names`; `LineupChannel.adult`) |
| Following what the household watches through server mode's event stream | `GET /api/v1/events` needs the `record` scope (`services/server_api._events`); what is told is cut per device (`services/server_events.view`): only an `admin` device hears which channel opened and who joined it, any other only that a connection was taken or freed on a source, a device paired or revoked to `admin` alone; a private playback is named to nobody, a recording of one has no title or channel; no error text (it may name an address) is told |
| Tying up the server with event streams | At most 32 streams and 4 per device (`STREAMS_MAX`, `PER_DEVICE`: 429); a queue of 128 events per stream - one that cannot keep up is ended, never buffered on (`QUEUE_MAX`) - a write held over 30 s ends it (`WRITE_S`); the recorder and the disk are looked at only while a stream is open and two minutes after (`EventHub._watching`) |
| A revoked device, or one whose token was replaced, still following the events | `EventHub.end_device` ends its streams at once from the API's revocation and new token; whichever way the token stopped opening it, a stream looks again within 5 s (`LOOK_S`, `ApiServer.holds`) |
| Learning what is watched from `/metrics` | Off unless turned on (`nerd_server_metrics`); a metrics token alone opens it, from `Authorization: Bearer` alone, on 3675 and on the API (`services/server_metrics.serve`, `server_api._metrics`), and opens nothing else; counts, states and the sources' own ids alone - never a title, a channel's or a device's name, an address, or anything of a private playback (`text`); a label written as Prometheus escapes it (`label`); on 3675 a wrong token counts towards the address's lock-out, a web page and a foreign Host refused; a budget per address and for every address together, shared by both ports, before any token is looked at (`rate_of`) |
| Guessing an Xtream login | Off unless turned on (`nerd_server_xtream`); answered on the home network and inside WireGuard's tunnel alone, never the internet. The user name is the player's own name and easy to guess; the password is 8 characters from the pairing code's alphabet (about 40 bits, `core/server_devices.new_password`) - short enough to type with a TV's remote, an exception to the 128 bits a server's token has (below, "The Xtream password is short"). Kept as `SHA-256("USER:PASSWORD")` alone and looked up as one, in constant time against every login (`DeviceStore.by_login`, `core/home_gate.hashed_token`); each wrong try counts towards the address's lock-out and waits a quarter of a second; tries at one user name are counted from every address together, this computer's too: 10 within 10 minutes lock it for an hour for every address but those its players already use, a wrong try from one of those making it a stranger again, and new user names past 1024 are not looked at - nobody pushes a count out (`services/server_xtream.Guesses`); a budget per address and for every address together (`Output.rate`). At most 10 guesses at a name an hour and ten minutes: about 31^8 / 2 tries, millions of years. A login made before 8 December 2026 (8 and 20, about 139 bits) is still taken |
| A player given an Xtream login getting more than the server serves, or a provider's address | `services/server_xtream.py`: only server mode's lineup - hidden, locked and adult categories left out as for the tuner, a kids login the kids rules and its kids profile's allowed list (`server_api.device_lineup`); every stream through the restream (one provider connection, the account's limit, the app's own use first); `stream_icon` empty, `direct_source` empty; nothing that changes anything; a stream ends within 5 s once its login is revoked or replaced, the output is turned off, or its channel leaves what the login may see - a category hidden or locked, a kids login's profile gone or its allowed list changed; a lineup that cannot be read then ends a kids login's stream (`server_xtream._live`'s *alive*, `home_server._stream`) |
| A player's Xtream login reaching films and series it may not see, or the provider's file address | `services/server_xtream_vod.py`: the API's own lists (`server_vod.Catalogues.shown`: no hidden, locked or adult category, nothing hidden by hand, a kids login the kids rules and its profile's allowed list, no Stalker portal, no kind the source's page turns off); its details and pictures the same title's - a picture from the server's own copy, fetched as a logo is (never a login in its address, never this computer), on a budget of its own (`PICTURE_RATE`); every film and episode through a file session of the login's device (`server_sessions.serve_file`: one counted connection, 503 on a full account, one title per login - the next takes its connection, `replaces`), the provider's address never in an answer (`stream_icon`, `cover`, `movie_image` the server's own `/images/` addresses, `direct_source` empty); ids the server's own numbers - an episode's packed from its series, season and place, the rest kept in memory alone (`pack`, `Loose`), nothing written; a stream ends once the login is revoked or the output turned off (*alive*) |
| A player's Xtream login reaching a file of this computer outside the folders shared, a folder not for kids, or a path | `services/server_xtream_lib.py`: only while Your files shares folders; a kids login the folders marked for kids alone, none once its kids profile is gone; a title named as the library names it - never a path; a file only through the library's own ids, opened only inside its shared folder by every spelling (`core/recording._inside`) and never through a link (`O_NOFOLLOW`, a plain file alone - server_rec.serve_file), the read ended within `ALIVE_S` once the login is revoked, the output turned off or the folder no longer shared for it; its picture from beside it as the library reads one (`server_library.poster_bytes`). Plain http on the home network as the rest of the output (above): who reads that traffic reads what a file holds too |
| A music app's API key opening more than the shared songs, a password taken, guessed, or a path | `services/server_subsonic.py`: OpenSubsonic's API under `/rest/` on the home network and inside WireGuard's tunnel alone, never the internet; nothing while songs are not shared (404). A key per music app, made on the server's page and shown once: 28 characters from the pairing alphabet, `secrets` - about 138 bits -, kept only as its SHA-256 and compared in constant time with every key's (`core/server_devices.add_key`, `by_key`), revoked alone, never written to the log (`apiKey` is masked, the key registered with the mask). The old Subsonic login - a password in the address, or a token made from it - is never taken (error 42), so no password exists to steal or reuse. A wrong key waits a quarter of a second and counts towards the address's lock-out; a web page and a Host not of the home refused; a budget per address and for every address together. It opens the shared songs and their covers alone - a song found by its id among those shared now, inside its folder and never through a link, no path sent or taken, the read ended once its key is revoked or the songs no longer shared; words from tags escaped in XML, never markup. Plain http as the rest of 3675 (below): who reads that traffic reads the key and what it plays |
| Playing, deleting or scheduling what a paired device may not, or reaching a file outside the recordings folder through the API | `services/server_rec.py`: watch lists and plays the finished recordings, record schedules jobs and rules, admin alone deletes (the maintainer's decision 3); a kids device none of it (`403 kids`); a device without admin sees, changes and cancels only the jobs and rules on a channel of its own lineup - a rule on any channel the admin's alone - and of the recordings those whose sidecar names a channel of its lineup or none, the rest a 404 (`Seen`); no job past 500 to come nor a rule past 200, the window's own counted (409); a recording named by an HMAC of its path under a key of the server's (`RecIds`), found again only among those listed, never a link or a file outside the folder by any spelling (`finished`: `recording._inside`), opened without following a link; one being recorded or saved as MP4 never served (`busy_paths`, `SETTLE_S`); a job's channel only one of the device's own lineup - and, when the client names it, known by that name there (a legacy "default" source id may be another provider) -, its times bounded, its address the server's own and never told back (`add_job`, `_times`, `job_view`) |
| Standing in for the home server towards the desktop - a fake server announcing itself, or someone in between at pairing | `core/server_link.pair`: the key the first connection showed is the one the device proves the code over, and the answer - its token too - is kept only once the server's proof checks out over that key (`server_pair.answer_ok`; `WRONG_SERVER`); after that every request goes over TLS to that pin alone, no certificate authority trusted, checked right after the handshake and before a byte is sent (`_tls`; `WRONG_KEY`); a search's answer trusted for nothing (`core/server_find.read_answer`: the server is the address it came from). A paired server no way reaches is looked for at a new address by itself (`_seek_moved`): the answers that name its id - no secret, anybody on the network may answer with it - are only addresses to try, taken when the stored pin checks out on the connection before a byte is sent and `/info`, asked there without the token, names the same id (`_try_moved`); a stranger sees a TLS hello, no token and no id, and does not hide the server's own answer (`server_find.search`'s *only*; tests/test_server_link.py) |
| Sending the desktop's requests to the server somewhere else - the internet, this computer by a name, a redirect | `core/server_link.parse_address`: an address at home or a home name alone; `_connect`: the connection judged where it landed - at home, core/dest_guard.peer_refusal, offline mode's peer_refusal - before a byte is sent; no redirect followed (a 3xx does not read); the client never fetches an address the server names: a recording by its id, from the pinned server, through the relay |
| The desktop's token at the home server leaving the computer | `core/server_link.py`: in the settings file alone (0600 in a 0700 folder), registered with the log's mask as it is read, never synced (`core/sync.SETTINGS_DENY`), never in a backup (`core/backup._LEFT_OUT`), never to dopeiptv.org (`core/backup.LOGIN_SETTINGS`, `core/site_out.account_logins`); sent only as `Authorization: Bearer` to the pinned server; never in the address mpv plays (`core/server_relay.py`: a key of its own, loopback alone) |
| Using the relay that plays the server's recordings from another program, account or web page | `core/server_relay.py`: loopback alone, a 192-bit key in every path compared in constant time and masked in the log, a Host not this computer's or a web page's request refused, GET and HEAD with one Range of its own form alone handed on, nothing of mpv's headers to the server; it ends itself once nothing has played from it for ten minutes, held only while the in-app player has one of its addresses loaded and closed as that playback ends; a live channel watched through the server read by the rewind buffer under an alias of the relay's own (80 bits from `secrets`, behind the same key), never the server's session id or the token - the session's stream opened with the token from the pinned server (the desktop keeps no stream key), its status alone handed on, the alias forgotten as the channel ends; a file of the server's library and a song of its music the same way, by an id of its own form and a format the app plays alone |
| The paired home server making this computer open a connection of its own beside the server's, or play something else | `ui/mw_home_watch.py`: a served source's live channel plays through the server's session alone - the player's one way to it the live hook's address of the app's own (its buffer read from the relay, else the relay), and anything that fails there `LiveHookRefused` or the player's `refusal`, said on the video: never its own rewind buffer or the provider's address in its place, the player's own replay of the channel given the same session again (media/embedded.py `_play_source`, `_hook_one_way`; `_live_hook_any`, `_hsw_again`; tests/test_home_watch.py) - a core that cannot start at all hands the stream to the external player as any play, its session ended there and the external play told and asked about as one more connection (`_hsw_core_failed`, `_hsw_external`); a refused channel change leaves the old one playing (`replaces`), never "play anyway" over a full account, nothing asked on the app's reconnect - held and tried again once there is room; the stream switch's own questions asked before the server; Join only a channel the person's lists show, played through their own path (`_chno_rows`, `play_live_channel`), never an address the server names; Stop it on another device only for a computer that may run the server, asked first, never for a kids profile or a channel the lists do not show - those hear only that a device at home holds it; what the server says of a full account read as from outside (core/server_watch.read_holders: bounded, plain text, ids of their own form, a private one by device alone) and shown as words (ui/message_box.py); its counts only decide whether to ask - none fresh, or a limit not known, is asked about; Stop, another profile or another source while the server is asked plays nothing (`_hsw_same`) |
| A paired device changing what the computer plays, or learning what it plays | `services/server_host.py`: `GET host` and `host.changed` only as that device's lineup names a channel - a private one named to nobody, a channel outside its lineup not at all, a change it may not see not sent (`view`, `told_now`, services/server_events `serve`'s *personal*); `host/play` and `host/stop` only with `control` - never a kids device's (`core/server_devices.shaped`, `set_control`), never this computer's login -, a channel of the device's own lineup through the window's own path, its questions the app's (`409 question`), never left on the screen (ui/mw_server `host_play` through `_phone_do`); the window's answer read as from outside (`clean`); nothing logged of which channel (tests/test_server_host.py) |
| A paired device changing the home server's settings, or opening its tuner to more devices unseen | `services/server_settings.py` (step 5): `GET`/`PATCH /api/v1/settings` for an `admin` device alone (any other a 403); a PATCH read as from outside and checked as the server's own page checks it - the port 1024-65535 and never the API's own or another of the app's servers' (so the next start never finds the API's port taken and every paired device cut off), tuners 0-64, the padding as recordings bound it, only sources the server has, each once and one served at least, `open` one of its three, at most 32 open hosts and home addresses or this computer's alone, one address an element, at most 32 keys, nothing half taken (`read_changes`, `Invalid`: a 422 naming the key) -, a port in use on the server's computer a 409 before anything is stored (`home_server.bindable`), read-only rows refused (`name`, `api_port`, `vpn_networks`), stored through the host's own save only where it changed, the API's own port never moved, the port row where the server really listens; a wider door, channels for adults, the Xtream output or `/metrics` turned on said back in plain words (`warnings`) and each asked about first on the desktop, No the default (`core/server_admin.widens`, ui/mw_home_admin.py) - the doors core/backup.py keeps apart too (`_SERVER_DOORS`); a widening by a device makes the window on the server's computer say it again on its card, naming the device (`K_OPEN_TOLD` cleared, `K_OPEN_BY`; ui/mw_server._server_open_changed), never marked told by a device, a narrowing closing a card already up; who opened it neither synced (`core/sync.SETTINGS_DENY`) nor in a backup (`core/backup._LEFT_OUT`, the told mark with it); the join's round lock let go by a join that fails before its round, sync looked at again under it; only the changed keys logged, never a value (tests/test_server_settings.py) |
| The household's sync code leaving the desktop, or the server joining a sync it should not | `POST /api/v1/sync/join` for an `admin` device alone: the code in the body of a request over the pinned TLS alone, never in an address (`core/server_admin.join`), read from this computer's settings - never typed or shown (ui/mw_home_admin.py `do_sync`, asked first); the server takes only the long sync code (the short pair code its own refusal, `pair_code`), keeps it secret at once (`core/sync.keep_secret`: the log's mask, and never itself sent to dopeiptv.org - sync sends only what HKDF makes of it) and logs only that it joined; refused where the server is not the one to sync - the window as host, a standby run, the demo, offline mode, sync already on, a window running on its computer - each with its own code (`join_refusal`); one round at a time with its own sync (`services/server_sync.ROUND`: a second is `busy`); a copy saved long ago only when the person says so (`sync_stale`, `stale_ok`); the round bounded to 120 s, the desktop's wait longer (`JOIN_S`, `JOIN_TIMEOUT`) |
| A revoked device, or one whose token was replaced, still watching or following | `server_api.ApiServer.revoke` ends its event stream and its sessions at once (`server_events.end_device`, `server_sessions.Sessions.end_device`) and a stream looks again every 5 s (`alive`): what it watches or follows ends within seconds - a new token asked for (`POST devices/self/token`) the same for what the old one opened; tests/test_server_settings.py does both mid-stream; the desktop revokes another device asked first, never its own (`core/server_admin.revoke`: Forget is the way to leave) |
| The home server's Find flooding the network, or taking an answer from outside | `core/server_find.search`: the other networks at home (Settings → Home server) asked by unicast only as the person presses Find - IPv4 home addresses alone, each once, at most 2048 (home_net's own cap), 64 at a time with what came read between, cancelable and stopped when the page goes (`unicast_targets`, `BATCH`, `PACE_S`); an answer taken from a home address alone, trusted for nothing (`read_answer`). By itself only for a server this computer is paired with that no way reaches: one broadcast at most once a minute, the other networks at most every ten minutes, and only as something asks for the server (`core/server_link._seek_moved`) |
| Making this computer send its wake-up call elsewhere, or learn a card it should not | `core/server_wake.py`: the server's network card learnt only right after a request reached it at home over its pinned key (`server_link.home_peer`), on one of this computer's own home networks - no tunnel, no virtual machine's bridge, a home range (`home_networks`) -, read off this computer's own neighbour table with an argument list, bounded and parsed strictly (one complete entry of six hex bytes, never all zeros, broadcast or multicast; two cards for one address are none); kept with the pairing in the settings file alone, read back as from outside and only for that server's id; the magic packet only to the broadcast of a home network this computer is on now and 255.255.255.255, from its own address there, each judged a home address (`dest_guard.ip_kind`) and asked of offline mode (`offline.host_refusal`), not on a network whose router has another card than the home's (that router's card learnt beside the server's, from this computer's own routes and neighbour table), only as the person presses Wake the server; the wait for its answer two minutes at most, over the pinned key, no token |
| Learning what the household records from server mode's page | Its `api/status` - where `dopeiptv --server` lists what it records, waits for and records next (`services/server_recorder.status`) - needs the page's own token (`K_ADMIN`), never the playlist's; a recording the window makes of what plays privately is not named there (its claim's `private`); nothing there can start, stop or change a recording |
| A title played through server mode by someone who is not the household's, or more of the account than it allows | Its films and episodes (`/vod/`, what `.strm` files point at: `services/vod_serve.py`) need the files' own key - never the playlist's token, which does not open them, nor does the key open anything else (`core/strm_served.py`: 192 bits from `secrets`, one per export folder, kept in the settings as its SHA-256 alone and found by it in constant time through `core/home_gate.hashed_token`, a wrong one counted towards the lock-out like any wrong token) -, a home name in Host and no web page's request (`cross_site`), as the restream does; only a title the export that key belongs to wrote (`core/strm_served.py`'s titles file beside the settings, 0600, by source, film id, series and episode id: a guessed id of another title is 404 before anything is asked of the provider, and a title a later export no longer holds stops being served; that record is the app's own and the one authority - an export tells it what it wrote itself, and the manifest in the export folder, which lies in a share, can only narrow it: a title a manifest names that the record does not hold is neither served, written again nor recorded, `strm_served.record`, `known`, `strm_export.Export`'s *known*), and only one the served source's lists show - never a hidden, locked or adult one unless server mode lets adults out (the host's `catalogue_filters`; a host that cannot say serves none); each read is one more connection counted with the channels (`core/restream.Restreamer.hold`): refused past the limit, let go when the app's own viewing needs it. The `.strm` files hold that key: anyone who reads them can play the exported titles through server mode from the home network - said once before the first export, written 0644 for a media server that runs as another user; "Forget the .strm files' key" (server mode's settings and its page) lets go of every hash - the hashes alone, the record of what was exported stays and opens nothing without a key -, so every exported file stops working until the next export writes a new key into it |
| A browser on the home network watching through the web player without being allowed or paired, seeing more than its device may, or a web page using it | Off unless turned on (`nerd_server_web`) and only while server mode and its API run (`services/web_player.py`); this computer's networks and WireGuard's tunnel alone, never the internet; a foreign Host or a page of another site refused before anything is counted (`home_gate.front`). A browser is a device made only once the person allowed the browser that shows an ask's code, where the server is run - its window (Deny the default and Escape's; never in a kids profile), a paired device of `admin` scope (`/api/v1/web_requests`), `dopeiptvctl web` (y alone) - never by itself (`services/web_asks.py`: a code of `CODE_LEN` characters alive `ASK_S`, at most `ASKS_MAX` waiting and one per address, the answer taken only by the address that asked and with its request - kept as its SHA-256, in memory -, told once; asking under the pairing budget; `ApiServer.admit_web`: the device made as the answer is taken, its key 32 bytes from `secrets` handed in that `no-store` answer alone and never logged), or with the live pairing code (`ApiServer.pair_web`): its proof over a label of its own (`core/server_pair.F_WEB`), so it opens no pairing of the API's and the reverse; wrong proofs counted towards the address's lock-out with the server's other doors; `watch` alone whatever the code offered, never reach from away, never `control`; a paired one's key derived on both sides (`web_key`) and never sent. Every request signed with that key as the phone remote's are (`phone_remote.check_signed`: the time, a nonce used once, the body), a picture's address signed for a quarter of an hour, a play's media by an id and a 128-bit key of its own in its path, compared in constant time and never logged (`server_transcode.Plays.by_key`) - never the browser's key in an address. What it lists and plays goes through the paired devices' own paths (`services/web_lists.py`, `services/web_play.py`): a kids device its kids profile's lineup and the folders for kids, no recordings; a live channel through the session every device shares - ffmpeg reads it on its input, no address in its arguments (`-protocol_whitelist pipe`). Revoked, its next request and its plays end at once; never in a backup or synced (`nerd_server_devices`) |

**What is left.**

- Anything on the network can announce itself under a familiar name. The
  app shows each device's address; it cannot prove what a device is.
- A Kodi the person let send its login over plain http ("Send anyway")
  gets it in the clear on every request, as HTTP's basic login is; Kodi's
  own HTTPS needs a certificate the system trusts, which Kodi does not
  make for itself.
- A Jellyfin or Emby server found on the network is sent the name and
  password typed into its sign-in (once, never kept,
  `ui/media_signin.py`): a fake one gets them. Plex signs in at plex.tv,
  and a Plex server is reached at the addresses plex.tv lists for it -
  never a plain http twin of an https one (an older release's, proven only
  by the public machine id, sent the token in the clear to whoever
  answered there; one kept from it is dropped and the source moved to
  https: `providers/plex._twins`). A router that drops DNS answers naming
  a home address does not need it: a Plex source's route connects a
  plex.direct name to the address the name spells, no lookup, over https
  alone with its certificate checked - the certificate proves the server
  (`core/net_route.plex_direct_address`, `Route.spelled`'s *secure*). Plain
  http to a plex.direct name - which Plex never uses - from a source on the
  internet is refused, its log saying "a plex.direct name over plain
  http": its streams, its pictures and what the player fetches through the
  bridge (`stream_address.PLEX_PLAIN`, `plex_plain`, `net_bridge._open_plain`),
  so such a server cannot name http://192-168-1-1.x.plex.direct/ to reach a
  device at home through the address the name spells; from a source at
  home it goes as before, to DNS. The player reaches an https plex.direct
  name through the bridge, Nerd or not (`nerd.player_route`). The
  probe of a server's identity sends nothing that tells this install apart.
  A server plex.tv lists only over plain http (its secure connections off)
  is still asked so: that is its owner's setting.
- The app's servers speak plain http: [below](#the-home-networks-servers-speak-plain-http).
- Server mode's tuner endpoints take no token: [below](#the-tuner-endpoints-of-server-mode-take-no-token).
- "Home" is any private address: [below](#home-means-any-private-address).
- The web player is plain http, and a browser keeps its key: [below](#the-web-player-a-browser-on-plain-http).
- Wake the server's magic packet is plain by its nature: it names the
  server's network card, and every device on that home network hears it -
  as it hears that card in every frame the server sends. It goes only to
  the broadcast of a home network this computer is on now, never routed
  beyond it; on another network with the same addresses (a friend's, a
  hotel's) it is not sent when that network's router has another card than
  the home's, learnt beside the server's. Where this computer cannot read
  its routes or that router's card, it goes out there too, telling that
  network the card's address and nothing more. Who answers afterwards is judged by the pinned key, as
  every request to the server is.

### Someone on the internet (Reach from away)

Off until the person turns on Settings > Home server > *Reach from away*
(or `dopeiptv --server --remote` for one run); this computer's alone, never
synced or put back from a backup. Then the server's API - and nothing else -
answers an address on the internet (docs/design/remote-access.md, way A).

| Attack | What stops it |
|---|---|
| A scan of the internet finding a dopeIPTV server | A connection from outside must ask, in its TLS ClientHello, for a paired device's hidden name (`<16 hex>.dopeiptv.invalid`, 64 bits of HKDF of that device's find secret). The hello is read before the handshake answers (`core/tls_hello.py`, peeked within `HELLO_S`) and a connection without such a name is closed with no certificate sent (`services/server_api.py`'s `finish_request`): a scanner sees a port that closes, nothing that says dopeIPTV. At home the name is not needed |
| Guessing the name, then a token | The name is 64 bits a device learns only over the pinned TLS (`/info`); behind it the device's own token of 256 bits. From outside a budget of its own, lower than the home's - 10 requests a second per address, 30 for every address together, a lock-out of half an hour after 5 wrong tokens (`OUTSIDE_*`, `outside_limiter`); logos a budget of their own - 50 a second per address, 100 for every address together (`OUTSIDE_LOGO_*`) - under the same lock-out |
| Pairing from away, or reading the server's numbers | Pairing is refused from outside (403 `home_only`): a device is paired where the person sees both screens. `/metrics`, an Xtream login and a metrics device answer nothing from there |
| Holding connections open from the internet to crowd out the home's devices | Connections from outside have a share of their own - 64 at once, 16 from one address (`OUTSIDE_CONNECTIONS`, `OUTSIDE_PER_ADDRESS`) - within the listener's 256, and a ClientHello must come whole within 5 seconds (`HELLO_S`), so the home's room stays |
| A lost or stolen phone | Revoking it, or a new token, ends it at once: its find secret is the HKDF of the server's find master with its id and its token's hash (`core/remote_find.find_secret`), so its hidden name opens nothing more, and its token nothing either |
| The other servers - the tuner and its playlist on 3675, the phone remote, the remote API, the page | Unchanged: home addresses only (`core/home_gate.at_home`), plain http that never crosses the internet. `tests/test_security_rules.py` holds that nothing but the API's door answers a public address |
| A server reached at a public IPv6 address of the computer | The API's IPv6 door (`_Listener6`, IPv6 only) is open only while the switch is on and never for an API on loopback alone (a standby run); the stable address is shown, never a temporary one |
| A router that lies, or something on the home network posing as the router | The router is asked only after the person's yes (*Open the port on my router*, `nerd_server_remote_router`, off by default, this computer's alone) and only while Reach from away is on. It is the gateway in the system's own routing table, a home address alone; a UPnP description is fetched from that host first and its control addresses taken only on the host that answered, over http, without redirects. Every answer is read as from outside (`providers/port_map.py`: sizes capped, the PCP nonce matched, ports range-checked, the XML through the DLNA reader's safe parse - no DTD or entity; fuzzed, `tests/test_fuzz_port_map.py`). The worst a lying router does is say it opened a port it did not, or name an outside address that is not one: the address is handed to a device only when it is on the internet, and the device still needs the hidden name, the pinned key and its token. Nothing is sent past the home network; what was opened is taken away when the switch goes off, Reach from away goes off or the server stops |
| A scan of WireGuard's UDP port | Off until the person turns on *WireGuard* (Settings > Home server, asked first, or the guide for a phone away - this computer's alone; never from the server's page) and running only while server mode is; then one UDP port, random at first start, that dopeIPTV asks the router to let in. WireGuard answers nothing to a packet not made with a device's key, so a scan sees a closed port |
| Reaching more than the server through the tunnel | `dopeiptv-wg` (wireguard-go and its user-space stack, no tunnel device, no root) listens inside the tunnel on the API's port alone and routes nothing: no other address, no way to the home network or the internet; a device's configuration sends only the server's /32 through it. A connection there is handed to the app's door and counts as a device at home, never as this computer (section 8.3 of docs/design/remote-access.md); its token decides as anywhere |
| A device's WireGuard key | Made on this computer for that device, shown once as a QR (or saved as a file of this user's alone, 0600) and never kept - its screen reader's words are the device's name, never the key; the server keeps its public key, name and address. Remove shuts that one out at once. The server's private key is in the settings files (rule 6), never synced or in a backup, and goes to `dopeiptv-wg` on its input, never in its arguments (rule 8) |

### A web page in the person's browser

**What they control.** The links the page opens (`dopeiptv://`), what
the browser sends to addresses of this computer and the home network on
the page's behalf (pictures, fetches, forms), and the DNS answers for the
page's own name - which can be made to point at this computer (DNS
rebinding).

| They could try | What stops it |
|---|---|
| A `dopeiptv://` link with a quote in it that adds `--server`, `--play` or Qt's `-platformpluginpath` | `core/commands.own_arguments`: nothing after a link is read, by the app or by Qt (`app.py` hands Qt the program's name alone) |
| A link that plays an address | Asked first in the window, with the server and the whole address shown (`ui/mw_commands._ask_link_play`), one question at a time; a stream only, never a file (`commands.stream_url_ok`) |
| A link that tunes a channel (`dopeiptv://channel/<name>`) | Since 1.6.11 asked first too, once the channel is found - its name in plain text, Cancel the default, one question at a time (`ui/mw_commands._ask_link_channel`); only a channel the lists show, never one of a hidden or locked category (`_play_channel_named`), and through the same questions as a zap. The person's own `--channel`, the remote API and Home Assistant are no links and play as asked |
| A request to the phone remote, the remote API, server mode, the rewind buffer or a cast | A token in every address that the page cannot know; the phone remote never counts a web page's guesses and refuses its changes (`cross_site`: `Sec-Fetch-Site`, `Origin`) |
| Someone on the home network who reads the phone remote's traffic | Its key never crosses the network: it is after the `#` of the code's address (`/r/#key`, which no browser sends) and kept on the phone; every request is signed with it - HMAC-SHA256 over the method, the address, the time, a nonce and the body (`core/phone_remote.signature`, the page's own SHA-256 since `crypto.subtle` needs https) - within a minute of this computer's clock, each nonce once (`SIGN_WINDOW_MS`, `NONCES_MAX`): one seen on the way can be neither changed nor sent again. A picture's address is signed until a quarter of an hour on (`PICTURE_TTL_MS`). An address of before, with the key in its path, makes a new key at once (`leaked`, `on_leaked`). The calendar app, which cannot sign, gets a key of its own that opens the calendar alone (`calendar_token`) |
| Someone on the home network who saw a converted cast's address | The converter serves only the receiver it was started for (`providers/cast_bridge.receiver_addresses`, 403 for any other address), a new token each run; the Apple TV's bridge, which is not told the Apple TV's address (Apple's menu picks it), serves this computer and the first other address that asks for the run's stream alone - the Apple TV, within seconds of being told -, 403 for any other (`providers/airplay_bridge.admits`) |
| Server mode's tuner endpoints, which take no token | Refused for a web page (`cross_site`) and under a name that is not a home's (`services/home_server.tuner_host_ok`, `home_net.HOME_SUFFIXES`): a rebound name is the page's own public one |
| The loopback proxy | A key made for each run as the proxy's login, 407 without it, and a page's `GET /...` refused (`core/net_bridge.py`) |
| Script in the pages the app serves | A Content-Security-Policy of their own script and style hashes (`core/phone_page.py`, `core/server_page.py`) |
| A sign-in's redirect made up by the page | Trakt's `state` checked and PKCE (`providers/trakt.py`); the listener on 127.0.0.1, its port never shared (`providers/oauth_loopback.py`) |
| The app opening an address a service's answer chose | `core/xdg.open_url`: https only, and server mode's page on this computer (`tests/test_security_rules.py`) |

**What is left.**

- A page can bring the window forward (`dopeiptv://open`) and open the
  link's question.

### Another user or program on the same computer

**What they control.** Another account on a shared computer controls its
own files and programs. A program running as the person controls what
the person can: their files, their session bus, the ports on 127.0.0.1.

| They could try | What stops it |
|---|---|
| Reading the settings files (every login, the sync code, the tokens) from another account | `core/settings_files.protect`: each file 0600 and the app's folder 0700, set at start before anything writes them, and only ever narrowed; on Windows the registry and the user's own profile. Where the drive keeps no permissions (FAT, exFAT, some shares) the app starts all the same, logs the file by name and says once where it is (`not_private`, `ui/mw_settings._tell_settings_not_private`) |
| Handing the running app a command, or taking a second start's (a `--play` address with a login in it) | `core/instance.py`: a socket in `$XDG_RUNTIME_DIR` or a 0700 folder of the user's own, never the shared /tmp, nor a folder another account owns; a folder that could not be made, read or narrowed to the user alone is never listened in - the app starts without the second start's handoff, said once (`_folder_refusal`); a second start hands its command only into a folder that is this user's alone and, on Linux, only to a program of this user's (`_send_refusal`, `_peer_refusal`: SO_PEERCRED) - else it opens a window of its own; on Windows a random word in the pipe's name (`_pipe_key`) |
| Using the loopback proxy to go out as the person, through their route | A key made for each run (`core/net_bridge.py`), and its guard: from it nothing reaches what the stream's source may not (`Policy`) |
| Connecting to WireGuard's door on loopback to pass as a device in the tunnel, or as this computer | The door (`services/wg_keeper.py`) takes a connection only after its first line names the run's secret - 128 bits from `secrets`, made for each start, handed to `dopeiptv-wg` on its input alone, compared with `hmac.compare_digest` - and an address inside the tunnel's network; a wrong line is closed with nothing sent. Whoever passes counts as that device at home - less than a program on this computer already is - and its token still decides |
| Reading a provider's address - an Xtream login, a token - Nerd's proxy with its login or a header that holds a token from the command line of a program the app starts (`ps`, `/proc/<pid>/cmdline`) | `core/recording.py`: never an address in a recorder's arguments - the app reads the stream and hands it over on its input (`Feed`), or the recorder reads an alias through the bridge that names nothing of it (`net_bridge.Bridge.alias`: a `.stream.invalid` host under a 192-bit token, the path's shape alone), or - another address with a login, `rtsp://user:pw@` - a 0600 file (ffmpeg's concat list, mpv's playlist). A cast's converter and look, the readers of a cast's archive and rewind buffer (the buffer's token too), AirPlay's converter and probe and server mode's HLS copy read an alias the same way (`net_bridge.hand_over`); a proxy is the bridge's to go through, a header that may hold a token the bridge's to add - only the user agent and the headers that open nothing are arguments (`net_bridge.split_headers`; `tests/test_security_rules.py` fails on a `-http_proxy`); the bridge's key in the program's environment alone (`net_bridge.child_env`), which only the same user reads. An encrypted channel's ClearKey keys go to the app's ffmpeg as options of the stream's own reader in such a 0600 concat list with the alias, never as arguments (`core/decrypt_here.reader`). An external player gets a 0600 playlist file, or is not started (`players.handoff_file`) |
| A provider's manifest made to wear out or mislead the bridge's pick of one picture quality (`core/manifest_pick.py`) | Read as from outside: a 200 of at most 2 MiB (`net_bridge.PICK_MAX`) asked for whole and uncompressed that begins as a manifest does, anything else handed on as it came - a stream's own bytes at once (`_not_a_manifest`); no DTD, at most 32 levels and 100 000 elements, linear patterns, numbers in range; only the server's own bytes cut out, nothing written anew; a pick that fails hands the manifest on as it came; fuzzed (`tests/test_fuzz_manifest.py`) |
| Reading the pair code or the sync code a computer without a window is given (`dopeiptv --pair`), or a backup's password (`dopeiptv --restore`) | `terminal.py`: asked on the terminal, never taken as an argument - a program's arguments every account reads -, the password without its echo (getpass), never logged (`sync_pair.derive`, `sync.keep_secret` hand the code to the log's mask; the password is never in a line), never typed into the server's page, which is plain http on the home network; the sync code then kept where the window keeps it, in the settings file (0600) |
| Slipping a risky setting into a server without a window with a backup (`dopeiptv --restore`) | The window's checks (`backup.read_any`, `locked`, `Locked.unlock`), each risky thing - a command after a recording, server mode's adult channels, other networks, a sync code, a source's proxy... - shown with its value, control characters escaped (`terminal.printable`), and brought only with a typed yes, none by default (`backup.without`); a restore under a running server or window waits for their next start, so nothing they hold in memory writes over it - a second `dopeiptv --server` started beside a running one leaves it waiting too (`headless.restore_at_start`); the scheduled recordings a backup holds are read as from outside, a start or stop that is no clock's time - JSON's Infinity - no job (`core/recording._a_time`), and an exception nothing caught is logged, never the end of the server (`headless.keep_running`) |
| Planting an ffmpeg where the app looks for one (AGENTS.md rule 8) | The app's own first - a package's, the Mac app's in `Contents/Frameworks` -, then the PATH as the person set it (`core/recording.RecordingManager.ffmpeg`); on a Mac, where that PATH has none (Terminal's often lacks Homebrew's bin), Homebrew's and MacPorts' bin only where the folder and the file - a link's target, Homebrew's Cellar - are this user's or root's, other accounts may not write them, and nor may their group unless it is `admin` (gid 80, `MAC_ADMIN_GID`: Homebrew's installer leaves its prefix `ug=rwx`, group admin, and its members may become root with sudo anyway) (`core/player_exec.mac_program`): a bin another group or anyone may write to is passed over. Started with an argument list, never a shell |
| Reading the rewind buffer's stream | A 144-bit token, loopback only (`core/dvr_server.py`) |
| Catching the Trakt sign-in's redirect | Its port never shared (`core/exclusive_bind.ExclusiveBindMixin`, `SO_EXCLUSIVEADDRUSE` on Windows), and the code it carries useless without the PKCE verifier that stays in the app (`providers/trakt.py`) |
| A socket of its own where Discord or lircd would be | `core/discord_rpc.py`: a socket this user owns only; `core/tv_input.lirc_socket_ok`: lircd's when root or this user owns it, or in a folder nobody else can write to |
| Reading a media server's token off the session bus | `services/media_session.art_for_bus`: no address with a login on the bus |
| A file planted in the cache | The guide's index is plain data with no code path - a header, texts and arrays' bytes checked against it (`providers/epg.read_index_blob`); no pickle anywhere in the app (`tests/test_security_rules.py`); pictures from disk only in the app's folders (`core/picture_files.py`) |
| Taking server mode's API key, or standing in for its API on its port | `core/server_identity.py`: the key and the certificate in `server-tls/` beside the settings, the folder 0700 and this user's - one another account owns, or that cannot be narrowed, is refused and the API does not start -, each file 0600, written whole through a file of its own (`O_EXCL`, then moved), read without following a link and no further than 64 KiB; a key that does not read is never replaced unasked. dopeiptvctl trusts that very certificate, checks the name in it and the pin of its key (`client_context`, `pinned`): a program that took port 3676 first is not believed |
| Using dopeiptvctl's credential from another account, or from the network | `services/server_api.py`: a token made for each run of the server (`dpl1_`, 256 bits from `secrets`), written 0600 into that same folder, its hash alone kept, opening `admin` only from loopback (`local_device`), gone with its run; whoever can read the settings is the server's admin already |
| Stopping a scheduled recording, or keeping the server from one, with a planted claim | `core/rec_claims.py`: the recordings' claims live in a folder of the app's own beside the settings (`recording-claims`), 0700 and this user's - one another account owns, or that cannot be narrowed, is refused, and then the server records nothing; every file in it 0600, opened without following a link (`O_NOFOLLOW`), at most 16 KiB, read as from outside (`parse`: a damaged one is nobody's); a claim is named by a hash of its job's id, so no id names a path, and it carries no stream address - a login never goes into one -, the job's folder only as a name inside the recordings folder, read back so (`_a_subfolder`; `RecordingManager.subfolder` judges it again as it is used); the power off a closing window asks of the server is a file there too (`power-off.ask`), this user's own, taken once, a window's of this computer written within two minutes or nobody's - and the server's answer beside it (`power-off.answer`), read the same way and naming the very ask: the window closes only on "taken" |
| A crafted comskip output, or a marks file planted in the cache, hanging the app or reaching beyond a recording | `core/comskip.py`: comskip only where the person installed it, never downloaded; started with an argument list, the recording by its absolute path (no option), at the lowest priority with a time limit (killed with its group past it), in a 0700 folder of the app's own made for the run; its EDL or frames' list read no further than 256 KiB and 2000 lines, every number through `core/num.py` in range, as advert breaks only (`core/skip_marks.clean`: at most 64, each 5 s to 20 min); the marks kept 0600 by a hash of the recording's path with its size and time, read back with no link followed, at most 64 KiB, `safe_json` - a file of another recording's, or changed, gives none; the player only offers to skip, and the recording is never changed |
| A series rule deleting what it should not | `core/recording.py`'s retention: only a recording whose sidecar names that rule's id (written as it starts; a backup's or a hand edit's read as from outside), a recording's own file inside the recordings folder by its real path, no link, no download; never one marked Keep, the one just done or an earlier part of it, one recording or being saved as MP4, one written to in the last five minutes; only when the person set a limit on that rule; one recorder at a time (`rec_claims.tidy_lock` - no lock, nothing deleted) |
| Having what starts with the computer start a program of theirs, or taking over the entry dopeIPTV writes for it | `core/server_autostart.py`: the entry names this very copy and `--server` alone - an argument list, never a shell; no environment and nothing secret in it (the server reads its settings as it always does) -, written only where every file it names is neither group- nor other-writable nor in a folder another account may change, as written and as it resolves (`untrusted`: `selfupdate.shared_folder` up to the root, as `desktop_entry._private_folder` judges) - a checkout's whole package beside its dopeiptv.py walked, every folder and file judged, any link inside it refused, every entry counted and past `WALK_MAX` refused, an entry gone between its folder's listing and its look skipped - only the folder's owner could have put it there (`_tree_shared`); not judged: the Python a checkout or a console script runs under beyond its own file, and the site-packages it imports from, a virtual environment's too -, and the folder the entry goes in the same, a link to it (stow, chezmoi) judged where it leads (`_folder_ok`); the program only this copy's own - an APPIMAGE inherited from an AppImage's terminal is not (`standby.own_appimage`); written through a file made for it alone and moved over it (`_write_file`); only dopeIPTV's own entry is ever written or removed - a systemd unit with its mark in [Unit], a LaunchAgent with its mark key, a Run value that starts dopeIPTV with `--server` alone -, one of that name that is another's, a link, a FIFO, unreadable or past 64 KiB is refused and said (`NOT_OURS`, read with `O_NOFOLLOW`; `read_unit` - line by line as systemd reads it: a carriage return, a NUL, another separator or a line joined to the next not ours; counted as starting this copy only as the app writes it, byte for byte - a second start line, an ExecStartPre / Post or any line added, or a folder beside it that adds to it (`BESIDE`: drop-ins, `.wants`, `.requires`, `.upholds`), is said as more than the server and never shown on -, `read_plist` - XML alone, no DTD - and `read_run_value` fuzzed), the Run value read again just before it is deleted, and a program whose Run value would not read back as ours not offered; a re-enable that fails puts the unit back as it was; a path systemd would read otherwise than it is written - a quote mark, `\`, a character that is not printable (U+2028, a lone surrogate from a name that is not UTF-8) - refused, never mangled (`systemd_program`; `systemd-analyze verify` in the tests); an AppImage update moves only our unit, only from exactly the file it replaced, only onto a file it trusts (`keep_up`) |
| Offering a share of their own, or misleading words, in Local files' Add a network share… | `core/net_shares.py`: only what the system says is mounted - Linux's mount table, read no further than 4 MiB and never its options (where a share's password can be), gvfs' folder names under this user's own runtime folder, a Mac's `/sbin/mount` by an argument list with a time limit and a cap, Windows' own enumeration - at most 200 shares; nothing under /proc, /sys or /dev; a share's name the host without a login and the share's path, cleaned of control and direction marks, cut, shown as plain text beside where it is mounted; nothing is added until the person presses Add, and dopeIPTV mounts nothing and asks for no password. A FUSE mount another account made is reachable only where that account let others in - and is then a folder like any the person could pick; fuzzed (`tests/test_fuzz_net_shares.py`) |
| Running a program of theirs, or reaching what the app reads, through a DVB tuner's tools | `core/dvb_tuner.py`: only the system's own dvbv5-scan and dvbv5-zap where the person installed them (`player_exec.find_program`: the PATH's own folders, a program alone), never downloaded or bundled, offered only on Linux with a frontend under /dev/dvb; started with an argument list, never a shell - the adapter and frontend as numbers, the files the app's own paths, what the tools read after `--` (the scan file the person picked, the app's own channel name `dopeiptv`), nothing from a channels file in an argument; the channels file dvbv5-scan wrote read as from outside - at most 4 MiB, 5000 channels, 64 keys each, a key and a value only of their own characters, a name printable and short, numbers in range - so nothing but those lines ever reaches the file dvbv5-zap tunes from (`parse_channels`, `tune_text`; fuzzed, `tests/test_fuzz_dvb.py`); the files in a 0700 folder of the app's data that is no link, each 0600, the tune file made for the run and deleted with it; every program ended with what started it - Stop, a search given up, the app's close and its exit (`stop_all`) - and waited for; its words read no further than their last 4 KiB; a channel's address names the tuner, never a host, so nothing about it goes on the network |
| Waking the computer, or keeping a wake, through what the app runs for it | `core/wake_timer.py`: the system's own tools by an argument list with nothing in it but a time the app computed - PowerShell and powercfg by their full paths under System32, a task of the user's own at limited rights that runs nothing but a harmless program; on Linux only what this user may already do (`rtcwake -m no`, the user's own systemd) - never sudo or pkexec, never a system file written; "Allow wake timers" only read; the RTC's alarm taken away only while it is still the one set here; what the tools say read bounded (`core/rec_wake.py`'s parsers) |

**What is left.**

- A program running as the person reads what the person can: [below](#logins-are-in-the-settings-files-not-a-keyring).
- An address that is not http(s) and holds a login the app does not see as one, and the page yt-dlp is given, are still arguments: [below](#programs-started-by-the-app-show-their-arguments).
- What the cache holds keeps the system's file modes, in a folder of this user's: [below](#what-the-cache-holds-keeps-the-systems-file-modes-in-a-folder-of-this-users).
- Any program on the session bus can drive the app: [below](#any-program-on-the-session-bus-can-drive-the-app).
- Any program running as the person can write the recordings' claims, and
  server mode opens a recording's connection by itself: [below](#server-mode-records-unattended).
- Any program running as the person can read server mode's API key and
  dopeiptvctl's credential: [below](#the-servers-api-what-pairing-and-its-key-leave).
- What starts the server with the computer is the person's own entry, which any program running as the person can change: [below](#the-server-can-start-with-the-computer).
- An administrator of the computer can read and change everything.

### Someone on the network path

**What they control.** The traffic between the app and a provider, a
service or a device at home: an open Wi-Fi, a router, an internet
provider.

| They could try | What stops it |
|---|---|
| Changing what dopeiptv.org sends | https to dopeiptv.org itself only (`core/build_check.secure`), no redirect followed; an update installs only what the signed list names (`selfupdate.signed_asset`), and its download follows redirects only over https (`selfupdate._get_https`) |
| Reading or changing a third party's answers (TMDB, Trakt, Simkl, ListenBrainz, OpenSubtitles, Plex.tv, radio-browser.info, GitHub...) | https with the certificate checked; `verify=False` is nowhere - `core/cert_pin.py` reads a certificate unchecked only to show it before it is pinned, and a pinned server is checked by its fingerprint instead (`core/net_adapter.py`) |
| The app's own requests to an https provider (its lists, guide, logos, the rewind buffer's connection, a recording's own connection) | The certificate checked against the system's authorities, or Nerd's pin for that one server (`core/net_adapter.py`) |
| The player's and recorder's https streams from the internet | The certificate checked against certifi's authorities (`nerd.checks_certificate`), unless the person let that source play unchecked when asked - a player whose core will not take the check plays nothing and says so (`nerd.CertificateUnchecked`); a program reading an alias has the bridge make the TLS connection, with that same check (`net_bridge.Alias.trust`) |
| Changing DNS answers | Nerd's own DNS over HTTPS, the presets reached by IP (`core/doh.py`) |
| Watching while a VPN has dropped | Nerd's VPN guard starts nothing while it is down (`core/nerd.py`, `vpn_blocks`) |
| Reading the MQTT broker's traffic | TLS on 8883, the broker's certificate checked (`core/mqtt.py`) |
| Reading or changing what a paired device and server mode's API say | TLS alone on port 3676 with the server's own key, pinned at pairing; TLS 1.3 preferred, TLS 1.2 only with ECDHE and AEAD suites, no compression, renegotiation or session tickets (`core/server_identity.server_context`); the handshake on the connection's own thread within ten seconds (`services/server_api._Listener.finish_request`) |

**What is left.**

- A provider on plain http: [below](#a-provider-on-plain-http).
- A source the person let play without its certificate checked, and a
  server at home checked only as mpv's own default does: [below](#every-internet-streams-certificate-is-checked-since-1611).
- The app's servers speak plain http on the home network: [below](#the-home-networks-servers-speak-plain-http).
- A Chromecast is spoken to over TLS, but its certificate is made by itself
  and names nobody, so the connection cannot show which device answers: a
  device on the home network that takes a Chromecast's address gets the
  cast, the stream's address with it (`providers/castv2.py`).
- Searches for devices (SSDP, mDNS, broadcasts) are plain by their nature,
  and a webhook goes over whatever address the person typed - to that
  address alone: it follows no redirect, which would carry its token
  header to wherever the answer pointed (`core/events._NoRedirect`).

### dopeiptv.org itself

The site serves the app the update feed and downloads, feedback and its
answers, reviews, settings sync, the Watch together relay and the Trakt
sign-in's redirect. Its code is on the `website` branch
(`donate/sync.py`, `donate/together.py`, `donate/feedback.py`,
`donate/release_sums.py`). A modified build uses none of these services
(`build_check.allowed`, `refuse`), and the site refuses one that says it
is.

**What it could do.**

- See the address each request comes from and when, the app's version and
  system (`core/updates.user_agent`) and the build's kind
  (`X-dopeIPTV-Build`, `core/build_check.py`).
- See which periods an update check is a copy's first of - its first ever,
  the year, the month, the week, the day - and the month the copy was
  first started (`X-dopeIPTV-Count`, `core/usage_count.py`): words every
  copy in the same situation sends alike, so it can count copies in use
  and how many stay, never follow one.
- Offer no update, or a late one.
- Hand back an earlier sync copy, keep one back or lose it
  ([below](#the-sync-server-can-hold-a-copy-back)); keep a pair code's
  sealed package longer than its ten minutes and try codes against it
  ([below](#a-pair-code-guards-the-sync-code-with-50-bits-for-ten-minutes));
  drop or delay Watch
  together messages, and see who is in a room
  ([below](#the-watch-together-relay-sees-who-is-in-a-room)).
- Read the feedback and error reports the person sends - they are for it -
  exactly as the person saw them before Send: the window scrubs its boxes
  with the person's own values on Send and shows anything more it hid
  before it sends (`ui/feedback_dialogs._ShownIsSent`, `core/report.py`).
  On failure the person can retry, copy the text or cancel. Only Copy
  puts it on the clipboard. Reading the local feedback list at startup
  also removes expired conversations from settings. This computer checks
  for answers for 30 days after the sender's last message. It keeps an
  answered thread until the first read at least 90 days after that
  message (`core/report.tickets`, `ui/mw_report`).
- Read a review the person sends. The site receives the stars and any
  selected topics, comment and display name, along with the app's language,
  version and system. The app scrubs the comment and name on Send
  (`ui/review_dialog.py`, `core/review.py`). Administrators can publish the
  stars, comment and name. The optional topics stay in the admin view and
  are deleted with the review. It carries no id, account or code, so the site
  cannot tell two reviews from one computer apart but by their address.
  Its one number more is work, not a mark (`core/review.work`): a number
  that, hashed with the review, begins with 18 zero bits - a moment for a
  person's computer, the same for a robot's every review - found from a
  random start, so it says nothing of who found it.
- See the Trakt sign-in's one-time code pass through `/trakt/callback`.

**What it could not do.**

- Read a sync copy or a room's messages: the keys come from codes it never
  sees (`core/sync.py`, `core/together.py`: HKDF, ChaCha20-Poly1305) - nor
  the sync code a pair code hands over, short of guessing the pair code
  (`core/sync_pair.py`).
- Change a copy or a message unnoticed: the tag refuses it; in a room every
  message is signed by its member's own key (`core/ed25519.py`) and an
  unsigned one is dropped, so no member speaks as another; an earlier copy is
  told to a computer that has
  seen a later one (`counter`, `RoundResult.older`), and a copy last saved
  more than a month ago is not taken by a computer that joins until the
  person says so (`saved_at`, `STALE_DAYS`); nor make an old room
  message new: a member since 1.6.11 is taken only from its first message
  that names this computer's id for this stay in the room, whatever time
  the relay says - after a restart too (`Room.receive`, `PROTO`); an older
  member's message out of its time is not acted on.
- Install anything: an update must be on a checksum list signed with a key
  that is never on the web server (`core/update_keys.py`,
  `selfupdate.signed_asset`), and the site mirrors a release's files only
  once that signature holds (`donate/release_sums.py`). An older signed
  release is refused too, under its own tag or a newer one
  (`selfupdate.names_version`).
- Tell who someone is from what the app sends: no account, name, e-mail
  or id the app makes up and keeps. A sync slot and its
  credential come from the sync code (`auth_of`); feedback's answers are
  asked for by the hash of a random code kept on the computer
  (`report.new_code`) - every report's in one request, so the site can
  tell that those reports came from one computer, never whose
  (`report.fetch_replies`).
- Use the Trakt code: without the PKCE verifier, which stays in the app,
  it cannot be exchanged for a token.

**What is left.** What the site keeps, and for how long, is its word:
[below](#what-dopeiptvorg-keeps-is-its-word). A site taken over together
with the release key could sign anything.

### A supply-chain attacker

**What they control.** A Python package, a binary the build downloads, a
GitHub Action, a build runner, GitHub itself - or the release key.

| They could try | What stops it |
|---|---|
| A new version of a package on PyPI | `packaging/requirements-release.txt`: every version and the SHA-256 of every file pip may take; `release.yml` installs with `-c` and pip refuses the rest |
| A known vulnerability in a shipped package | CI's audit job and the release's (`tools/audit_deps.py`; the release is not signed until it passed - `release.yml`, `needs.audit.result`); an audit that did not finish fails too (exit 2: no answer after three tries, a package left unchecked); an exception only in `packaging/audit-allowlist.txt`, with a reason and a date |
| A changed binary at a download address (libmpv for Windows, the AppImage runtime and tool, micromamba) or a moved git tag | `packaging/build-inputs.json`: each file's SHA-256 and each tree's commit, fetched only through `tools/build_inputs.py` |
| A changed action, or a token left in a clone | Actions named by commit, workflows read-only unless a job says otherwise, `persist-credentials: false` (`.github/workflows/`) |
| A download swapped on GitHub or on the site | The signed `SHA256SUMS` (`tools/sign_sums.py`) checked by the app and by the site; GitHub's artifact attestations: `gh attestation verify <file> --repo slimture/dopeIPTV` |
| A changed or added file in a package | The signed build manifest (`core/build_check.py`, `tools/build_manifest.py`): such a build calls itself modified and uses no service of the site |
| A Mac app that is not ours as the next update | `core/macupdate.py`: Solecraft AB's Team ID and Apple's notarisation checked before anything is replaced |
| A new dependency slipped in | AGENTS.md rule 10: a reason in its commit and a pinned version. The newest, PyCA's `cryptography` (exactly 51.0.1 in `requirements.txt` - the newest release older than two weeks - and in the release lock with its hashes; not on an Intel Mac, which has had no wheel of it since 49.0.0), makes server mode's API key and certificate and nothing else: imported in those two functions alone (`core/server_identity.py`, `_new_key`, `_new_certificate`; a test fails on any other import of it), and without it - or with one that does not load - only the API does not start |
| A changed yt-dlp download, or its checksum list swapped beside it | `tools/ytdlp_pin.py` in `release.yml`'s `ytdlp-pin` job: the release's `SHA2-256SUMS` checked with `gpgv` against yt-dlp's own key (`packaging/yt-dlp-signing-key.asc`, its fingerprint in `core/ytdlp_pin.py`), the SHA-256s written into the app's signed release; the app installs only those bytes and runs only a copy it marked itself (`core/ytdlp.py`: `install`, `own_copy`) |
| A changed speech model, or a moved whisper.cpp tag | whisper-cli built from the commit `packaging/build-inputs.json` pins (`packaging/whisper/build.sh` through `tools/build_inputs.py verify-git`, the Flatpak's module the same commit); each model's size and SHA-256 written in the app (`core/whisper.py`, `MODELS`: Hugging Face's own record of the file, read when the table was written) - checked before the download is put in place and hashed again before every use (`model_ok`), never a list downloaded beside it |
| A changed package or tool in a build job that changes a release's files | The build jobs have read rights alone and hand their files on; the publish job, which builds, installs and starts nothing of theirs, attaches them (`release.yml`, `publish`; `tests/test_nightly_workflow.py`) |
| The update key taken from a build job that ran a changed package or tool | The build jobs never get it: they sign their manifest with `DOPEIPTV_BUILD_KEY`, which signs nothing else (`tools/build_manifest.py`, `BUILD_KEYS`) |

**What is left.**

- [Builds are not yet reproducible](#builds-are-not-yet-reproducible).
- [The Windows and Linux packages carry no code signature](#the-windows-and-linux-packages-carry-no-code-signature).
- [The build key signs in jobs that run other people's code](#the-build-key-signs-in-jobs-that-run-other-peoples-code).
- [Test builds carry every push](#test-builds-carry-every-push).
- [yt-dlp is trusted by its own signature](#yt-dlp-is-trusted-by-its-own-signature).
- [Subtitles from the sound: Hugging Face serves the model](#subtitles-from-the-sound-hugging-face-serves-the-model).
- Still as package managers give them, with their own signatures and not
  pinned here: apt's packages (the AppImage's and the .deb's libmpv and
  FFmpeg),
  Homebrew's and conda-forge's for the Macs, NSIS from Chocolatey, the
  Flatpak's runtime and SDK from Flathub (`docs/MAINTAINING.md`, "What the
  build downloads").

### Someone with a backup or the sync code

**A backup** holds every setting a person would miss and every profile
with its PIN as kept (`core/backup.py`). Its logins - playlists'
passwords, tokens and box MACs, a login in their addresses, proxy and
headers, Trakt's, Simkl's, ListenBrainz's and OpenSubtitles' sign-ins, the sync code, a
Kodi's password, MQTT's and the webhooks' - go in only with a password,
and then the file is encrypted ([below](#a-backups-password)). Without
one they are left out (`backup.without_logins`, `LOGIN_SETTINGS`,
`LOGIN_FIELDS`), and so is a webhook's address (it opens the hook). Every
other value of every file is looked through too (`_Logins`, `scrub`): an
address kept anywhere - History's and a resume point's (an Xtream one has
the password in its path), a scheduled recording's, a favourite's picture
(a Plex one has the token in its query), a web stream's - holds no login
in the file. A source's own login there - its password, token or MAC,
the login in its addresses, as written or percent-encoded - becomes a
mark that names the source and which login (`_MARK`); a login of no
source - one before a host, a query's login word (`player_exec.LOGIN_WORDS`,
the log's own, X-Plex-Token among them), an Xtream address's password
of no source here - is taken out. Last, the file is refused, nothing
written, if a login of any source or of the person's other accounts, in
any of its encoded forms, is still in it (`stayed`, `LoginStayed`; the
log names where, never the value). The file says it holds no logins, and
putting it back keeps the logins of the computer it is put back on - a
playlist that is there too keeps its own, but only when the file's is the
same account: the same kind, user name and server, and no backup address
that is not one of its own (`same_account`, `_logins_from_here`) - and its
marks take that computer's own login of the same account - only inside
an address that goes to that account's own host and port as that computer
has them (its server, its backup addresses, a Plex server's connections:
`_own_places`, every reading of the host), never into the playlists
themselves - so History, recordings and favourites on the source's own
server play there as before; anywhere else a mark takes nothing
(`_filled`): a file that names the playlist exactly cannot carry its
login to another playlist's server, a web stream or a picture of its
choosing. A row on another host than its source's (an M3U's streams on a
CDN, a portal's elsewhere) comes back without its login. A file whose playlist of the same id names another
server takes no login from here, so a backup sent back "fixed" never
hands that server the password, token or MAC. The honest limits: a
source's user name stays (the playlist keeps it); a login shorter than
six characters, or one of digits only, is looked for where an address
holds a login - before its host, in a query's login word - and as a token
of its own (between what is no letter or digit, a %XX escape counted as
none) in any address on the source's own hosts or one that holds its
user name (`_tokens`), but not in an address elsewhere without the user
name nor in text that is no address; a login is found as written,
percent-encoded once or twice and in base64 that reads as text holding it
(`log.base64_masked`), not in any other encoding; and a login in a path
of a source no longer here, not in the Xtream form, cannot be told from a
folder and stays. The last look (`stayed`) judges by the same rules, so
it cannot find more than they do. The file is
written readable only by its owner where the system has such a thing.
Left out either way: the remote API's, the phone remote's and server
mode's tokens, the media servers' device id, where the windows sit,
caches.

**A backup someone else made** is outside input. Before it is put back,
the window names what would run something, let others in or send the
connections elsewhere (`backup.risky`, `risky_sources`,
`ui/backup_dialogs.RestoreBackupDialog`): the command after a recording
in full, mpv's options and folder, a proxy, headers, udpxy, webhooks, an
MQTT broker and a DNS server (`RISKY`); the remote API, sharing, MQTT's
commands and server mode switched on, and adult channels through it
(`RISKY_ON`); a sync code to join; and each playlist's proxy, headers,
rewrite, udpxy, catch-up address, backup addresses, own DNS, trusted
certificate, connections at once and whether its recordings may use
another connection - each changes when the app asks before one more
connection - and whether its addresses may lead into the home network
(`RISKY_SOURCE`). A playlist's option counts whatever its form - text, a
list of rules, true, a number (`_risky_keys`), as the readers take it. Since 1.6.11 none of these is brought
unless the person ticks it - one box each, none ticked, over everything or
as playlists beside the ones here (`backup.risky_choices`, `without`): a
setting not ticked stays as it is on this computer, with what is one
setting with it (server mode's reach with its switch, a sync's own with its
code, a watch history's whole sign-in with its token - `_WITH`;
`Backup.keep`, kept in a staged restore), and a playlist not ticked comes
without those options and their companions. A restore over everything
waits for the next start (`stage`, `apply_pending`). A colour from it is used only as
`#rrggbb`.

**The sync code** reads and writes the household's copy: favorites,
settings from the allow-list (how the app looks and plays - never Nerd's,
never this computer's, never a secret: `sync.SETTINGS_ALLOW`,
`SETTINGS_DENY`), and, where the household syncs them, playlists with
their logins and watch history. It cannot put a playlist's proxy, headers,
rewrite, udpxy, catch-up address, backup addresses, DNS, trusted
certificate or its addresses on the home network in place by itself: those wait for the person's Apply
(`hold_back`, `ui/sync_review.py`). It never carries a PIN and never takes
a profile out. A code that has leaked is replaced by stopping sync on every
computer, deleting the synced copy when asked, and starting again on one.

**A room code** lets its holder into the room: the display names, what
plays, and play, pause and seek for everyone, within bounds
(`MEMBERS_MAX`, `VER_JUMP`, never past a title's end). **A room's id**
without the code opens nothing since 1.6.11: every request to the relay
carries the room's credential (`together.auth_of`, `AUTH_HEADER`: HKDF of
the stretched code under a label of its own), of which the relay keeps
only a SHA-256; the first request binds the room, and from then on a
request without it - a message, a seat, reading the sealed messages,
leaving - is turned down, compared in constant time (`donate/together.py`,
`Relay._admit`). The relay also holds a room to `MAX_MEMBERS` seats,
`MAX_PER_MINUTE` messages a member, `ROOMS_PER_ADDR` rooms an address has
made (an IPv6 address by its /64), 2 KB a message and a day's life. **The phone
remote's address** is the remote for whoever is on the home network with
it; New address shuts out every phone that had the old one. **Server
mode's playlist** carries its token, which watches but changes nothing: [below](#server-modes-playlist-token-lets-a-device-watch-all-it-serves).
The remote API's shared playlist likewise carries a token of its own
(`nerd_share_token`, `RemoteServer.share_token`): it opens the playlist,
the guide and the streams alone, never `/api/` (play any address, try a
profile's PIN) or the calendar, and the remote API's token opens none of
the shared lists (`core/remote_api.is_shared`, `authorized`); neither is
synced or in a backup, and each is renewed alone - New token the remote
control's, New playlist address the shared lists' - so shutting out the
one's users never shuts out the other's.

## A backup's password

The design behind a backup's optional password, with its test vectors
(AGENTS.md rule 9; its line on the transparency page belongs to the
`website` branch's `tools/transparency.py`). A person
may give the backup a password where it is made (Settings > Privacy and
data > Backup, a field and its repeat). Without one the file leaves every login
out (`without_logins`, above), and a plain or an old file restores as
before.

**The file** (`core/backup.py`: `seal`, `lock`, `for_file`) is one JSON
object, written as every backup is (`backup.write`: whole or not at all,
0600):

```json
{"dopeiptv_backup": "encrypted", "v": 1, "kdf": "pbkdf2-sha256",
 "cipher": "chacha20-poly1305", "rounds": 600000,
 "salt": "<16 bytes, base64>", "nonce": "<12 bytes, base64>",
 "data": "<the ciphertext and its 16-byte tag, base64>"}
```

- The key: PBKDF2-HMAC-SHA256 of the password - NFC-normalised, UTF-8 - with
  the salt, in `rounds` rounds, 32 bytes (`backup._key`).
- The data: ChaCha20-Poly1305 (RFC 8439, `core/chacha20poly1305.py`) of the
  backup's own bytes - exactly the file the same backup is without a
  password (`backup.encode`) - under that key and the nonce.
- The associated data: every field but `data` as canonical JSON - keys
  sorted, `,` and `:` without spaces, ASCII (`backup._aad`). A changed
  header fails the tag as a changed byte does.
- The salt and the nonce: 16 and 12 bytes from `secrets`, new for every
  file. A new salt is a new key, so a key seals one message and its nonce
  never repeats.

**Reading one** (`backup.read_any`, `locked`, `Locked.unlock`). Before any
work: `v` 1 (a higher one is said to be from a newer dopeIPTV), exactly
these fields, the kdf and the cipher by name, `rounds` an integer from
100 000 to 5 000 000 (`MIN_ROUNDS`, `MAX_ROUNDS`), salt and nonce of their
exact sizes, every base64 field strict (the alphabet, the padding, the
canonical spelling), the data longer than its tag, the whole file within
the 64 MiB a backup is read up to. Only then is the key made and the tag
checked. A wrong password and a changed file are one error - "Wrong
password, or the file was changed" - never which, never a traceback, and
asked again. What opens is read as a plain backup is and goes on to the
restore window unchanged. Put back over everything, it waits for the next
start where every restore waits (`stage`, `apply_pending`): beside the
settings files, 0600 in their 0700 folder, removed as it is put in place -
as protected as the settings files that then hold the same logins.

**Why these.** Only what is here (rule 9): ChaCha20-Poly1305 is the
cipher sync and Watch together use, and PBKDF2-HMAC-SHA256 in 600 000
rounds is how a PIN and a room code are stretched (`core/pins.py`,
`core/together.py`) - no new primitive, no new dependency. A memory-hard
function (scrypt, Argon2) would slow a graphics card more, but Python's
scrypt depends on the OpenSSL a build links, and Argon2 is not in the
standard library: a backup made by one copy must open in every other. The
rounds are in the file, so a later version can raise them and still open
an older file. Measured on the development machine: the 600 000 rounds
0.15 s; ChaCha20-Poly1305 in plain Python about 0.08 s a MB either way
(4 MB 0.3 s, 16 MB 1.3 s). Both run on a thread of their own while a small
window says so, the window's thread going on
(`ui/backup_dialogs.run_working`, `UnlockBackupDialog`).

**What it protects.** A backup file that is lost, left on a USB stick or in
a cloud folder, or shared by mistake: without the password it shows
nothing of what it holds, and a changed one is refused, never put back.

**What it does not.**

- A weak password against an offline guesser. Whoever has the file can try
  passwords as fast as their hardware computes PBKDF2: the rounds make each
  guess slower, a graphics card still tries thousands a second. A long
  passphrase is the protection; the app does not judge the password.
- Malware, or another program running as the person: it reads the settings
  files, where every login is in plain text anyway
  ([below](#logins-are-in-the-settings-files-not-a-keyring)), or the
  password as it is typed.
- The password in memory: Python cannot wipe a string. The field is
  emptied once the backup is made or the password sent, and the thread
  lets go of it when it ends; a copy can stay in the process's memory until
  it is reused. Never in the log, a report or an error's text.
- The file's size and when it was written. The header says only how it is
  locked: no version, no date, no names.
- A lost password: nothing recovers it, and the app says so where it is
  given.

**Test vectors** (`tests/test_backup_lock.py`): PBKDF2-HMAC-SHA256 against
RFC 7914's own, and the file's: the password "correct horse battery
staple", salt 00..0f, nonce a0..ab, 100 000 rounds and the plain text
`{"dopeiptv_backup": 1, "stores": {}}` as `backup.encode` writes it give the
key `49d49c25…175d2a1e` and exactly the file in the test - the same bytes
pyca/cryptography's ChaCha20Poly1305 gives (checked once when it was made).

**An older app** (1.6.8 and before) does not know the layout: it says the
file is not a dopeIPTV backup or is damaged, and changes nothing.

## Honest limits

What the app does not protect against, each with the reason it stands.
Some are decisions; some are open work, said so.

### The home network's servers speak plain http

The phone remote, server mode, the remote API on the home network and a
cast's servers speak http, not https - all but server mode's API, which is
TLS alone ([above](#the-servers-api-what-pairing-and-its-key-leave)). The phone remote's key never crosses
the network - its requests are signed, each once (`core/phone_remote.py`) -
so someone who only listens can neither use nor replay them; but what they
carry does cross it: whoever reads the home network's traffic (an open
Wi-Fi, a device that has taken over the router) sees what plays, the lists
the phone asks for and the calendar's own key. Someone who can change that
traffic - not only read it - can also change the page itself on its way to
the phone, and a changed page can read the key the phone keeps: they can
then drive the remote (play, stop, record, the volume) until New address,
though never reach a login, a file or anything beyond what the remote does.
Server mode's and the remote API's tokens are in their addresses (the
shared playlist's own token, which opens only the shared lists), as an
Xtream login is in every request a player makes to server mode's Xtream
output, a music app's API key in every request it makes to the Subsonic
API (`/rest/`) and a metrics token in every scrape of its `/metrics` on
3675, so such a reader can use them - and the remote API's shared playlist hands each
stream on as a redirect to the source's own address, an Xtream login in it
(`core/remote_api._redirect_stream`), so its token reaches those logins
too; server mode restreams instead and hands out none. A converted cast serves only its receiver's address -
or, where that is not known, the first that asks for its own address -,
which another device on the network could take. A cast through the home
server (`services/server_sessions.py`'s `cast`) is read over plain http on
the tuner's port at an address with a 256-bit token, kept only as its hash,
by the receiver's address and the asking device's alone (403 for any
other) until the cast ends: whoever reads the home network's traffic sees
the token and, from the receiver's or the device's address, could watch
that channel until then - never another channel, the provider's address or
a login.

*Why:* a certificate for a home address could only be one the app makes
itself, which every phone's browser would warn about and ask the person to
accept - and a changed page would come with a warning just as the real one
does, so it would protect nothing; a trusted one needs a public name per
computer and a service handing out certificates (Plex runs one), which puts
every computer in the public certificate logs. A TV, Kodi or VLC given a
playlist cannot sign, and neither can Home Assistant's plain REST calls,
which is what the remote API is for. What holds them is
the home network, a 192-bit token, the lock-out and New address.

### Server mode's playlist token lets a device watch all it serves

Every TV, Kodi or VLC given server mode's playlist holds its token, which
opens the playlist, the guide and every stream served
(`services/home_server.py`, `_authorized`). Its page and its `api/` take a
token of their own (`nerd_server_admin_token`), never in a backup: a device
with the playlist cannot change what is served.

*Why:* a playlist of its own per device is not built; the playlist token
is for watching only.

### Server mode joins the multicast groups a source names

A channel a served source lists as a multicast group (`udp://@239.1.2.3:1234`,
`rtp://@...`) is read by the server itself and handed out over HTTP as every
channel is (`core/multicast.py`, `services/home_server.py`'s `_ingest_of`).
What a source can cause with it, and what holds it:

- **A join on the home network.** When a device at home watches such a
  channel the system sends an IGMP or MLD report for the group - nothing
  else is sent - and the network then delivers that group's traffic to
  this computer until the restream lets the channel go. Only a group of
  that exact shape (udp or rtp, a group and its port, no login, path,
  query or source), never 224.0.0.0/24 - the local network's own control
  groups, mDNS among them - nor an IPv6 group of the interface's or the
  link's scope, and never a unicast address, whichever source names it
  (`multicast.group_of`); joined on the system's route to the group, as
  the window's own player joins it.
- **What is read is a stream's bytes.** Only whole transport stream packets
  out of each datagram - RTP's header taken off - go into the buffer; the
  rest is dropped, and what comes is read as every provider's stream is.
  Anyone at home can send to a group - that is multicast's own nature - and
  on Windows, which binds no group address, a datagram sent to that port of
  this computer is read too.
- **Never to a device away.** The group is the home network's: a device
  that reaches the server from the internet (the API's devices away) or
  through WireGuard's tunnel - whose peers have private addresses - is
  refused such a channel (403), its session too
  (`core/home_gate.from_away`, `services/server_sessions.py`).

*Why:* an operator's IPTV at home is multicast; the server relays it as
udpxy would, and no further than the home.

### The server's page: a browser allowed by its code

Nothing secret goes on a command line or in an address the app hands
another program: a command line is read by every account on the computer,
and a browser keeps what it is opened with in its history. Settings'
*Open in the browser* opens the page's bare address, and the server's log
and terminal say only that address and the command that allows a browser.
The page holds no secret and is served to any device at home; with no
session it asks to be allowed (`home_server.PageKeys`, `api/page/ask`) and
shows a short code - four characters from an alphabet without look-alikes,
from `secrets`, good for two minutes - while it looks again with a request
of its own (24 random bytes, kept only as their hash). The window asks
"Allow the browser that shows 7K3F?" (ui/message_box.py: Deny the default,
and Escape's) - at once when the person just pressed *Open in the browser*,
and then only about the browser opened from there: the first of this
computer's browsers to ask after that press (`PageKeys.expect`,
`Asking.opened`). One on the network that was waiting already or asks in
those two minutes, and a second browser of this computer - another
program's, another account's - that asks after it, never ride the question
the person expects nor take that browser's place: they wait on a card that
asks on a click, and the question says when a second one of this computer
asked -, else on a card that asks on a click; never in a kids profile. Without a
window, `dopeiptvctl page` (`docker exec -it dopeiptv dopeiptvctl page`)
shows each waiting browser's address and code and asks y/N, No the
default; it answers through the server's API with this run's own
credential over its pinned TLS (`server_api` `page_requests`: that
credential alone, never a paired device). Only an allowed browser gets a
session - 32 random bytes, twelve hours, in memory alone - and it is no
cookie: a browser hands a cookie to every port of the computer, another
program's page on another port too. The page keeps it in its tab's
`sessionStorage`, which is its origin's - so its port's - alone, and sends
it in a header of its own (`X-Dopeiptv-Session`); a web page of another
origin cannot send that header without a preflight, which the server never
grants. Asking is
bounded - four waiting at most, one per address, each address's asks paced
and every address's together (`ASK_RATE`, `ASK_TOTAL_RATE`), this
computer's own browser never kept out by what the network asks (a place
and a pace of its own) -, a denied or
run-out request is gone, and no code, request or session is ever logged.
The answer to an ask names the command that allows a browser; only this
computer's own browser gets it whole - any other, which needs no token to
ask, gets each program by its name alone (`home_server.without_folders`):
the folder the app runs from often holds the person's name.
The asking, the looking again and the session hold only under a home name
and not for a web page of another site (`home_gate.host_ok`, `cross_site`):
a rebinding page's name gets nothing. The session opens the page and its
`api/` alone - never the playlist, the guide or a stream. What is left: the
code is what the person compares - someone at home who asks at the same
moment shows another code, and allowing a browser without looking lets it
in; another account of this computer whose ask lands between the press
and the person's own browser's is the one the question shows, with a code
the person's browser does not show; the page is plain http, so the session crosses the home network
readable, as the token always did; a script running in the page's own
origin could read it, as it could the token in the address; and the token itself, typed or
bookmarked, still opens the page.

### The server's API: what pairing and its key leave

Server mode's API (`services/server_api.py`, port 3676) is TLS alone, with
an ECDSA P-256 key of the server's own and a self-signed certificate over it
(`core/server_identity.py`, made with PyCA's `cryptography` - its one use);
a paired device pins the key, not the certificate, so a renewed certificate
keeps every pairing. Each device has a token of its own, kept on the server
only as its hash, revoked alone (`core/server_devices.py`). What is left:

- **Trying codes offline.** Someone who can change the home network's
  traffic and sees a device's pairing proof can try codes against it -
  each try costs 600 000 rounds of PBKDF2, and the code is dead ten
  minutes after it was made: by the measure of sync's pair code
  ([below](#a-pair-code-guards-the-sync-code-with-50-bits-for-ten-minutes)),
  a graphics card works for centuries to find one.
- **The code on the page.** The server's page is plain http, so it shows a
  code only to a request from loopback (127.0.0.1, ::1) - never by the
  computer's own address on the network, which a rootless container's port
  forwarder or a NAT can make every client look like. Opened from another
  device, by the computer's network address, or through a reverse proxy
  on that computer (a request that says it was forwarded), it says how to
  make one with `dopeiptvctl pair new` on that computer instead - in a
  container `docker exec dopeiptv dopeiptvctl pair new`
  (`home_server.ctl_command`, `in_container`). A proxy on loopback that
  adds no such header hides this: the page behind one shows a code to
  whoever has the page's token.
- **The QR is the code.** Shown where the code is shown and nowhere else
  (the page on loopback, `dopeiptvctl pair new`, `pairings`' answer to an
  `admin` device), it holds the code, the server's id, its key's pin and
  its addresses at home (`core/server_pair.qr_text`): whoever sees it can
  pair as the code allows, within its ten minutes, as whoever reads the
  code can. It carries no URL scheme, so no web page, mail or other app
  can hand a device a pairing; a device that scans it checks the key
  before it sends anything, so someone in between is shut out by the pin
  itself. The page draws it as an `<img>` of an SVG made on the server
  (`img-src data:`, its script and style still by their hashes alone).
- **The key on disk.** A program running as the server's user reads the
  key (0600 in a 0700 folder, never in a backup or a synced copy) and can
  then stand in for the server at home until the key is replaced - and
  every device pairs again. Likewise dopeiptvctl's credential of the run,
  which opens `admin` from loopback: whoever reads the settings files is
  the server's admin already.
- **A device's name is its own word.** Shown as plain text, control
  characters out; it proves nothing about the device.
- **A kids device is as safe as its kids profile.** It belongs to one of
  the household's kids profiles, named when it is paired (`dopeiptvctl pair
  new --kids --profile <name>`, or the page's code on loopback): it gets the
  lineup without anything for adults, of no category or of one its source
  does not list, or locked, and no recordings - and that profile's "Only
  what a grown-up allows" on top (`server_api.ApiServer.lineup_for`). Once
  the profile is gone, or no longer a kid's, it gets nothing. What a
  grown-up chose for the profile is what holds.
- **Home means any private address** for the API too
  ([below](#home-means-any-private-address)); a request that says it came
  through a reverse proxy is refused, but a proxy that hides it would
  make the internet look like home.
- **Logos are fetched by the server** (`services/server_lineup.py`): a
  client gets the server's own address for one (`/api/v1/logos/<id>`, an
  HMAC of the channel under a key drawn from the TLS key) and never
  contacts a logo's host. The server fetches it over the source's own
  route and proxy through the guarded request path (core/dest_guard.py),
  never with a login in its address (such a channel's `logo` is null),
  never from this computer or the home network for a source on the
  internet - judged as the window judges its pictures, a playlist file
  on this computer being none -, never from a link-local host; image
  types alone, at most 2 MiB, within about ten seconds in all (a trickle
  cut at its deadline); redirects followed by hand, each hop judged
  again, the source's own headers sent only to its own scheme, host and
  port. At most four are fetched at once - one that waited its turn
  answers 503, asked again later - and the cache keeps the lineup's
  logos alone. Only
  a raster picture is decoded - told by its first bytes, never an SVG,
  whose renderer would want a GUI - and only within 4096 x 4096 pixels by
  its header; it is served re-encoded as PNG, kept 0600 in the server's
  cache. A kids device gets only its own lineup's. What is left: Qt's
  image decoders read a picture from outside in the server's process.
- **A session's key can be in an address.** A player that cannot send the
  device's token gets a session's stream with `?key=` - 128 bits from
  `secrets`, kept only as its hash, compared in constant time, never
  logged (so never handed to the log's mask, which would grow with every
  session), good for that one session while its device is paired and
  dead when it ends (with `DELETE`, after 30 s with no reader, or when
  its device is revoked or its token replaced - one revoked while it
  asked for the session keeps none). The desktop needs none: its relay
  sends the device's token. A player may write that address in its own
  log; it opens that stream alone, and only while the session lasts.
- **A private session stays in memory** (`services/server_sessions.py`,
  core/restream.py): its channel is private to its end - named to nobody
  in the status, the conflict answer, the events and the log - and its
  buffer is in memory out of a disk's reach, else it is refused
  (`409 private_unavailable`) and the desktop plays it directly, asked
  first. A channel others already watch is shared, as one connection,
  while they do - what it wrote to the disk dropped, never kept, once it
  is let go - and moves into memory, or ends, once only private viewers
  are left; the hosting window's own read of it stays the window's until
  it lets go - and marked private again as the channel is let go, should
  the window have read it meanwhile. A fault opening a private channel is
  logged with where it happened alone, never the exception's words, which
  may name its address. Another device without `admin` never counts a
  private viewer among a channel's viewers.
- **Not on an Intel Mac.** `cryptography` has shipped no macOS x86_64
  wheel since 49.0.0, so the Intel Mac build carries none and the API stays
  off there (`core/server_identity.Unavailable`, said in the log); the
  tuner, the playlist and the page run as before.
- **A demo server** (`dopeiptv --server --demo`) is a server like any
  other at home - the same gate, key and pairing - serving the demo's test
  streams; its settings, key and paired devices are in a folder of its own
  (`core/demo_folder.py`: 0700, this user's, never a link or a folder with
  anything else in it - a kept one marked as a demo's by a file of this
  user's, with no link and nothing of another account's anywhere in it,
  and every part checked again as it is used, so a planted `config` link
  never leads it to this computer's own settings), removed when it stops
  unless the person pointed it at one to keep. It reads none of this computer's own settings, so none
  of its logins either. On macOS too: every folder the app keeps - its
  main settings (an INI file in the demo's folder, never the Mac's
  preferences, which no folder can be given), the cache, the logs, its own
  yt-dlp, the recordings and the folder a program is handed its address
  in - is asked of one place (`core/app_folders.py`), which answers with
  the demo folder's parts while it runs; a runtime part that is not this
  user's alone, or is a link, gives no such file at all - said once -,
  never one in the system's temporary folder (`Refused`).
  `tests/test_demo_macos.py` runs the real server under a fake macOS and
  finds this computer's home and the temporary folder empty after it. It
  refuses Windows, where it has never been tried.
- **The server's name** a device without a token learns is the one the
  HDHomeRun discover.json gives every device already, "dopeIPTV"
  (`server_api.server_name`) - never the computer's own name. Its admin
  may give it another on the server's page (`nerd_server_name`): only with
  the page's own token or session, never the playlist's token nor any
  paired device, an admin one included (read-only in the API's settings);
  read as from outside wherever it is read (`hdhr.own_name`: plain text,
  no control, format or private-use character, at most 40 characters),
  escaped in device.xml, cut to fit the UDP answer and one mDNS label.
  Whoever hears the network hears it, as before - a person's name put
  there is theirs to choose; the app never puts one there itself.
- **Found by name, in the clear.** While the API runs the server answers
  mDNS questions for `_dopeiptv._tcp.local` (`services/server_mdns.py`):
  its name ("dopeIPTV" unless its admin gave it another) and the first
  eight digits of its id, its API's port, its
  home addresses - the id and the port also in its TXT record, nothing
  more; never the computer's name. Anyone on the link hears it, as they
  hear the HDHomeRun discovery, and anyone on the link can answer for the
  same names: nothing in it is trusted - pairing proves the server (the
  code, or the QR's pin). It answers only questions for its own names,
  only from a sender inside one of this computer's own home networks (the
  network of one of its own RFC 1918, link-local or unique local
  addresses - never a container's or virtual machine's bridge nor a
  tunnel; a link-local IPv6 sender only on an own interface) or among
  the other networks at home - never any other private address, so a VPN's
  peer or a network behind a router learns nothing of it; on Linux its
  sockets hear only the groups they joined (`IP_MULTICAST_ALL` off), as a
  Mac's do by themselves. On a Mac `dopeiptv --server` reads its
  interfaces through Qt's QtNetwork (QNetworkInterface), which it loads
  at its start on the main thread - on macOS alone: never on Linux, where
  a Qt whose network library cannot load stopped the app (issue #36) -
  and leaves out Apple's peer to peer Wi-Fi (awdl, llw), a VPN's utun,
  the generic and 6to4 tunnels (gif, stf), its bridges from bridge100 on
  and a VM's end of one (bridge100..., vmenet, feth - never bridge0, the
  Thunderbolt Bridge, which may carry the home's network), the link to its
  own processors (anpi), its
  access point (ap) and loopback's lo0, which holds fe80::1; the tuner's
  own networks leave out the same tunnels and virtual interfaces
  (`core/home_net.MAC_TUNNEL_NAMES`, `MAC_VIRTUAL_NAMES`). It
  tells an asker the addresses of the interface it asked on alone, paces
  per asker and in all, and reads a packet no further than its questions
  (bounded names, pointers only backwards). A QU or a legacy question is
  answered to the address that asked, a few hundred bytes (a legacy
  answer 512 at most) for a question of a few dozen - a spoofed asker at
  home gets at most the pace's worth. `--no-discovery` turns it off.
- **What changed on a Mac for everyone, not only the demo.** Every
  `dopeiptv --server` on a Mac reads the Mac's real interfaces through
  QtNetwork, each network with its real prefix - before, it took the /24
  or /64 each route leaves from, which could be narrower or wider than the
  network itself. A Mac's own networks - server mode's in the window too -
  leave out its virtual interfaces (bridge100 and on, vmenet, feth, anpi,
  ap) and Apple's peer to peer Wi-Fi and tunnels (awdl, llw, gif, stf), so
  a device behind Internet Sharing or in a VM no longer counts as on this
  computer's own networks - for the tuner's discovery, or a tuner opened
  to this computer's networks without its token. A network left out that
  the person wants in -
  a VM's, a network shared from the Mac - they list in Nerd's other
  networks, which this never narrows. A Mac window run from source finds
  Homebrew's or MacPorts' ffmpeg where its PATH has none, by the rule of
  the row above (`core/player_exec.mac_program`).
- **Sharing UDP 5353 on Linux.** Beside avahi running under another
  account, a datagram sent to this computer's port 5353 by unicast reaches
  one of the two sockets - the one bound last, the server's when it
  started after avahi. While dopeIPTV runs, avahi may then miss the
  unicast replies to its own unicast questions; multicast reaches both,
  and the server never answers for any name but its own.
- **The Xtream login and the metrics token cross the home network in the
  clear.** The Xtream output and `/metrics` on port 3675 are plain http,
  as the tuner: IPTV players take no self-made certificate, and
  Prometheus would need one set up. Whoever reads the home network's
  traffic reads an Xtream login in every request a player makes - and a
  player keeps it in its own settings, sometimes in its own cloud backup -
  and the metrics token in every scrape. Each is made for one player or
  one Prometheus, watches live channels or reads counts and nothing more,
  from home only, and is revoked alone (`dopeiptvctl xtream revoke`,
  `dopeiptvctl metrics revoke`, the server's page). On the API's port the
  metrics token is under its TLS like any other.
- **The Xtream password is short.** Eight characters, about 40 bits, so a
  person can type it with a TV's remote - the maintainer's decision of
  8 December 2026, an exception to the 128 bits every other token of a
  server has. What holds it: the output answers at home and in the tunnel
  alone; guesses at a user name are counted from every address together and
  lock it for an hour after ten (`server_xtream.Guesses`), so a device that
  asks from address after address, or another account on this computer by
  loopback, gets no more tries than one address; someone who reads the
  home network's traffic reads the login anyway (above). Someone who could
  lock a user name keeps a new player of that name out for the hour; the
  players already using it go on.
- **The logins are the API's.** They are devices in its list: with the API
  off (`--no-api`, an Intel Mac) the Xtream output and `/metrics` answer
  that it is off and let nobody in.
- **The server's page shows a new login once,** in the answer that made
  it - over plain http, as the login itself travels; it is never shown
  again, and only its hash is kept.

- **The desktop as the server's remote** (`core/server_link.py`,
  `ui/mw_home_server.py`) is a paired device like the others: what it may
  is what the server granted its pairing. Its token sits in the settings
  file beside the other logins - a program running as the person reads it,
  as it reads every login there - and is never synced, in a backup or sent
  to dopeiptv.org; Forget takes the pairing away on the server too, and
  when the server does not answer then, the person is told to revoke it
  there. A search's answer is believed for nothing; the code typed proves
  the server. The pin is the server's key: a server set up again without
  its key is refused until it is paired again - the way a changed key is
  said. While the server is out of reach the computer asks the network it
  is on for it, at most once a minute and also away from home: whoever is
  on that network can see that dopeIPTV looks for a server, not which one.
- **The server's recordings through the relay.** mpv cannot pin a key, so
  a recording of the server plays through the app's relay on loopback,
  whose address holds a key of its own (never the token); another program
  of the same user could read that address from the process and fetch the
  recording while the relay runs - a recording the person could open
  anyway. The relay ends itself ten minutes after the last connection -
  but not while the in-app player has one of its addresses loaded (a long
  pause), and as soon as that playback ends. A live channel watched
  through the server is read the same way by the rewind buffer, under an
  alias of the relay's own: the same program could read that channel while
  it plays - a channel the person watches anyway.
- **Watching through the server tells it what this computer plays.** The
  server learns which of its channels this computer watches, and of what
  this computer plays of a served source by itself - a film, an episode,
  catch-up, an external player - that it plays and its title (at most 120
  characters, for the devices that may run the server), so its other
  devices hear the connection is taken: no title while viewing privately
  or in a kids profile, and a private channel is asked for in the server's
  memory or not at all (`ui/mw_home_watch.py`, `core/server_watch.py`). The
  server's word on the account - its counts, who holds a full one - is
  believed as far as asking goes: a server that says there is room when
  there is none leads to a play here that the provider may refuse, as
  playing without the server would; counts older than five minutes are
  not used. A server that does not answer is remembered for a minute: what
  is played then plays here at once where the last counts showed room -
  said in the status line when those counts are over a minute old - else
  the person is asked, and their Play here holds until the server answers
  again. An external player opens at once, judged by the counts already
  at hand beside the player here, and its direct hold reaches the server
  a moment after its own connection to the provider: in that moment
  another device may still be let onto a full account. That hold ends
  with the external player's process; the player's own ends with its
  play. A multiview cell, a cast, a recording over its own connection and
  a download are not told to the server: before they are asked about, its
  counts are asked again when they are over a minute old (0.4 s at most,
  an answer later than that kept for the next question; a scheduled
  recording coming due takes the counts at hand and waits for none), so the
  question knows of the server's devices - but the server's other devices
  are not told of those connections. All of this holds for a paired
  computer with Watch through the server off too: only its live channels
  stop going through the server. A film another device plays is named in
  a full account's holders only while no parental PIN keeps the lock shut
  here - what it plays may be of a category hidden here.
- **Recording on the server** goes to that server's own recorder and list:
  a job made there is recorded there alone, never by this window (where a
  window and the server share the settings folder, core/rec_claims.py's
  claim keeps it one recorder, as it does every job of that list). The
  server's recording ids are an HMAC of each path under a key drawn from
  its TLS key: a client cannot work a file's name out of one.
- **What a device is shown of the household's recording.** A device paired
  with `admin` sees every job, series rule and recording. Any other sees,
  changes and cancels only the jobs and rules on a channel of its own
  lineup - server mode's chosen sources and categories, never a hidden or
  locked one, nor one for adults unless the server lets them out - and of
  the finished recordings only those whose sidecar names a channel of that
  lineup, or names none; one outside it answers 404, as if it were not
  there (`server_rec.Seen`). A rule on any channel is the admin's alone to
  see and remove. A recording is matched by the channel's name its sidecar
  keeps, so one made on a channel since renamed, or from another source of
  that name, is judged by that name; a recording that names no channel -
  one recorded by address - is shown to every device that may watch.
- **Going on after a drop.** A session's read says where in its stream it
  begins (`X-Stream-Offset`) and `?from=` goes on from a byte the device had
  (services/server_sessions.py): a whole number of at most 2^53, anything
  else a 422; only that session's own positions, through the device's own
  token or the session's key as any read - a position names a byte of
  what that session itself was sent, nothing of another's, and one it
  never reached or the buffer no longer holds goes on from live. Two reads
  of one session at once only for a moment (the older ends once the newer
  has sent for 5 s), one viewer and one connection: a second read opens no
  second connection to the provider. What the session keeps of where its
  bytes came from is bounded (`MARKS_MAX`) and goes with the session.
- **Films and series through the server** (services/server_vod.py, the
  file sessions of services/server_sessions.py). A device that may `watch`
  lists what the source's own lists show of its films and series - never a
  hidden or locked category's, one hidden by hand, or one for adults unless
  server mode lets them out; a kids device by its kids profile's rules,
  nothing once that profile is gone - and only of a source the server
  serves, never a portal's. A title's words come to it as plain text, cut to
  their most; its pictures by the server's own address, fetched by the
  server as a logo is (the source's route, no login in an address, never
  this computer or - for a source on the internet - the home network, each
  redirect judged, at most 8 MB, decoded only as a raster picture) and kept
  as JPEG. A film or an episode plays through a session: one connection to
  the account counted as it opens - a full account says who holds it, by
  scope, as for a channel -, the provider's address and login never handed
  out, a byte range passed on only as one range of plain numbers, one read
  from the provider at a time (a newer read closes the one before first),
  an answer that is no video refused. Its key is the channel sessions'
  (128 bits, its hash alone kept). What a session plays was checked as it
  opened: a title hidden since plays on until the session ends - written
  down, since asking the lists again on each seek would wait for the
  provider's whole list. A paused film keeps its connection counted until
  its session ends (120 s after its last read unless renewed).
- **Continue watching through the server** (services/server_continue.py).
  A device that watches - a child's never - picks which of the household's
  profiles it watches as; the list it picks from names each profile and
  whether it has a PIN, never the PIN. A profile with a PIN takes it, or the
  parental PIN, as the app does, and a wrong one counts with the app's own
  wrong tries (two free, then waits up to a minute; a slow-down, never a
  lock); one PIN is checked at a time, whoever asks, and none while the wait
  runs - so several devices asking at once get no more tries. The choice is
  kept with the device with a stamp of that profile's PIN as kept then (a
  hash of its hash and salt, never the PIN): a PIN set or changed since and
  the choice is gone, so a PIN set later is never got round. A kids device
  watches as its kids profile alone. Which profile a device watches as
  decides whose resume points it reads and keeps, never what it may see -
  that stays the device's own (its kids rules, the lists' hidden and locked
  categories). Where it says a title is - two numbers, read in range - is
  kept only for its own file session, never for a private one, nor while
  the host computer views privately; Continue watching lists only what the
  source's lists show the device, what was kept read as from outside (a
  sync may have written it). Nothing new is sent anywhere: the app's own
  resume points, in the settings folder they were in. Written down: a
  device that watches as a profile can read and change that profile's
  resume points - what to come back to, not what was watched -, and the
  window shows a device's point once it reads the file again.
- **What the server's own window plays, and changing it** ("take over the
  server", services/server_host.py). Every device that may `watch` can ask
  what the window plays (`GET /api/v1/host`) and follow it on the event
  stream (`host.changed`, the one event a device without `record` is sent):
  the channel only where that device's own lineup holds it - a kids device
  hears only of its own lineup's -, never one played privately (named to
  nobody, as the holders have it), and a change that tells a device nothing
  new is not sent to it. Changing the channel or stopping it needs
  `control` ("May control what plays on the server computer"): ticked by default where
  a code is made for watch, record or admin, never given to a kids device
  nor to this computer's own login, and changed after pairing by an admin
  (`PATCH devices/<id>`, `dopeiptvctl devices control`). A channel is
  played through the window's own path, as the phone remote plays one - the
  lists' hidden and locked categories, a kids profile's door, the
  account's connections, the source the lists show alone - and any question
  the window would ask comes back to the app (`409 question`): nothing
  starts without an answer, and nothing waits on a screen nobody may be at.
  Which channel is never logged. *What is left:* a device with `control`
  can change what someone watches on the computer without being in the
  room - which is the point; the person pairing it chooses whether it may.

*Why:* a certificate a device's system trusts would need a public name per
computer; pinning the server's own key at pairing gives the same assurance
on the home network and over a VPN. The code's strength holds only for the
minutes it lives; the proofs bound to the key keep someone in between from
pairing in the device's place without knowing it.

### Reach from away: the API answers the internet

While *Reach from away* is on, the API's port is open to the internet:

- **The hidden name is in clear text.** TLS sends the ClientHello's server
  name unencrypted; someone on the path between a device away and the
  server (its mobile network, a café's Wi-Fi) sees it and can then get the
  server's certificate - its self-signed key and id, nothing more. Behind
  it the token still holds, and the device pins the key, so they can
  neither use nor impersonate the server.
- **The address is seen.** Whoever the device connects through learns that
  it talks to that address and how much.
- **One more door to keep shut.** The API's own code now answers strangers'
  bytes: the ClientHello's reader is bounded and fuzzed, Python's TLS does
  the rest, and the budgets slow a guesser - but a flaw in either is
  reachable from the internet while the switch is on. Leave it off unless a
  device away needs it; a VPN of one's own (the other networks at home,
  `--other-networks`) keeps every port shut.
- **The router's port is opened only with a yes.** *Open the port on my
  router* asks the router, by PCP, NAT-PMP or UPnP, to forward the API's
  port and to let it in over IPv6; that is the same door made reachable
  through the router, not another. A router that says yes may still keep it
  shut, and one that cannot say no (UPnP without authentication) also lets
  any program at home ask the same - which is why it is off until asked.
- **The desktop as a device away** asks the server's addresses on the
  internet that `/info` gave it, with the hidden name in its ClientHello -
  seen on the path as the Apple apps' is. Each connection is held to the
  pinned key before a byte is sent, so an address that has become someone
  else's (a dynamic IPv4) shows another key and is passed over: it never
  gets the token. It lands only on the very address it asked, within
  dest_guard's and offline mode's rules; offline mode keeps it home.
- **The meeting point on dopeiptv.org** (core/meet.py, services/
  meet_keeper.py). While the switch is on the server leaves, for each
  paired device, the addresses `/info` would give it at a slot there,
  sealed with ChaCha20-Poly1305 under a key made from that device's find
  secret, the slot the associated data: the site cannot read them, cannot
  make one, nor move one to another slot, and a device keeps only a blob
  newer than the last it had. A slot looks random and is written only with
  a credential made from the server's find master, which no device has;
  the site keeps its hash. Neither the find secrets, the seal keys nor the
  hidden names ever go to the site (`site_out.never`), and nothing is sent
  from a modified build, offline, or over anything but https to dopeiptv.org
  without redirects. *What is left:* the site sees the server's address
  when it writes and a device's when it reads - a connection has one - and
  could see one address write several slots; it keeps neither, and a
  hostile site can only withhold or hand back an old blob, never steer a
  device to another server: the pinned key still decides. Turning the
  switch off takes every slot away (after a restart too, from the slots
  kept on this computer alone).
- **`whoami` and the check.** The server asks the site every 15 minutes
  which address it sees the server come from, so `/info` can name the
  outside IPv4 a router without UPnP does not; that answer is read as
  from outside, and an address not on the internet is none. *Check now* -
  only on the person's press - asks the site to connect back once to the
  address the request came from, that one alone, at the port devices away
  use, with a name of the check's own registered for 60 seconds (never a
  device's hidden name): the API finishes the handshake for it and reads
  not one byte more, and the site says reached or not reached. On the
  site's host its jail may then connect out to a port above 1023 on the
  internet, never to an address of a home or the host's own
  (dopeiptv-server's `deploy/meet-check.sh`); the check's own rate limit
  keeps it from being anyone's scanner.

### Sharing one TV schedule with paired devices

Sharing a virtual channel is a separate permission from sharing folders.
It starts off for every channel. A paired adult device with viewing access
can read programme names and times and can save the entire current video
while it is on, including a finished recording. Removing access cannot
recall bytes already sent. Only the server chooses a local file, based on
the channel ID and the current slot. It rechecks the owner, sharing flag,
registered location, file identity, device and slot during playback.
See [section 19.7 of the paired API](design/server-api.md#197-shared-virtual-channels).

### Your files on the server: what a paired device may read

While *Your files* is on (docs/design/server-api.md, section 19):

- **A paired device reads the folders you share.** Every device that may
  watch sees every shared folder - films, series and other videos, their
  pictures and the files themselves; a kids device only those marked for
  kids. A device's token, or a stolen one, is enough: removing the device
  shuts it out. Nothing outside the shared folders is reachable - no path
  is ever sent or taken, a file is opened inside its folder by every
  spelling and never through a link -, but what is in them is.
- **Names from files are words.** A title comes from a file's name or the
  NFO beside it, read bounded and shown as plain text; a crafted name says
  what it says and nothing more.
- **The app's player reads your files for a device.** A file a device cannot
  play is made HLS by the app's own player (dopeplayer, written in Rust), in
  the server's process, which reads only that file; a flaw in one of its
  readers is reachable through a file you put in a shared folder. One
  conversion at a time, stopped when the disk has less than 2 GB free. The
  text subtitles inside the file come out of the same read.
- **Subtitle files beside a video are read too.** A `.srt`, `.vtt`, `.ass`
  or `.ssa` named as a shared video is, or in a `Subs` folder beside it - a
  plain file, never through a link, at most 4 MB -, read by the app's own
  parser (`services/server_subtitles.py`: bounded, linear patterns, fuzzed)
  and handed to the device as plain WebVTT; a crafted file says what it says
  in a subtitle and nothing more.
- **A music app's key opens the shared songs.** While songs are shared,
  a music app given an API key on the server's page (`/rest/`, OpenSubsonic)
  lists and plays every shared song and its cover - over plain http, at home
  or through WireGuard alone. Whoever reads that traffic, or the app's own
  settings, has the key until it is revoked on the page; it opens nothing
  else - no video, channel, recording or setting.
- **A play's address is its key.** The HLS of one play is opened by a key
  of 128 bits in its address (an HLS player drops a query); whoever has the
  address while the play lasts - two minutes after its last read - can
  read that one play. It is never logged, and kept only as its hash.

### The web player: a browser on plain http

While the web player is on (docs/design/server-api.md, section 22):

- **The picture crosses the home network as it is.** The page, its lists
  and the video go over plain http, as the rest of the server's port:
  whoever reads that traffic sees what plays and what the lists hold, and
  could read a play's own segments while the play lasts - two minutes after
  its last read. They cannot sign a request or pair a browser of their
  own, nor learn a paired browser's key: neither the pairing code nor that
  key crosses the network (an allowed browser's key does, once - below),
  and each request is signed over its time and a nonce used once.
  A certificate the server made for itself would bring a warning in the
  browser that proves nothing to the person, so there is none.
- **A browser allowed to watch is handed its key over plain http.** Once,
  in the answer to its look after the person allowed it: someone who reads
  the home network's traffic at that very moment can take the key and
  watch as that browser - the server's page's session has the same limit.
  The browser shows in the server's devices, named by what it says it is,
  and is removed there. A browser paired with a pairing code (*Have a
  pairing code?*) never sends or receives the key. Who asks is known by
  its address and the code it shows alone - what its User-Agent says it is
  any program can say -, so allow only a browser that is yours and shows
  that code.
- **The browser keeps its key.** It is in the browser's localStorage for
  the page's address: whoever uses that browser profile, or anything that
  runs script in that origin, can watch as that device. Only the page's own
  script runs there - its Content-Security-Policy names its own hashes and
  nothing else - and the key opens the web player alone, `watch` alone.
  *Forget this browser* on the page, or removing it with the server's
  devices, ends it at once.
- **The server keeps the key itself.** A device's token is kept as its
  SHA-256; a browser's key must be at hand to check its signatures, so the
  server's devices (`nerd_server_devices`, in the settings file: 0600 in
  the app's 0700 folder, never in a backup or synced) hold it as it is.
  Whoever reads that file can sign as the browser - which opens what that
  browser could open, nothing more.
- **The app's player reads a live channel and a provider's film for a
  browser.** What a browser cannot play as it is is made HLS by it, from the
  bytes the app hands it alone; a flaw in one of its readers is
  reachable through what a provider sends, as it is when a recording is
  saved.

### WireGuard in the server: one more open port, and a QR that is a key

While *WireGuard* is on (docs/design/remote-access.md, section 8):

- **One more port reads the internet's packets.** It answers none that is
  not a device's, but wireguard-go's code reads every packet sent to it,
  and gVisor's network stack every one that passes. Both are pinned in
  `packaging/wireguard/go.sum`, at the newest the build's Go builds
  (gVisor's newer commits need a newer Go than the build has), and a flaw
  in either is reachable while it is on.
- **A device's QR is its key.** Whoever has it - a screenshot, a saved
  file, a phone left unlocked - reaches the server as that device until it
  is removed. Inside, its token still decides what it gets; without a token
  it reaches no more than a stranger at home would.
- **The endpoint is what the person typed or what was seen.** A name of
  their own that someone else takes over sends the device's handshakes
  there - which fail, since the server's key is pinned in the device's
  configuration - and an IPv4 address that changes leaves a device without
  a way in until a new QR.
- **The router lets the port in by itself.** Turning WireGuard on is the
  yes to asking the router - over UPnP, PCP or NAT-PMP, the home's own
  router alone - to forward the UDP port over IPv4 and let it in to this
  computer over IPv6 (providers/port_map.py); its question says so, and it
  is taken away again as WireGuard stops. A router that takes such
  requests from any program at home is the router's own exposure.
- **It needs nothing of Reach from away.** Since 8 December 2026 WireGuard
  runs with server mode and its own switch alone: a phone through it needs
  neither the API answering the internet nor the meeting point, so the
  guide "Watch on your phone away from home" turns on server mode,
  WireGuard and the Xtream output and nothing more - one question naming
  each and what it costs (services/away_guide.py). The phone it adds gets
  its WireGuard code and an Xtream login, each shown once and never kept.
- **The server's page lets a phone in too, never WireGuard on.** While
  WireGuard runs, the page - opened with its admin token, or in a browser
  the person allowed on this computer - makes a phone away as the guide
  does (`api/logins` with *away*): its tunnel and its login in one answer,
  the tunnel's configuration only as its QR picture, nothing of it kept or
  logged, and a login that cannot be made takes the tunnel back. While
  WireGuard does not run the page only says where to turn it on in the
  app: switching on a port the internet reaches stays this computer's.
- **3675 inside the tunnel.** A device in the tunnel reaches the playlist,
  the tuner and the Xtream output as a device at home does - through a
  door of the home server's, each connection counted as its address in
  the tunnel, never this computer -, and still with its token or its
  login. What crosses the tunnel is WireGuard's to keep private; at home
  the plain http stays as before.
- **Built with a Go pinned by its hash.** release.yml builds `dopeiptv-wg`
  from source with Go 1.27.5 - Go's own toolchain module from Google's
  module proxy, only the bytes `packaging/build-inputs.json` names by
  SHA-256, as the media libraries are (never a toolchain go.mod's line
  would fetch) - and the modules go.sum names. Beside ffmpeg in each package, it is -
  like ffmpeg - outside the build manifest, which lists the package's own
  files: the release's signed checksums and, on macOS, the app's signature
  cover it. The Flatpak builds it from the same source in its own build,
  without the network: Flathub's Go extension for its runtime, and the
  modules go.sum names as sources whose sha256 the manifest pins - each
  checked against go.sum by tools/flatpak_go_sources.py as the lines are
  written, and by Go again as it builds (no checksum server asked: go.sum
  names them all).

### The tuner without its token, when the person lets a device in

Since 1.6.9 the HDHomeRun API (`discover.json`, `lineup.json`,
`/auto/v<n>`) needs the token, in the tuner's own address
(`/t/<token>/discover.json`, and every stream address of its lineup under
it): Jellyfin, Emby and Channels take such an address. The UDP discovery
on 65001 says nothing to a device not let in. Plex asks a tuner by its
address alone, so Settings > Nerd > Remote and automation can let devices
in without the token (`nerd_server_open`): only the addresses listed
(`nerd_server_open_hosts`, home addresses or this computer's), or - what
1.6.0 to 1.6.8 did, and what a server set up then keeps until it is
changed - every device on this computer's own networks. A device let in
watches within the channels at once and at 10 requests a second per
address (`TUNER_RATE`), and the person is told what that means: the
server's Settings card says what the tuner is open to now, in plain words,
for each choice (`home_server.exposure`). Since 1.6.11 a server that kept
the open tuner from before 1.6.9 unasked keeps working and is told so
once, while it runs, on a decision card (`open_untold`,
`ui/mw_server._server_tell_open`): "Close it" lets in, by their addresses
alone, only the devices that used the tuner without its token this run -
or, when none did, nobody, with a message that says where a device is let
in (`closed_mode`, `note_open_use`); dismissed, it is kept and not said
again (`nerd_server_open_told`). `dopeiptv --server` says it in the log at
every start (`headless.open_note`). Server mode turned on for the first
time stores the door with the switch, as the card shows it - nobody unless
another choice was made there: up to 1.7.3 only the switch was stored, and
the server's first start took it for one from before 1.6.9 and opened the
tuner to every device while the card said nobody (`ui/set_home_run.py`,
`ui/nerd_settings.py`). The switch is Settings > Home server's since 1.7.4,
no longer behind Nerd, and the move starts nothing: a switch left on while
Nerd was off - a server that never ran - is turned off once as the window
or `--server` starts (`home_server.settle_switch`), and one read before
that counts only with Nerd on (`switch_on`); a backup from before put back
settles by its own Nerd state. Never for a kids profile: no card, and
Settings' commit and a backup put back from one never turn it on.
The open tuner's card goes, unanswered, once a door is chosen in Settings,
and its "Close it" does nothing unless the tuner is still open to every
device (`_server_open_card_settle`): up to 1.7.3 a card left up after
"nobody" was chosen could, answered late, let in by address the devices
that had used the tuner. Since the first of these went unseen, the card is
said once more to anyone it told before 1.7.4 whose tuner is still open to
every device - its words now that dopeIPTV may have opened it itself,
before 1.6.9 and by mistake in 1.6.9 to 1.7.3, and to keep it only if they
chose it (`nerd_server_open_retold`, this computer's alone: never in a
backup, and let go when a restore puts server mode back, so an open tuner
put back is said again; set only by an answer or by picking it in Settings,
never by a card that went because another door was chosen);
`dopeiptv --server`'s line at every start says the same. A restore over
everything that brings no server mode, or brings it off, leaves the door as
it is here and brings none of its own (`core/backup.restore`): the server's
device id is never in a backup, and a device id with no door stored is read
by `dopeiptv --server` as a server from before 1.6.9 - open to every device.
The window's card never reads it so: it shows nobody, and stores that.

A computer paired with the server as its admin can change the door too
(step 5, `PATCH /api/v1/settings`): it is asked first there, and the
server's window says it again on its card, naming that device
(`nerd_server_open_by`, kept out of sync and backups -
`nerd_server_open_told` out of backups with it, so a backup put back never
says the door answered while the device that opened it is forgotten; the
API takes back both told marks, `nerd_server_open_retold` too), whatever
was dismissed before; closing the door from there closes a card already
up, the same devices in another order name nobody, and the door changed on
Nerd's card - its mode or its devices - lets the name go. A backup put
back that brings server mode and its door lets this computer's told marks
and the device named go with it, and one that opens the tuner to every
device is said on the card as the backup's ("A backup put back lets every
device ...", `nerd_server_open_restored`, this computer's alone) - never as
one dopeIPTV may have opened itself, never a device that did not open it.
A Settings window open on that computer never puts the door back as it
was: it writes only what was changed on its page, and shows what a paired
admin changed behind it (a narrowed door, a port) where that control was
left alone - so a door an admin closed is not opened again by the next
change or Close there, nor its port moved back. Each door the card writes
is what it shows: opened and closed again in one visit, it is stored
closed - never left open while the card says Nobody -, and the device that
opened it is named no longer whichever choice of the card's came after.
The door is one on the card: a change to who may use the tuner or to the
devices listed writes both as the card shows them, so a change behind one
part while the other was being chosen never leaves the tuner open to
devices the card does not show; a change behind it that was left for the
person's edit is followed once the edit is written or taken back. Devices
typed while the devices' field was hidden - picked, typed and the card's
choice picked again - choose nothing: a door an admin narrowed meanwhile
stays narrowed, only the devices are written; and while a device an admin
added waits for the field's focus to leave it, the line under the choice
already names it, never fewer devices than the tuner lets in. The window's
card also goes once the door is narrowed over the API, and names whoever
opened it last (narrowed and opened again before it was answered, it is
put up again in those words). A `dopeiptv --server --port N` keeps N
through a change of anything else, so the whole settings sent back never
store a port that was this run's alone.

A home device the tuner turns down for want of its token is kept, for an
hour and at most eight at once, to be let in by its address with a click
(`home_server.note_asking`, `let_in`): on a decision card in the window -
never to a kids profile, asked first with No the default
(`ui/mw_server._server_let_in_review`) - or with Let in on the server's page,
asked there too (`api/let_in`, behind the page's own token or session).
Only an address that asked can be let in; it joins the addresses listed,
nothing else changes; No leaves it out for the rest of the run. An address
of the internet is never kept, nor any while every home device is let in.
The name it is shown by (Plex, Jellyfin, Emby, Channels DVR) comes from its
User-Agent, read against that list alone - never the words it sent - and
any device can send one, so the address is always said beside it: the
person lets in an address, not a name.

*Why:* a device let in by its address is trusted by its address; on the
home network another device could take that address. Never a web page
(`cross_site`), never under a name that is not a home's (`tuner_host_ok`).

### The shared folders over DLNA, with no token

A TV's or a game console's own media app speaks DLNA / UPnP and carries no
token, login or session: it finds a media server by SSDP and reads what the
server's description names. *Share with TVs by DLNA* (Settings > Home
server > Your files, `nerd_server_dlna`; off, asked about first, this
computer's alone - never synced, never in a backup, as the device's UDN,
`nerd_server_dlna_uuid`, made once from `secrets`) is therefore an honest
exception to rule 7's token, the way the HDHomeRun endpoints are, and it
borrows their door rather than opening one of its own
(`services/server_dlna.py`, `home_server.open_to`): only the devices let
use the tuner without its token are answered - nobody by default
(`OPEN_OFF`, and the switch's line says it answers nobody), the addresses
listed, or every device on this computer's own networks
(`home_net.LocalNetworks`, never every private range). Every request under
`/dlna/` asks, in this order: the switch on, the device let in, not
through WireGuard's door (`home_gate.from_away`), not a web page
(`cross_site`: an Origin or a cross-site Sec-Fetch-Site), under a home name
or an address (`host_ok`: a DNS rebinding's public name refused), paced per
address (`RATE`, `BURST`); a public address never reaches it
(`home_gate.at_home` before anything).

What it serves is the server's shared folders and nothing else: the
library's own Snapshot (`services/server_library.py`) as UPnP objects -
never a path, only the library's HMAC ids -, a file only when it is still
inside its folder by every spelling (`_inside`) and opened without
following a link (`O_NOFOLLOW` in `server_rec.serve_file`), its folder
looked at again every second while it is read with the device still let
in (*alive*). Never the recordings, the settings or anything else of the
computer unless the person shared that folder. A DLNA client has no
profile, so every shared folder is listed to it - the folders not marked
for kids too; the switch's hint and its question say so.

The pictures a TV shows beside them (`upnp:albumArtURI`) come from the
same folders and through the same door: `/dlna/art/<size>/<id>.jpg` by
the library's own id - never a path -, every check above asked first,
paced with the rest. A film's, a series' or an episode's is the picture
the library found beside it, read only while it is inside its folder by
every spelling and without following a link
(`server_library.poster_bytes`: `_inside`, `O_NOFOLLOW`, at most 16 MiB
read); a song's is its folder's, or the one inside the song once the song
itself is still inside its folder and no link (`_library_picture`).
Nothing is looked up on the internet for a TV
(`server_music.cover_bytes`' *online* False), whatever the album search
allows the paired apps. A picture is decoded by the server's one way
(`server_lineup.to_picture`: its size read from its header first,
`PIXELS_MAX`) and sent only as the JPEG made of it, 160 or 480 pixels a
side; kept in memory, `ART_KEPT` pictures and `ART_BYTES` at most.

What it reads from outside is held as the rest: a SOAP body of at most 16
KiB (`SOAP_MAX`) through `core/safe_xml.py` - no DTD, no entity -, at most
16 arguments of 1 KiB, numbers through `core/num.py` (out of range: UPnP's
402); an SSDP datagram of at most 2 KiB and 20 lines (`read_search`); both
fuzzed (`tests/test_fuzz_dlna.py`). SSDP is IPv4 on UDP 1900, its group
joined on this computer's own home interfaces alone
(`server_mdns.own_home`): an M-SEARCH is answered by unicast only to a
device let in, from port 1900 or one above 1023 (no answer bounced onto a
service's port), a few a second per address and for all together; the
announcements (NOTIFY alive, every 10 minutes, and byebye as it stops or
the door changes) go only where the door lets - the group on each home
interface while every home device is let in, else each IPv4 address listed
by unicast, never the group (which every device on the link hears). Not
started for a server on loopback alone (`--standby`) or without its
discovery (`--no-discovery`).

*Honest limits:* DLNA has no secret, so a device is trusted by its address
alone - another device of the home network that takes a listed device's
address reads the shared folders, as it could use the tuner. The files go
over plain http on the home network: whoever reads that traffic reads what
plays. A device let in sees every shared folder, kids' or not. No eventing
(SUBSCRIBE is refused), so a TV notices a change when it browses again.

### A cast hands the TV the stream address

A DLNA TV, a Kodi and an Apple TV fetch the stream themselves, and so does
a Chromecast on a direct cast: they are handed the stream's own address -
for an Xtream channel the login is in it - and a Kodi the source's user
agent and headers too (`providers/kodi.py`). Only when the app converts the
stream for the TV - a sound or picture it cannot play, a chosen track,
subtitle or quality, the archive or the rewind buffer in pieces
(`providers/cast_bridge.py`, `providers/cast_feed.py`,
`providers/airplay_bridge.py`) - does the TV get an address of the app's
own under a token, the provider's staying here, and what the converter
fetches goes through the app's guard
([below](#what-the-in-app-player-opens-itself)); what a TV fetches itself
is the TV's. A Chromecast is Google's device running Google's receiver.
A channel cast through the paired home server is different: the TV - or
the converter here for a Chromecast or an Apple TV - is handed the
server's own address for that cast alone, under a token
([above](#the-home-networks-servers-speak-plain-http)), and the provider's
address and login stay on the server (`ui/mw_home_cast.py`).

*Why:* a DLNA TV, a Kodi and an Apple TV are made to fetch a stream
themselves, and a cast through the converter costs the computer's
processor and starts later. Sending every cast through the computer
instead would keep the computer awake and in the path for the whole cast,
which makes a cast less dependable than the TV fetching the stream itself.
To a Chromecast or an Apple TV the person can have one cast go through
the app: choosing a quality, a sound track or a subtitle in the cast window
converts it. The TV is one
the person chose to cast to; the app says which device a name stands for
(`casting.where`).

### Every internet stream's certificate is checked (since 1.6.11)

The player and the recorder check the certificate of every https stream on
the internet against certifi's authorities, as the app's own requests
always did, whether Nerd is on or not (`nerd.checks_certificate`,
`nerd._apply_tls` before every stream - the docked player and each
multiview cell -, `nerd.strict_tls_recorder` for mpv as a recorder; a
recorder reading an alias has the bridge make the TLS connection to the
stream's server itself, checked the same way - `net_bridge.Alias.trust`:
`CHECKED` with the authorities the player is given, `PINNED` by the pin,
`UNCHECKED` only where the player and the recorder would not check either,
the trust the recorder had when it read the address itself). Someone on
the network path who answers with a certificate of their own gets nothing - the login in an Xtream address
least of all. A server at home is checked as mpv's own default does (0.37
nothing, a newer mpv everything) - its certificate is often its own -
unless Nerd's strict check asks for it too (Nerd > Network, "Check every
stream's certificate", `nerd_tls_strict`). A host whose certificate the
source pins is the bridge's to check (below).

**A player that cannot check it.** Where the certificate is to be checked
and the player's core does not take the check - `tls-verify` or
`tls-ca-file` refused, or `tls-verify` not on when read back - the stream
is not opened at all, the one before it stops, and the video says why
("This player cannot check this stream's certificate, so it was not
opened"): `nerd.CertificateUnchecked`, `EmbeddedPlayer.refusal`, a
multiview cell's title. Such a stream is never handed to an external
player instead, as play()'s other failures are (`main_window._start_playback`).

**One that does not check out.** The stream plays nothing, its diagnosis
says why (`diagnostics._probe_url`: "the provider's certificate could not
be checked"), and the window asks once, on the decision card, whether that
source may play without the check (`MainWindow._tls_offer`). Only that
answer stores the source's own option `tls_unchecked`; its page has the
switch to take it back (Advanced, "Play without checking the certificate").
It is a connection setting like a proxy: sync never takes it unasked and a
restored backup names it first (`backup.RISKY_SOURCE`).

*What stays:* a person who answers "Play without checking" accepts the risk
for that source; a cast's receiver checks as it does itself; an external
player checks as its own defaults do; and a stream on plain http has no
certificate to check ([below](#a-provider-on-plain-http)).

**What Nerd's trusted certificate does.** For one source and one server
(host and port), the person sees the certificate first and pins exactly
that one by its SHA-256 (`core/cert_pin.py`, `ui/cert_trust.py`). The
app's own requests to it accept that certificate and no other
(`core/net_adapter.py`). The player, a multiview cell and the recorder
read that server through an alias of the loopback bridge (`nerd.opened_for`,
`net_bridge.Bridge.alias`): the bridge makes the TLS connection itself and
compares the fingerprint on that very connection, every time, and refuses
it when it differs (`net_bridge.Bridge._upstream`) - never a check of its
own on one connection that vouches for the next. An HLS playlist or a
redirect that names an address in full - on the pinned server or another
host - is handed on with that address in a form the bridge reads itself,
one alias per host however many segments (`Bridge._host_alias`,
`core/hls_rewrite.py`), so that connection too is the bridge's: the pin
for the pinned server, the authorities for another https host. A tunnel
to the pinned server is refused (`_pinned_tunnel`): in a tunnel the TLS is
the player's, and the bridge cannot see the certificate there. Every
other https host a stream reaches by a tunnel is checked by the player
itself against the authorities (`nerd._apply_tls`: tls-verify on), and by
the recorder's mpv (`strict_tls_recorder`'s *pinned*). A changed
certificate is noted and offered for review (`cert_pin.PinMismatch`,
`cert_trust.offer_review`). Its limits: it holds only while Nerd is on
(`net_route.route_for`); it covers https, not rtmp, rtsp or udp; an address
on the pinned server named in full anywhere but an HLS playlist, a DASH
manifest's addresses or a redirect - a manifest over 2 MB or sent
compressed, an MPD in another encoding than UTF-8 - is a tunnel, so it
does not play, and the recorder's ffmpeg, which takes
no TLS option for the alias it reads over plain http, is refused a tunnel
to another https host (`_sealed_tunnel`); behind a proxy - Nerd's or the
source's own - the player reads the pinned host through the route's
bridge going on through that proxy, as a recording does, so the pin is
compared there too (`nerd.player_route`, `net_bridge.route_bridge`'s
*upstream*), but the proxy finds the server's address, not the route's
DNS; and a cast cannot carry it - the app asks first
(`ui/mw_cast._cast_pin_ok`).

### A provider on plain http

A provider whose address is http sends its lists and streams in the clear,
and an Xtream login travels in every address (`player_api.php?username=…`,
`/live/<user>/<pass>/…`). Test connection says so ("Plain http - nothing is
encrypted", `core/conn_test.py`), and since 1.6.11 so does the address
field itself while an Xtream server or a portal on the internet is typed
at http:// or with no scheme (`SourceFields.plain_http`,
`playlist_http_note`) - a note, nothing refused. The same note is said
for every kind that sends a login there: a media server's sign-in and
token (Jellyfin, Emby, Plex typed by hand), a box with a login typed, a
playlist whose address holds one (`_carries_login`,
`playlist_http_note_login`). A Jellyfin or Emby server's name on the
internet typed without a scheme is asked over https first - its
login-free public page - and signed in to there when it answers
(`jellyfin.secure_first`, Quick Connect too). The password goes over plain
http to a server on the internet - one that did not answer over https,
or an http:// address typed - only once the person says so, asked before
anything is sent, Cancel the default (`jellyfin.PlainLogin`,
`ui/media_signin._sign_done`, as a Kodi's plain login is asked); Quick
Connect sends no password, and its token over http is what the note
under the address says.
A box's address typed without a scheme still becomes http (the add form
asks it nothing before it is kept): the note says so.

*Why:* it is the provider's choice; the app can only use what it offers.

### A list chooses where its pictures come from

The picture addresses in a list are fetched as they are (`core/workers.py`).
Since 1.6.9 a source on the internet names no device of the home network
either - a private or unique local address, a name without a dot or with a
home ending - for its streams, its pictures or its guide
(`core/stream_address.HOME`, `providers/client._pictures_kept`), unless the
person let that source in (its own option `home_addresses`: a list of
their own, on the internet, of their boxes). The one shape still taken is a
multicast group through a relay at home (udpxy: `/udp/<group>`), which an
operator's list names - since 1.6.11 only as udpxy has it: a private
address written as one, its port, `/udp/` or `/rtp/`, a multicast group and
its port, and nothing after it, no query, login or escape
(`stream_address._RELAY`), so a list cannot reach another page of the
device that answers there. A source of the home network's, or a playlist file,
names what it likes - but a network share only on a host at home
(`stream_address.share_refusal`, from the M3U reader and `make_client`'s
wrappers): on Windows opening `smb://host/...`, `\\host\share\...` (and
`\\?\UNC\host\...`, `\??\UNC\host\...`, `\\?\GLOBALROOT\Device\Mup\host\...`,
`//host/share`, a WebDAV `\\host@SSL\...`) or `file://host/...` signs in
to that host with the person's account, a login hash handed over - also
inside mpv's protocols that wrap a path (`appending://`, `mf://`,
`archive://`, a disc's device after `dvd://`, `bd://`, `bluray://`,
`cdda://`: `_WRAPS`), each judged as the path it wraps. A host is read
with the full stops Windows takes for a dot (U+3002, U+FF0E, U+FF61), and
one in another script is never at home. At home is an address in the ranges
`core/home_net.is_home_client` counts - RFC 1918, the shared range
100.64/10 that carrier NAT and Tailscale hand out, link-local, IPv6's
unique local, this computer - or a name of the home (one label, a home
ending such as .local, .lan, .home.arpa, Tailscale's .ts.net), read as
written in every spelling the other rules read and never looked up;
anything else is refused and said once in the log. Every address the
other networks at home take is in those ranges already, so a VPN on another
address cannot be let in there. The player's last look and an address
the person opens by hand are not judged so: a share they open themselves
is theirs. `ytdl://` in a playlist file stays the person's. A public name that resolves to a home address is not
caught for the player (mpv looks names up itself). The app's own requests
are caught for this computer and link-local hosts whatever the name
(`dest_guard`), and since 1.6.11 a name a source on the internet named for
its pictures or its guide (`dest_guard.note_outside`, from
`client._pictures_kept` and `M3UClient._guide_ok`) never reaches a home
address either, checked on the socket after it connects: the source's own
server names (`note_own`, from `make_client`: its server, list, guide,
portal and backup addresses - split-horizon DNS for one's own server is
common) and Plex's `*.plex.direct` (a home address by design) excepted.
Whoever runs a source's own name's DNS - its provider - can point it home
as well, and the app's requests to that name (its lists, and the pictures
and guide it names there) then reach a device at home: a GET of its
choosing whose answer it never sees, never this computer or a link-local
host. That is not narrowed: a server at home by its public name looks the
same in every way the app could tell - its port, its paths, the moment its
answer changes (a laptop coming home flips it too, and the rewind buffer's
connection is one of these requests). At most `OUTSIDE_MAX` names are kept; a list that names more makes every
public name count as an outsider's until the app closes (`dest_guard._FULL`)
- it fails closed rather than let an early name go and reach home.

*Why:* a box's picons and a media server's artwork are at home addresses,
and a playlist on a server at home is common - those are home sources.

### TMDB learns what is looked up

With the built-in key - the default - a film's or a series' title and year
go to The Movie Database for its poster and details, and with them this
computer's address, as to any service; never a login or the provider's
address (`providers/metadata.py`). Nothing is asked about what plays
privately (`privacy.title_private`), and the pictures TMDB named for it
before - its poster, backdrop, cast and episode stills - come from the
copy on disk alone while it plays, none fetched from image.tmdb.org
(`privacy.hold_pictures`, `picture_held`; `core/workers.LogoLoader`).
A person's name goes to it when their titles are asked for - a click in
the cast, or the Search page's People: there only once its chip is picked
(the row that offers it says TMDB is asked) are the words typed sent, the
newest winning, no adult entries asked for, nothing kept
(`TmdbClient.search_people`, `PosterResolver.find_people`).
A person's own film or show whose NFO file names its TMDB or IMDb id
(Local files, `core/nfo.py`) is asked for its poster by that id instead of
its words: the key and the id alone - `/movie/<id>`, `/tv/<id>`, or
`/find/<imdb id>` with `external_source=imdb_id` - and its words after only
when TMDB knows no poster by the id (`TmdbClient.poster_by_id`,
`poster_by_imdb`); nothing offline, nothing about a title that plays
privately by any name it goes by - its NFO's, its file's, its show's, the
folder it lies in - nor by the words it would be asked by: the names noted
as it begins to play (`ui/mw_privacy.note_titles`, `every_name`), one its
NFO gives it after it began added to that playback alone
(`privacy.more_titles`), each row's own checked before it is asked about
(`ui/mw_local_library._poster_names`). Nothing else an NFO names - its
pictures, a person - is ever fetched.
**Provider artwork, TMDB off**
(Settings → Posters & info: `services/coverart.OFF`) asks TMDB nothing at
all: no title search, no ids for Trakt or Simkl, no chart of the week, no
picture of the provider's moved onto image.tmdb.org. A picture the
provider's own list names on TMDB's server is still loaded from there -
the provider chose where it is.

*Why:* posters and details are what most people want from a list of
films; turning them off is one choice away, said where it is chosen.

### Podcasts: Apple learns what is searched, a feed's server what is opened

The box over Podcasts sends the words typed and the code of the country
whose store it searches - nothing else, no id - to Apple's podcast search
(`itunes.apple.com`), and with them this computer's address, as to any
service; only when the person searches (`providers/podcasts.search`). The
country is the one picked beside the box, else the system's as its locale
says it, and only a code of a store Apple has (`core/podcasts.STORES`,
`country_for`); where neither is one, none is sent and Apple answers from
its default store. The phone remote's search of it sends the same. The pictures of what it found come from
Apple's picture servers as the list shows them. A podcast opened is read
from its own feed's address and an episode played from the address the
feed names: those servers learn that this computer asked, and when - as a
web browser's would. Nothing is asked at start or by itself: a
subscription is read again only when it is opened.

Apple's answer and a feed on the internet are outsiders: an address they
name - a feed, an episode, a picture - is never this computer, a
link-local host or the home network, as written, and its name may not
resolve there for the app's own requests (`providers/podcasts.refusal`,
`core/dest_guard.note_outside`); the player takes an episode through the
bridge, which judges each redirect the same way. A picture kept with a
subscription is judged again every run (`picture`). A feed the person
**typed** is their own, as a source's server is: its name may lead home
(`note_own` - whoever runs that name's DNS can point it there, a GET the
feed's reader then fails to parse), and one typed at a home address may
name episodes and pictures at home; never this computer.

*Why:* a podcast is an RSS feed on somebody's server - there is no way to
read it without asking that server. The search is the one service in
between, asked only on purpose.

### ListenBrainz learns the music played, once it is turned on

Settings > Integrations' ListenBrainz switch is off by default. On, with
the person's user token, each song the player plays is told to their
account at `api.listenbrainz.org` (`providers/listenbrainz.py`): as it
starts (`playing_now`) and once it has played half its length or four
minutes, at least 30 seconds, counted only while it plays (a `single`
listen, with when it began). Each says the artist, the title, the album
where the song's tags name one, its length where it is known and that
dopeIPTV sent it (`metadata`) - and with them this computer's address, as
to any service. Only music with an artist and a title of its own - a
file's own tags, or the home server's row; never a title made of a file's
name, and never a channel, a film, an episode, a station, a podcast or an
audiobook (`what_plays`). Nothing for a playback that is private - asked of
that very playback as a listen is queued and again as it is sent
(`allowed`; `core/privacy.playback_private`) - and nothing while offline
mode is on; a song found private or offline once sends nothing more.

The token goes in the `Authorization` header alone, never in an address,
and is registered with the log's mask before any request carries it; it
is a login like Trakt's (`core/backup.LOGIN_SETTINGS`, `SIGN_INS`: in a
backup only with a password, said as a sign-in before a restore puts it
back; `core/site_out.account_logins`: never sent to dopeiptv.org; never
synced - `core/sync.SETTINGS_DENY_PREFIX`), and a profile's own
(`core/profiles.OWN_KEYS`). What comes back is read as from outside: at
most `ANSWER_MAX`, JSON held to safe_json's depth, two fields
(`read_validation`, `read_submission`; `tests/test_fuzz_listenbrainz.py`),
no redirect followed. A listen that fails is not tried again: what
ListenBrainz missed while it could not be reached stays missed.

*Why:* a listening history lives on its service; ListenBrainz is the open
one, run by the MetaBrainz Foundation, and takes no more than this.

### Subtitles from the sound: Hugging Face serves the model

"Make subtitles from the sound…" (the player's Subtitles menu while a file
of the person's own plays; Local files', Recordings' and Downloaded's menus
for a video) writes down what is said in a video file with whisper.cpp's
`whisper-cli`, on this computer (`core/whisper.py`, `ui/mw_whisper.py`).
Nothing of the file, its sound or its words leaves it: the app's own player
reads the file alone (`core/own_convert.py`, by its absolute path) into a 16 kHz WAV in a folder of this user's (0700, the file 0600, gone when
the run ends and swept at the next), whisper-cli reads that and writes an
.srt beside the video - never over a file there, else in the app's
subtitles cache, said where. Only a file of this computer by its absolute
path (`looks_local`, `is_local_file`); never an address, a share's `\\`
path or what plays privately (`privacy.playback_private`, asked as the entry
is offered and again as it starts); private viewing turned on stops a run.
Its programs get an argument list, each path the value of its option.

The speech model is downloaded once, only when the person said yes to its
size, never while offline mode is on: from `huggingface.co`, which answers
with a redirect to its storage (`*.hf.co`, e.g. `us.aws.cdn.hf.co`) -
https alone, each hop followed by hand and refused off those hosts
(`host_ok`, `_get`), through the app's guarded request path; only the app's
name and version with it. The file is written as `.part` (0600, `O_EXCL`,
`O_NOFOLLOW`) in the data folder's `whisper/` (0700), its bytes taken only
to the size the app names, and put in place only once that size and its
SHA-256 are the ones written in the app (`download_model`); else removed.
It is hashed again before every use (`model_ok`): one changed since is not
used, and removed. The model chosen (`whisper_model`) is this computer's:
never synced, never in a backup.

*What stays:* Hugging Face, and the CDN it sends the download to, see this
computer's address ask for that model file - that someone downloaded a
speech model, not what it is used for. A model whose file Hugging Face
itself replaced would not match its SHA-256 and is refused; a model that is
itself bad, the one the SHA-256 names, is not seen - it is read by
whisper.cpp as data, never run. whisper-cli is built from the pinned
commit (`packaging/whisper/build.sh`, the Flatpak's module), for every
processor (`GGML_NATIVE=OFF`, the CPU variants loaded at run time), with
no network code of its own (`WHISPER_CURL=OFF`); a whisper-cli on the PATH
is the system's, as ffmpeg is.

*Why:* subtitles where none can be found, in any language, made where the
film is; a model to download is how speech recognition works without a
service that hears the film.

### A private podcast feed's address can itself be a login

A feed for paying listeners - a supporter's feed, a members' one - is
usually opened by a token in its address's path, with no user name or
password beside it. The app cannot tell such an address from any other:
it is kept with the subscription (`core/podcasts.SUBS_KEY`) as every
feed's is. A backup made **without a password** leaves out the settings
that are logins and takes a `user:password@` or a login in a query out of
the addresses it keeps (`core/backup.without_logins`) - but it keeps the
subscriptions, and a token in a path with them. Whoever reads that file
can read the feed.

*What to do:* with a private feed among the subscriptions, give the backup
a password - it is then sealed whole. The subscriptions are never synced
and never sent to dopeiptv.org.

*Why:* nothing marks a path's token as one; leaving every subscription
out of a backup without a password would lose them for everyone who has
none.

### Schedules Direct's stored hash is as good as its password

Schedules Direct's API takes the SHA-1 of the account's password as the
password. The app keeps that hash instead of the password
(`providers/schedules_direct.HASH_KEY`), in the settings files as every
login (0600), masked in the log, never synced, left out of a backup
without a password, refused in anything sent to dopeiptv.org. But whoever
reads the hash can sign in to Schedules Direct's API with it, and an
unsalted SHA-1 of a weak password can be turned back into the password:
it is a login, and is treated as one - not a safer stand-in for it.

*Why:* their protocol's own; nothing stronger can be sent.

### What the in-app player opens itself

(Before 1.6.11: "The player and the recorder look names up themselves".)

The app's own requests are checked where they land (`core/dest_guard.py`).
FFmpeg and mpv fetch an HLS playlist's segments, its keys and the redirects
they meet themselves, so the app hands every stream it does not read itself
to the app's bridge (`core/net_bridge.py`):

* **The in-app player** - the docked player and each multiview cell, libmpv
  inside the app - for every http(s) stream of a source on the internet,
  Nerd on or off: its `http-proxy` is the bridge (`net_bridge.player_proxy`,
  set in `nerd.apply_stream` - an option of the core in the app's own
  process, no program's argument), put back to none for the next stream
  that needs none. On a Nerd route (own DNS, IP version, a pinned
  certificate) the route's own bridge, which guards the same way. A radio
  station is judged as what it is, no source's.
* **Every program the app starts on a stream** - the recorder, server
  mode's HLS copy - and the app's own player where it converts for a cast or
  an Apple TV, or reads a cast's archive and rewind buffer, reads an alias
  through it (`net_bridge.hand_over`); with no bridge it is not started.
* **What a playlist names in full.** A program reading an alias makes the
  TLS connection itself to every https host a playlist names in full - a
  segment, a key, a variant on a CDN - through a tunnel: the recorder's
  ffmpeg takes no TLS option for the alias it reads over plain http, and
  FFmpeg 6 checks no certificate by default. Since 1.7.4 the bridge reads
  every HLS playlist it hands on through an alias and puts each absolute
  http(s) address in it, and a redirect's `Location`, in a form it reads
  itself (`Bridge._host_alias`, `core/hls_rewrite.py`, read as FFmpeg's
  HLS reader reads it: a line ends at a newline, a carriage return or a
  NUL and is cut at FFmpeg's 4095 bytes; a tag's `URI=` attribute quoted
  or not, after a comma and blanks; a scheme-relative `//host/...`, which
  the client would resolve against the alias's plain http, on the real
  address's scheme - in a redirect's `Location` too; no regular expression, at most
  `PICK_MAX` read, one alias per host and `HOSTS_MAX` hosts a stream at once, one
  neither named nor read for ten minutes giving its place to a new one) -
  and every DASH manifest the same way (`core/dash_rewrite.py`, where
  FFmpeg's DASH reader takes an address: every BaseURL's text at any level
  and Location's, and the media, initialization, sourceURL and index of a
  segment's elements, names in any case and with any prefix; read by
  expat with no DTD and so no entity of its own, UTF-8 alone, bounded in
  size, depth and elements, each value put back escaped where it was,
  every other byte the server's own): the
  bridge makes that connection, judged where it lands (`Policy`), with
  that host's own trust - the pin, the authorities as the player would
  check them, or unchecked where the player would not check either; to
  another host than the stream's own - however deep a playlist names it,
  through another host's alias or the stream's own (`Alias.home`) - only
  the source's headers that open nothing (`SAFE_HEADERS`). And it fails closed: a bridge handed to a
  program that checks no certificate itself - the recorder's ffmpeg, a
  cast's converter, server mode's copy (`hand_over`, `guard_for`'s
  *sealed*) - refuses a tunnel to any https host whose certificate is to
  be checked (`_sealed_tunnel`), so an address the rewrite did not put in
  its form - in a compressed or too large manifest, an MPD in another
  encoding or past a bound, an attribute FFmpeg reads that it does not
  know of, past `HOSTS_MAX` - is refused, never fetched unchecked; a home server or a
  source let play unchecked is tunnelled to as before. The player's own
  bridge tunnels as before: mpv checks every tunnel's certificate itself.
  A stream that played only because a segment's certificate went
  unchecked now fails there.
* **A playlist a stream answers with.** A channel's address may answer with
  an M3U or PLS list, and mpv expands it and opens its entries itself - over
  rtsp, rtmp, mmsh, srt and whatever else it calls safe for a list from the
  network, none of which goes through the bridge (an `mmsh://` entry is a
  plain GET to any host and port). Since 1.7.4 every core has a hook on
  mpv's `on_load` (`media/open_guard.py`, run before every script's, mpv's
  ytdl hook among them): the file the app loaded passes - on a libmpv
  older than 0.36, without `playlist-path`, told by the address the player
  said it loads, the rewind buffer's next run on its server here among
  them (`open_guard.again`) - and an entry of an
  expanded list is judged by `stream_address.refusal` where that list is - a
  list file on this computer as the person's own, a source's stream at its
  source's level (on the internet: no host of this computer, link-local, or
  the home network unless its `home_addresses` says so), any other by its
  own address. A refused entry fails to load, said once per reason. The
  recorder's mpv reads no list itself (`--demuxer=lavf`: FFmpeg's HLS reader
  takes http(s) segments alone, through the bridge).

Every connection FFmpeg or mpv makes there - each segment, key and
redirect hop - is judged by its host as written and on its socket before a
byte is sent (`Policy`), so a public name whose DNS answer is 127.0.0.1, a
redirect there, or a playlist whose segments or key are on this computer,
a link-local host or - for a source on the internet - the home network,
gets a 502 and nothing is sent. Nerd's proxy, where it takes streams, is
chained behind the bridge (an http proxy: `upstream`; with a socks or
an https one, which no bridge can go through, nothing is opened or recorded
at all, `cannot_take`), and without one the
environment's `http_proxy` as FFmpeg itself takes it (`system_proxy`): the
way out stays the person's. A connection the client has left is closed at
once, so a stalled provider's is not held against the account's one
connection (`pipe`). The app's own player reads no `no_proxy` of the
environment: with a proxy set every connection it makes goes through it,
so no host named there is reached past the bridge. A client that keeps its connection to the bridge and
asks again on it (FFmpeg does, for an HLS stream) has each request read on
its own - its key checked, judged and sent on a connection of its own -
and nothing it sends past a request goes on as it came (`relay`): before
1.7.4 only the first was read, and the next went to the server whole, the
bridge's key and an alias's token in it. With no bridge to be had the
player plays as before and says so once in the log - never no playback.

*What is left:*

- **A source of the home network, a playlist file, this computer's own
  servers.** Their streams in the player go out as before, judged by the
  address as written (`core/stream_address.host_refusal`); a home source is
  the person's own network, and its programs' aliases are judged by
  `dest_guard`'s rule (a name an internet source named never at home).
  The rewind buffer's own server and AceStream's engine on this computer
  are not bridged at all.
- **A TV that fetches the stream itself.** A Chromecast on a direct cast, a
  DLNA TV, a Kodi and an Apple TV given the original address open what it
  names on their own; that is outside the app
  ([A cast hands the TV the stream address](#a-cast-hands-the-tv-the-stream-address)).
- **A web page through yt-dlp.** The person's own web streams (YouTube,
  Twitch and the like) are left out (`apply_stream`'s *guard*): yt-dlp is
  a program of its own that opens the page and resolves it itself, which
  the bridge does not see, and an address the person typed is no
  provider's; what it resolves to - and the list it makes of a page - is
  played as it always was. mpv's ytdl hook takes nothing else: the address
  the app gives such a page (`ytdl://`) alone, never - as libmpv's default
  had it - any http(s) address that fails to load (its "full hook",
  shut by `video_surface.YTDL_OWN_ONLY` since 1.7.4: a provider's channel
  that answered with no stream had yt-dlp fetch it, past the bridge). An
  address the person opened by hand (Open address, `--play`, a link they
  let play, a saved address) that does not load is tried once more as
  such a page (`EmbeddedPlayer.ytdl_next`, armed by
  `main_window._ytdl_arm`) - their own word, as before; never a source's
  address, a list's entry, or an address a program asks for through the
  remote API. A source's own `ytdl://` is refused where it is handed out
  (`stream_address`), and in a list a stream answers with by the open
  guard, before the hook runs.
- **A libmpv older than 0.36** has no `playlist-path`: the open guard tells
  the app's own file from a list's entries by the address the player said
  it loads. A python-mpv or libmpv without hooks gets none, said once in
  the log, and a list's entries open as they did before.
- **Through Nerd's proxy** only the address as written is judged - the
  proxy connects. On such a stream the player goes through the guard's
  bridge, not a route's, so a pinned certificate is not checked there.
- **A window of its own** is the app itself in another process, with the
  same player and the same bridge.
- **On Windows** an environment's names are one whatever their case, so
  `no_proxy` cannot be kept from FFmpeg alone: there libmpv still connects
  past the bridge to every host `no_proxy` (or `NO_PROXY`) names - said
  once in the log at start.
- **What it costs.** Every such stream is copied through the app's process,
  and a plain http request through the bridge is a connection of its own
  (`Connection: close`, so each is looked up for its own host): an HLS
  segment over plain http opens a new connection where it might have
  reused one.
- **A public name of the stream's own server** that the home's DNS answers
  with a home address is let in (split-horizon DNS for one's own server),
  and so are the person's own names and `.plex.direct` (`Policy.entry`,
  `dest_guard.note_own`).

*Why:* the libraries resolve and connect inside themselves; the app cannot
see their sockets, only what they ask a proxy for - so the proxy is the
app's, and every stream from the internet goes through it, at the cost of
a copy of each through the app's process.

### Server mode records unattended

`dopeiptv --server` records what is scheduled while no window runs
(`services/server_recorder.py`): at a recording's time it opens a
connection to the provider by itself - the one the person scheduled, with
the source's own route, user agent and certificate check as the window's
recording has them. It counts it with the channels it streams to devices
and the window's own connections, and never goes over the account's limit
by its own count: the recording waits, said in the log, and fails at its
stop time when no room came (`NO_ROOM`); a channel nobody watches gives way,
a device watching never does. What it cannot see is a window on another
computer, or another app on the account - what a provider says is in use is
not counted, it is too often wrong: a recording it opens then can be one too
many, as one the window opens beside another device's. It sends nothing anywhere new: the
provider's own address and the guide's, as the window would.

Each job is recorded by one recorder (`core/rec_claims.py`): on one
computer the claim is the system's lock, held by the recorder's process and
gone with it, so two never record a job and a crashed one's is taken over.
Two computers that share a settings folder over the network may not share
the lock; a claim of another computer stands as long as its recorder
touches it (`STALE_S`, 90 s). Two recorders that come to one job within the
same moment through a share that keeps no locks could both take it; a
recorder that loses the share for longer than that has its claim taken
over while it still records. Any program running as the person can write
the claims - stop a recording, or keep the server from one - as it can
change the settings.

*Why:* the claim needs no server of its own and works wherever the
settings do.

### A server without a window takes what sync brings by itself

`dopeiptv --server` with a sync code (`dopeiptv --pair`,
`services/server_sync.py`) syncs at its start and every half hour, and puts
in place what another computer of the household changed - its sources, their
logins among them, and the household's settings - without asking, as the
window does; whoever holds the sync code can therefore change the server's
sources. What would send a source's streams elsewhere - its proxy, headers,
address rewrite, a trusted certificate and the rest of
`backup.RISKY_SOURCE` - is held back as in the window (`sync.hold_back`), and
a server cannot ask: those settings wait, unused, logged by which settings
they are and never by their values, counted on its page; `--pair` and
`--sync-review` show them and take them only with a typed yes - Keep mine,
the default, never sends a setting the server has none of its own of as a
removal (`sync.keep_own`). A `--sync-review` answer written while a round of
the running server is under way can be written over by that round; it is
asked again then. A copy last saved more than a month ago is not taken by a
server that joins again after a restore - it cannot ask whether to - until
another computer has synced since. It never syncs a profile's own settings
(`Context.household`), never while the app's window runs on the same
computer, offline or in standby, and never from a modified build.

*Why:* a server in a cupboard or a container has nobody at it; the
connection settings are the ones worth most to whoever holds the code, and
they are the ones it leaves to a person.

### The server can start with the computer

Settings > Nerd > Remote and automation > Start with the computer
(`core/server_autostart.py`, `ui/nerd_autostart.py`; off by default) writes
the system's own entry that starts `dopeiptv --server` - a systemd user
unit, a LaunchAgent, the user's Run key -, so the server runs, opens
connections to the provider and records with no window and nobody at the
computer, as `dopeiptv --server` does when started by hand. The entry is in
the person's own folders and registry: any program running as the person can
change it to start something else, as it can change the person's shell
profile or desktop autostart, and the app does not watch it afterwards - it
reads it again only when Settings shows the switch, and then touches it
only while it is still dopeIPTV's own (and says so when it starts another
copy than this one, or nothing, or when systemd would run more than the
server with it: a line added to the unit or a folder beside it that adds to
it - turning it on writes the unit again, and what is in that folder is the
person's to remove; while systemd still starts it so, the switch shows on and
says so, so turning it off removes dopeIPTV's unit). Drop-ins in the administrator's folders
(`/etc/systemd/user`) and the runtime's are not looked at: whoever can
write those can change every user's units. Where the user's systemd lingers the
server starts before anyone logs in, and the line under the switch says so;
it starts again 30 seconds after a crash, never after its own refusal (exit
2: a settings file not private, its port in use) nor after a clean end.
Turning it off removes the entry and leaves a server it started running -
said on the line - until it stops or the computer restarts. Windows' access
lists on the program's folder are not looked at, only the POSIX modes
elsewhere; an installed copy in Program Files is the administrators' to
change. For a checkout the whole package is walked - every entry counted, any
link in it refused -, but not the Python it
runs under beyond its own file, nor the site-packages it imports from - a
virtual environment's too -, and for an installed `dopeiptv` command not
the interpreter its script names: whoever can change those can change
what the server runs, entry or not. Reset all turns it off - the entry
removed, or in the Flatpak the desktop asked while the answer it last gave
is still known (read on the window's thread; ten seconds for its answer, an
answer not heard said so) -, and what did not go is said in its last words;
it never stops the reset, nor holds the app's exit more than two seconds.

In the Flatpak nothing of the host's is written: the desktop's Background
portal (`services/background_portal.py`, `org.freedesktop.portal.Background`
on the session bus) is asked with `autostart`, the command
`["dopeiptv", "--server"]`, `dbus-activatable` false, a reason in words and
a random handle token - nothing secret, nothing over the network. The
desktop may ask the person; what it answers is read as from outside
(`read_response`, fuzzed), a no or a closed question said and the switch put
back. The request runs on a thread of its own and never holds the app's
exit, and an answer the bus would not let it listen for is never waited
for: refused before the call, FAILED at once and nothing asked; refused at
the path an older portal hands back, which is known only once the call was
made, UNKNOWN - the desktop was asked and may do it -, as is no answer
within the wait. Then the switch keeps what was known before and the line
sends the person to the desktop's own settings for background apps; a yes
asked for and not heard is kept as such ("unknown", shown off), so Reset all
asks the desktop to stop it as it does after a yes. What the portal last said is kept in `nerd_server_autostart`, this
computer's alone: never synced (`core/sync.py`'s `SETTINGS_DENY` by name) nor
in a backup (`core/backup.py`'s `_LEFT_OUT`), each with a test; nor is the
entry itself among the settings, so neither another computer nor a backup
can start a server here.

*Why:* a server in a cupboard has to come back after a power cut; the
system's own way to start a program at login or boot is the one the person
can see and undo outside the app (`systemctl --user status
dopeiptv-server`, `launchctl list`, Task Manager's Startup apps). Without
systemd it is not offered: a desktop autostart file would start only with a
desktop session and restart nothing.

### Downloaded films and episodes are files on the disk

A film or an episode downloaded to watch without the network
(`core/downloads.py`) is a file in the downloads folder - by default one
of the app's own in the person's videos folder - with a sidecar beside it
(`<file>.dl.json`) and its poster as a picture file. The sidecar holds
what offline mode needs and nothing else: the kind, the source's id and
the name the person gave the source, the stream id and the playback key,
the title, year, plot, length and category, the poster's file name, and
for an episode its series (id, title, plot, category, poster's file name),
season, number and title. It never holds an address, a login, a token or
an account; a text that came with an address in it is kept without the
address (`clean_meta`), and a source's name that holds a login - one an
older release made of an address with "user:password@" in it, which the
start now renames to the host and port (`PlaylistStore.rename_login_names`)
- is left out whole. The queue of what is still to download is in the
settings file (0600) - the poster's address too, never the stream's: that
is asked of the source's client when a download starts.

The files take the folder modes the system gives, as recordings do: where
the folder lets another account in, it can see what was downloaded, by
its file names alone. Nothing downloads while viewing privately (a running
download waits), the downloads are never synced and never in a backup, and
Delete download removes the file, its sidecar and its poster.

A file of the paired home server's library downloads the same way, kept
by the server's id and the file's library id; its bytes are asked of the
server over the pinned key with the device's token in the `Authorization`
header alone (`core/server_download.py`) - never in an address, the queue,
the sidecar or the log. Only the server paired here, while the pairing may
watch and is not a child's; the server's 401, 403, 404 or 410 ends the
download, and the server ends a read itself once the device is revoked,
its token replaced or the file no longer shared with it
(`services/server_library.still_yours`), so a download of hours never
outlives the pairing that allowed it. The server hands only a file by its
library id, inside a shared folder, never through a link - a device never
names a path.

*Why:* a download is a file the person keeps, like a recording, and the
person chooses its folder. An HLS film cannot be carried on where it was
cut: a pause or a cut starts it again.

### Offline mode keeps the app off the internet - not the system

While offline mode is on (`core/offline.py`) the app's own requests, the
connections the bridge opens for the programs it starts, webhooks, MQTT,
Test connection and Nerd's checks go only to this computer, a link-local
host, the home network or a multicast group: judged by the host as
written in any spelling and again on the socket, before a byte is sent; a
public name is refused without being looked up, unless the person gave it
(a source's own server), which is then judged by every address it
resolves to (`tests/test_security_rules.py` holds every way out, and every
program the app starts). What a program opens itself is judged before it
starts: a web page before yt-dlp is looked for or run, an external mpv or
VLC by the address it is handed, a stream's address with every address
written inside it (mpv's ytdl://, lavf://, edl://, FFmpeg's concat:), and
a playlist or a stream's manifest on this computer - known by its name or
its first bytes, read at most 1 MiB - by the addresses it names; one that
names another list on this computer, is longer than that or spells an
address in XML's character references is refused, as it cannot be judged.
The sidecar
now keeps a category's own name too (a kids profile's lists judge it
offline), and a series' known episodes are kept in the app's cache - id,
season, number and title - for a series' page offline, never while
viewing privately.

Not covered: a home name (one without a dot, or with a home ending) is
looked up by the system's resolver, which may ask a DNS server outside;
what the system, the desktop or another program sends is theirs; a
Chromecast or a TV cast to fetches what it plays itself; a stream at home
whose own playlist names the internet (an HLS list a server at home hands
out) is fetched by the player as it names it; and detection is the
system's word (Qt's QNetworkInformation) - offline mode by itself starts
only once the system says there is no network (its "limited" or "No
Internet" alone, which a DNS blocker or a VPN can make it say with the
internet working, is no reason: a login that fails for want of a network
is), so in the seconds before it the app may still try, and it never
stops what plays: while something plays from the internet it waits, and
that stream's connections go on until it ends. Offline mode turned on by
hand stops it at once.

### Logins are in the settings files, not a keyring

Every login and token is in Qt's settings, as plain text, in files only
this user can read (`core/settings_files.py`: 0600 in a 0700 folder on
Linux and macOS; on Windows the registry and the user's own profile). A
program that runs as the person can read them, and so can anyone with the
person's account or a copy of the disk. Where a drive keeps no permissions
(FAT, some shares) the window asks before it goes on - close, the default,
or go on with that file, remembered by its hash - and server mode without a
window does not start until `--settings-not-private` says so once.

*Why:* a program running as the person can, on most desktops, also ask an
unlocked keyring; no keyring library is a dependency today, and keyrings
differ on every desktop and are missing on some. Kept as it is: the
maintainer's decision.

### Programs started by the app show their arguments

On Linux, by default, every account on the computer can read another's
program arguments (`ps`, `/proc/<pid>/cmdline`), and an Xtream address
carries the login. No program the app starts on a stream - a recorder, a
cast's converter, an external player - is given a provider's address, Nerd's
proxy or a header that may hold a token as an argument:

* **A recording over its own connection** is read by the app itself - the
  rewind buffer's way in, with its reconnects, its route and its check of
  where it lands (`core/dvr_ingest.Ingest`) - and handed to ffmpeg or mpv
  on their standard input (`core/recording.Feed`, `piped`): the recorder's
  command line has `-i pipe:0` and `-protocol_whitelist pipe`, no address,
  and ffmpeg may open no network protocol at all.
* **What `dopeiptv --server` records** (`services/server_recorder.py`) is
  recorded as the window records it: an http(s) channel is read by the
  app into a buffer session of the server's own (`SharedRecording`) and
  written by it - no program at all, no address anywhere but the app's
  memory - and every other address goes through `RecordingManager` as
  below.
* **An HLS playlist**, which the recorder must fetch itself segment by
  segment, and a stream whose certificate the app cannot check while the
  player would play it unchecked (`Feed.classic`), are read through the
  app's bridge under an alias (`net_bridge.Bridge.alias`): an address such
  as `http://<192-bit token>.stream.invalid/~/~/~/~.m3u8`, which names
  neither the host, the folders, the login nor the query, resolves nowhere
  and works through the bridge alone. A request to it is mapped back by
  position, so a playlist's relative addresses resolve as against the real
  one (`real_target`); the bridge sends the source's login and makes the
  TLS connection with the stream's own check. ffmpeg reads only what that
  needs (`player_exec.BRIDGED_PROTOCOLS`); the alias is forgotten as the
  recording ends; with no bridge there is no recording (`NO_BRIDGE`).
* **A cast's converter and look** (`providers/cast_bridge.py`), the
  **readers of a cast's archive and rewind buffer** (`providers/cast_feed.py`
  - the buffer's own token in its address kept out too), **the Apple TV's
  converter and probe** (`providers/airplay_bridge.py`) and **an HLS film's
  download** (`core/restream.ffmpeg_opener`) read an alias the
  same way (`net_bridge.hand_over`): the options are still chosen by the
  real address (live or an archive window); the casts' run in the app's own
  player, no program with arguments, server mode's ffmpeg reads
  `BRIDGED_PROTOCOLS` alone; the alias is forgotten as the run ends, and
  with no bridge nothing is started - the cast says so
  (`cast_err_no_bridge`).
* **Server mode's copy of an HLS or ClearKey channel** (`core/own_stream.py`)
  is read by the app's own player through the bridge in the same way, in the
  app's process: no command line at all. With no bridge the channel is not
  copied (`restream.NO_PRIVATE_WAY`).
* **The bridge's address and key** are in the program's environment,
  which only the same user can read (`net_bridge.child_env`), never in its
  arguments.
* **Nerd's proxy** is the bridge's to go through (`stream_proxy`,
  `upstream`), never `-http_proxy`; **Nerd's headers** are the bridge's to
  add to every request it reads - one to the alias and any plain http one;
  to another host than the stream's own, an alias's or a plain one, only
  those that open nothing (`Alias.foreign`, `_headers_to`) -
  and only those that open nothing (`net_bridge.SAFE_HEADERS`: Referer,
  Origin, Accept... - a value with a login in it never) are ffmpeg's
  `-headers` (`split_headers`). `tests/test_security_rules.py` fails on a
  `-http_proxy` or an unsplit `-headers` anywhere in the app.
* **Every other network address but a multicast group's** - rtsp, rtmp,
  srt and the rest, with a login the app sees (`player_exec.carries_login`)
  or not, since a token may stand in an address's path or under a query
  word of its own (`player_exec.handed_privately`) - is put in a 0600 file:
  the recorder's concat list (its input's options in it from ffmpeg 5) or
  mpv playlist (`recording.concat_list`, `player_exec.private_file`), or
  the list of a program handed it by `hand_over` (`player_exec.private_list`, read as `ffmpeg_protocols` says, gone with
  the run, `net_bridge.Handoff.listed`). With none to be made nothing is
  started (`NO_PRIVATE_FILE`, `cast_err_no_bridge`). A multicast group
  (udp, rtp: an address and a port) with no login stays an argument, and so
  do two more: a SAT>IP tuning, which holds the tuning and nothing else,
  and, for the recorder, an address an ffmpeg older than 5 would read
  without its options.
* **A window of its own** (`media/players.launch_window`) gets everything -
  address, title, headers, keys, the source's options - through its
  standard input (`core/window_handoff.py`): nothing on the command line,
  in the environment or in a file, and what may be a login is masked in
  that process's log. Of the settings it gets those the player reads. The
  channels or episodes it can step to come the same way. What it writes back
  is a note of its own (`core/window_notes.py`, 0600 in a 0700 folder):
  seconds, track numbers and a number the app chose, never a title or an
  address, and nothing for private viewing. Its rewind buffer is a folder of
  its own process (0700, files 0600), gone as it closes; after a crash the
  app, or its next start, removes it (`core/dvr_store.WINDOW_MARK`).

*What stays:* a header that may hold a token does not reach an https host
other than the stream's own server - a segment on a CDN of its own, which
the bridge only tunnels - from a program the app starts: it would have to
be an argument (FFmpeg's `-/opt <file>` reads only its own options' values
from a file, not an input's, so there is no private way to hand it over);
the log says once which headers were left out of such hops, by name. The
in-app player, which takes no arguments, still sends them everywhere it
did. yt-dlp is given the page it opens. A SAT>IP tuning, a multicast
group, and for the recorder an address an ffmpeg older than 5 would read
without its options, go as an argument (above). A local file's title stands
beside its path, which is there anyway. An alias's token is in the program's arguments: it is
of no use without the bridge's key. A playlist that names an absolute path
whose folder is itself "~" is read under the real folder at that place
(`real_target`'s one difference from the real address). The docked player and multiview are
libmpv inside the app, not a program of their own.

### What the cache holds keeps the system's file modes, in a folder of this user's

The cache folder is narrowed to this user (0700) at every start, the
window's and `--server`'s - only a folder of the app's own (its name says
dopeiptv), this user's and no link (`core/source_files.private_cache`);
one that is not is left as it is, and said in the log. What in it holds a
provider's login is written this user's alone, 0600, never through a link
(`core/source_files.write_private`): a source's lists as they came and
the links a portal knows - they name its MAC or a play token - and a
playlist's map of its channels' addresses (`providers/client._save_list`,
`core/m3u_ids.save_map`). The rest - pictures, guides, the rewind buffer
kept on disk, a cast's working files - keeps the modes the system gives,
inside that folder (`core/dvr_store.py` makes its own 0700); the logs are
0600 in a 0700 folder (`core/log.py`). Where the cache folder is not the
app's own and the home folder lets another account in, it can read them.
A file written before this keeps its old mode until it is written again;
the folder shuts it. The log is scrubbed of logins and
tokens (`core/log.py`), keeps a private playback's titles out
(`privacy.for_log`), and a private channel's rewind buffer is deleted when
it is left. A channel private from its start keeps its buffer only in
memory out of a disk's reach, or has none
([below](#private-viewing-writes-nothing-to-a-disk)). What runs as the
same user can still read a buffer while it is being written, as it can
read the screen.

*Why:* on most current systems a home folder is closed to other accounts.
Open work.

### Private viewing writes nothing to a disk

What the app makes of a private playback - the rewind buffer, a cast's
converted stream (its HLS segments and the spool a pause is kept in, the
Chromecast's and the Apple TV's converter alike), a subtitle fetched for
it - goes only to a folder in memory that swap cannot carry to a disk, or
is not made at all (`core/memory_safe.py`):

- **In memory, for real.** Linux's `$XDG_RUNTIME_DIR` when it is this
  user's own (0700, theirs) and a tmpfs by the mount table
  (`private_base`), and a folder there made and checked itself - not a
  link, this user's own, 0700, in memory where it really is (`own_folder`,
  `stays_in_memory`; a link under the runtime folder to a disk, or a disk
  mounted there, is found).
- **Out of swap's reach.** A tmpfs's pages can be swapped out, so it
  counts only when what swap keeps cannot be read from a disk afterwards
  (`swap_safe`): no swap, every swap area zram without a backing device (one
  whose backing cannot be read does not count) or
  dm-crypt - directly, or under LVM or another mapping whose every part is
  one - a swap file on such a device; or the tmpfs mounted `noswap`, or
  ramfs. Swap on a plain partition, a swap file on a plain disk, a system
  that cannot be asked: not memory, said once in the log.
- **Else nothing.** A private channel then plays with no rewind buffer of
  the app's (`dvr_pool.NoPrivateBuffer`: no connection opened for the try,
  the player opens the provider's address), mpv's own rewind is in its
  memory for every stream (`cache-on-disk` no), a cast
  that needs converting is refused with the reason (`cast_err_private_memory`
  - the converter of the stream before goes first), a subtitle reaches mpv
  as bytes in its address (`hex://`), no file. A copy of a subtitle without
  stray right-to-left marks is not made. A subtitle search opened while
  what plays is private asks nothing as it opens: the words in its box -
  the title playing, filled in - go to OpenSubtitles only when the person
  presses Search, and on each search after (`ui/subtitle_search.py`,
  `subs_private_ask`): what the person asks for right then goes (rule 3).
  Otherwise it searches at once, as it always did.
- **Turned on midway.** Private viewing turned on while a channel plays
  from a buffer on the disk - the app's or mpv's - opens it again, in
  memory or with none, and the disk buffer goes (`private_reopen_needed`,
  `DvrPool.on_disk_private`). A cast's converter does not wait for the
  window: each run - a cast, a seek, a recast, the watchdog's reconnect,
  each a run of its own - is watched once a second by a thread of its own,
  and one whose work is on the disk stops within a second of private
  viewing beginning, its files gone - what it wrote in that second was on
  the disk for that second (`cast_bridge._watch`, `airplay_bridge._watch`,
  `private_stopped`). The window then sends the cast again under the same
  rule (`_cast_private_on`); a send still on its way is looked at again
  as soon as it is done (`_cast_send`'s `_private_check`). A disk buffer a
  recording or a cast reads goes on: what it writes is written for them,
  and a second connection is not opened beside it. As the last of them
  lets go, the channel is opened again as when private viewing is turned
  on - nothing more is written there for the private playback alone
  (`dvr_pool.on_private_disk`, the player's `private_on_disk`).
- **Within its room.** A private cast's work - a channel's segments, a
  film's, the archive's or the rewind buffer's pieces, the spool a pause
  is kept in - is measured once a second while it runs, and past its room
  (`private_cap`: Settings' cap, `PRIVATE_CAP`, half of what is free in
  memory) the converter stops and the cast says so (`folder_bytes`): a
  budget looked at once a second, not a ceiling no byte can pass - a
  second's worth of a stream more at the most, never one on the disk.
- **A recording asks.** A recording of what plays, or one set from the
  guide, while viewing privately is a file kept in Recordings with its
  name: asked first, Cancel the default - on the phone and in TV mode as
  their own question (`_rec_private_ok`).
- **The crash file.** While something plays, the file a crash outside
  Python is told from at the next start (0600 in a 0700 folder) holds a
  few technical words of it - its kind, how it comes to the player, its
  formats and decoding - never its name or address (`core/crash_note.py`,
  `ui/mw_crash_note.py`); while what plays is private it holds none, and
  the next start empties it.
- **A crash.** What a run that ended without tidying left in memory is
  swept at the next start (`memory_safe.sweep`: entries named by their
  process, only one that has ended); a reboot empties it anyway.

macOS and Windows have no such folder for the app: there a private channel
has no rewind buffer and a private cast is not converted. Their swap is
encrypted by the system (macOS always; Windows with BitLocker), but the
app does not count on it.

*What is left.* The player's own memory - mpv's demuxer cache, the decoded
picture - is the process's memory, which the system may swap like any
other; that is protected only as the system's swap is. A hibernation image
or a crash dump the system writes is the same. A media server the person
watches from (Jellyfin, Emby, Plex) is told, as private viewing begins,
that what played before has stopped and where it got to, as Stop would
tell it (`ui/mw_media._ms_leave`); nothing of what then plays privately.

### Any program on the session bus can drive the app

On Linux the app's media session (MPRIS, `services/mpris.py`) answers
every program on the person's session bus: it can pause, play, seek, skip
channels and quit the app (`Quit`, as the window's close). `OpenUri` does
nothing, and no address with a login is said on the bus.

*Why:* the session bus is the person's own; the desktop's media controls,
the media keys and KDE Connect need these. It can be turned off under
Settings > General.

### A PIN can be short

A profile's PIN is 4 to 12 digits (since 1.6.11; it was 4 to 8) and the
parental lock's at least 4 characters - 12 digits or a passphrase too
(`core/profiles.valid_pin`, `PIN_LONGEST`, `ParentalControl.SHORTEST`);
where either is set the app says six digits or more are much harder to
guess. Four digits are 10 000 PINs. They are kept by PBKDF2 with 600 000 rounds and a
salt each, and after two wrong tries each further one waits, 5 s growing to
a minute (`core/pins.py`) - one count, kept in the settings, for a PIN asked
in the window, in TV mode, and over the phone remote, the remote API and
Home Assistant alike (`ui/mw_profiles._profile_switch_remote`): a restart
does not start it over, and a right PIN forgets only its own wrong tries.
A copy of the settings file - a backup - is slow
to try, not hard, and whoever can change the file can take the PIN out of
it.

*Why:* a PIN keeps a family member out, not someone with the computer
(`core/pins.py` says so); a remote types digits, so a longer PIN is the
person's choice, not a rule - and an old PIN of four goes on working.

### A kids profile holds only with a grown-up's PIN

A kids profile plays only what its lists show - never a file on this
computer, a recording, an address opened by hand, or a row of a category
the source does not list - however it is asked (`_start_playback`'s one
door, `ui/mw_profiles._kids_may_play`; since 1.7.4 every external player
the app starts asks it too, with the kind it plays - the lists' Open
externally, a recording, a file, a station, Mine's titles, a series page's
episodes, a web page, before yt-dlp's offer -, held by
tests/test_kids_external.py), and is left for a grown-up's
profile and opens Settings only with a grown-up's PIN. A new one made
on this computer requires a grown-up's PIN. A kids profile added by sync
starts with no approved categories and waits for a grown-up to edit and
save it here before it can be selected on the desktop or its remote.
PINs, the list of approved categories and this setup step are local
(`core/profiles.ProfileStore.merge_public`, `ui/mw_profiles`,
`ui/profiles_ui`, tests/test_kids_allowed.py). Existing profiles keep
their local choices. A profile made before 1.6.9, in a household
with no grown-up's PIN, is left freely so nobody is locked in, until a
grown-up sets one. A provider that files a channel for adults under an
ordinary category, unmarked, is not seen - unless the kids profile sees
**only what a grown-up allows** (since 1.6.11, off by default, its window
behind a grown-up's PIN as the rest: `core/profiles.only_allowed`,
`allowed_for`, `ui/profiles_ui.AllowedPicker`): then only the categories a
grown-up ticked for each source are shown or played, and nothing else -
no other category, no radio. Rows and categories go through one rule
(`ui/mw_profiles.KidsFilter`, its `category_ok`): the lists, the category
column and its search, the favourites, Mine, History and Continue, the
guide, the phone remote's lists and sections, the remote API, Home
Assistant, multiview, the command palette and TV mode; the search across
sources takes each source's own (`services/search_sources.Plan.allowed`,
`core/search_all.visible`, which since 1.6.11 also leaves out what a kids
profile's lists leave out - a row of no category, or of one the source
does not list). A channel of another source - Every source's, the Search
page's, failover's - is played for a kids profile only when that source's
own lists, read for this profile, hold it: its hidden and locked
categories, the kids rules and what a grown-up allows, as its own lists
would show it (the door, `_kids_may_play`'s *key*,
`ui/mw_every_source._other_source_listed`); while they have not been read,
none is. Server mode is the household's, never a profile's.

*Why:* without the mode the app knows a category by its name and a row by
what the provider says of it; with it, by a grown-up's choice.

### A backup's password is as strong as the password

A backup without a password leaves the logins out (above); it is made
only after a warning that says so, Cancel the default
(`ui/mw_settings._backup_save`). With one - at least `PASSWORD_MIN` (10)
characters - a copy of the file can be tried offline as fast as PBKDF2's
600 000 rounds allow: a common password falls
([A backup's password](#a-backups-password)).

*Why:* a memory-hard function is not in the standard library, and the app
does not judge a password beyond its length. A password is the person's
choice, not the default: one forgotten is a backup that cannot be put back
(the maintainer's decision).

### The sync code is the whole key

One code gives its slot, the slot's credential and the key: whoever has it
reads and writes what syncs. Since 1.6.9, Settings > Sync makes a new code
(`_sync_new_code`): the copy under the old one is deleted at the site, and
the other computers join again with the new one.

*Why:* nothing else ties the computers together - no account. A code that
may have been seen is replaced, not guarded.

### A pair code guards the sync code with 50 bits for ten minutes

Add another computer (`core/sync_pair.py`) shows a code of ten characters
from a 31-character alphabet, about 50 bits. The computer that syncs seals
its sync code with a key from that short code (PBKDF2-HMAC-SHA256 in
600 000 rounds, then HKDF, ChaCha20-Poly1305) and hands the sealed package
to dopeiptv.org under a slot from the same code; the new computer takes it
once with the code's credential. The site keeps it in its memory alone,
gives it once and forgets it after ten minutes - asked for or not, within
a minute of them (`donate/sync_pair.py`, swept by `donate.py`'s loop). A
package taken when the answer then never reaches the other computer is
gone all the same: a new code is made. Anyone may hand packages over, so
the site keeps a number at once and per address a day (10 000, 30): one
who fills it from many addresses makes new short codes wait - the long
code works as ever.
While it waits, the sync code in it is guarded by the short code's 50 bits
and the stretching - not by its own 256 bits. A site that broke its word
and kept the package could try codes against it - against the slot alone,
which a guess's own slot is checked against, then open the package with
the code found: each try costs 600 000
rounds of PBKDF2 - on the order of a thousand years of one of today's
graphics cards for one package, a year for a thousand of them - but it is a
cost one can pay, where against the sync code itself there is none. Whoever sees the short
code within those ten minutes can join, as whoever sees the sync code can at
any time.

*Why:* the sync code is 52 characters to copy by hand. The short code is
for the moment the person sits between two computers; the long one stays
for those who prefer it, and New code replaces both.

### Home means any private address

The phone remote, and the remote API and server mode on the home network,
let in any private, link-local or ULA address - every part of a network
split in VLANs (`home_net.is_home_client`). On a shared network - an
office, a hotel, a guest Wi-Fi - that is everyone on it. The token still
holds.

*Why:* a home split in VLANs has its phones on another part than its
computer, and an address cannot tell a home from an office. Narrowing the
phone remote and the remote API to this computer's own networks (as server
mode's tuner is: `home_net.LocalNetworks`, the one place that takes no
token) would shut out every phone and Home Assistant on another part of the
network until the person listed it under Nerd, a feature the remote is not.
Every request still needs the token or the phone's signature, a few wrong
tries lock the address out, and a request from a public address is refused
before anything is read.

### Cast to this computer trusts a device's name and address

A device let in for good ("Always allow this device") is known by the
address it asks from and the name its request gives (`cast_receiver.Device`):
another device on the home network that takes that address and says that
name casts without the question. What it can do then is play a stream's
address in the player - never a file of this computer or this computer
itself - and pause, seek or stop that cast. There is no eventing (GENA):
devices ask the state again.

*Why:* a "Play to" sends no token and no key the app could check, and a
question at every cast is the very thing "Always" is there to spare. The
list is this computer's alone, never synced or in a backup, shown with
Forget them under Settings → Casting; the receiver is off until turned on,
and only this computer's own networks reach it - and the other networks
at home the person listed under Settings → Home server
(`home_net.LocalNetworks`).

### The Watch together relay sees who is in a room

The relay sees the room id, a random id per member, the sizes and times of
the sealed messages and the addresses they come from - so who is in a room
with whom, and when. It keeps rooms in memory only and logs nothing
(`donate/together.py`; the site's privacy policy). Whoever has the code is
in the room: a code is 10 characters (about 50 bits, 600 000 PBKDF2 rounds
before the relay could test a guess - from the room id or from the hash of
the room's credential alike); 1.6.7's codes of 8 and 1.6.8's unsigned
members are refused.

What the credential leaves:

- A room only apps before 1.6.11 use is not bound: its id is all it takes
  to post or read there, as before. Once a newer member binds it, the
  older ones already seated keep their seat while they keep asking; an
  older one who comes later is turned down - their app says the room is
  full - and the others are told once that someone on an older app was
  left out (`Polled.older`).
- Whoever learns a room's id while the relay does not keep the room -
  before its first request, or once it was forgotten - could bind it
  first. The members are then turned down, are told so
  (`together_refused`), and start a new room.
- An older member's messages are judged by time alone (`JOIN_SLACK_MS`):
  after a restart, a relay that says the wrong time could hand an old
  message of theirs again.

*Why:* a relay has to know where to pass a message on; it cannot check
what it cannot open, and it cannot tell an older app from someone without
the code.

### The sync server sees when, and how much

The site sees a slot's id, the sealed copy's size, when it comes and the
address it comes from. It cannot open the copy: the key never leaves the
computers (`core/sync.py`).

*Why:* a copy has to be put somewhere both computers can reach. Padding it
to a few sizes would hide little of how often a computer syncs.

### The sync server can hold a copy back

The sealed counter tells a computer that has seen a later copy. A computer
that has never synced - one that joins, or joins again after a restore -
has seen no counter. Since 1.6.11 every copy also carries, sealed, when it
was put there (`core/sync.saved_at`; an unchanged copy is put back once a
week, `REFRESH_DAYS`, so the time says when a computer last synced), and a
joining computer handed one last saved more than 30 days ago is asked
before anything is merged, put back or applied: "This copy was last saved
N days ago - another computer may have a newer one. Use it anyway?", No
the default, sync then left off (`STALE_DAYS`, `round_trip`'s *stale_ok*,
`ui/mw_sync._sync_ask_stale`; the welcome's Bring step the same). The join
says how old the copy it took was.

*What stays:* a copy handed back from within the month is taken by a
joining computer without a question, and the server can keep a copy back
or lose it altogether. An app up to 1.6.10 does not stamp its uploads, so
a household whose only changes come from such an app is judged by its
entries' own times. A slot that only an app up to 1.6.8 has written is not
bound to its credential until a newer app writes it.

*Why:* inherent to a server that stores; written on the transparency page.

### A test build left for Releases

An update is offered and installed only when it is strictly newer than
the copy running, on either channel and whoever offers it
(`core/updates.offered`, `selfupdate.refuse_older` for every installer).
The one exception: a person who switched from Test builds to Releases
while a test build runs (1.4.0.12) is offered the release that build
carries the number of (1.4.0), which sorts below it, so the channel means
releases again. It holds only for that very build and only once the
window saw the switch (`updates.leave_nightly`, `ui/mw_updates.channel_seen`);
a test build on Releases that was never switched there waits for the next
release.

*Why:* without it a person leaving Test builds would stay on one until the
next release; the release is signed as every one is, and the step is the
person's choice.

### Builds are not yet reproducible

Nobody can rebuild a release and get the same bytes. What vouches for a
download instead is the signed checksum list, the signed build manifest
and GitHub's attestations of where each file was made. They say a file is
what the release's own jobs made - not that what they made is sound: a
build tool someone tampered with changes what it builds, and that is then
attached and signed. Keeping write rights out of the build jobs stops such
a tool from changing a release's files afterwards, not from changing its
own output.

*Why:* not done yet.

### The Windows and Linux packages carry no code signature

The Windows installer and zip are unsigned (SmartScreen asks), and the
AppImage, the .deb and the Flatpak carry no signature of their own. The
Mac builds are signed with Solecraft AB's Developer ID, and releases are
notarised by Apple (test builds are not). The app's own update checks the
signed checksum list on every system.

*Why:* Windows code signing is open work (`docs/MAINTAINING.md`).

### The build key signs in jobs that run other people's code

Every build job signs its build manifest with the build key after it has
run PyInstaller, pip's packages and other people's tools. Whoever takes
that key can make a modified build call itself official - not sign an
update: the update key is used only by the checksum step
(`release.yml`, `tools/sign_sums.py`). A leaked update key cannot be
distrusted by a copy already installed before it updates
(`docs/MAINTAINING.md`, "The release key", has the steps for both).

*Why:* a build has to be signed where it is made.

### A modified build can be made to look official

The build manifest stops the builds that do not bother. A fork that takes
the check out of the code, or sends "official" itself, cannot be stopped
by anything in the app (`core/build_check.py`).

*Why:* the code is open.

### Test builds carry every push

A test build is made and signed from every push to `testing` and offered
to everyone on Settings > General > Update channel > Test builds
(`.github/workflows/nightly.yml`). Releases never take one
(`updates.is_nightly`).

*Why:* that is what the test channel is for; it is off unless chosen.

### yt-dlp is trusted by its own signature

The yt-dlp the app may download is the release the build pinned: its
`SHA2-256SUMS` signed by yt-dlp's key, checked when the build is made, its
SHA-256s in the app's signed release (`core/ytdlp_pin.py`). A release of
yt-dlp's that is itself bad - its key or its build taken over - is not
seen, and it runs as the person. A new yt-dlp comes only with the next
release of the app. The copy is checked against that SHA-256 when it is
installed and then known by its mark - the SHA-256, its size and time - in
the user's own 0700 folder. Since 1.6.11 its bytes are hashed against the
mark right before every run the app starts (`ytdlp.own_copy`, `_may_run`:
finding it for a page, `resolve`, `version_of`), so a file swapped under
the same size and time is not run either, and the log says so. mpv's ytdl
hook runs it by itself - for a page, and as a fallback for a stream that
would not open -, so on Linux and macOS mpv is handed a small wrapper that
hashes the copy with the system's sha256sum, shasum or openssl before each
of those runs and refuses it on a mismatch (`hook_path`, `_hasher`).

*What stays:* on Windows, and where the system has none of those
programs, mpv is handed the copy itself, hashed before each page the app
opens but not before mpv's own fallback runs. Whoever could change the
file between the hash and the run - milliseconds - could as well change
the app itself.

*Why:* an old yt-dlp is the usual reason a stream stops opening. The app's
copy can be turned off (`ytdlp_managed`): then only the system's is used.

### Bugs in the media libraries are theirs

A stream's bytes, a subtitle and a picture are decoded by FFmpeg, libmpv
and Qt. A bug there is reported upstream; the app picks up their fixes
with the libraries it ships. The AppImage and the .deb carry Ubuntu's
libmpv and FFmpeg as they were at build time (22.04's for x86_64, 24.04's
for ARM64), the Flatpak a libmpv built on its runtime's FFmpeg, the
Windows builds a pinned mpv build, the Macs Homebrew's and conda-forge's
(`.github/workflows/release.yml`, `packaging/flatpak/`).

*Why:* a player cannot avoid a decoder.

### A hostile source can make the app work up to its ceilings

The ceilings (`RESPONSE_MAX` 32 MiB, a source's lists `LIST_MAX` 512 MiB, a
guide 2 GiB unpacked, a picture `PICTURE_ALLOC_MIB`) are far above any
real answer, so a source that sends that much makes the app read, unpack
and index that much - memory, disk and time - before it is refused. The
guide's index is built in a process of its own, so a guide cannot take the
window with it.

*Why:* a large provider's real lists and guides come close to tens of
megabytes; a ceiling a real one could reach would break playback.

### What dopeiptv.org keeps is its word

What the site keeps, and for how long, is what its code on the `website`
branch does and its privacy policy says (<https://dopeiptv.org/privacy/>):
the app cannot check it from outside.

*Why:* the code is open and the transparency page shows it; the app sends
nothing that says who asks, so what is kept is little.

### The reviews so far are by AI assistants

Every round in `docs/SECURITY_REVIEWS.md` so far is an AI assistant's:
the reviewers that look at each round of work before it is pushed, and,
in earlier rounds, independent assistants given the review kit's
questions and code. No review by a person outside the project is
recorded there yet.

*Why:* none has been made yet. Anyone's findings are welcome as a report
([`SECURITY.md`](../SECURITY.md)).

## How it is kept

- **The rules.** The security and privacy rules in
  [`AGENTS.md`](../AGENTS.md#security-and-privacy-rules) hold for every
  change, however small; a change that cannot follow one stops and asks.
  Each rule names where it is already done right. The module table there
  says what each module owns.
- **The tests.** `tests/test_security_rules.py` holds the rules that read
  the whole code base, each exception listed beside it with its reason.
  Beside it each rule has tests that fail when it is broken - among them
  `test_stream_address.py`, `test_player_command.py`,
  `test_picture_safety.py`, `test_response_cap.py`,
  `test_epg_index_safe.py`, `test_epg_limits.py`, `test_commands.py`,
  `test_commands_outside.py`, `test_local_servers.py`,
  `test_net_bridge_key.py`, `test_stream_guard.py`, `test_player_guard.py`,
  `test_exclusive_bind.py`,
  `test_phone_remote.py`, `test_server_mode.py`, `test_app_folders.py`,
  `test_demo_macos.py`, `test_server_mdns_macos.py`, `test_dvr_server.py`,
  `test_settings_files.py`, `test_pins.py`, `test_rec_extras.py`,
  `test_recording_safety.py`, `test_downloads.py`, `test_downloads_hls.py`,
  `test_downloads_window.py`, `test_privacy.py`,
  `test_privacy_playback.py`, `test_privacy_logs.py`, `test_log_redaction.py`,
  `test_report.py`, `test_feedback_fit.py`, `test_remote.py`,
  `test_update_channel.py`, `test_welcome_sync.py`,
  `test_sync.py`, `test_sync_edges.py`, `test_sync_pair.py`,
  `test_sync_pair_ui.py`, `test_together.py`,
  `test_backup.py`, `test_backup_lock.py`, `test_restore_choices.py`,
  `test_kodi_plain_login.py`, `test_kids_allowed.py`, `test_dest_guard.py`,
  `test_build_check.py`, `test_selfupdate.py`,
  `test_winupdate.py`, `test_macupdate.py` and `test_ytdlp.py`. CI runs
  them on every push, with the audit of the shipped packages.
- **A review of every round** (AGENTS.md rule 13) before it is pushed,
  recorded below. An independent AI's look through the review kit
  (`tools/review_kit.py --app <checkout> --ref testing` on the `website`
  branch, one `ALL.txt` with every question of the transparency page and
  its code) is optional, taken when the maintainer asks for it.
- **The record.** Every round - who looked, what they found, how severe,
  what was done - is in [`SECURITY_REVIEWS.md`](SECURITY_REVIEWS.md),
  nothing left out because it was awkward.
- **The transparency page** shows the code it speaks of, taken from the
  code (`tools/transparency.py` on the `website` branch, which stops on a
  host the app names that the page does not explain), and never claims
  more than the code does (AGENTS.md rule 11).
- **Reports from outside** are welcome: [`SECURITY.md`](../SECURITY.md).
