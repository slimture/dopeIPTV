# Security and privacy reviews

Every review round of dopeIPTV's security and privacy: who looked, at what,
what they found and what was done about it. Nothing is left out because it
was awkward. Before every release a round is made with the review kit
(AGENTS.md, rule 13: `tools/review_kit.py` on the `website` branch gives
every question of the transparency page with its code, and the questions
about the rest of the app); its findings are added here.

Severity: **critical** - anyone could take something that matters now;
**high** - a real way in or out under conditions an attacker can make;
**medium** - a real weakness that needs something unusual to use;
**low** - defence in depth; **info** - wording, documentation or a limit
written down.

## November 2026 - independent AI reviews of 1.6.7 and 1.6.8

The owner gave the transparency page's code and questions to an independent
AI assistant, area by area, for 1.6.7 and then for 1.6.8, and an overall
assessment of each. The findings, and what came of them:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Error reports | The last scrub before sending did not know the person's own values (source names, logins, addresses) - only the patterns | medium | 1.6.9: `report.send`/`send_status` take `personal` as a required argument; the last pass scrubs with them |
| Error reports | `build_check.secure` checked the scheme, not that the host is dopeiptv.org | low | 1.6.9: https to dopeiptv.org itself only (loopback for tests) |
| Error reports | The pattern scrub missed quoted and JSON values, Authorization and Cookie lines, bearer tokens, addresses without a scheme | medium | 1.6.8 |
| Settings sync | The slot alone let anyone who learnt it read, replace or delete a household's copy | high | 1.6.9 + website: a credential from the code (`auth_of`, `X-Sync-Auth`) the server keeps only a hash of; a bound slot refuses requests without it |
| Settings sync | A slot only an older app has written stays unbound, so its slot alone still opens it | medium | 1.6.9: the first round of a computer with this version writes the slot with its credential even when nothing changed, binding it at once |
| Settings sync | Whoever held the sync code could change a playlist's proxy, headers, rewrite, DNS or trusted certificate in the copy, and it was taken without a word (red team) | high | 1.6.9: those settings are held back, said on a card and taken only on Review's Apply |
| Settings sync | The server could hand back an earlier copy unnoticed | medium | 1.6.8: a counter sealed in every copy; an earlier copy is told and this computer's put back |
| Settings sync | The counter is no freshness guarantee for a computer that has never synced, and the server can withhold a copy | info | Written down: inherent to a server that stores; the transparency page says so |
| Settings sync | Requests could follow a redirect or go over plain http | low | 1.6.8: https only, no redirect followed |
| Watch together | Room codes of 8 characters (about 40 bits) and 120 000 rounds were guessable offline from the room id | high | 1.6.8: 10 characters (about 50 bits), 600 000 rounds; old codes still join |
| Watch together | Replayed messages were acted on | medium | 1.6.8: a sequence number per sender; 1.6.9: the relay's backlog at joining not read, messages out of their time ignored |
| Watch together | Every member holds the room key, so one member can write as another | medium | 1.6.9: member ids the hash of an Ed25519 key of their own, every message signed (1.6.8 members protected once they update) |
| Watch together | Padding not checked strictly on opening | low | 1.6.9: one of the padded sizes, zeros after the text |
| Watch together | The relay sees who is in a room with whom, when and from which address | info | Written down: a relay has to; it keeps it in memory only and logs nothing |
| Private viewing | A resume point, a log line or Trakt/Simkl could still name a private playback after the switch was turned off | medium | 1.6.8: kept per playback (`playback_private`, `private_key`, `for_log`) |
| Private viewing | Other reporters, metadata lookups and logs outside `for_log` were not shown to be covered | medium | 1.6.9: every reporter, store and lookup audited against the playback - the automatic watched mark, Trakt's start after its lookup, a title cast again, the radio click, TMDB, stream health and details, track, subtitle, delay and teletext choices, a series' season, the folder opened, the wake lock's reason and log lines now ask the playback; a private channel's rewind buffer deleted when left, at private viewing's end and before the app closes. The system's media controls show "dopeIPTV" and the remote API's status `private: true` for a private playback |
| Updates | A build without the release key trusted the site's checksum | high | 1.6.8: no key, no update |
| Updates | A download could follow a redirect to plain http, and was not size-limited while read | low | 1.6.9: redirects by hand, each https; stops past the file's size |
| Updates | An older signed release could be offered | info | Checked: only a newer version is offered, the asset name and the signed list must match, and the new copy's self-check confirms its version |
| Website statistics | One secret kept 25 months made visitor ids recomputable; detailed visits kept 400 days; raw logs a week; the front server's log 30 days | high | 1.6.8 + website: a key per month, deleted after the month after; visits 30 days; raw logs two days; the front server logs nothing |
| Website statistics | Visitor ids kept 25 months; rare combinations in anonymous visits | medium | Website: a month's ids go with its key (only counts kept); finished months made k-anonymous (k = 5) |
| Website statistics | Referrer and URL queries in the raw log; the content server's default log | low | Website: queries and fragments never logged; no other log |
| Website statistics | A completed payment was noted on the visit | medium | 1.6.8 + website: counted per day only |
| Transparency page | "Every destination", "built from exactly this code" and the site's own checksum check were claimed more strongly than shown | info | Website: what a search found, not a promise; builds not yet reproducible, said so; the site's check shown in code |
| Players | A playlist line such as `--log-file=` or `--include=` was read as an option by an external mpv/VLC or the mpv recorder (live attack, sweeps; proven) | high | 1.6.9: the address after `--`, and nothing but a stream's address or a file's path handed over |
| Players | ffmpeg read `concat:`, `subfile:`, `unix:` and local files behind an address | medium | 1.6.9: a stream's protocols only, everywhere ffmpeg is started |
| Local servers | The loopback proxy took anyone's requests; one address could open unlimited connections; a forged Host reached the token-bearing addresses | medium | 1.6.9: a per-run key, connection caps, time limits, `host_for_addresses` |
| Recordings | A batch file after a recording ran a title's `&` / `%VAR%`; a NUL or `..` in a name or folder | high (Windows) | 1.6.9: text only; names and folders made safe |
| Backups | A restore turned on server mode or joined a sync unnamed | medium | 1.6.9: named before it is put back |
| Backups | A full backup held every login as plain text, with no way to lock the file | medium | 1.6.9: an optional password - ChaCha20-Poly1305 under PBKDF2-HMAC-SHA256 (600 000 rounds), the header covered by the tag, test vectors; a weak password against an offline guesser written down (docs/SECURITY.md, "A backup's password") |
| Build chain | Downloads by "latest", actions by tag, unhashed pip installs, the update key in every build job | high | 1.6.9: SHA-256 pins, a hashed lock, actions by commit, read-only workflows, the key in one signing step |
| Updates | A taken-over site could offer an older signed release; a file lying in the download folder | medium | 1.6.9: never older than the copy running; a file of the updater's own |
| Player text | A station's or programme's title drawn as rich text over the picture | low | 1.6.9: plain text |
| Stream addresses | An `av://lavfi` channel address made the player write a file of the provider's choosing; `gopher://`, `edl://`, `memory://` reached past streams (input review; proven) | critical | 1.6.9: `core/stream_address.py`, checked where every address is handed out and in both players |
| Guide cache | The guide's index was unpickled with no restriction | high (needs local write) | 1.6.9: a plain format of its own, no pickle in the app |
| Pictures | A logo naming `/dev/zero` or `\\host\share` was read on sight; an SVG made Qt open files it named; no size cap | high | 1.6.9: `core/picture_files.py`, `core/svg_safe.py`, a 64 MB download cap and allocation limits |
| Answers | An endless M3U, Xtream or API answer filled memory; deep JSON raised past the handlers | high | 1.6.9: a ceiling on every answer read whole |
| Links | A quote in a `dopeiptv://` link could add `--server`, `--play` or Qt's `-platformpluginpath` (code run as the person); any web page could make the app open any address | high | 1.6.9: a link read alone, Qt given the program's name only, a play link asked about first |
| PINs | One SHA-256 per PIN (all 10 000 tried at once from the settings file); unlimited tries | medium | 1.6.9: PBKDF2 600 000 rounds; waits after two wrong tries |
| Local IPC | Discord's socket in /tmp and lircd's socket taken from anyone; a media server's token in the artwork address on the session bus | medium | 1.6.9: this user's own only; no login address on the bus |
| Casting | An SSDP or DLNA answer could send the app's requests (and the stream's address) anywhere; a device taking a known TV's name got the next cast | medium | 1.6.9: same host, no redirect, capped; a TV known by its own id |
| Parental lock | A locked category's title played without the PIN from History, Continue, Recently watched and Mine; a kids profile could rename an adult category past its filter; the sidebar search named locked channels (ui sweep; proven) | medium | 1.6.9: one lock filter for every reader; the provider's own name counts; names only |
| Settings from outside | A nav colour from sync or a backup was pasted into a style sheet, and a bad one stopped the app starting | medium | 1.6.9: `#rrggbb` only |
| Links | A sign-in page or a download from a service's answer was opened whatever its scheme | low | 1.6.9: https only (and this computer's http) |
| Devices | A SAT>IP server's description could name a local file or a share on another host as its channel list (providers sweep; proven) | high | 1.6.9: http(s) on the server's own host only |
| XML | The entity defences were bypassed by a `]` in a declaration, UTF-16 or UTF-7 | medium | 1.6.9: one shared check, expat reads the prolog (`core/safe_xml.py`) |
| Patterns | Quadratic regular expressions froze the app on hostile playlist text (proven) | medium | 1.6.9: linear patterns, compared with the old on real and made-up input |
| Cache | A source id from a backup or sync could name a file outside the cache folder | medium | 1.6.9: `core/source_files.file_part` |
| Discovery | Redirects followed and whole answers read; a crafted HDHomeRun reply ended the search | low | 1.6.9: no redirect, short reads, deadlines |
| Markup | Words from outside reached labels, tooltips and message boxes as rich text (ui sweep; proven on five sinks) | medium | 1.6.9: plain text everywhere, enforced by a whole-code-base test |
| Boxes | An Enigma2 box's screenshot was read and decoded whole on the window's thread | low | 1.6.9: 64 MB, three formats, size from the header, off the window's thread |
| Stream addresses | A provider's `ytdl://` address ran yt-dlp | low | 1.6.9: refused from a source |
| Threat model | The rules had no written threat model behind them | info | 1.6.9: docs/SECURITY.md |
| Logs | Logins outside an address (a bare query, a header, `key=value`, a MAC) reached the log; control characters were written as they came; log files had the default mode | medium | 1.6.9: masked, escaped, 0600 in 0700 |
| Updates | The update check followed dopeiptv.org's and GitHub's redirects anywhere, the yt-dlp download too | low | 1.6.9: the site's none, GitHub's https only |
| VPN guard | An address in another IPv4 spelling or an IPv4-mapped IPv6, and a network path, slipped past the guard | low | 1.6.9: `nerd.ipv4_any`, paths by their server |
| Numbers | "1e999", "Infinity", NaN or thousands of digits from a provider raised or overflowed | low | 1.6.9: `core/num.py` |
| Sign-in | Trakt's loopback sign-in took any request with a code and waited on a silent connection | low | 1.6.9: state checked, 5 s |
| Sharing | A logo, a source's name or the guide's icons carried a login to another device | medium | 1.6.9: left out |
| MQTT | A broker could hold the events thread and flood the app with commands | low | 1.6.9: bounded and paced |
| Local IPC | The command socket's last place was the shared temporary folder | low | 1.6.9: a folder of the user's own |
| Windows | System tools by bare name, ffmpeg and mpv from the current folder or a batch file | low | 1.6.9: full paths, programs only |
| Internet sources | A provider on the internet could send the player to a file share, a raw socket, WebDAV or a service on this computer (a printer's page, a cloud's metadata), its pictures and guide too | medium | 1.6.9: media protocols only, never this computer or link-local (AceStream's engine the one exception) |
| Settings files | A settings file on a drive without permissions stayed readable by others without a word | low | 1.6.9: said once, by name |
| Overall | The parts reviewed are not the whole attack surface: parsers of provider data, logins at rest, the local servers, the programs the app starts, the build chain | info | 1.6.9 (in progress): five more reviews - local servers and processes, untrusted input and secrets, supply chain and platforms, the website's services - with their findings to be added here |

## November 2026 - independent AI review of 1.6.9 (testing)

The owner gave the review kit's `ALL.txt` from `testing` to an independent
AI assistant, which scored each of its 18 parts and the whole against
[docs/SECURITY.md](SECURITY.md): **6/10 overall**. The findings, and what
came of them:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| The app's own requests | A public name could resolve to this computer or a link-local host (DNS rebinding), and requests followed a provider's redirect into this computer, the home network or a cloud's metadata service - `stream_address` judged only the address as written | high | 1.6.9: `core/dest_guard.py` - every request through the shared requests session and the route adapter checked on its socket after it connects, before a byte is sent; every redirect requests follows, and each one the cast follows by hand, judged by its target as written and as it resolves |
| yt-dlp | The app trusted the `SHA2-256SUMS` downloaded beside the binary: whoever could replace one could replace both | high | 1.6.9: the build checks yt-dlp's PGP signature (`tools/ytdlp_pin.py`, `gpgv`, the key's fingerprint in the app) and writes the SHA-256s into the signed release (`core/ytdlp_pin.py`); the app installs only those bytes and runs only a copy it marked itself |
| Build chain | Without a build key the build jobs - which run PyInstaller and other people's packages - were handed the update key | high | 1.6.9: never: the manifest is signed with `DOPEIPTV_BUILD_KEY` alone; without it a build calls itself modified and a tag's build stops. The owner makes the key (docs/MAINTAINING.md, "The release key") |
| Profiles | A kids profile could play local files, recordings and addresses opened by hand, a row of no category or of one the source does not list, and from the phone; it was made without a grown-up's PIN and left for a grown-up's profile freely | high | 1.6.9: one door in `_start_playback` (`_kids_may_play`), no local files or recordings on the phone, a category must be one the source lists; made only once a grown-up's PIN exists, left for a grown-up's profile and Settings opened only with it (a kids profile from before, in a household with no such PIN, is never locked in) |
| Server mode | The playlist's token, which every TV holds, also opened the server's page and settings | medium | 1.6.9: a token of its own for the page and `api/` (`nerd_server_admin_token`), never in a backup |
| Private viewing | The remote API's status and the events still carried the profile, cast device, position and length of a private playback; a private stream's address in the log kept its server's name | medium | 1.6.9: nothing of them; `url_for_log` says `<private>` |
| Error reports | An address that began as the version did (1.6.8.10) was left in a report as if it were the build's number | low | 1.6.9: only exactly this build's own four-part version |
| Pictures | A link inside a trusted picture folder (a shared picon folder, a share) could point at any file; a pipe or device there made the read wait | medium | 1.6.9: links followed only while they stay inside, or are the person's own file; looked at before opening, opened without following a link swapped in since |
| Backups | A backup without a password, holding every login, was made without a word; any password was taken | medium | 1.6.9: a warning first, Cancel the default; a password of at least 10 characters |
| Watch together | 1.6.7's 8-character codes still joined, and 1.6.8's unsigned members were taken for a release of overlap | medium | 1.6.9: both refused; an old code is said to be one |
| Website | `SOCKET_OPEN = yes` could open the service's socket to every user on the machine | low | website: gone; nothing opens it |
| Server mode | The HDHomeRun endpoints take no token | medium | Answered: Plex and other HDHomeRun clients send none; this computer's own networks only, never a web page or a name not a home's, paced (docs/SECURITY.md) |
| Links | `dopeiptv://channel/` plays without a question | low | Answered: only a channel the lists show, through the zap's own questions; a link with an address is asked about (docs/SECURITY.md) |
| Feedback | Replies to an answer are tied together by the code's hash | info | Answered: that is what lets a reply reach its thread; the hash says nothing of who, and the person's code stays on their computer |
| Player | mpv and FFmpeg resolve names and follow redirects inside themselves | medium | Written down: the app cannot see their sockets; FFmpeg is kept to a stream's protocols (docs/SECURITY.md, "The player and the recorder look names up themselves") |
| Limits | The ceilings let a hostile source make the app read and unpack up to 256 MiB, 1 GiB and 2 GiB | low | Lowered in the next round (32 MiB, 512 MiB); written down (docs/SECURITY.md, "A hostile source can make the app work up to its ceilings") |
| Home network | Plain http on the home network, cast addresses with a login, a relay that sees who is in a room, a sync server that can hold a copy back, files without owners on some drives | info | Written down, each with its reason (docs/SECURITY.md, Honest limits) |

## November 2026 - second independent AI review of 1.6.9 (testing)

The kit made again from `testing` (64956d7) and the website (737166a), given
to an independent AI assistant: **7/10 overall** against
[docs/SECURITY.md](SECURITY.md). What came of its findings:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Casting | A Kodi typed as `https://` was asked over http, its login in the clear | high | 1.6.9: the scheme is kept (`KodiDevice.secure`, `parse_target`), stored with the device; never asked over http instead |
| Server mode | The HDHomeRun endpoints let any device on this computer's networks watch without a token | high | 1.6.9: the token is needed, in the tuner's own address (`/t/<token>/`); devices are let in without it only as the person says - the addresses listed, or every device on this computer's networks (what a server set up before 1.6.9 keeps); the UDP search answers only those let in |
| Remote API | No Host or Origin check on requests with the token | medium | 1.6.9: a Host that is not a home name, a page of another site (Origin, Sec-Fetch-Site) refused whatever the token |
| Network bridge | The loopback proxy started a thread for every connection before the key, without a limit | medium | 1.6.9: `MAX_SERVING` (64) at once, closed before any work beyond it; a request's head within `HEAD_TIMEOUT` in all, a trickle let go |
| Recordings | The folder check was by name: a link inside the recordings folder could send a recording elsewhere | high (conditional) | 1.6.9: no link on the way down, where it resolves still inside (`_stays_inside`), a link where the file goes a name taken; a folder others may write in logged |
| Settings files | A drive that keeps no permissions left the logins readable, with only a calm note | high (conditional) | 1.6.9: the window asks first - close the default, or go on with that file; server mode without a window does not start until told |
| Providers | A source on the internet could send the app to any device of the home network | medium | 1.6.9: never, unless the person lets that source in (`home_addresses`); a multicast relay at home (udpxy) still taken |
| Private viewing | Turned on mid-play, events still waiting named what plays | medium | 1.6.9: taken back unsent (`withdraw_titled`); what was sent already is said to be beyond reach |
| Error reports | Logins told in words, tokens without a name, other accounts' home folders and phone numbers survived the cleaning | medium | 1.6.9: each removed (`_SAID`, `_JWT`, `_PREFIXED`, `_LONG`, `_HOME_DIR`, `_PHONE`), with tests; the page's promise says the cleaning removes what it recognizes, which the person reads first |
| Sync | One code is the whole key, with no way to replace it | high (conditional) | 1.6.9: a new code from Settings > Sync; the old one's copy deleted |
| Release chain | The signing job runs on what the workflow says, with no person in the way | high (conditional) | 1.6.9: release.yml's `checksums` in the environment `release-signing`, nightly's `publish` in `nightly-signing`; the owner sets a required reviewer and moves the key there (docs/MAINTAINING.md, "The release key") |
| Website statistics | k=5 counted visits, not people; the numbers were kept long and could be tied back | medium | website: no address is written anywhere - the front server hands each request to the service's memory over a local socket, and the download counter has a log of its own without one; the month's key lives in memory only; a visit is kept with a visitor id of that day alone, its times in 10-minute steps, and sealed so only that day's key can tell two visits of one person apart; how many different people is a sketch per day (bits, no list, no ids); a day's lists keep no name fewer than five people saw once it is a month old, then the month's the same, so what is kept for years names nobody |
| Feedback | A thread's code hash linked its reports for 12 months | low | website: gone after 120 quiet days (`forget_codes`) |
| Website deployment | The CSP and who may reach the content server could not be seen in the repository | high (conditional) | a check of the live site's answers, run from outside after every deploy (the server's own repository) |
| Backups | A backup without a password, or a weak one | high (conditional) | Answered: a password of 10 characters or more, and without one a warning with Cancel the default (1.6.9); the hint now recommends one |
| Phone remote, casts | Tokens in plain http on the home network | high (on-path) | 1.6.9: the phone remote's key never crosses the network - after the `#` of the code's address, kept on the phone - and every request is signed with it (HMAC-SHA256 over method, address, time, nonce and body; a minute's window, each nonce once), a picture's address signed for a quarter of an hour, an address of before a new key at once, the calendar a read-only key of its own; a converted cast serves only its receiver's address. What plays is still readable on the way: written down (docs/SECURITY.md, "The home network's servers speak plain http") |
| Watch together, sync | The relay and the sync server see timing and sizes; they can drop or hold back | medium | Written down (docs/SECURITY.md, Honest limits); a rejoin in the same run still knows every message number taken (`together.remembered`), and a member of an older app is said, not silently left out |
| PINs, kids profiles | Four digits; a provider's categories decide what is for adults | medium | 1.6.9: a profile's PIN 4 to 8 digits, the parental PIN at least 4 characters (a longer one typed where a grown-up's is asked); written down (docs/SECURITY.md, "A PIN can be short", "A kids profile holds only with a grown-up's PIN") |
| Media libraries | mpv, FFmpeg and Qt parse hostile media natively | medium | Written down ("Bugs in the media libraries are theirs") |
| Private viewing | A private channel's rewind buffer was on disk until it was left | medium | 1.6.9: a channel private from its start keeps it in memory (Linux's `$XDG_RUNTIME_DIR`, this user's own tmpfs, a budget of its own: `dvr_store.memory_base`, `memory_budget`); elsewhere on disk, marked and deleted as before - written down |
| Limits | 256 MiB for an answer and 1 GiB for a source's lists let a few requests at once take the memory | low | 1.6.9: 32 MiB and 512 MiB (`_lazy_requests.RESPONSE_MAX`, `LIST_MAX`) |
| Media session | Any program on the session bus can drive the app | low | Answered: Settings > General turns the system's media controls off (docs/SECURITY.md, "Any program on the session bus can drive the app") |

## November 2026 - third independent AI review of 1.6.9 (testing)

The kit from `testing` (a47e613) and the website (147f133), given to an
independent AI assistant with the rule to review those commits alone:
**7/10, preliminary**. What came of its findings so far:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Website statistics | One person whose address changed counted as several people, so one phone could pass k=5 | medium | website: each visit also carries its device's sealed mark (browser, language, exact screen - no address); the smaller of the two counts is taken; both deleted when the month is made anonymous |
| Website statistics | The page that linked (its path) was counted per day; a path can name a person | medium | website: kept nowhere; days and months kept before lose theirs at the next run; the privacy policy says so |
| Watch together | The note for an older, unsigned member never reached the person: such a frame was dropped before the room saw it | low | 1.6.9: the link says it once (`older_frame`, `Link`'s *on_older*), still taking nothing of it |
| Casting | Without the receiver's address the converter fell back to its token alone | low | 1.6.9: the first address that asks for the run's own stream becomes the only one (`CastBridge.admits`) |
| Phone remote | An attacker who can change the home network's traffic can change the page and read the key | medium (on-path, active) | Written down (docs/SECURITY.md, "The home network's servers speak plain http"): https needs a public name and a certificate service per computer; the remote reaches no login or file |

## November 2026 - fourth independent AI review of 1.6.9 (testing)

The kit from `testing` (d1e359c) and the website (b2b02c3): **7/10**; the
website's statistics 5/10. It found no way for someone far away to steal
a provider's login or slip in an update that is not signed. What it found,
and what was done:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Website statistics | The days' sketches use the same two bits for a visitor all month: two quiet days side by side could show that someone came on both | medium | website: the sketches are kept only where the month's key is - in the service's memory or beside the key on a tmpfs - never on a disk or in a backup (`stats_collect.sketches_file`); the copy on the disk read into memory once and deleted |
| Website statistics | Five visitor or device marks are not five people: the five-people promise of the anonymous months could not be proven | medium | website: no row of a visit is kept past its days any more - neither in detail nor as anonymous rows; after 14 days only the day's counts stay (per way in too, `funnel_of`). The anonymous rows of before were made those counts and deleted; the policy no longer promises a number of people |
| Website statistics | A month summed the days' rarer names: one person on five days kept a rare site named | medium | website: a name is kept only from a day when five visitors brought it; nothing adds days up again under a name, and the months' lists of them are dropped (`fold_day`, `_old_rows_off`) |
| Website statistics | Detailed visits and their timing for 30 days help a guess at who it was; the policy said it could not be done | medium | website: 14 days (was 30), the start to the half hour (was ten minutes), no device mark, keys kept two months (was three); the policy and the transparency page say plainly that it is much harder, not impossible |
| Website server | The server's runbook still described a statistics log with addresses and a key file on disk | medium | the runbook: those parts rewritten, the old sections marked superseded with a warning never to make that log again; a test fails if an `install` or `echo` step names it |
| Website server | Whether only the front proxy reaches the content server cannot be seen in the repository | conditional | the check from outside asks the content server's port after every deploy; it answered nothing (run after the second round) |
| Private viewing | The runtime folder was checked to be on tmpfs, the folder written into was not: a link or a disk mounted under it would put the buffer on disk | medium | 1.6.9: the buffer's own folder checked before a byte is written - no link, this user's own, 0700, in memory where it really is (`dvr_store.memory_folder`); else on disk, marked and deleted, said in the log, no second connection |
| Phone remote | A web page that pointed its own name at this computer could make failed tries that shut the phone out for a while | low | 1.6.9: a Host that is no name of the home is refused (421) before anything is counted (`home_net.home_host`) |
| Phone remote | An attacker who controls the home network's traffic can change the page | documented | Accepted as written down (docs/SECURITY.md, "The home network's servers speak plain http"); the remote is off until turned on |

## November 2026 - fifth independent AI review of 1.6.9 (testing)

The kit from `testing` (8a1ee68) and the website (ee704ee): **8/10**;
private viewing 6/10, the website's statistics 7/10. Again no way for
someone far away to steal a provider's login or slip in an unsigned update.
What it found, and what was done:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Private viewing | A cast's converter kept its work - HLS segments, the spool a pause is kept in - in the disk cache, private or not; private viewing turned on midway did not touch it | medium | 1.6.9: what plays privately is converted only in memory out of a disk's reach (`cast_bridge.private_cast_dir`, the Apple TV's bridge too), else the cast is refused with the reason; private viewing turned on sends a disk-converted cast again under that rule (`_cast_private_on`); a crash's leftovers in memory swept at the next start |
| Private viewing | tmpfs may swap: "in memory" was not "never on a disk" | medium | 1.6.9: a folder counts as memory only when swap cannot carry it to a disk - no swap, zram, dm-crypt (under LVM too), a swap file on such a device, or a tmpfs mounted `noswap` (`core/memory_safe.py`) |
| Private viewing | Too little memory or a failed check put a private buffer on the disk | low | 1.6.9: no buffer at all then (`dvr_pool.NoPrivateBuffer`, no connection opened for the try); a disk buffer of the channel from before goes as it is watched privately; mpv's own disk cache never for a private playback; private viewing turned on opens a disk-buffered channel again |
| Private viewing | Recordings and other outputs were not asked | low | 1.6.9: a recording while viewing privately is asked first, Cancel the default (`_rec_private_ok`, the phone and TV mode too); a fetched subtitle in memory or as bytes in mpv's address, never a file; no copy of a subtitle in the cache |
| Website statistics | `STATS_VISITS_DAYS` could keep visits past 14 days | low | website: never more than 14 (`VISITS_DAYS_MAX`), said at the start |
| Website statistics | A failed deletion of what should be gone was silent | medium | website: every one through `_gone` - said once, tried again every run; after each run `left_behind` lists what should no longer exist and `sweep_left` deletes it; what stays is said at the top of the admin page |
| Website statistics | The keys and sketches on a tmpfs could reach a disk through swap | medium | website: the server's swap encrypted with a one-time key (the server's runbook); `swap_state` asks the system, swap that keeps what it is given is said in the start line and on the admin page |
| Website statistics | The privacy policy said the key was never in a file, that a restart of the service forgets it, and named two statistics logs of before | medium | website: corrected in English and Swedish, the transparency page too; `test_policy_text.py` fails on the old sentences |
| Website server | The error logs kept a line with an address until removed by hand | low | website: both servers' error logs turned over every night, six days kept (the server's runbook) |
| Supply chain | The dependency audit passed when it could not ask | medium | 1.6.9: an audit that did not finish fails (exit 2: no answer after three tries, a package left unchecked); the release runs it too and is not signed until it passed (`release.yml`, `needs.audit.result`) |
| Media libraries, credentials on command lines, plain http at home, sync's first join, direct casting, parental denylist | Known limits | documented | As written down in docs/SECURITY.md; unchanged this round |

## November 2026 - sixth independent AI review of 1.6.9 (testing)

The kit from `testing` (0a9da33) and the website (771a074): **8/10**;
private viewing 6/10, casting 6/10, the website's statistics 7/10, every
other part 8 or 9. Again no way for someone far away to steal a
provider's login or slip in an unsigned update. What it found, and what
was done:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Private viewing, casting | Private viewing turned on while a cast was being sent skipped the check, so a converter on the disk could go on | medium | 1.6.9: each converter run is watched by a thread of its own and stops by itself the moment private viewing begins, its files gone (`cast_bridge._watch`, `airplay_bridge._watch`, `private_stopped`) - a cast, a seek, a recast, a reconnect alike; a send on its way is looked at again once it is done (`_cast_send`'s `_private_check`); tests turn private viewing on at each of them |
| Private viewing, casting | A private cast's HLS in memory had no cap while it ran - a long film or a high bitrate could fill the memory | medium | 1.6.9: its folder measured once a second, the converter stopped past its room (`folder_bytes`, `private_cap`) |
| Casting | The Apple TV's bridge served anyone on the network who had its address | medium | 1.6.9: this computer and the first other address that asks for the run's stream alone, 403 for any other, said once a run (`airplay_bridge.admits`, `refused_peer`); the address's token as before |
| Credentials | A login of three characters or fewer was not masked by value in the log | low | 1.6.9: masked as a word of its own (`core/log.py`, `_short`) |
| Website statistics | A day's visits could stay almost 15 days | low | website: the 14th day back is gone at the first run that day - 14 dates, never more (`_forget_old`, `left_behind`: `<=`) |
| Website statistics | zram with a backing device counted as safe swap | medium, conditional | website: zram counts only without a disk behind it; dm-crypt followed through LVM and other mappings (`_block_encrypted`) |
| Website statistics | Swap that could not be asked gave no warning | low | website: said on the admin page as well as plain swap (`trouble`: "could not be asked") |
| Website server | The deployment's state cannot be read from the repository | documented | the runbook's checks after a deployment (the web server's configuration, the logs and their turnover, the service and swap) run on the server; the start line says the swap and how long visits are kept |
| Local servers | Server mode's tuner open to the whole home network | answered | Already off by default since 1.6.9 (`home_server.OPEN_OFF`): the tuner takes its token in its own address unless the person lets named devices or the home in |
| Profiles | A four-digit PIN is weak | answered | 4 to 8 digits; PBKDF2 with 600 000 rounds and growing waits after two wrong tries (`core/pins.py`); a longer one is the person's choice |
| Commands from outside | A link or the media keys change channel without asking | answered | A link that plays an address is asked first, the whole address shown; a channel change by `--channel` or the media keys comes from this user's own session (its socket and session bus), as a key pressed does |
| Viewing metadata | Titles go to TMDB even with the provider's artwork (Trakt's ids, the watched marks) | low | 1.6.9: **Provider artwork, TMDB off** asks TMDB nothing at all - no resolver, no chart, no picture moved onto image.tmdb.org (`services/coverart.OFF`); a picture the provider itself keeps on TMDB's server still loads from there |
| Player TLS, credentials on command lines, the OS keyring, default-encrypted backups | Known limits | kept | The maintainer's decision, each for what it would cost: checking certificates in the player stops a provider with a broken one from playing; a proxy in front of every recording and external player is one more thing to fail; the keyring differs on every desktop and is missing on some; a password chosen by default is a backup lost when it is forgotten. Each stays written down in docs/SECURITY.md as an honest limit |

## November 2026 - seventh independent AI review of 1.6.9 (testing)

The kit from `testing` (1ea3e89) and the website (4df5f39): **8/10**; 9 for
updates, connections, sync and Watch together, 7 or 8 elsewhere. No
critical weakness, no way found to run code or take a login from afar. It
confirmed the sixth round's fixes - the cast watches and their lock, the
in-flight check, the Apple TV bound to its first receiver, the short
logins, the 14 dates - and what it found:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Private viewing, website statistics | zram whose `backing_dev` cannot be read counted as safe swap | medium | 1.6.9 and the website: missing (no writeback in the kernel) is safe, there but unreadable is not (`memory_safe.encrypted_block`, `stats_collect._block_encrypted`) |
| Local servers | A sign-in's error callback without the state could end a Trakt sign-in | low | 1.6.9: an error too must carry the state asked for (`oauth_loopback._taken`) |
| Viewing metadata | No switch that turns TMDB off | medium | Already in `testing` after the reviewed commit: **Provider artwork, TMDB off** (`services/coverart.OFF`) |
| Casting, private viewing | The watch looks once a second; the private cap is a budget stopped when passed, not a hard ceiling | medium | Answered: a run on the disk is stopped within the second, a private run's work within its room's second; written down so in docs/SECURITY.md |
| Server mode | A server set up before 1.6.9 keeps the tuner open to the home | medium | Answered: what it had, so Plex and the TVs it serves go on playing; Settings shows the choice |
| Credentials, player TLS, keyring, backups, LAN casting, direct cast addresses, a home source's protocols, player redirects, the website's visit detail, reproducible builds | Known limits | kept | The maintainer's decision: each change would cost playback, recordings or a restore, or add a question; all written down in docs/SECURITY.md |

## The end of the rounds for 1.6.9

Seven rounds, from 7/10 to 8/10 overall with every confirmed defect fixed
in code. What stays below 9 is what the project chose to keep - each
written down in docs/SECURITY.md with its reason. 1.6.9 is released from
here; the next round comes before a release that changes what the app
sends, keeps or serves.

## November 2026 - the website's own copy, read by an up-to-date AI (after 1.6.9)

The maintainer pasted what the Behind the scenes page's Copy everything
button gives (its questions and code, from `v1.6.9`) into an up-to-date AI
assistant. With only that, it saw neither the page's promises nor the
limits each part names, nor parts 4 and 5, so much of what it raised the
page already said (plain HTTP between the site's servers on one machine,
the error logs, the honest limits). Checked against the code, what holds:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Logs | A line whose masking failed went out as it was | medium | After 1.6.9: withheld instead, a traceback too (`core/log.py`, `WITHHELD`) |
| Private viewing | A channel recorded or cast while watched privately kept writing its buffer to the disk after the recording or cast ended, until it was left | medium | After 1.6.9: opened again as the last of them lets go, as when private viewing is turned on (`dvr_pool.on_private_disk`) |
| The page | Its copy carried no promises or limits, parts 4 and 5 had no question, and several answers lacked their code | low | The website: each part's copy carries its promise, what we can know, its hosts and its limits with the rule for judging them; parts 4 and 5 have their questions; excerpts of `refuse_older` and `_get_https`, the settings file's question, the report sent on Send only, the relay's backlog left unread, private viewing turned on mid-play |
| Feedback, Watch together | The page did not say that feedback carries `"supporter": "yes"`, nor that the relay cannot check signatures | low | The website: both said, in English and Swedish |
| Updates, TMDB, the relay's clock, sync, the admin cookie, swap | Raised as unknown or open | answered | Already in the code: `selfupdate.refuse_older`, **Provider artwork, TMDB off**, the first answer's backlog left unread and the clock taken from it, the sync slot bound on its first write, the 600 a minute limit by address, the server's encrypted swap watched by `swap_state` |

## November 2026 - the website's parts read one at a time, and a CodeQL scan (after 1.6.9)

The maintainer gave each part of the Behind the scenes page, with its code
from `v1.6.9`, to an up-to-date AI assistant on its own, and ran GitHub's
CodeQL on `main`. Checked against the code, what holds:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Updates | The signature covers the file, not the tag: a site or mirror taken over could offer an older release's signed file under a newer tag - a step back to a version with a known fault | medium | After 1.6.9: the signed file must name the release offered (`selfupdate.names_version`); a size beyond any release file is not fetched |
| Error reports | An IPv6 address ending in "::" (`2001:db8::`, `fe80::`) went through the cleaning, and `::ffff:192.0.2.7` left the IPv4's last three numbers | low | After 1.6.9: both go, in the app and in the site's second cleaning |
| Error reports | The window said "exactly what is sent" while the version, the system, a supporter's mark and the answer code's hash went beside the text unseen | low | After 1.6.9: the window says each (`report.sent_beside`); the page says the version and system |
| Error reports | Several reports' hashes are asked for in one request, and how long the limits hold an address was not said | info | The website: both said, the limits' windows and handlers in the excerpt |
| Private viewing | "Nothing written to a disk" while encrypted swap counts as memory; a cast or server mode holding the buffer keeps it on the disk; it does not work backwards | info | The website: "nothing unencrypted", each written down as a limit |
| Statistics | The page said nothing kept ties a visitor's days together, while a kept visit carries the visitor's mark sealed - opened by the service itself while the month's key is in memory | low | The website: who can link two kept visits (the running service, within the month) and who cannot (a copy of the disks) said; what a visit holds for its 14 days listed whole; the swap check warns but does not stop counting |
| Sync | The cipher's excerpt was said to be whole without the stream cipher | info | The website: `chacha20`, `block` and their helpers in it, with the RFC 8439 / 5869 vector tests; the code's place on Windows and a slot only an older app wrote as limits |
| Watch together | A restarted app does not know old running numbers and takes the relay's clock from the relay, so a lying relay could hand an old genuine message again; a ten-character code is for an evening's room | low | The website: both written down as limits; the padding and encryption (`_seal_text`, `_open_text`) and the tests in the excerpt |
| CodeQL | 4 TLS contexts without an explicit least version (Python's default is TLS 1.2 already) | info | After 1.6.9: TLS 1.2 said where each is made (`cert_pin.at_least_tls12`) |
| CodeQL | yt-dlp's own copy and wrapper runnable by other users; SHA-1 for ids kept in memory | low | After 1.6.9: this user's alone (0700); SHA-256 |
| CodeQL | 40 log lines "logging a password", a cache file "storing a secret", SHA-1 for the picture cache's file names, MD5 in NextPVR's login, three sockets on every interface | answered | False positives or by design: the stream address (which holds an Xtream login) taints every row that carries one, while each line logs `url_for_log`, `redact_url`, `address_scheme` or `for_log` of it; the cache's names are no secret; NextPVR's protocol is MD5; the HDHomeRun and mDNS answers and server mode must listen on the network |
| CodeQL | 25 in the tests (fake servers, test regexes) | answered | The tests' own, not the app's |

## November 2026 - an independent AI review of 1.6.10 (testing at ec467dd)

The maintainer gave the review kit (`tools/review_kit.py`, 19 parts, the
code at `ec467dd`) to ChatGPT, which read the excerpts and the linked
files. It scored the whole 6/10 against docs/SECURITY.md, found no
critical or unauthenticated takeover, and listed 46 weaknesses. Checked
against the code and the threat model, none is a defect the code did not
already mean: almost every one is a limit docs/SECURITY.md writes down
with its reason, and three that it did not say were written down.

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Network boundary | A public name that resolves to a home address is not refused for the app's own requests (pictures) nor for the player; "close this first" | medium | Written down: **A list chooses where its pictures come from**, and its reason (a media server's artwork and Plex's `plex.direct` names resolve to home addresses). Put to the maintainer as a choice for a later version: refuse it for an internet source's own requests, the source's own server and Plex's names left out |
| Logins | Kept in the settings files, not a keyring; http providers send them in the clear; the player does not check certificates on old libraries | high | Written down: **Logins are in the settings files, not a keyring**, **A provider on plain http**, **The player checks certificates only as its libraries do** (the maintainer's decision: playback first) |
| LAN servers | Plain http: a reader takes the tokens, a changer can change the phone remote's page | high | Written down: **The home network's servers speak plain http**. Added: the remote API's shared playlist redirects to the source's own address, an Xtream login in it, so its token reaches those logins (server mode restreams instead) |
| Casting | A receiver gets the stream address, a device can take a name, the Apple TV bridge serves the first asker | high/medium | Written down: **A cast hands the TV the stream address**, the device table's "what is left", the bridge's `admits` |
| Tuner | Endpoints without a token for the devices let in | medium | Written down: **The tuner without its token**; off by default since 1.6.9 |
| Updates | The site can hold an update back or offer an older signed release still newer than the one running; the release key and the build are trusted | medium/high | Written down: **What dopeiptv.org keeps is its word**, **Builds are not yet reproducible**, **The build key signs in jobs that run other people's code**; the release key signs only after the maintainer approves (`release-signing`) |
| Updates | The AppImage checked by its path, then moved by its path - a race in a folder another account can write to | medium, conditional | Answered: whoever can write that folder can replace the AppImage itself at any time; nothing new is opened |
| yt-dlp | The app's copy known by its size and time after install, not hashed before each run | medium, conditional | Answered and written down under **yt-dlp is trusted by its own signature**: the folder is the user's own (0700); whoever can write there can change the app too |
| Private viewing | Turned on midway: a converter's second, a request already sent; providers and TVs see what they serve | medium | Written down: **Private viewing writes nothing to a disk** (the second each converter is watched in, what it does not reach) |
| Private viewing | A subtitle search sends the title | low | Written down: the search asks by the words in its box as the person opens it - what is asked right then goes (rule 3) |
| Reports | Pattern cleaning cannot catch every name; the site sees the address and the time | medium/low | Written down: the report is shown whole before Send, and **What dopeiptv.org keeps is its word** |
| Sync | The code is the whole key; the server can hold a copy back from a new computer; a slot only an older app wrote is unbound | high/medium | Written down: **The sync code is the whole key**, **The sync server can hold a copy back** (the older slot there too) |
| Watch together | The relay sees who is in a room and when; a replay across a restart | medium | Written down: **The Watch together relay sees who is in a room**; the restart's limit in the round above |
| Statistics | Visits kept 14 days could single someone out; swap is warned about, not enforced | medium | Written down on the transparency page (part 10) and in the round above |
| Backups | An unencrypted export, a weak password, a restore staged decrypted, a restore that turns things on | medium | Written down: **A backup's password is as strong as the password**; the staged file is 0600 beside the settings that then hold the same logins; what a restore turns on is named before it is put back (`backup.RISKY_SOURCE`, `SIGN_INS`) |
| Profiles | A short PIN offline; kids filtering by the provider's categories | medium | Written down: **A PIN can be short**, **A kids profile holds only with a grown-up's PIN** |
| Links | A web page can play a named channel | low | Written down: **A link to a channel plays without a question** |
| Third parties | TMDB sees the titles looked up; the built-in key can be read from the app | medium/low | Written down: **TMDB learns what is looked up**; Provider artwork, TMDB off asks it nothing; the key is public by nature |
| Media libraries | mpv's and FFmpeg's parsers and their own requests | medium | Written down: **Bugs in the media libraries are theirs**, **The player and the recorder look names up themselves**, **A hostile source can make the app work up to its ceilings** |

## November 2026 - an independent AI review of 1.6.11 (testing at cb79269)

The maintainer gave the review kit (20 parts, the code at `cb79269`, part
20 the changes since 1.6.10) to ChatGPT. It scored the whole 6/10, found
no critical weakness and no way past the signed updates, and ranked what
to close first: logins out of process arguments and receivers' addresses,
the phone remote's first page and the home network's plain http,
certificates checked by default, the bounded name registry, backups and
report cleaning. This round closes in code what can be closed without
risking playback; what stays is written down with its reason.

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Logins | An Xtream address - its login - in the recorder's and an external player's command line, readable by every account on Linux | high | Fixed: a recording over its own connection is read by the app (`dvr_ingest.Ingest`, its route, reconnects and landing check) and handed to ffmpeg/mpv on their input (`recording.Feed`, `piped`; `-protocol_whitelist pipe`); an external player gets an http(s) address in a 0600 playlist file (`players.handoff_file`). What stays - an HLS recording, a cast's converter, server mode's HLS copy - is written down under **Programs started by the app show their arguments** |
| Logins | Nerd's bridge key in the recorder's arguments | high | Fixed: in its environment only (`net_bridge.recorder_env`) |
| Certificates | Strict TLS only opt-in; an https stream's certificate unchecked on older libraries | high | Fixed: every internet https stream's certificate checked in the player and the recorder, Nerd or not (`nerd.checks_certificate`, `_apply_tls`); one that does not check out is said (`diag_certificate`) and asked about once per source (`MainWindow._tls_offer`), the answer the source's own `tls_unchecked`, taken back on its page, a risky setting for sync and restore (`backup.RISKY_SOURCE`). Written down: **Every internet stream's certificate is checked** |
| Network boundary | The 8 192-name registry lets an early name go | medium | Fixed: it fails closed - past the bound every public name counts as an outsider's but the person's own and Plex's (`dest_guard._FULL`) |
| Network boundary | A proxied connection is the proxy's; mpv and FFmpeg resolve and redirect themselves | medium | Answered, written down: **The player and the recorder look names up themselves**; a recording over its own connection now goes through `dest_guard` (above) |
| Reports | A login of one or two characters stayed in free text | medium | Fixed: a login however short hidden as a word of its own (`report.SHORT_SECRET`, as `core/log.py` does) |
| Private viewing | A TMDB lookup queued before its title turned private still went | low | Fixed: asked again on the worker just before the request, nothing kept (`metadata._PRIVATE`) |
| Private viewing | A cast's converter on the disk stopped only at the next second's look | medium | Fixed: turning private viewing on wakes both bridges' watches at once (`privacy.wait_change`) |
| LAN servers | The remote API had no per-client budget or lock-out | medium | Fixed: a request budget per address and ten wrong tokens a minute shut it out for ten minutes, never this computer (`RemoteServer.limits`) |
| LAN servers | Plain http: a reader takes tokens, a changer the phone remote's page; the shared playlist redirects to Xtream addresses | high | Written down: **The home network's servers speak plain http** - a page on the home network cannot be authenticated without a certificate the phone trusts; server mode restreams instead of redirecting |
| LAN servers | The tuner's token-free endpoints; optional browser headers | medium | Answered: off by default since 1.6.9 (`home_server.OPEN_OFF`), the devices let in named by the person |
| LAN servers | Any private address counts as home | medium | Answered, written down: **Home means any private address** - the token, the signatures and the Host check are the lock; server mode keeps to this computer's own networks |
| Casting | A device can take a name; a direct cast hands the receiver the address | high/medium | Answered, written down: **A cast hands the TV the stream address**; a device known by more than its name is not preselected (`ui/cast_dialog._is_stranger`) |
| Logins | Plain text in the settings files, not a keyring | high | Written down: **Logins are in the settings files, not a keyring** |
| Backups | An unencrypted export | high | Answered: a backup without a password is made only after a warning whose default is Cancel (`MainWindow._backup_without_password_ok`); written down: **A backup's password is as strong as the password** |
| Profiles | A four-digit PIN can be guessed offline; kids filtering trusts the provider's categories | medium | Written down: **A PIN can be short**, **A kids profile holds only with a grown-up's PIN** |
| Updates | An older but newer signed release; a compromised signing key or builder | medium/high | Written down: **What dopeiptv.org keeps is its word**, **Builds are not yet reproducible**, **The build key signs in jobs that run other people's code** |
| Sync, Watch together | A new computer cannot tell an older copy; the relay sees who is in a room and can hold messages back | medium | Written down: **The sync server can hold a copy back**, **The Watch together relay sees who is in a room** |
| Statistics | A day's visits linkable; keys in memory | low/medium | Written down on the transparency page (part 10); the server's swap is encrypted and watched (`swap_state`) |
| Guides | 2 GiB of guide is still work | medium | Written down: **A hostile source can make the app work up to its ceilings** |
| yt-dlp | Checked by its hash, not at the moment it runs | low | Answered: whoever can change it runs as the person already (outside the model) |
| Poster cache | A picture let go is asked for again | low | Answered: the same host, the same picture; **Provider artwork, TMDB off** asks TMDB nothing |
| Third parties, update checks, links | TMDB sees titles; an update check shows the system; a web page can offer a stream | low | Written down: **TMDB learns what is looked up**, what an update check sends, the question before an address from a link (`mw_commands._ask_link_play`) |

## November 2026 - a second independent AI review of 1.6.11 (testing at cb28ead)

The maintainer gave the 21-part kit (the code at `cb28ead`, part 21 the
fixes after the first review) to ChatGPT. It scored the whole 7/10 (from
6/10), found no unauthenticated critical weakness, no way past the signed
updates and no way for the server to read sync, and named what stood
between 7 and 8: logins in the arguments of the programs the app starts in
every mode, the media engines' own requests (an HLS playlist's segments,
keys and redirects) outside the app's destination guard, a certificate
check that did not fail closed, and Kodi's and the home network's plain
http. This round answers the whole table, most of it in code; four
agents and a second pass worked on it, each change with real tests (real
ffmpeg, real mpv, `/proc/<pid>/cmdline` read while they run).

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Logins | The recorder still got the address for an HLS playlist, the certificate fallback and RTSP; an external player fell back to the address | high | Fixed: no program the app starts is handed a provider's address. The recorder, a cast's converter and probe, the cast's archive and buffer readers, AirPlay's converter and server mode's HLS copy read an alias (`net_bridge.Bridge.alias`: a `.stream.invalid` host under a 192-bit token, the path's shape alone, mapped back segment by segment so relative HLS addresses work) through the bridge, its key in their environment alone (`child_env`); an rtsp/srt/rtmp address with a login goes in a 0600 file (ffmpeg's concat list, mpv's playlist); an external player gets its 0600 playlist or is not started; a token header never in argv (`tests/test_security_rules.py` fails on `-http_proxy` or an unfiltered `-headers` anywhere) |
| Network boundary | FFmpeg/mpv fetch nested HLS resources, keys and redirects outside the app's guard (SSRF) | medium | Fixed: the bridge judges every connection it opens - by the host as written, then on the connected socket before a byte is sent (DNS rebinding) - by where the stream's source is (`Policy`): a source on the internet's never this computer, link-local, a metadata service or the home network, but the stream's own server, the person's own names and `.plex.direct`. The in-app player (docked, multiview, radio) reads every stream of an internet source through it, Nerd on or off (`nerd.player_proxy`); every program above too. A home source is left as it was (written down) |
| Certificates | A refused `tls-verify` was logged and playback went on | high (conditional) | Fixed: the stream is not opened and the video says why (`nerd.CertificateUnchecked`); never handed to another player instead. An https alias's certificate is checked by the bridge as the player checks it |
| Network boundary | A proxied request is the proxy's; the source's own names and udpxy are exceptions | medium | Fixed in part: a request through a proxy has its name looked up here first (`dest_guard.proxied_refusal`); udpxy only in its own shape; an address with no host counts as this computer. Answered: `note_own` stays (a server at home by its public name), its reason in `dest_guard` |
| LAN servers | The remote API plays any network address for a token holder; a global budget | medium/low | Fixed: no address that leads to this computer or a link-local host (`remote_api.play_refusal`); a budget for every device together beside each address's (`RateLimiter`) |
| LAN servers | The tuner open to the home network, carried over from before 1.6.9 | medium | Fixed: said once on a card with "Close it" (only the devices that used it), `--server` logs it at every start, Settings says what the tuner is open to |
| Casting | Kodi's login over plain http | high | Fixed: asked once per Kodi before a login goes over http - "Send anyway", "Use HTTPS" (tried first), Cancel the default (`kodi.KodiPlainLogin`) |
| Links | A `dopeiptv://` link changes the channel unasked | low | Fixed: asked first, the channel's name in plain text |
| Backups | Risky settings restored when the restore is approved | medium | Fixed: every risky thing a box of its own, none ticked; what is not ticked stays as it is here |
| Profiles | Kids filtering trusts the provider's categories; short PINs | medium | Fixed: "Only what a grown-up allows" (per source, off by default); PINs of 4 to 12 digits with a hint |
| Reports and logs | An encoded login escapes redaction; the outgoing report not editable | medium | Fixed: percent-encoded, JSON-escaped and Basic base64 forms masked; the report sends exactly what its window shows |
| Sync | A new computer can be handed an older copy | medium | Fixed in part: a copy last saved more than 30 days ago is asked about before a joining computer takes it (`sync.saved_at`, `STALE_DAYS`); a server that withholds stays written down |
| Watch together | The relay cannot tell members from anyone who knows a room id; replay after a restart | medium | Fixed (app and website): a room credential the relay keeps only a hash of binds the room; limits per member, address and day; a member since 1.6.11 taken only from its first message naming this stay's own id |
| Updates | Nightly-to-stable at the same three numbers offered automatically | low | Fixed: only for the build the person left Test builds on; else strictly newer |
| yt-dlp | Checked by size and time between hashes | low | Fixed: hashed before every run; mpv's hook through a wrapper that hashes it first |
| Instance socket | The folder's error path went on | low | Fixed: fails closed (`instance._folder_refusal`) |
| Recordings | A stream with no end fills the disk | medium | Fixed: a recording stops while a gibibyte is still free (`recording.DISK_FLOOR`) |
| Website statistics | Visit-level retention; raw server logs | medium/low | Fixed: single visits 7 days (was 14); the service warns on the admin page while an old log with addresses is on the disk; the servers' configuration is checked by hand (written down) |
| Release signing | A compromised signing environment | high | Answered: the update key lives only in GitHub environments of its own (`release-signing`: a required reviewer, `main` and `v*` tags only, administrators may not bypass; `nightly-signing`: `testing` only) - nothing else reads it |
| Logins at rest | The settings file, not a keyring | medium | Answered: a keyring is planned as a round of its own after 1.6.11 (it touches every login); written down |
| Third parties, metadata | TMDB sees titles; the update check shows the build | low | Answered: Posters & info can turn TMDB off; written down |
| Crypto | An own ChaCha20-Poly1305 | low (unproven) | Answered: RFC 8439 test vectors in the tests; written down |
| Casting | A device can claim another's identity | medium | Answered: discovery is unauthenticated by design of those protocols; a device known by more than its name is not preselected |

## November 2026 - a third independent AI review of 1.6.11 (testing at 3886b6f)

The maintainer gave the new 21-part kit (the code at `3886b6f`, part 21
the fixes after the second review) to ChatGPT. It scored the whole 8/10
(from 7/10), found no unauthenticated critical weakness, and named what
was left: arguments that still name something, the person's proxy
connecting where the bridge cannot see, a backup without a password
holding every login, and the home network's plain http and wide reach.
This round closes what can be closed without losing a feature or risking
playback, and writes down why the rest stays.

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Logins | A non-http address goes to a program as an argument unless the app sees a login in it - a token in an rtsp or rtmp path, or under a query word of its own, escapes | medium | Fixed: every network address but a multicast group's goes in a 0600 file (`player_exec.handed_privately`) - the recorder's list, the external player's playlist, and now a cast's converter, ffprobe and the Apple TV's converter too (`player_exec.private_list`, through `net_bridge.hand_over`), which before got an rtsp address with a login as it was. A SAT>IP tuning (the tuning alone), a multicast group, and for the recorder an address an ffmpeg older than 5 would read without its options, stay an argument - written down |
| Privacy | The external player's title in its arguments | low | Fixed: with a handoff file the title is that file's `#EXTINF` line alone, which mpv and VLC show; a local file keeps its title beside its path, which is there anyway |
| Network boundary | Through Nerd's proxy the bridge cannot see where the proxy connects | medium | Fixed in part: a name is looked up here before the proxy is asked, and each of its addresses judged as a connection that landed there (`Bridge._proxied`, best effort as `dest_guard.proxied_refusal`); the proxy's own lookup stays the proxy's - written down |
| Backups | A backup without a password holds every login in plain text | medium | Fixed: without a password the file holds no login (`backup.without_logins`: Trakt, Simkl, OpenSubtitles, a TMDB key of one's own, the sync code, MQTT, the webhooks' header, a proxy or header with a login, a Kodi's password, a playlist's password, token and box MAC, a login in its addresses); a restore keeps the logins of the computer it is put back on (`Backup.keep`, `_logins_from_here`); a login written into an address's path stays - written down |
| Casting | A direct cast hands the TV the stream's address, an Xtream login in it | medium | Answered: a DLNA TV, a Kodi and an Apple TV are made to fetch a stream themselves; every cast through the computer would keep it awake and in the path and make casting less dependable. To a Chromecast or an Apple TV one cast can go through the app (a quality, track or subtitle chosen). Written down in docs/SECURITY.md |
| LAN servers | The remote API's token travels over plain http | medium | Answered: a certificate for a home address would be one every client warns about, and Home Assistant's REST calls, VLC and Kodi cannot sign; the token is 192 bits, with a lock-out and New address. Written down |
| LAN servers | "Home" is every private range | medium | Answered: narrowing the phone remote and the remote API to this computer's own networks would shut out phones and Home Assistant on another part of a network split in VLANs; every request needs the token or the phone's signature, a lock-out holds, server mode's token-free tuner already uses the narrow rule (`home_net.LocalNetworks`). Written down |
| Casting | Kodi over http allowed after the person says so | low | Answered: the person's choice per Kodi, "Use HTTPS" tried first, Cancel the default |
| Network boundary | `note_own` lets a source's own name lead home | low | Answered: a server at home under its public name needs it; its reason in `dest_guard` |
| Sync | A computer new to the slot can be handed an older copy | low | Answered: the 30-day question holds; a server that withholds stays written down |
| Media engines | FFmpeg and mpv decode outside input in the app's own process | medium | Answered: a sandbox for the decoders is the step towards 9/10, a project of its own after 1.6.11 (the Flatpak runs in Flatpak's sandbox already) |
| Release signing | The signing infrastructure | medium | Answered: the update key lives only in GitHub environments of its own with a required reviewer, administrators may not bypass; the next kit's part 19 says so |
| Logins at rest | The settings file, not a keyring | medium | Answered: planned as a round of its own after 1.6.11 |

## November 2026 - two independent AI reviews of the released 1.6.11

The maintainer gave the released 1.6.11's kit to an independent AI
assistant twice: once all ten parts, once part 1 (the provider's login)
alone. Neither found a critical weakness, nor any way a login reaches
dopeiptv.org; both said the code shown cannot prove that none ever could.
This round makes that a rule the app enforces and tests, rather than a
promise, and closes the smaller findings.

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Logins | "Nothing proves no path sends a login to dopeiptv.org" - the absence of a leak shown, not proven | - | Fixed: every request the app makes goes out through one adapter (`_lazy_requests`), which asks `core/site_out.check` first; one for dopeiptv.org that holds a source's login (user name, password, token, MAC, a login in an address or header, HTTP Basic's base64) or the person's other logins (Trakt, Simkl, OpenSubtitles, the sync code, Nerd's proxy and headers, a Kodi's), readable in its address, headers or body in any encoded form, is not sent. Only what is sealed under a key the site never has (a synced copy, a room's message) is not read. tests/test_site_out.py, a report whose scrub missed a login among them |
| Logins | A login registered with the log only once its client is made | low | Fixed: every source's login is known to the log's mask as the sources are read (`site_out.learn` from PlaylistStore) |
| Logs | `redact_text` fell back to the registered values alone on a fault - it failed open for what is not registered | medium | Fixed: a fault in any step gives the withheld line, never the text half-masked |
| Logs | A record kept its exception after its traceback was masked; a handler reading it saw it unmasked | low | Fixed: once masked into `exc_text`, `exc_info` is dropped |
| Logs | A login of three characters or fewer is masked only as a word of its own | low | Answered: as a substring it would blank ordinary words all over the log; written down (the report hides such a login as a word too) |
| Settings files | Only the first file others may read was asked about | medium | Fixed: every such file, one after another (`settings_files.waiting`, `with_accepted`; a mark of before kept); server mode names and refuses them all |
| Settings files | The question failing let the window go on | low | Fixed: a question that could not be asked closes the window |
| Settings files | A link to nowhere passed the check; ownership was not looked at | low | Fixed: a link to nothing, and a file or folder another account owns, count as not private |
| Updates | A checked file could be changed before it runs or is put in place, where others may write to its folder | medium (conditional) | Fixed: an AppImage in a folder another account may change gets no update (`selfupdate.shared_folder`, a message in 27 languages); the file is checked again right before its start-up check and before it is put in place, the Windows installer right before it runs (`verify_again`), the Mac app by codesign in the swap itself |
| Private viewing | A TMDB request already on its way when private viewing begins is not called back | medium | Answered: it is asked again right before the request; one already sent cannot be taken back - written down |
| Private viewing | A disk buffer a recording or cast holds keeps writing during private viewing | medium | Fixed: as private viewing is turned on a card asks - Stop it ends the recording and the cast that keep it there, dismissed lets them finish; nothing is stopped by itself (the maintainer's choice) |
| Watch together | Older apps' messages rely on the relay's clock | medium | Fixed: a message without PROTO (1.6.10 and before) is not taken at all; the person is told once that someone is left out until they update |
| Watch together | Rooms are bound by the first credential | medium | Answered: a room id travels only to the relay over TLS; a new room is bound by its creator's first request, and after a relay restart by the members' next (they long-poll); only the relay, which can deny the service anyway, could race them. A room id that commits to the credential would close it at the price of 1.6.11 and later not meeting in one room - kept for a later protocol (the site's runbook) |
| Website | Statistics go on when swap is unsafe | medium | Fixed (website): nothing is counted while swap keeps what it is given - no month key made or read, no line looked at, the lines dropped and said |
| Website | Access logs, error logs and backups not shown | medium (conditional) | Answered: every access log is off in `deploy/` (the statistics' lines wait in memory); the runbook now says how to check it by hand, turn the `crit` error logs over, and which backups or snapshots to destroy (the site's runbook) |
| Wording | Absolute words ("never", "nothing") where the code does not enforce them | info | Open: the transparency page's words, on the website branch |
| Release signing | The Apple certificate and notary key were repository-wide secrets | low | Fixed: the macOS job runs in the environment `macos-signing` (main, testing, v* only); no other job names them (tests/test_nightly_workflow.py); the maintainer moves the secrets in (docs/MAINTAINING.md) |

## November 2026 - reviews before 1.7.0 (testing at 6300516)

Before the kit, an AI review of everything changed since 1.6.12 - the
first-run guide, offline mode, downloads and the recordings shared with
`dopeiptv --server` - found no way a login leaves, and a list of smaller
faults that were fixed on testing before the kit was made: offline mode
let web streams and an external player out and turned itself on at the
system's "limited" word alone; the guide could come up over TV mode or
under what a command played, kept a login typed for a failed try, and left
a Plex sign-in and a sync fetch running after it closed; a damaged
download sidecar could hide every download; a download could take the one
connection a reconnecting channel needed; and the window could freeze
while `--server` held the recordings' list (CHANGELOG, 1.7.0's Fixed).

The maintainer then gave 1.7.0's kit (22 parts) to an independent AI
assistant. It found no critical or high weakness and no way a provider's
login reaches dopeiptv.org in parts 1 to 10 (provisional scores 8-9/10).
It could not open GitHub, so parts 11 to 22 - which gave links, not code -
were not reviewed; they go to it again with the source itself. Part 4
came without its list of hosts: the kit now carries it (website branch,
`tools/review_kit.py`).

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Logins | A settings read that fails leaves the check against dopeiptv.org with what it learnt before | low | Fixed: it fails closed - settings that cannot be read send nothing to the site (`site_out.UNCHECKED`; the update check then asks GitHub). tests/test_site_out.py |
| Logins | The check recognises known values; it is not a general information-flow control | low | Answered: each service sends fixed fields of its own (a report shown in full first, sync and Watch together sealed under keys the site never has); the check is the net behind them, and says what it cannot: a login it was never told |
| Logins | Equal file permissions are not shown for Windows | conditional medium | Answered: on Windows the settings are in the registry under the user's own key and in the user's profile, which Windows keeps to that user; written down in docs/SECURITY.md (reading the settings files) |
| TMDB | A provider's title could carry identifying text past the cleaning | low | Answered: the title is what the lookup needs; artwork can be taken from the provider alone or TMDB turned off (Settings > Posters & info) - nothing is then asked of TMDB |
| TMDB | A lookup already sent when private viewing begins is not called back | low | Answered, as for 1.6.11: it is asked again right before the request; one sent cannot be taken back - written down |
| Updates | The server sees the address and the build's kind | low (intended) | Answered: needed for an update; no id, account or name; what the site keeps is in its privacy policy |
| Hosts | A list cannot show what runs at runtime | not rated | Answered: the transparency page says so and how to watch it (tcpdump, ss); every request the app makes goes through one adapter and the destination guard (`core/dest_guard.py`) |
| Private viewing | What was kept before stays during private viewing | info | Answered: private viewing keeps and sends nothing new; earlier posters and metadata in the cache stay - said on the transparency page |
| Sync | The server sees a copy's size and when it comes | low | Answered: written down (docs/SECURITY.md, the sync server); padding a copy would hide little of how often it syncs |
| Crypto | ChaCha20-Poly1305 and Ed25519 are the app's own code | low | Answered: checked against RFC 8439's and RFC 8032's own vectors (tests/test_sync.py, tests/test_ed25519.py) and fuzzed; no dependency the builds would have to trust |
| Watch together | About 50 bits in a room code; padding hides lengths, not sizes' classes or timing | low | Answered: a code a person reads out loud, 600 000 PBKDF2 rounds before a guess can be tested, the relay keeping rooms in memory only; what the relay sees is written down (docs/SECURITY.md) |
| Website | A visitor mark is sealed with a 48-bit nonce and an HMAC pad, no tag | low | Answered: the mark is six bytes under a pad from HMAC-SHA256 of the month's key and a random nonce - unreadable without the key, which lives in memory alone; at tens of thousands of visits a month two equal nonces are about one in ten thousand months, and changing a mark takes writing to the service's files, which already means its statistics are not to be trusted - and given a longer nonce and a tag all the same in the second round (below) |
| Website | The month's key ties a month's visits together while it is kept | low (intended) | Answered: that is what counts a visitor once a month; the key goes with its month (the privacy policy) |

The kit then went to the independent AI assistant again, with the source
of every part. It scored the whole 9/10, with no critical or high
weakness; it did not score casting (part 16) or the first-run guide (part
21) apart. Two findings were fixed on testing; the rest were answered:

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Updates | An AppImage's folder its group may write to is taken as private when the group is the user's own, though other accounts may be in that group | medium | Fixed: a group-writable folder takes an update only while no other account is in its group - a member or an account whose own group it is; a group that cannot be looked up counts as shared (`selfupdate.shared_folder`, `_others_in_group`; `upd_err_folder_shared`). tests/test_selfupdate.py |
| Website | A visitor mark's seal: a 48-bit nonce and no tag | low | Fixed: a 12-byte nonce and a 10-byte HMAC-SHA256 tag over the nonce and the mark, checked in constant time; a mark sealed before still opens (website branch, `donate/stats_collect.py`, `seal`, `unseal`). donate/test_stats_privacy.py |
| Logins | Settings files on Windows, and no keyring | medium | Answered: on Windows the registry and the user's profile, which Windows keeps to that user; no keyring is the maintainer's decision, written down (docs/SECURITY.md, "Logins are in the settings files, not a keyring") |
| Logs | A login of three characters or fewer is masked only as a word of its own | low | Answered: masked anywhere it would hide ordinary words with it; as a word of its own, encoded and with the word around a longer one (`core/log.py` `_short`, `core/report.py` `SHORT_SECRET`) |
| Services | What each request to dopeiptv.org carries is not listed per endpoint in the kit | low | Answered: each service's docstring and the transparency page say what it sends and what the site keeps; the login check is the net behind them, and fails closed since the first round |
| TMDB | A title is sent as the provider names it; a lookup sent before private viewing is not called back | low | Answered, as in the first round: artwork from the provider alone or TMDB off asks nothing; a lookup is asked again right before its request, one sent cannot be taken back - written down |
| Casting | A private cast's room is enforced once a second, not on every write | low | Answered: the watch looks once a second (`cast_bridge.WATCH_EVERY`) and stops the work past its room; the room is at most half of what is free there (`private_cap`), so a second's writing past it cannot fill the memory it is kept in |
| Reports | Scrubbing rests on patterns and the person's own values | low | Answered: the whole report is shown before Send, editable, and only what is shown is sent (`ui/feedback_dialogs._ShownIsSent`); a pattern is the net, the person's eyes the check |
| Sync | The server sees a copy's size and when it comes; an old copy | low | Answered: written down (docs/SECURITY.md, "The sync server sees when, and how much" and "The sync server can hold a copy back"); a copy older than this computer's is told and this computer's put back, and a computer new to the slot asks before it takes one over a month old (`sync.STALE_DAYS`) |
| Watch together | About 50 bits in a room code; the relay sees timing | low | Answered, as in the first round: 600 000 PBKDF2 rounds before a guess can be tested, the relay keeping rooms in memory alone; written down (docs/SECURITY.md, "The Watch together relay sees who is in a room") |
| Website | A month's key links a month's visits; how long counts are kept | low (intended) | Answered: that counts a visitor once a month; the key goes with its month and what is kept, and for how long, is in the privacy policy |
| Home servers | Tokens travel over plain http on the home network, and some in an address | medium | Answered: written down (docs/SECURITY.md, "The home network's servers speak plain http"); the phone remote's key never leaves the page's address after `#` and every request is signed with it, the tuner's token is in its own address only because the HDHomeRun clients take no header |
| Proxies | A request through the person's proxy is judged by a name looked up here, and the proxy looks it up again | low | Answered: best effort and said so (`core/dest_guard.proxied_refusal`); what the proxy does with a name is the proxy's - the person chose it |
| Backups | A backup's password is as strong as the password | low | Answered: at least 10 characters (`backup.PASSWORD_MIN`) and 600 000 PBKDF2 rounds; written down (docs/SECURITY.md, "A backup's password is as strong as the password") |
| PINs | A four-digit PIN | low | Answered: a PIN keeps a family member out, slowed after two wrong tries, and the app says six digits or more are much harder to guess; written down (docs/SECURITY.md, "A PIN can be short") |
| Builds | The build key signs in jobs that run other people's code | low | Answered: whoever took the build key could make a modified build call itself official, never sign an update - the update key signs only in its own step; written down (docs/SECURITY.md, "The build key signs in jobs that run other people's code") |

A third independent AI assistant read the kit at the released 1.7.0 (a
static review of the supplied excerpts; part 11 not supplied). It scored
the whole 8.5/10 and found no critical or high weakness, no way a
provider's login reaches dopeiptv.org, no plaintext access to synced
settings or Watch together messages, and no way for the website alone to
install an unsigned update. Fixed on testing; the rest answered:

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Logins | The check against dopeiptv.org still swallowed some settings-read errors: keys that could not be listed, a Kodi list or a list of sources that is no JSON counted as no logins | low | Fixed: each counts as settings that could not be read - nothing is sent (`site_out.account_logins`, `_fresh`, `UNCHECKED`). tests/test_site_out.py |
| Logins | The app's own headers' values are not inspected; a short login only as a word of its own | low | Answered: those headers carry the app's fixed words (user agent, build kind), never a person's text; a login of five characters or fewer is matched as a word so ordinary words in feedback are not refused - written on the transparency page |
| Logins | Windows' permissions are not checked | low, conditional | Answered as before: the registry and the user's profile, which Windows keeps to that user (docs/SECURITY.md) |
| TMDB | A lookup under way could make its second and third request after its title began to play privately | low | Fixed: asked again before each request (`TmdbClient.fetch_details`' *go_on*). tests/test_privacy_playback.py |
| TMDB | A provider's title reaches TMDB as the provider wrote it | low | Answered as before: what the lookup needs; artwork from the provider alone or TMDB off asks nothing |
| TMDB | Cached artwork might be fetched during private viewing | unverified | Fixed - it could: details TMDB gave before were shown and their pictures not yet on disk fetched from image.tmdb.org. Now the poster, backdrop, cast and episode stills of what plays privately come from the disk's copy alone, none fetched while it plays (`privacy.hold_pictures`, `picture_held`, `LogoLoader`). tests/test_cover_flow.py, tests/test_privacy_playback.py |
| Updates | A compromised update server could redirect the download to another https host | low | Answered: the file is checked against the signed list wherever it comes from; that host learns an address and a user agent, which the update server already had; a fixed list of hosts would stop updates the day GitHub moves its downloads |
| Updates | A compromised site could withhold updates | low | Answered: written down; the update check asks GitHub when the site does not answer, and the signed list names the version |
| Updates | The file could be changed between its check and its start | unverified | Answered: checked again right before it runs or is put in place, and no AppImage update in a folder another account may change (`verify_again`, `shared_folder` - its group too since the second round) |
| Builds | The signing step is a trust boundary | low | Answered: the update key is in an environment that waits for the maintainer's approval at every release, used only by the checksum step |
| Private viewing | Its card offered a Stop that stopped nothing when only a device watching through server mode held the buffer | low, conditional | Fixed: no card then, said in the log; the buffer moves off the disk once the device lets go (`mw_privacy._private_ask_kept`). tests/test_privacy_buffer.py |
| Private viewing | A media server is told the playback before stopped as private viewing begins | low, conditional | Answered and written down: that is the end of a playback that was not private, as Stop tells it; nothing of the private one (docs/SECURITY.md, the transparency page) |
| Private viewing | Hibernation and crash dumps | info | Written down beside swap (docs/SECURITY.md) |
| Reports | A known title of one or two characters is not masked by name | low | Answered: the whole report is shown, editable, before Send |
| Reports | The reply hash works as a bearer value; asking for answers in one request links the reports | low | Answered: the hash only fetches answers the site already holds; the link between reports asked for together is written down (docs/SECURITY.md, the transparency page) |
| Crypto | The app's own ChaCha20-Poly1305 | assurance | Answered as before: RFC 8439's own vectors in the tests, fuzzed |
| Website | Unknown swap status still collects; encrypted swap need not mean a forgotten key | low | Answered: the server's swap is a one-time-key `.eli` device, which FreeBSD gives a new key at every boot; the statistics stop on plain swap |
| Website | Old marks without a tag are still read | low | Answered: read only until the visits sealed before the tag are gone (7 days), then removed |
| Website | A deletion that fails keeps a record longer | low | Answered: logged and tried again, shown on the admin page |


## November 2026 - an independent AI review of 1.7.1 (testing at 2312c0b)

Before 1.7.1 the review kit (`tools/review_kit.py`, 22 parts) went to an
independent AI assistant: a static review, parts 1-10 from their excerpts,
11-22 partly from the linked files (its scores for those marked
preliminary). It scored the whole 8/10 and found no critical weakness, no
way a provider's login reaches dopeiptv.org, no way for the developer to
read a synced copy, no update-signature bypass and no remote code
execution; the plain http of the home network's servers it named its most
significant concern. Fixed on testing; the rest answered:

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Logins | With no settings handed to the check yet - before the sources are read at the start - or theirs gone, a request to dopeiptv.org was checked against what had been learnt, which could be nothing (F03) | low | Fixed: the window's start and `dopeiptv --server` switch the check to fail closed first thing (`site_out.require_settings`); with no settings to read nothing is sent (`UNCHECKED`). Nothing of the app reached the site that early, so nothing changes for a person. tests/test_site_out.py |
| Logins | A login of five characters or fewer is not looked for in an address's path; the app's own headers are not inspected (F01, F02) | low | Answered: the paths to dopeiptv.org are the app's own words and hashes (a sync slot, a room id), never a person's text - a short login matched there as a word would refuse the app's own paths; a longer one is looked for anywhere; the app's headers carry its fixed words, as the third review of 1.7.0 was answered |
| Logins | Settings are plain files kept by permissions; Windows' are not checked; a file that cannot be made private can be accepted (F04, F05) | low / medium, conditional | Answered as before: another account is kept out by 0600 in 0700 (the registry and the profile on Windows); accepting is asked file by file, by name, and the default is to close (docs/SECURITY.md) |
| TMDB | Its debug trace wrote the title and query looked up, whatever played privately (F08) | low, conditional | Fixed: "<private>" for a title played privately and while private viewing is on, the request's words with it (`metadata._tmdb_trace`; AGENTS.md rule 4). tests/test_privacy_playback.py |
| TMDB | What a lookup tells TMDB; a request already sent when private viewing begins (F06, F07) | low | Answered as before: asked before each request; TMDB off, or the provider's artwork, asks nothing; a request sent cannot be called back, written down |
| Updates | The update request says the version, system and build; a site can withhold updates; no overall deadline; a file changed between check and start (F09, F10, F11) | low / medium, conditional | Answered as before: no id of any kind, written down; GitHub asked when the site does not answer; the download stops past the file's size, each read under a timeout; checked again right before it runs, and no AppImage update in a folder another account may change |
| Private viewing | A disk buffer a recording or a cast holds; memory against hibernation and crash dumps; a private cast's room checked once a second (F12, F13, F14) | low | Answered as before: the card asks, nothing stopped by itself; written down beside swap; the room is half of what is free, so a second's writing past it cannot fill it |
| Reports | Unknown secrets can survive the scrub; the reply code links a conversation (F15, F16) | low | Answered as before: the whole report is shown, editable, before Send; the code's hash only fetches answers the site holds, forgotten after 120 quiet days (the privacy policy) |
| Sync | A computer new to the slot cannot know the newest copy; the server sees sizes and times; the app's own cipher (F17, F18, F19) | low / medium, conditional | Answered as before: a copy over a month old is asked about before it is taken (`sync.STALE_DAYS`); written down; RFC 8439's vectors in the tests, fuzzed |
| Watch together | About 50 bits in a room code; the relay can delay or drop messages (F20, F21) | low | Answered as before: 600 000 PBKDF2 rounds before a guess can be tested, rooms in the relay's memory alone; every message signed and judged by its own time (`JOIN_SLACK_MS`, `STALE_MS`, `AHEAD_MS`), a delay at most a stutter |
| Website | A month's visits linked while its key lives; unknown swap still counts; old marks without a tag (F22, F23, F24) | low / medium, conditional | Answered as before: the key goes with its month; the server's swap is a one-time-key `.eli` device; the old marks are read until their visits are gone (7 days) - their reading comes out in the website's next round |
| Home servers | Plain http: someone who can change the home network's traffic can change the phone remote's page; tokens in the clear (F25, F26) | high, conditional | Answered: written down in full (docs/SECURITY.md, "The home network's servers speak plain http") - such a person can drive the remote until New address, never reach a login or a file; nothing of it is on until the person turns it on |
| Home servers | A web page's requests use up the shared budget before the cross-site check (F27) | low | Planned, and done in 1.7.2: a web page's request refused before it is counted, after who asks and the Host (`home_gate.front`'s *foreign*, `CROSS_SITE`; the phone remote's `from_another_site`) - the gate's order is the three servers'. tests/test_home_gate.py, tests/test_phone_remote.py |
| Home servers | The tuner's routes without a token (F28) | low | Answered: off by default (`OPEN_OFF`), then only the devices the person names (`open_to`) |
| Programs | yt-dlp's answer was read whole, under a timeout alone (F29) | low, conditional | Fixed: read as it comes, no further than 16 MB - past it yt-dlp is stopped and the answer refused (`ytdlp.capped_run`, `OUTPUT_MAX`; AGENTS.md rule 5). tests/test_ytdlp.py |
| Offline mode | A check before a program starts does not hold what the program then opens (F32) | low, conditional | Answered: offline mode starts no yt-dlp for a page on the internet at all, and the player's and the recorder's streams go through the bridge, which refuses the internet while offline; it is no firewall, written down |
| Backups, PINs | A weak password or a short PIN (F30) | low, conditional | Answered as before (docs/SECURITY.md) |
| Casting | Kodi's and DLNA's http (F31) | medium, conditional | Answered as before: Kodi over https where it answers (`use_https`), a login over plain http asked first; DLNA has no TLS of its own |
| First run | A stop between the connect step's requests, not during one (F33) | low | Answered: each request has its timeout, and nothing of a stopped try is kept |
| Builds | The python-dist job, which may attach to the release, took pip and the wheel's dependencies from PyPI unpinned for its smoke test (F34) | medium, conditional | Fixed: pip by its hash, the dependencies as the release pins them; every pip install in release.yml is checked so (tests/test_audit_deps.py). Planned: the smoke test in a job of its own without write access |

## December 2026 - an independent AI review of 1.7.2 (testing at 9a510eb)

Before 1.7.2 the review kit (`tools/review_kit.py`, 22 parts) went to an
independent AI assistant, with three changes made since the last round to
look at closely: the release workflow's write rights, the Linux menu
entry's launcher, and every file dialog through one module. A static
review - parts 1-10 from their excerpts, 11-22 partly from the linked
files (those scores marked provisional). It scored the whole 8.6/10 and
found no critical weakness, no remote credential theft, no update-signature
bypass, no code execution a provider could cause and no hidden collection
of what is watched. Its first priority was the launcher's folder and the
entry's temporary file; both fixed on testing, the rest answered:

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Linux launcher | The launcher's folder, when it was there already, kept the mode it had (`mkdir(exist_ok=True)` narrows nothing), and no folder above it was looked at: an account allowed to write there could put a link of its own in the launcher's place | medium, conditional | Fixed: the folder is made 0700 - narrowed when it was wider, no launcher if it cannot be -, and no launcher at all where another account may write to a folder above it (`desktop_entry._private_folder`, `selfupdate.shared_folder`); the link's temporary name is random. The entry then starts the AppImage itself, as before 1.7.2. tests/test_desktop_entry.py |
| Linux menu entry | The entry was written through a temporary file of a name one could guess, opened without O_EXCL or a refusal of links | medium, conditional | Fixed: a file made for it alone (`tempfile.mkstemp`: unguessable, exclusive, no link followed), then moved over the entry - which replaces whatever is at its place and never writes through a link there (`desktop_entry._write`). tests/test_desktop_entry.py |
| Linux menu entry | "The entry changes only as the app closes" has an exception: an update moves an entry from before onto the launcher | info | Answered: once, for an entry an older release wrote, as the app restarts for the update (`keep_up`); said in CHANGELOG.md and AGENTS.md, with the dock's second icon it can still cause that one time |
| Release workflow | The checksums job writes to the release too, so the publish job is not the only one with `contents: write` | info | Fixed in the words: release.yml's header and docs/MAINTAINING.md say both jobs write, and that neither runs anything of the builds' |
| Builds | Signing what the release's own jobs made does not say it is sound: a tampered build tool's output is attached and signed | high impact, conditional | Answered and written down (docs/SECURITY.md, "Builds are not yet reproducible"): write rights out of the build jobs stop such a tool from changing a release's files afterwards, not its own output; the attestations say where each file was made. Reproducible builds stay open work |
| Logins | Short logins inside other text; the site guard's own headers and sealed payloads; Windows' permissions; a file readable before its warning | low / medium, conditional | Answered as in the 1.7.1 round (F01-F05) |
| TMDB | What TMDB sees; a request already sent when private viewing begins; the bundled key can be read out of the app | low | Answered as before; the bundled key reads TMDB's public film data and nothing of the person's, and TMDB off - or the provider's artwork - asks TMDB nothing |
| Updates | The counting header's month of the first start adds to what the site could correlate | low | Answered: the month is alike for every copy first started then, and lets the site count copies without an id of any kind (`core/usage_count.py`, the transparency page); with the update check off (Settings > General) no check is made unless asked for in About |
| Updates | A site can withhold updates; the AppImage's folder is checked, not every folder above it | low / medium, conditional | Answered: GitHub is asked when the site does not answer; an account that can write to a folder above the AppImage can replace the AppImage itself whether the app updates or not - the account isolation the threat model rests on - and the updater makes no file another account could replace where it writes |
| Private viewing | Process memory, hibernation and crash dumps; what was sent before it began | low / boundary | Answered as before: written down beside swap (docs/SECURITY.md) - private viewing keeps nothing on purpose and keeps its buffers out of a disk's reach where it can tell; it promises no more |
| Reports | Unknown personal text can survive the scrub; the reply code links a conversation | low | Answered as before: the whole report is shown, editable, before Send; the code's hash only fetches the answers to it |
| Sync | A computer new to the slot cannot know the newest copy; sizes and times; the app's own cipher | low / medium | Answered as before: a copy over a month old is asked about first (`sync.STALE_DAYS`); RFC 8439's vectors in the tests, fuzzed |
| Watch together | No check of a message's time before the relay's clock is known | low | Answered: what keeps an old message out then is not the clock - a sender is taken only from its first message that names this stay's own id, made for this stay (`Room.receive`, `_prove`; core/together.py's docstring); time is a layer on top once the clock is known |
| Watch together | The relay still seats a member that joined a room before its credential bound it | low | Answered: such a member is an app without the credential, 1.6.10 and before, whose messages no app since 1.6.12 takes; the relay's allowance goes in the website's next round |
| Website | A month's visits linked while its key lives; unknown swap still counts; deleted files in backups or snapshots | low / medium, conditional | Answered as in the 1.7.1 round (F22-F24) |
| Home servers | Plain http on the home network; the tuner's legacy open access | medium | Answered as before: written down in full; the tuner is closed by default, a server open from before 1.6.9 is told once with Close it, and closed to the devices that used it (`_server_tell_open`) |
| Programs, providers | Native decoders read hostile media; data near the size limits costs memory and time | residual | Answered as before: written down (docs/SECURITY.md); every reader has a ceiling and is fuzzed |
| Casting | Discovery is not device authentication | medium, conditional | Answered as before: a device known by its own id is not preselected, nor cast to on Enter, when another answers under its name (`cast_dialog.known_ident`); written down |
| PINs | Four digits are few | low | Answered as before: 4 to 12 digits, six or more suggested, waits that grow after two wrong tries |
| Offline mode, first run, recordings | Not a firewall; a stop between requests; connection accounting across the window and server mode | low | Answered as before; recordings, the restream and the window's playback are counted against the account's one limit (`core/connections.py`, `services/server_recorder.py`) |
| File dialogs | No finding (10/10 for the change) | - | - |

## December 2026 - four attackers' reviews after 1.7.3 (testing at 2fcd88e)

After 1.7.3 four AI reviewers were each given one attacker to be, with the
code and nothing sent outside the computer - each proof ran the app's own
code against 127.0.0.1: **A** someone on the network path, **B** a hostile
source or file, **C** someone after what is on the person's own computer
and home network, **D** someone on the internet against dopeiptv.org, its
service and the server around it (the private server repository too). No
critical finding; nothing let D into the admin page or anyone's sync copy,
pair package, room or feedback. Every finding was checked against the code
before it was fixed; each fix has a test that fails without it.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Backup | A backup "without logins" put this computer's logins back into a playlist by its id alone, whatever server the file named (B) | high | `backup.same_account`: back only into the same kind, user name and server, and every backup address one of this computer's |
| Backup | A playlist's risky options passed the restore window unseen when they were not text (a rewrite list, `tls_unchecked: true`); `home_addresses` was in no risky list, here or in sync (B) | medium | Counted whatever their type; `home_addresses` risky in both, with its words |
| Backup | A backup "without logins" still held them inside addresses: History, scheduled recordings, saved web addresses, a Plex token in a picture, the webhooks (C) | medium | Every value looked through: a source's login a mark put back only into the same account here, any other one removed, `nerd_hooks_urls` left out; no file written while a known login is still in it (`LoginStayed`) |
| Player | A pinned certificate was compared on a probe connection, kept ten minutes, and the stream went over another that nobody checked (A) | medium | The pinned host read through an alias, the pin compared on the very connection the stream comes over; the addresses its playlist names in full read by the bridge too (`core/hls_rewrite.py`), so every https host the player or recorder fetches through it is checked on its own connection |
| Player | mpv followed a playlist the channel's address answered with, to rtsp, rtmp, mmsh, gopher - past the bridge and the app's judging (B) | medium | `media/open_guard.py`: mpv's on_load hook judges every entry by the source's own rule; the mpv recorder reads with `--demuxer=lavf` |
| Player | mpv's yt-dlp hook ran on any http address that failed to load, outside the bridge (B) | medium | The hook takes `ytdl://` alone; the person's own address that fails is tried through yt-dlp once, as before |
| Player | A rewrite rule switched the source's judging off for every address it touched (B, Nerd) | medium | The source's word judged as the source's always; only a host the person typed into the rule is theirs |
| Plex | A plain-http twin of each local https connection, proven by the server's public id - the token in clear (A) | medium | No twin, none kept; plex.direct names reached at the address they spell, no DNS, the certificate checked |
| Recordings | A recording's sidecar kept the channel picture's address with its token, 0644 on a shared folder (C); it was read with plain json.load (B) | medium / low | No address with a login kept, one from before removed as the folder is read; read as from outside (64 KiB, no link, depth, types) and fuzzed |
| Phone remote | It named what plays during private viewing - channel, programme, episode, a recording's title (C) | medium | Nothing of what plays while private; a track keeps its language alone |
| Website | A handful of addresses could use up a budget everyone shares: feedback, rooms, sync, the waiting list (D) | medium | A share per network a day (an IPv4 address by its /24, IPv6 by its /64); rooms where one member spoke make way |
| Bridge | The rest of a kept-alive connection was piped as it came - the bridge's key and an alias's token to the server (A) | low | Each request read, checked and sent on its own connection |
| Sources | A box's or media server's login on plain http to the internet without a word (A) | low | The note for every kind that sends a login; a media server asked over https first |
| Webhooks | A redirect followed anywhere, the token with it (A) | low | No redirect followed |
| Player | The environment's `no_proxy` sent hosts past the bridge (B) | low-medium | Kept from libmpv (POSIX); Windows written down as a limit |
| Recordings | A title in the command after a recording could be read as an option (B) | low | A filled-in argument is never an option |
| Remote API | The shared playlist carried the token that drives the player (C) | low-medium | A token of its own for the playlist, guide and streams; a playlist saved before must be fetched again |
| Cache | A portal's lists and an M3U's address map, with logins, at 0644 in 0755 folders (C) | low | The cache folder 0700, those files 0600 |
| PINs | Tries over the phone remote and the remote API counted apart, in memory (C) | low | The window's own kept count |
| Second start | A command handed to whoever owned the socket's folder (C) | low | The folder this user's alone, and the peer's uid on Linux |
| Private viewing | A failed catch-up try saved which channel and when (C) | low | Kept in memory while private |
| Kids profile | A web page, and other titles, to an external player without the kids profile's door (C) | low | Every external player asks it first |
| Playlist files | A playlist file could name smb:// on any host - a Windows sign-in sent there (B) | low | A network share only on a host at home |
| Website | IPv6 each address counted alone; the release mirror took any signed list under any tag; an admin's name locked their password sign-in; card testing; admin changes without a fresh sign-in; the counter, the owner's hint to Stripe, any push endpoint (D) | low / info | Fixed on the website branch and the server repository: /64 everywhere, the app's version rule and no older release, a known browser never locked out, an hourly ceiling on payments, a passkey or password again before account changes and `__Host-` cookie, a file counted once a day per visitor, the hint gone before Stripe loads, the browsers' push services alone |
| Website | The waiting list takes anyone's address | low | Written in the privacy policy: not checked to be yours, removed on request, looked over before anyone is invited |
| CodeQL | Alerts in the tests (fake servers, sockets for a test) and five in the app: NextPVR's MD5, sockets on every interface in server mode, mDNS and HDHomeRun, a surrogate range in boxes.py | answered | The tests left out of the analysis (`.github/codeql/codeql-config.yml`); the five are the protocols' own or by design, as in November's round |

## December 2026 - a check of those fixes (testing at d528774)

Before the fixes above went out, a fresh reviewer was given them alone -
each fix, its test and the attacker it answered - and asked to break them
again, with proofs run against 127.0.0.1 as before. It found one fix that
still leaked a login and nine that could be got round; each one below has
a test that fails without its fix.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Backup | A restore filled a "without logins" mark wherever it stood once the playlist was the same account - a file could put this computer's password into another server's address, a web stream or a picture of its own | high | `backup`: a mark filled only on its account's own host and port |
| Backup | A login shorter than six characters, or of digits alone, was looked for only as a whole path piece or query value, and the last look judged the same way - beside the user name in a CDN path, after a dash, encoded in a proxy's query, as base64 of the address, it stayed | medium | Found as a token anywhere a login can be, in each encoded form; the last look the same |
| Playlist files | A share outside the home slipped past inside mpv's wrapping protocols (appending://, mf://, archive://, a disc's device), as an NT path (`\??\UNC\`, `\\?\GLOBALROOT\Device\Mup\`) and with ideographic or full-width dots in its host | medium | Each read as mpv and Windows read it; the share judged on its host |
| Rewrite rules | A bare host in a rule's replace text was the person's whatever port and protocol the source wrote - telnet or ssh at home from a source on the internet | medium | A place is the person's only when the rule fixes its port or scheme too |
| Plex | A plex.direct name was spelled to its address with no lookup over plain http too, and a source on the internet could name one over http | medium | Spelled only where TLS runs over the connection; plain http to plex.direct from an internet source refused |
| Jellyfin, Emby | A server typed without a scheme fell back to plain http when 443 did not answer, and the password went in the clear | medium | Plain http to a server on the internet only once the person says so, before anything is sent |
| Bridge | The playlist rewrite missed forms FFmpeg reads as an address (a bare CR or NUL ending a line, an unquoted or later `URI=`, a line past 4095 bytes, a host past the cap) - each a tunnel nobody checked for the recorder, a cast's converter or server mode's copy | medium | Lines read as FFmpeg reads them; a bridge handed to a program that checks no certificate refuses a tunnel to any https host it should check (the player's unchanged) |
| Bridge | A scheme-relative `//host/x` in a playlist or redirect went on over plain http; another host's alias took "foreign" from its parent alone, so the stream's own server named through a host alias handed the source's headers on one level down | medium | `//host` takes the real address's scheme; foreign judged against the stream's own server however deep |
| Player | Behind Nerd's or the source's proxy, the player skipped the route's bridge and a pinned certificate was compared nowhere | medium | The pinned host read through the route's bridge going on through the proxy |
| Bridge | A playlist read whole lost the server's own headers - a CDN's segment cookie with them; a host alias long gone still counted toward its stream's cap | low | The server's head kept but for framing and range; only live aliases counted |
| Player | On a libmpv older than 0.36 the open guard refused the rewind buffer's own reopen for a source on the internet | low (stability) | The reopen told to the guard as the app's own |

## December 2026 - server mode, standby and the recorders (testing at cbcfebc)

Before the server's API was built on them, a reviewer took the parts it
stands on - the two recorders and their claims, standby and power off,
server mode, the HDHomeRun tuner and the new terminal commands - as a
device or web page at home, another account on the computer and a hostile
source, and looked as hard for ways to lose a recording. Each finding
below was shown against the code and has a test that fails without its
fix.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Recordings | A job whose time is no clock's (`Infinity`, `1e999`, from a restored backup or an edit) raised in the recorder's tick every five seconds - no job after it ever started, and the server's status raised on it | high (stability) | A job's start and stop taken only finite and in a clock's range |
| Server | `dopeiptv --server` kept Python's own excepthook, so PyQt6 ended the process on any exception out of a timer | high (stability) | An uncaught exception logged and the server goes on |
| Server | Closing the terminal or ssh session (SIGHUP) killed the server outright - no clean stop of what recorded | medium (stability) | It stops as SIGTERM does; a hangup `nohup` ignores stays ignored |
| Restore | A second `--server` started beside a running one put a staged restore in place under it | medium | It waits while another server is present too |
| Tuner | The HDHomeRun discovery ended on any socket error | low-medium | It goes on, giving up only after twenty errors in a row |
| Power off | "Power off when recordings are done" in the window did not count a device watching through server mode | medium (stability) | Counted, as the standby server already did |
| Servers | A request line that is no address (`GET http://[x/`) raised in server mode, the remote API, the phone remote and the browser sign-in's listener - no answer and a log line each time | low | Answered 400 |

What it could not show - two recorders scheduling one airing in the same
instant, a sync review racing a server's round, more than 500 claims - is
in its report; a 192-bit token behind a 0.25 s wait per wrong guess was
judged out of reach.

## December 2026 - the server's API, step 1 (testing after cbcfebc)

The API on port 3676 was reviewed as it was built: a device or web page at
home, someone on the network while a device pairs (a code guessed or
replayed, a man in the middle with a certificate of their own), a paired
device reaching past its scope, another account on the computer, and the
new dependency. TLS, the pairing proofs (bound to the key's pin, the
server's id and both nonces, the device's proof to the device as sent),
revocation and token rotation, scopes, the files' permissions and
dopeiptvctl's credential held.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Kids devices | A kids device got channels of a category the source does not list (a kids profile never sees one) | medium | Only listed categories; a source whose categories cannot be read gives a kids device nothing |
| Pairing | Behind a reverse proxy on the server's computer every request comes from loopback, so the plain-http page made and showed a pairing code to anyone holding the page's token | medium | A request that says it was forwarded is never "this computer"; a proxy that says nothing is written down as a limit |
| API | An address that does not read answered 500 and logged a line each time, no token needed | low | Answered 400, nothing logged |

Left for the maintainer: whether the page may count the server's own LAN
address as "this computer" (a rootless container's forwarder can make
every client look like it), a kids device and "Only what a grown-up
allows", a category renamed to an adult name in the app, and the page's
token handed to the browser in its address.

## December 2026 - the maintainer's decisions and the page opened by approval (testing at 7e717c9)

The maintainer's answers to the two reviews above were built - power off
handed to a running server with a taken or refused answer, a standby server
that cannot record ending at once, a crashed recorder's job taken over at
the next start, a kids device bound to a kids profile, the pairing code
shown to loopback alone, and the server's page opened with no secret in its
address: a browser shows a short code and waits until the person allows it,
and its session is kept per port in the tab, sent in a header of its own,
never a cookie. Each part was reviewed again as it was built, as a device
or web page at home and as another program or account on the server's
computer.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Recordings | A recorder that started took over a crashed one's recording that rode what played privately, by its title - into the log, the server's page and paired devices | medium (privacy) | A private claim is left alone, as a closing window never carries a private recording on |
| Server page | A browser that asked to open the page, with no token, was told the command that allows it with this copy's full path - often holding the person's name | medium (privacy) | A browser on the network gets each program by its name alone |
| Server page | Four devices at home asking in turn held every waiting place and spent the shared budget, so this computer's own browser got 503 or 429 | medium | This computer's browser has a place and a budget of its own |
| Server page | After Open in the browser the window asked at once about whichever browser had waited longest - a device at home could have its code in the question the person expected for their own | medium | Only this computer's browser is asked about at once; one on the network waits on its card |
| Server page | Another program or account on the computer asking from loopback after the person's browser took that one's place in the question | low-medium | The first browser of this computer to ask after the press keeps its place; a second waits on the card and the question says one more asked |

What stays, written down as a limit on the transparency page: the session
crosses the home network in plain http, the code is what the person
compares, and another program here that asks before the person's own
browser is the one the question shows.

## December 2026 - films and series as .strm files, the trailer and the guide's new fields

A reviewer took the round that writes a source's films and series as `.strm`
files for Jellyfin, Emby and Kodi and serves them at `/vod/`, the trailer in
the detail form and the guide's categories and episode numbers, as someone
who can write the export folder (a share), a device at home, a media server
mid-scan and a hostile provider. The key of its own (192 bits, only its hash
kept, constant-time, counted when wrong), the leaks (no provider address,
login or key in a file, log, header or redirect), the hidden, locked and
adult rules on `/vod/`, the one-connection rule, the parser's bounds and the
trailer's strict YouTube key held.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Export | A provider's passing empty answer for one series deleted every file of a series still listed | medium | Its files kept, the series counted as not read |
| Export | The manifest in the export folder could make the app overwrite or delete any `.strm` file it named | medium | Only a file holding one of the app's own `/vod/` addresses is touched; `:` and control characters refused in a name |
| `/vod/` | Someone who can write the export folder could widen what `/vod/` serves through its manifest | medium | The maintainer's answer: the app's own record (0600, beside the settings, matched by folder) decides; the manifest only narrows it; Forget removes the keys alone |
| `/vod/` | While the window was busy the keys read as none, so a media server's right key counted as wrong - ten shut it out mid-scan | medium | Keys that cannot be read answer 503 with Retry-After, nothing counted |
| Portals | The export and `/vod/` would page a Stalker portal's whole catalogue | medium | The maintainer's answer: no export for a portal, said in the dialog; `/vod/` answers 404 for one before any request |
| Export | Files written in place - a media server could read an empty one, a crash left one the app no longer took for its own | small | Written beside it and moved over it |
| `/vod/` | Two first requests each fetched the whole list; the provider's size passed on for a body unpacked on the way | small | One fetch shared; `identity` asked for, no size for a packed answer, the server's own headers |
| Export | A film phase cut short was not finished on the next round; films kept a dead key after a new one | small | Finished when carried on; films re-addressed with no provider request |

## December 2026 - player round 2: skip marks, timeline pictures, clips, multiview sets, the refresh rate, deinterlacing

The round's seven features were reviewed with playback first: what mpv is
told for anyone who chose nothing new (play_ops' existing scenarios word for
word as before), observers and references to the core, the window's thread,
what a failure leaves playing, and the programs started.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Refresh rate | Closing the app in full screen never put the screen's rate back: the app leaves through `os._exit`, so `atexit` never ran | high (stability) | Put back as the window closes, waited for a moment at most |
| Refresh rate | An estimated frame rate that moved could switch the screen's mode every second | medium | Acted on only after three steady looks, once per stream |
| Refresh rate | `xrandr --query` probed the outputs again - a frozen picture on some drivers as a stream starts | medium | `--query --current` |
| Refresh rate | The pop-out full screen on another monitor switched the main window's screen; moving the video left the first one switched | medium | The screen the video is on, and the one left put back |
| Deinterlacing | The player held its mpv core strongly for deinterlacing - a crash in libmpv on close | medium (stability) | Weak references, as every other listener |
| Recordings | ffmpeg read a recording - whose bytes came from a provider - with no protocol limit (rule 8): a playlist dressed as a `.ts` could make it fetch | small | `-protocol_whitelist file` on every ffmpeg and ffprobe that reads one |
| Refresh rate | The leftover rate after a crash was put back on the window's thread at start; Xwayland taken for X11 | small | On its own thread; a Wayland session never switched |

Left as built on purpose: a clip of what plays privately is saved only after
a question with Cancel as its default, with no title, channel or sidecar, as
Save a picture and a recording are.

## December 2026 - the sport view, channel matching, Schedules Direct and podcasts

A reviewer took the round as a hostile feed, a hostile guide service, a
backup put back and a person who signs in with a wrong password. The
feeds' and services' answers (size caps, no DTD, depth limits, numbers and
text cleaned), the Schedules Direct login (only its SHA-1, kept as a login,
never logged), rule 1 (Apple asked only on a search with the words alone,
Schedules Direct only for a source it is on for, a feed only when opened or
added) and private viewing held.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Schedules Direct | A failed read - the service down, an account expired, a wrong password - signed in again at every look at the guide, which risks their lock-out; the copy on disk was not shown meanwhile | medium | Asked again after an hour at most; the copy shown meanwhile |
| Schedules Direct | A clock ahead made every request sign in again; one airing dated year 9999 failed the whole guide; a copy stamped by a clock ahead counted as fresh for ever | medium | A token kept an hour at least; moments read within the copy's range; a fuzz target for answers to XMLTV |
| Podcasts | A subscription's picture address kept in the settings - from a backup put back - was fetched without being judged, so it could name a home address | medium | Every stored picture judged before it is fetched |
| Guide | The source's own guide failing for a moment replaced the copy of both with Schedules Direct's alone, the source's channels without a guide until the next refresh | medium | The copy stays; with none yet, the added guide alone shows |
| Podcasts | A feed cut off mid-read logged requests' error with its address; dates far ahead raised on Windows | small | One error of its own; dates bounded |

Written down as limits: a private feed whose address is its login stays in a
backup without a password; Apple sees the words of a search and a feed's
server the address of whoever reads it.

## December 2026 - priority, retention, comskip and the wake for recordings

The recording round was reviewed with one rule above the others: no
recording may be lost. The programs started (argument lists, full paths,
nothing of a title in the PowerShell script), comskip's output read as
outside data, the wake never set for a past or running job and private
recordings never analysed held.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Retention | Two episodes back to back with "keep the latest 1": the second was deleted while it was being recorded | high (data loss) | A file written to in the last five minutes is never deleted, the one just done aside |
| Retention | A recording in two parts - carried to the server, cut by a crash, stopped for a higher priority - lost its first part when the second finished | high (data loss) | Parts carry their airing, are counted once and deleted together |
| Priority | A higher priority stopped a lower recording even when that made no room - the lower lost its rest and the higher still did not record | high | Stopped only when the connection count says it makes room |
| Priority | In `dopeiptv --server` the stopped recording took the room straight back, so priority never worked there | high | The lower lets the higher start first |
| Retention | A recording playing now, or the `.ts` an MP4 was made from, could be deleted on its own | medium | What plays is never deleted; the `.ts` goes only with its MP4 |
| Wake | The wake stayed set after the app closed: the computer could start at night with nothing to record | medium | Taken away at close unless a server runs on; it wakes from sleep |
| Wake | A systemd timer that had fired was never taken away | small | Its "not loaded" counts as gone |

## December 2026 - the home server's API, steps 2, 3, 6 and 7

The desktop as the home server's remote (pairing, the pinned key, the
relay for its recordings, recording on the server) and the server's
event stream, `/metrics` and Xtream output were each reviewed against
the rules before they went in. Nothing let a device in without its
token, and no token reached a log, an address or a program's arguments.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| API calls | A call that timed out on the host's thread still ran later: a job added, a file deleted after the 503 | high | Marked abandoned under a lock; the runner skips it |
| One connection | A job scheduled on the server was not counted against what this computer plays | high | Asked first when the account's limit is 1 or unknown |
| Per device | Jobs, rules and recordings were the whole household's for every device | medium | A device without admin sees and changes only what is on its own lineup |
| Search on the network | `--no-discovery` left UDP 3676 answering; the answer was larger than the question; the port could be shared | medium | Closed with the flag, never larger than the question, its port its own |
| Relay | Closed under a paused recording still loaded | medium | Held while the player has it |
| Limits | No cap on jobs or rules over the API | medium | 500 jobs, 200 rules |
| Events | A replay of more than the queue ended the stream as too slow; ids could repeat across runs | medium | `reset` past the queue; ids carry their run |
| Xtream | Two reads of the lineup in one request gave a 500; a stream went on after the output was turned off or its channel left the login's lineup | medium | One lineup per request; a stream ends within seconds |
| Backup | The Xtream and metrics switches came back without server mode | small | Kept as they are here unless server mode is brought on |
| Small | The relay's key unmasked in the log; no overall deadline on the server link; a server recording cast with a loopback address; `/metrics` unpaced | small | Each fixed |

## December 2026 - small items: skip intro, the multiview window, podcasts on the phone, the podcast country, guide matches

Reviewed before it went in. The phone remote's podcasts go through its signed
requests and play only what was listed; the podcast country sends only a
store code from the app's own list, and only with a search the person typed.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Multiview | Where the desktop ignores a raise, View > Multiview did nothing, press after press | medium | A second press shows the grid anew, a third closes it |
| Multiview | The "grid in front as the menu opened" reading could go stale without the menu's close | low | Timed, and cleared by another View action |
| Guide matches | A kept match could not be undone with Nerd off | medium | "Guide channel: back to automatic" on the channel's own menu |
| Phone podcasts | A failed read was kept as an empty list for ten minutes; a feed's version by its object id | low | Failures not kept; the version a hash of the episodes |
| Small | A declined play answered ok to the phone; the stored matches parsed on every call | small | Each fixed |

## December 2026 - the home server found by Bonjour, the pairing QR, a demo server

Reviewed before it went in. The mDNS answer reads only its own questions, with
bounded names and pointers, says nothing but the server id and its port, and
answers only this computer's own home networks; the QR is design 7.3's text;
the demo server lives in a folder of its own and never reaches the person's
settings.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| mDNS | Any private address was answered - a VPN peer got the home addresses; a multicast answer could leave on an unknown interface | medium | Only this computer's own home networks; no multicast answer without its interface |
| mDNS | The question echoed lower-cased; a legacy answer could pass its size; the pacing was per answer combination; a v6 asker got every interface's IPv4 | low | Each fixed |
| mDNS | Sharing 5353 with avahi under another account on Linux | low | The limit written down |
| QR | Its addresses could all be container bridges | low | The default route's first, bridges and tunnels left out |
| Demo | A marked folder's contents were trusted - a planted link could lead to the real settings | low | The mark and every part checked: no link, this user's |

## December 2026 - the demo server on a Mac

Reviewed before it went in. Every folder and the main settings are asked of
one place (core/app_folders.py): the demo's own parts while a demo runs,
otherwise exactly what each place asked before - the review compared each
moved call site with the old expression on Linux, macOS and Windows and
found none changed. A Mac server reads its interfaces through QtNetwork,
which Linux never loads.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| ffmpeg | Homebrew's prefix is writable by the admin group, so its ffmpeg was never found | medium | Group write accepted only for macOS's admin group (its members may sudo); other-writable and a foreign owner still refused |
| mDNS | The loopback interface rule (macOS's lo0 holds fe80::1) applied on Linux too | low | macOS only; Linux as before |
| Interfaces | bridge0, a Mac's Thunderbolt Bridge, counted as a VM's bridge | low | Only bridge100 and on are virtual |
| Interfaces | Apple's tunnel names could have changed Linux | low | macOS only, tested on Linux |
| Docs | What changed for every Mac user, not only the demo, was not said | low | SECURITY.md and FEATURES.md say it |
| Tests | The fake Mac's run needed QtNetwork to load on Linux; app.py was exempt from the folders rule as a whole file | low | Each fixed |

## December 2026 - the tuner's door when server mode is first turned on

Found by reviews of the server's settings over its API, in the code that
was already out. Nerd's server card stored the switch alone when server
mode was turned on for the first time, so the server's first start read
the switch as one from before 1.6.9 and stored the open door - every
device on this computer's networks could use the tuner without its token,
while the card said nobody and the window's card then said it was kept
from before 1.6.9.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| The tuner's door | Server mode turned on for the first time opened the tuner to every device on the home network unasked (since 1.6.9) | medium | The door is stored with the switch, as the card shows it; tested on the real card, and that a switch from before 1.6.9 is still the server's to settle |
| The window's card | The open tuner's card stayed up after "nobody" was chosen in Settings; its "Close it", answered late, let in by address the devices that had used the tuner (since 1.6.11) | medium | The card goes once the door is no longer open to every device; "Close it" acts only on a door still open |
| Those it opened for | The card those versions showed called the open tuner a setting from before 1.6.9, so a person who dismissed it may never have chosen it | medium | Said once more, with honest words, to anyone told before whose tuner is still open to every device (the maintainer's choice); the server's log line says the same |
| A restore | Found by the review of this fix: a restore that put back an open tuner on a computer already told kept the mark, so nothing was said | medium | The mark lets go when server mode is put back; a card gone unanswered sets no mark |
| A restore without server mode | A backup that brought no server mode took the door away and left the server's device id, which `dopeiptv --server` reads as a server from before 1.6.9 - every device | medium | The door stays as here and none comes by itself; the window's card never infers an open door from a device id |

## December 2026 - the server starts with the computer

Reviewed before it went in, three times over. It starts this very copy as
`dopeiptv --server` - an argument list, never a shell, nothing secret and no
environment in the entry - through a systemd user unit, a LaunchAgent, the
Run key or, in the Flatpak, the desktop's Background portal; only an entry
of its own is ever touched, and a program another account could change is
never written into one.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| What starts | An $APPIMAGE inherited from another AppImage (a terminal, an IDE) became what starts at every login - also standby's, self-update's and the desktop entry's | medium | Taken only when this process is that AppImage (frozen, its program inside $APPDIR); said once when it is not |
| Reset all | The entry stayed after Reset all, and in the Flatpak the switch then read off | medium | Reset all turns it off first, off the window's thread; what could not be undone is said |
| Our entry | A unit with a drop-in beside it read as off while it still started, and could not be removed from the switch | medium | Shown on, with what is beside it; turning it off removes it |
| Reading back | systemd's line rules (only "\n", a trailing "\"), an invisible character, a second ExecStart, a drop-in folder, a Run value it would not know again | low | Each read as systemd and Windows read it; anything more is not "on" |
| Trust | A checkout's package judged by its top folder alone; a symlinked unit folder; a file gone mid-walk | low | The whole package walked, links refused; the link's target judged; a vanished file skipped |
| Changes | A failed re-enable deleted a working unit; the update hook could raise after the swap; a program merely missing moved the unit | low | The previous unit put back; the hook never raises; moved only from the old file |
| Portal | A failed subscription, a listener freed on the wrong thread, an unheard answer, the exit held | low | Each checked; an unheard answer is "unknown" and Reset all still asks |

## December 2026 - watching through the server

Reviewed before it went in, nine times over, server and window apart, each round's fixes checked by the next. A
device watches a live channel through the home server's own rewind buffer -
one provider connection however many watch - with a session read by its
token or a 128-bit key kept only as its hash; anything else it plays straight
from the provider is told to the server as a hold, so the account's limit is
counted in one place. The window's playback path asks the server first for a
source it serves, and never for one it does not.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| One connection | A refused channel change could take its old channel back over the limit - a live channel of the same key overwritten, a count not made when the channel it meant to join went meanwhile, the box's tuners not asked | medium | The viewer put back on a live channel of its key, else counted again and the box asked before anything opens; never opened on a count it did not make |
| One connection | A recording due before the server's counts arrived opened its own connection beside a device's | medium | It waits for the counts, then is judged by them; what is at hand only when the server is known down |
| One connection | A refused zap, a reconnect, a film's end, a play while the server was away: holds ended too early, never told, told twice, or a needless question and two connections for seconds | medium | A hold ends only after what replaces it opened, an untold one is told once the server is back, one at a time; this computer's own ended connections taken out of the counts before it asks |
| Private viewing | A device's private session could reach the server's disk, keep its name in a log line, or turn the host's own picture private when both shared a channel | medium | In memory or not at all; a device's private mark kept apart from the host's; nothing named before it is marked |
| Logos | Fetched by the server for its devices: redirects, logins, home addresses, the cache outside a demo's folder | medium | The source's route, redirects by hand, headers only to its own server, never with a login, never home or this computer for an internet source; PNG re-encoded, SVG never decoded; capped in size and time; the cache in core/app_folders |
| Stability | The window's thread waited up to 2 s for the server's counts, every minute from the recorder; a channel the server refused never reconnected; the loading indicator stayed; a held answer replaced a channel picked meanwhile | medium | Late answers posted back to the window's thread, never waited for from the recorder; reconnects go on; each ask owns its indicator and is dropped once stale |
| Questions | The recording guards' answers carried out before the server could refuse; a stale answer started a recording; the tuner question counted a recording the answer stops | low | Asked first, carried out only once the play goes ahead and only for the recordings asked about; without a served source the old order exactly |
| Scope | Who holds the account named to devices that should not see it; a kids profile's or a locked category's title in a hold | low | Without the record scope only "the server"; titles only where the lists would show them |
| Counts | One blocking call per source per status request; a failed count read as 0; tuners.changed with a stale count | low | Cached two seconds, one ask at a time, the last good value kept, events only with fresh counts |
| One connection | The desktop did arithmetic on the server's counts after its own ends: a channel another device still watched read as freed, so on a limit of 1 a film opened beside it unasked | high | No arithmetic on the counts: after an own end they are marked not known and asked again, the end waited for on its way; only a direct hold's own end is taken out, as a hold is never shared |
| One connection | Counts after Stop or a zap kept an ended session for minutes: a waiting download never resumed, a running one stopped on each zap; this computer's own session counted on a cast, so it asked every time | medium | Asked once after each own end; readers that ask nothing wait quietly while counts are marked; the player's own session freed for a cast of it |
| One connection | A recording that had to make way did not stop a player reading through the server; a cast, a multiview cell or a recording taking over left the server's channel open for its grace; external players not all counted, an ended one's hold kept | medium | The player stopped either way; the session ended at once unless another device watches it; every external player counted, its hold ended before the gates ask |
| One connection | An external player's hold handed on across sources; the player's channel read as freed when the server's word on another device watching it had not come | medium | Handed on only within its source; the channel counted as kept unless the word is fresh; a recording never stops a channel another device watches - it is held and said |
| One connection | Every device could hold one connection per served source, so a TV asking each source in turn held every account | medium | One hold in all for any device but the desktop; the desktop's only on sources served to it, never over the source's limit, a renewal ended once its source is not served; the cap binds again |
| One connection | Counts over a minute old that did not come in time decided without a question; a recording's wait for the word decided on the wall clock and asked again in a storm at its deadline | medium | Not known, so the question that already exists is asked; one ask at a time, a monotonic clock, the recording held and said, decided once the word comes |
| Privacy | An address opened by hand could be told to the server as a hold, its title with a login in it | medium | Never told; a hold's title never carries a login |
| Server | A channel gone between two locks joined without the box or the guards asked; private viewing begun while the box was asked not respected in the tuner's name; a dead session set apart for nothing; three failed counts said as a full account | low | Asked again before a connection opens; named as each line is written; set apart only once the device's session exists; 503 unavailable |
| Honest limit | A device that joins within two seconds of the word being asked can go unseen, so the desktop may open one connection more | info | Written down in the design note; an ask on the server that holds only if there is room would close it - assessed and left for a later round (docs/MAINTAINING.md) |
| One connection | Found by the check after the ninth round: any device but the desktop has one kind of hold for every source, and an ask of a second source made while one of the first was on its way took the first's answer - the second source never counted | medium | The waiting ask compares the source too; it waits, then holds its own |
| One connection | Found by the same check: a desktop paired as a kids device was told every served source but its hold refused on one its lineup had no channel of, so the film it played there was never counted and a TV could open that source past its limit | medium | The desktop's hold is taken on any source the server serves, kids or not, never over the source's limit |
| One connection | Found by the same check: three tries that could not be counted, now a 503 rather than a full account, made the desktop play on counts held | medium | A server that answers it is busy is up and its account being taken: asked, never played on counts held |
| One connection | An external player's hold refused for the source's limit after the core failed, or after going over and stopping the player, untold until the next tick; old counts with a slow server ask the "not known" question after a quiet spell | low | Written down for the later round (docs/MAINTAINING.md) |

## December 2026 - favourite folders' marks, Home's favourites (#75), the trailer, NFO files

Each reviewed before it went in, then the three together once more after
their fixes. What came of it:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Private viewing | NFO files: a title playing privately could still be looked up on TMDB by another name its row goes by (the NFO's own title, its original title, the folder's) | high | Every name a row goes by is the private playback's (`privacy.more_titles`); the worker checks them all before any request |
| Outside data | NFO files read without bounds on size, nesting and text; a guide or NFO declaring an escape codec (`unicode_escape`, `undefined`) went past the encoding check | medium | `NFO_MAX`, no DTD, depth and element caps, text capped as it is read, ids by strict patterns, numbers in range; `safe_xml` refuses the `*_escape` and `undefined` codecs |
| Local files | A cache file written without `O_NOFOLLOW` or a part file; lone surrogates in a name broke the write | medium | `core/cache_file.py`: 0600, `O_NOFOLLOW`, a part file and an atomic replace; surrogates written as "?" |
| Trailer | A web page's parts with fragments (DASH segments) and an answer naming a home or loopback address could be handed to the player | low | yt-dlp's format filter refuses fragments, checked again on the answer; its addresses judged as an internet source's (`stream_address.refusal(internet=True)`) |
| Trailer | An external track's title was its address - a web page's sound holds tokens and the person's IP address - in the menus, TV mode, multiview and the phone sheet | medium | `media/tracks.shown_title`: no title for a track whose file is an address |
| Trailer | Found by the joint review: a web page sent from the window to a multiview cell was opened with the active source's headers, user agent and proxy, through the bridge - the provider's token sent to the video host | high | The cell knows what the docked stream is (`_alone`: a web page or an address opened from outside the lists) and gives neither the source's options, a web page never the bridge; the cast window names tracks as the menus do |
| Favourites | A folder locked in one source showed its titles elsewhere; the lock shut or opened was not followed outside the category column; the guide's favourite channels kept a locked folder's | medium | One lock for a folder across sources; `ParentalControl.on_change` followed everywhere; locked folders left out of the guide's favourites |
| Favourites | A badge's star unreadable on light themes; a colour Qt cannot read drew black | low | `BADGE_STAR` at 7:1 on every theme; any spelling Qt reads |
| Home (#75) | Found by the joint review: Series' ★ folder followed Series' recently-updated default while Home showed the same folder in the person's own order; an order chosen in 1.7.3 for a ★ row was lost | low | A ★ folder never takes that default; 1.7.3's choice carried over once to the folder's one order |
| Home (#75) | Found by the joint review: with a page opened over Home, the poster's button played the list's row under Home rather than what the column showed | low | It plays what the column shows |
| Honest limit | A guide or NFO declaring UTF-16 together with an escape codec is not checked for the codec; no DTD gets through either way | info | Left for the next security round (docs/MAINTAINING.md) |

## December 2026 - running the server from the app, and its switch out of Nerd

A paired admin app changes the server's settings over its API (port,
tuners, sources and categories, the tuner's door, devices and their
tokens), the desktop joins the household's sync through the server, and
server mode's switch moved from Nerd to Settings > Home server. Reviewed
in two rounds before it went in, the switch's move once more after it:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| The tuner's door | A device opening the door to the home over the API also marked the old open tuner as told, so the desktop never said it was open; narrowing it left a card naming the open door up | medium | Only a widening clears the mark; a narrowing takes the card down; the card names who opened it now (`K_OPEN_BY`), a backup's door as the backup's, never marked told unanswered |
| Admin app | A wider door, channels for adults, the Xtream output or `/metrics` turned on from a device went through unasked | medium | The desktop's admin cards ask first (`message_box.confirm`, danger, No the default); the server warns back in plain words (`server_settings.warnings`) |
| Devices | A device revoked, or one that asked for a new token, kept the stream and the event stream its old token opened | medium | Both end within seconds; the old token opens nothing |
| Port | A port a device set could be the API's own, another of the app's servers', or one in use - stored before it bound | medium | Refused with 409 before anything is stored (the page binds first, as the API's PATCH does); a move on its way never starts a stopped server again |
| Settings window | An open Settings window wrote back, on Close, the door, port, tuners or sources an admin had changed over the API meanwhile | medium | A page writes a key only once its control changed there; what changed behind it is followed |
| Join through the server | The join round's lock was kept after a failure before its thread started; sync turned on meanwhile was not looked at again | low | Let go on any failure; checked again under the lock |
| Backup and sync | Who opened the door, and the told mark, could travel to another computer | low | Out of every backup and sync, by name |
| The switch's move | Moving server mode out of Nerd could have started a server that never ran - a switch left on while Nerd was off - and a first switch-on with no door stored would read as a server from before 1.6.9, open to every device | high | Settled once at the start (`home_server.settle_switch`): one on while Nerd was off turned off, one on with Nerd on kept; a page only looked at writes nothing; the first switch-on stores the door shut (`OPEN_OFF`); a backup carries the settled mark with the switch |
| Kids profiles | Server mode could be turned on or off from a kids profile through Settings or a backup put back | medium | No card for a kids profile, Settings' commit refuses the key, a backup restored there leaves server mode as it is (`backup.without_server`) |
| The API's query | Every value was cut to 128 characters: a guide asked for about twenty channels lost the last ones, or read "29" as "2" and answered a channel never asked for | medium | `streams` read whole (`server_api.WHOLE_FIELDS`), the whole query still at most `QUERY_MAX`; a test fails without it |
| With Nerd off | Server mode now runs while Nerd is off: a setting read through Nerd would read as off | info | Checked: every server setting is read directly; only Nerd's other networks go through Nerd, and off they leave the server's own networks as home - narrower |
| Honest limit | In Docker the other networks and the API port arrive only through a backup put back with `--restore`; logos are cached a day with no ETag | info | Said in docs/DOCKER.md and docs/design/server-api.md |

## December 2026 - small open items: logos' ETag, the server's run flags, a hold only with room, Home's bands, no test on the internet

Five items left open, and two the owner found while testing (the port's
words, a gap on the server's page). Each reviewed before it went in, then
together once more. What came of it:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Tests | A test run asked dopeiptv.org, GitHub, Trakt, Simkl and radio-browser.info for real: a window starting in a test checked for updates and filled its places, and Simkl's sign-out test revoked a token at the real Simkl | medium | No test reaches the internet (`tests/no_internet.py`): a global address refused at once in the test process and in every program a test starts (a sitecustomize first on their PYTHONPATH), the machine's proxy left out of the run; Simkl's test revokes at its fake |
| Server's port | The tuner's port stored as the phone remote's read "in use by another program" | low | A port of the app's other servers as set (`home_server.app_ports`) that no dopeIPTV server answers on is said as theirs (`HOLDER_APP`); nothing more asked of the port than before (its `discover.json` on loopback) |
| Server's port | The first draft took every port never offered for the tuner - the defaults too - as the app's own, so a default port another program held would have been named the app's | low | Only the ports the app's servers use as set |
| Hold only with room | Two devices asking for the last connection at once could both be told there was room | medium | `hold_direct`'s *if_room* decides and holds under one lock; a hold it replaces is counted once; three tries at most when the count moves, then refused |
| Run flags | `--other-networks` taken in part would have counted a public or too wide network as home | medium | All or nothing, home ranges only, a /22 at most each, as Nerd's list; never stored; `--api-port` 1024-65535 and never the tuner's |
| Logos | An ETag lets a device ask whether a logo changed | info | Checked: a strong tag of the picture's own bytes, sent and compared only after the device's token and a kids device's lineup; at most 16 tags read from If-None-Match |
| Server's page | A stacked setting's words stood 220 px tall | info | CSS alone; its hash in the page's CSP made from the page as served; a test measures it in Chromium |
| Home (#75) | A drop in one of the folder's bands had to land at the same place in the folder's own list, whatever kind is around it | low | `_band_reordered`: after the card before it of the dragged kind, else before the card there; a test for each kind |
| Honest limit | The test guard sees Python's sockets: what libmpv or Qt opens by itself in a test is not refused | info | Written down in AGENTS.md and `tests/no_internet.py` |

## December 2026 - Reach from away, step 1 (way A of docs/design/remote-access.md)

The first door to the internet: the home server's API answers devices
paired with it from outside, while the person turned *Reach from away* on.
Reviewed by the round's author against rules 1-12; rule 7's text changed in
AGENTS.md in the same round.

- **What answers outside.** Only the API, and only `services/server_api.py`
  admits a public address (`where`): `tests/test_security_rules.py`'s
  `test_nothing_but_the_api_answers_an_address_on_the_internet` fails if
  another module calls `outside_address` / `name_known` or hands the gate a
  judge that admits anyone; the phone remote, the remote API, the page and
  3675 refuse 8.8.8.8 and a public IPv6 as before.
- **Silent to a scan.** The ClientHello is peeked (MSG_PEEK) within
  `HELLO_S` and read by `core/tls_hello.py` - bounded to `MAX_BYTES`, every
  length checked, no recursion, fuzzed (`test_fuzz_a_client_hello_s_name`,
  a 30-second run clean); no paired device's hidden name, no TLS at all:
  the test shows no certificate for no name, the server's own name, a
  wrong one, and a revoked device's.
- **Keys** (rule 9): HKDF-SHA256 as core/sync.py has it, `secrets` for the
  find master, `hmac.compare_digest` for the name; nothing new. The address
  list is proved by the pinned TLS and, at the meeting point later, by the
  per-device seal - the draft's "signed" replaced, so no new signature
  scheme.
- **Secrets** (rule 6): the switch, the master and the outside port are
  this computer's - left out of a backup (`backup._LEFT_OUT`) and sync
  (`SETTINGS_DENY`), tested; the find secret goes to a device only over the
  pinned TLS, never in a log.
- **Budgets.** From outside its own `RateLimiter` (10/s, 30/s together, 5
  wrong tokens a half-hour lock-out), loopback's spare never applied to it;
  a wrong session key counted the same way (`server_sessions.by_key`).
  Found in review: strangers could hold the listener's 256 connections in
  the hello wait - fixed with a share of their own (64, 16 an address),
  tested.
- **What a device away may do.** Its token's routes; never pairing (403),
  `/metrics` (404), an Xtream login or a metrics device - tested.
- **IPv6.** A door of its own (IPV6_V6ONLY) only while the switch is on and
  never for an API on loopback (a standby) - tested; its own test skips
  where the machine has no IPv6.
- **Honest limits** written in docs/SECURITY.md: the hidden name travels in
  clear text in TLS, the address is seen, and a flaw in the hello reader or
  Python's TLS would be reachable while the switch is on.

Not in this round, and nothing contacted yet: the meeting point, `whoami`,
the reachability check, UPnP / PCP.

## December 2026 - Reach from away: a test flag, and the logos' budget

Two asks of the Apple session, reviewed by the round's author.

- **`--test-away`** (`dopeiptv --server`, for the run alone, never stored):
  every device at home but this computer is taken for one away - the
  hidden name needed, pairing refused, the internet's budgets and
  connection share. It only narrows: `where` answers "outside" for an
  address it would have let in as "home", never the reverse, and this
  computer stays home (dopeiptvctl, the page on localhost). Said in the log
  as a warning. Tested end to end.
- **Logos' budget.** An app opening a list of a few hundred channels asks
  for every logo at once and ran into 10 a second from the internet (15 at
  home). A logo now draws on a bucket of its own through `home_gate.front`'s
  existing *bucket* - 50 a second, 400 at once per address; 200 a second for
  every address at home, 100 from the internet - and not on a device's own
  budget. Still before it: who asks, the Host, a web page's request and the
  lock-out (`limiter.blocked`); a wrong token on a logo is counted where the
  lock-out is. The bucket is chosen from the same parse of the path the
  route takes (no normalisation, so a crafted path cannot draw on it for
  another route). Tested: the bucket used, the device's not counted, a wrong
  token counted.
- **A session gone, by its key: 404, not a counted 401** (found answering
  the Apple session: a device away stops at a 401 until it pairs again).
  Guessing a key needs a session there - its id 80 bits from `secrets` - so
  a key for a session that is gone is no guess; a wrong key for a session
  there is still a 401 counted. Tested.

## December 2026 - the server's page laid out as the app, a device let in by address, what a session plays

Reviewed by the round's author, against the rules it touches (5, 7, 11, 12).

- **A device let in by address from a card or the page.** Only an address
  that was turned down for want of the token and asked can be let in
  (`let_in` checks it is in `asking`); the page's route sits behind the
  page's own token or session like every `api/` route, takes a JSON object
  of `MAX_BODY` with typed fields, and answers 409 for anything else. The
  name shown comes from a fixed list matched in the User-Agent, never the
  sent words; since a User-Agent is anyone's to send, the address is said
  beside it and is what is let in. Never an internet address, never while
  every home device is let in, at most eight kept for an hour; No turns the
  address away for the run. The window asks first, No the default, never in
  a kids profile. Tested: each of these, the route, the card.
- **What a session plays and who holds a channel.** A session's answer
  names its channel (name, number, a logo only through the server's logo
  cache - one with a login has none), now and next from the guide's copy on
  disk, and whether the server's window plays it too. A full account's
  holders now name the channel watched - by another device or the window's
  player - with its source and stream to every device of the household, so
  it can watch that channel instead: a kids device only for a channel in
  its own lineup, a private one never (its entry stays bare, as before;
  the window's player says private for anything private viewing or the
  playback marked). The host's answer is read as from outside: a stream id
  of a fixed shape, a missing private flag read as private, at most four.
  Tested: named, kids, private.
- **Also from away at pairing.** A code made on the server's page or with
  `dopeiptvctl pair new --away` turns Reach from away on once a device has
  paired with it, never before; offered only where the API is not bound to
  loopback, and through the API only from dopeiptvctl on this computer
  (422 otherwise) - a paired device that may run the server cannot open the
  server to the internet by itself. Settings left open never turns it back
  off (it writes only the person's own change). Tested.
- **The page.** Everything it draws is text (`textContent`), its icons
  constant path data built with createElementNS, no new source in its CSP;
  addresses for another device are never a loopback one (the home address
  when the page is opened on localhost). Its words in every language.

## December 2026 - take over the server: what its window plays, seen, followed and changed from a paired app

Reviewed by the round's author, against the rules it touches (4, 5, 7, 11, 12).

- **Seeing what the window plays.** `GET /api/v1/host` and the event
  stream's `host.changed` give every device that may `watch` the window's
  live channel - name, number, a logo only through the server's logo
  cache, now and next from the guide's copy on disk - only where that
  device's own lineup holds the channel: a kids device hears only of its
  own lineup's. A private playback is named to nobody (`playing` null, as
  the holders have it), and the window's answer is read as from outside: a
  stream id of a fixed shape, a missing private flag read as private. A
  device without `record` is sent this one event on the stream and nothing
  else; a change that tells a device nothing new (a private zap, a channel
  outside its lineup) is not sent to it, so the stream does not leak that
  something changed. Tested: lineup, kids, private, the dedupe, the scope.
- **Changing it.** `host/play` and `host/stop` need the new `control`
  scope: only beside watch, record or admin, never on a kids device
  (dropped as a pairing's scopes are shaped, refused by `set_control`),
  never this computer's own login; admin holds it. The channel must be in
  the device's lineup (404) and of the source the window's lists show (409
  other_source); it plays through the phone remote's own path - hidden and
  locked categories, a kids profile's door, the account's connections - and
  a question the window would ask comes back as `409 question`, answered by
  sending the request again: nothing starts without it and nothing is left
  on the computer's screen. Which channel is never logged. Tested: scope,
  lineup, the question round trip, stop, a kids device, `PATCH devices`.
- **Pairing.** "May change this computer's channel" is ticked by default
  on the page and in `dopeiptvctl pair new` (`--no-control` leaves it
  out), hidden for a child's code, held for admin; an admin changes it later
  (`PATCH /api/v1/devices/<id>`, `dopeiptvctl devices control`). The
  pairing route accepts one household scope with `control` beside it, no
  duplicates. The page draws it as text only. Its words in every language.

## December 2026 - a session's stream going on where it left off

Reviewed by the round's author, against the rules it touches (5, 12).

- **`?from=` is read as from outside.** A whole number of at most 2^53
  (16 digits), anything else a 422 naming the field; the route still needs
  the device's token or the session's own key, and only that session's
  positions mean anything: a position maps to a byte of what that session
  was sent, never another's. A position it never reached, older than the
  buffer, of a buffer since replaced, or more than `LAG_MAX` behind live
  goes on from live and says so. Tested: exact mid packet, by key, live,
  each malformed value.
- **No second connection.** A newer read no longer ends the one before at
  once - the older ends once the newer has sent for 5 s, one older than
  that at once - and both read the session's one viewer: one connection to
  the provider. Tested: both send for a moment, the older ends, one
  connection and one viewer throughout.
- **Bounded.** The marks of where a session's bytes came from are at most
  `MARKS_MAX` per session and go with it; a buffer segment held for a
  resumed read is let go as the read moves past it, ends, or never begins
  (tested: the segment's file is gone once let go).

## December 2026 - films and series through the server

Reviewed by the round's author, against the rules it touches (1, 3, 5, 6,
12).

- **Only what the lists show.** Every route - a list, a title's details, a
  picture, a file session - asks the same view of the source's films or
  series (`server_vod.Catalogues.shown`): the host's filters as the .strm
  files' (hidden and locked categories, rows hidden by hand, adults unless
  server mode lets them out) and Uncategorized when it is hidden; a kids
  device never one for adults, of no category or of a category the source
  does not list, its profile's "Only what a grown-up allows" on top,
  nothing once that profile is gone; a source not served, a portal or a
  kind turned off nothing. A title whose id is not a provider's form is
  never listed. Tested: hidden, locked, by hand, adult with the setting on
  and off, a kids device, the routes of a hidden title 404.
- **From outside, read as such.** Rows, vod_info and series_info: every
  word plain text and cut (tags, control and format characters gone), a
  rating, year and time in range, a season's episodes within `SEASONS_MAX`
  / `EPISODES_MAX`, a picture only a web address with no login; fuzzed
  (`tests/test_fuzz_server_vod.py`), the ask's new fields too
  (`tests/test_fuzz_server_sessions.py`). A provider's rating of a
  vanishing number came out as 0.0 - none now.
- **Pictures as logos are.** The same fetch (the source's route, no login,
  never this computer or the home network for an internet source, each
  redirect judged, a deadline), at most 8 MB, decoded only as a raster
  picture within its pixel limit, kept as JPEG in a cache of its own swept
  to 5000; on the logos' rate budget, never the requests'.
- **One connection, counted.** A file session holds its connection from
  its POST - a full account is a `409 connection_limit` with the holders by
  scope, now also for a hold, which said it as a busy server before (the
  .strm path still answers 503) -, the next episode's counted as its own;
  its reads one at a time, a newer closing the provider's answer to the
  one before first and waiting for one still opening. Tested: a seek while
  a read is open never has two answers open in the process; the server's
  own viewing ends it.
- **Written down.** A title hidden after its session opened plays on
  until the session ends; a paused film keeps its connection counted until
  its session ends.

## December 2026 - Continue watching on the server

Reviewed by the round's author, against the rules it touches (4, 5, 6,
12).

- **A PIN is never got round.** A profile with a PIN is chosen only with
  it or the parental PIN; a wrong one counts with the app's own wrong tries
  (the household's `pin_tries`), one check at a time across every device
  and none while the wait runs (429 `pin_wait` with Retry-After). The
  choice keeps a stamp of the PIN as kept then - a hash of its hash and
  salt -, so a PIN set or changed later undoes it. A kids device watches as
  its kids profile alone. Tested: no PIN, a wrong one and its wait, the
  parental PIN, a PIN set after the choice, a kids device asking for
  another profile.
- **Who watches is not what may be seen.** The profile picks whose resume
  points, never the lists: Continue watching and a title's `resume` read
  the same view of the source as its lists (`server_vod._shown_for`), a
  kids device's rules on top. Tested: a film hidden by its category is not
  listed though it has a point.
- **Private viewing.** A private file session keeps nothing (`kept`
  false), and the host's own private viewing keeps nothing either
  (ResumeStore's check), the same as the app. A file session's answer says
  no resume point when it is private.
- **From outside, read as such.** The position and length are two numbers
  in range (core/num: "1e999" and a whole number of three hundred digits
  are a 422 - the fuzzer found the second, `test_fuzz_found`); what the
  resume file holds is read as from outside before it is listed; a stored
  choice with a malformed profile or stamp is dropped. Fuzzed
  (`tests/test_fuzz_server_continue.py`).
- **No write over another.** The window's own store is used when it is
  that profile's and source's; otherwise a store over the same file reads
  it again before each write, and the app's own store does the same now,
  so a device's point and the window's do not undo each other. Tested with
  two settings objects over one file and through the headless host.
- **Written down.** A device that watches as a profile can read and change
  that profile's resume points; the window shows a device's point once it
  reads the file again; the wrong tries may be counted apart by the window
  and a server without one, as the app's are - a slow-down either way.

## December 2026 - a provider's own no said as such (HTTP 512, 458)

Reviewed by the round's author. Words only: a 4xx or 5xx status HTTP does
not name (`diagnostics.turned_away`) is said in the connect step as the
provider turning the app away, with what to do, and on a stream as the
provider blocking it - the 458 a stream already said so. Nothing new is
sent, asked or kept; the reconnect's codes that end it at once are as
before, so playback goes on as it did. A CDN's 520-530 stays a server in
trouble. Tested: the codes either way, the connect step's words through a
real server.

## December 2026 - the router asked to open the port (way A)

Reviewed by the round's author, against the rules it touches (1, 5, 6, 8,
11, 12).

- **Nothing without a yes.** *Open the port on my router* is off until the
  person turns it on and says yes to a question whose default is No; it is
  shown and asked only while Reach from away is on, never on an API bound
  to loopback alone, never from a kids profile, and its keys are this
  computer's - never synced, never in a backup. `dopeiptv --server
  --router` asks for one run. Tested: none for away off, a no, loopback, the
  settings deciding when nobody says.
- **Only the home network is asked.** The router is the gateway in the
  system's own table, a home address alone (Linux's files, macOS's and
  Windows' route command with an argument list, never a shell, output
  capped); a UPnP description from that host first, its control addresses
  on the host that answered alone, http, no redirect. Nothing is sent past
  the home network, so nothing new for the transparency page's hosts.
- **What the router says is hostile.** PCP and NAT-PMP answers matched to
  their request (the nonce, the ports, the size), the IGD's XML through the
  DLNA reader's safe parse, a routing table's numbers read as ASCII digits
  alone - the fuzzer found `str.isdigit` taking "²" and `int` refusing it
  (`test_fuzz_found`) -, what was kept in the settings checked field by
  field before it is used. Fuzzed (`tests/test_fuzz_port_map.py`).
- **What a lying router can do.** Say it opened a port it did not, or name
  an outside address that is not one. The address goes to a device only
  when it is on the internet (never carrier NAT or a private one: tested),
  and a device away still needs the hidden name, the pinned key and its
  token - the door is the one step 1 reviewed, reached another way.
- **Taken away.** A mapping is renewed before its two hours run out, kept
  so the next run renews it, and taken away when the switch goes off,
  Reach from away goes off, the port changes (the old one first, then the
  new one asked) and the server stops. Tested against a fake router over
  UDP and a fake IGD over HTTP.
- **Written down.** A router that says yes may still keep the port shut; a
  UPnP router lets any program at home ask the same, which is why it is
  off by default; a server in a container reaches its router only with the
  host's network.

## December 2026 - the desktop as a device away (way A)

Reviewed by the round's author, against the rules it touches (3, 5, 6, 12).

- **The token goes to the pinned key alone.** Every way - the pairing's own
  address, the home's, the server's IPv6 and IPv4 on the internet - is held
  to the pin right after the TLS handshake and before a byte is sent, as at
  home. A way that shows another key is passed over, not trusted; tested
  with a wrong pin on the internet's way - nothing reached the server's
  budget of wrong tokens.
- **What `/info` says is hostile.** Its `remote` is read as from outside:
  the hidden name of its own form, literal addresses alone - nothing looked
  up -, a home one only at home, one on the internet only on the internet
  and of its own family (carrier NAT, a private address or a name dropped),
  ports in range, at most eight. Kept with the pairing, read back the same
  way. Fuzzed (`test_fuzz_server_api.py`, `server-link-away`).
- **Where it lands.** Over the internet a connection must land on the very
  address it asked, an address on the internet, within dest_guard's rules;
  offline mode refuses it. The hidden name is in clear text in the
  ClientHello, as the Apple apps' is - it gates only the handshake; behind
  it the pin and the token hold.
- **Nothing more sent or kept.** No new host: the addresses are the
  server's own. The hidden name is kept in the pairing's setting, which is
  this computer's alone - never synced, never in a backup - and is
  registered with the log's mask; which way answered is logged as "at home"
  or "from away", never an address.
- **Written down.** When every address the server named is stale the
  desktop cannot find it until it is home again; the meeting point is the
  later step for that.

## December 2026 - a device joins the channel the window just tuned to

Reviewed by the round's author (rules 5 and the one connection).

- **One connection, kept.** A device asking for the very channel the window
  has just tuned to waits for the window's rewind buffer - five seconds at
  the most - and joins it, instead of being refused (a one-connection
  account) or given a second connection. Nothing more is opened: the wait
  only asks the window, as `app_session` did.
- **Bounded.** The wait polls the window every 0.1 s, ends as soon as the
  window turns away from the channel or the server stops, and is asked
  only when the window's player is opening that channel on a buffer a
  device may join (rewind on, a stream the buffer reads, the source's own
  address, a player that did not give up). A channel never buffered is
  answered at once, as before.

## December 2026 - the meeting point on dopeiptv.org (way A)

Reviewed by the round's author, against the rules it touches (1, 2, 5, 6,
9, 11, 12).

- **Rule 2: dopeiptv.org's service.** Every request goes sync's way
  (`sync.SiteCall`): https to dopeiptv.org alone, no redirect followed,
  never from a modified build, offline refused; it carries the app's name
  and version, a write credential and sealed bytes - nothing about anyone.
  The site keeps a slot 14 days after its last write and logs no address
  (its docstring, the privacy policy).
- **Rule 9: only what is here.** HKDF-SHA256 as sync uses it for the slot,
  the seal key and the write credential; ChaCha20-Poly1305 from
  `core/chacha20poly1305.py`, the slot in the associated data; nonces from
  `secrets`. The design and test vectors are in docs/design/remote-access.md
  and `tests/test_meet.py`; Audit us names the host and what it sees.
- **Rule 6: secrets.** The find secrets, seal keys and hidden names are
  registered with the log's mask and with `site_out.never`, so not even a
  bug can send one to the site readable; tested. A device's find secret is
  kept with its pairing (this computer's alone). The slots kept are this
  computer's alone - never synced nor in a backup (core/sync.py,
  core/backup.py).
- **Rule 5: the site is hostile.** Its answers are read to 8 KiB, JSON
  depth-limited, an address of its form, a blob of 29 to 2048 bytes that
  must open under the device's key, its time newer than the last one taken
  and its rows read as `/info`'s (literal addresses, a home one only at
  home). Fuzzed (`tests/test_fuzz_meet.py`): a blob that does not open, one
  that does but holds anything, the site's answers, the slots kept. A
  hostile site can withhold or replay; it cannot steer a device to another
  server - the pin decides.
- **The check.** Only on the person's press, on a worker. The API finishes
  the TLS handshake for a name of the check's own, registered for 60
  seconds - never a device's hidden name - and reads nothing after it; it
  is reached only while devices away are let in. On the site's host the
  jail may connect out to ports above 1023 on the internet only, never to a
  home's or the host's own addresses (the site's own
  `deploy/meet-check.sh`, tested under three awks).
- **Rule 1: nothing leaves unseen.** The site is asked only while Reach
  from away is on, which Settings asks about first; Settings says the
  server leaves its addresses there, and the check is a button. The
  transparency page's hosts, the privacy policy and docs/FEATURES.md name
  it in this round.
- **Written down.** The site sees the server's address as it writes and a
  device's as it reads, and could see one address write several slots;
  `whoami` answers over IPv4 alone until the site has IPv6 of its own.


## December 2026 - the guide over the API, as the Apple apps ask it

Reviewed by the round's author (rules 5 and 12; the server's answers).

- **gzip and what it could tell.** A compressed answer's size depends on
  everything in it, so an answer holding a secret beside text a request
  chose could leak that secret byte by byte through its size (BREACH).
  Only answers that hold no secret are compressed - categories, channels,
  the guide, films' and series' lists -, never `info` (the device's find
  secret and hidden name), a pairing, a session or an error; tested. The
  ETag is the uncompressed body's, so nothing about the answer changes
  but its encoding; `gzip`'s own header carries no time (`mtime=0`).
- **The 304 decided early** compares the very objects the answer is made
  of - the lineup the server holds, the guide's copy by size and time, the
  texts read from it - and is never used for a kids device, whose profile
  can change what it is served without the lineup changing, nor for a
  guide still being written. A device's tag is kept by its id: one device
  never learns another's.
- **One writer.** Every reader of the guide's texts on the server - the
  API, the sessions, the page's cards, the Xtream output - now shares one
  `Programmes`, so two never write the same file at once (they could
  before, and a spoiled file was read as none). The texts follow the real
  time, written at most once a half day per copy from the copy on disk -
  never a download, whatever a device asks.
- **Bounded.** `guide/now` pages at most 500 channels, reading two
  programmes each from the texts; `desc` takes 0 or 1 alone; the tags kept
  are at most 512, forgotten together when full.


## December 2026 - WireGuard in the server (way B)

Reviewed by the round's author (rules 1, 5, 6, 7, 8, 10 and 12; section 8
of docs/design/remote-access.md).

- **Nothing new leaves.** `dopeiptv-wg` opens one UDP port and answers
  only the devices let in; no host is contacted, so the transparency
  page's hosts are unchanged (rule 1). The endpoint in a device's
  configuration comes from what the server already knows - the person's
  own name, this computer's IPv6, the outside IPv4 the router or
  `whoami` gave.
- **Secrets on the program's input, never its arguments** (rule 8). It is
  started with its path alone; the server's private key, the peers and the
  door's secret go in as JSON lines, and it ends when that input closes,
  so it never outlives the server. Its answers are read as from outside:
  each line bounded, a key only of WireGuard's form (`is_key`), a
  handshake's time a whole number in range.
- **Who a tunnel's connection is.** It comes over loopback, which the app
  counts as this computer, so it goes to a door of its own that takes it
  only after a first line with the run's 128-bit secret (`secrets`,
  compared with `hmac.compare_digest`) and an address inside the tunnel's
  network; read byte by byte so nothing of the TLS after it is taken off
  the socket; within 5 seconds, 128 bytes at most. It then counts as that
  device at home - never this computer - and its token decides (rule 7).
  Tested: a wrong secret, an address outside the network, no line.
- **Kept, this computer's alone** (rule 6): the server's private key, the
  port, the network and the devices in the settings files, never synced
  (`core/sync.py`) nor in a backup (`core/backup.py`) - tested. A device's
  private key exists only in the configuration's text until its window
  closes: never in what a screen reader is told (the device's name is),
  saved only on the person's word into a file of this user's alone (0600,
  no link followed).
- **Off until asked.** The switch is asked first, No the default, and
  WireGuard runs only while server mode and Reach from away are on and the
  API listens beyond loopback (never `--test-away`'s). A first start's
  random port that another program holds is replaced, five tries at most;
  a stored one is kept and said, never moved behind the person's back.
- **The components** (rule 10): wireguard-go and gVisor's network stack,
  pinned in `go.sum` at the newest the build's Go (1.26 here) builds -
  wireguard-go 2026-10-24, x/crypto 0.60, x/net 0.63, x/sys 0.50, gVisor
  2026-10-08. gVisor's commits after that need Go 1.27, which could not be
  fetched for this round; the vulnerability databases (vuln.go.dev, OSV)
  could not be reached either, so `govulncheck` is still to be run on
  these pins - before they reach a package.
- **Not yet, and written down:** the program is not bundled or signed in
  the build manifest yet (only a checkout with `DOPEIPTV_WG` runs it); the
  router is not asked to forward its UDP port; 3675 inside the tunnel is
  not offered. SECURITY.md's honest limits name the open port and the QR
  that is a key.

## December 2026 - dopeiptv-wg in the packages

`dopeiptv-wg` (WireGuard in the server) built by release.yml and put in the
AppImage, the .deb and so the Docker image, the Mac app and the Windows
packages. No independent assistant this round (rule 13 is optional between
releases); what was checked:

- **What builds it** (rule 10): a job of its own on one runner, read-only
  token, the checkout without credentials. Go is Ubuntu 24.04's
  `golang-1.26-go` from its signed archive - nothing fetched by address -,
  held to that toolchain (`GOTOOLCHAIN=local`: go.mod's `go` line never
  fetches another), the modules go.sum names (`-mod=readonly`,
  `go mod verify`), `go vet` and `go test` before it builds; pure Go with
  CGO off, six programs cross-compiled, their SHA-256 in the log. Not yet
  the toolchain pinned by its own SHA-256 in `packaging/build-inputs.json`
  (go.dev could not be reached from this round), written down in
  SECURITY.md and docs/MAINTAINING.md.
- **govulncheck, as the last round said it must be before a package**:
  v1.10.0 (its module checked against Go's checksum database by
  `go install`), for Linux, macOS and Windows; a known vulnerability the
  program calls in a module go.sum pins fails the job
  (`tools/vuln_gate.py`, tested). One in Go's own standard library is a
  warning: Ubuntu's Go takes security fixes into the version it names, so
  the version govulncheck reads says nothing of them.
- **A failure never stops a package**: the package jobs run whatever became
  of the wireguard job; without its program a package ships none and says
  so in the log, and the app then offers no WireGuard
  (core/wireguard.program()). A package job that names a program and finds
  none stops (the specs' `_find_wireguard`).
- **Where it goes**: beside ffmpeg, where `program()` looks; on macOS signed
  with the rest of the app's Mach-O files (Developer ID, hardened runtime).
  Like ffmpeg it is outside the build manifest, which lists the package's
  own files; the release's signed checksums cover it. Not in the Flatpak
  yet (its build has no Go).

## December 2026 - your files on the server (the library)

The home server shares folders the person chooses with its paired devices,
and makes HLS of a file a device cannot play (docs/design/server-api.md 19).
No independent assistant this round (rule 13 is optional between
releases); what was checked:

- **Off until asked, this computer's alone** (rules 1 and 6): the switch is
  asked first, No the default; it and the folders are never synced nor in a
  backup (core/sync.py, core/backup.py - tested). A disk's or the system's
  root is refused, at most 32 folders.
- **Nothing outside the folders** (rule 5): ids are HMACs, never paths; a
  client sends no path; a file is found only among those listed and opened
  inside its folder by every spelling, never through a link (O_NOFOLLOW);
  links are not followed by the walk. A kids device sees only the folders
  for kids - anything else is a 404 (tested).
- **What is read from files is hostile** (rule 5): names and NFOs bounded
  and plain text; a picture read to 16 MB and made a JPEG of at most 600
  pixels a side here; the walk capped in folders and files.
- **ffmpeg** (rule 8): an argument list, never a shell; `-protocol_whitelist
  file` and `file:` before the path, so no name is read as an option or an
  address; its probe and its conversions bounded in time and output;
  listed in tests/test_security_rules.py's programs. Its folder 0700 in the
  app's cache, a log file opened O_EXCL | O_NOFOLLOW at 0600, swept of what
  a crash left.
- **A play's key** (rules 6 and 7): 128 bits from `secrets`, kept only as
  its SHA-256, compared with `hmac.compare_digest`; a wrong one counted by
  the gate's lock-out; a play ends with its device, its file no longer
  shared with it, or two minutes idle. Its view never carries the key or a
  path (tested).
- **The desktop's side**: the server's words plain text, its files through
  the app's own relay on loopback with the pinned TLS, posters checked as
  JPEG and kept 0600 in the app's cache; never in a kids profile.
- **Not yet, and written down:** subtitles are not carried into HLS; a play
  is not limited per device beyond one at a time.

## December 2026 - films and series in the Xtream output

A player with an Xtream login now lists and plays the sources' films and
series (services/server_xtream_vod.py; docs/design/server-api.md 12.2). No
independent assistant this round (rule 13 is optional between releases);
what was checked:

- **What a login may see** (rule 5, the API's own rule): the lists are the
  API's (`server_vod.Catalogues.shown`) - no hidden, locked or adult
  category, nothing hidden by hand, a kids login its kids profile's rules,
  no Stalker portal, no kind a source turns off. A title a login may not
  see answers `{}` in its details and 404 as a file or a picture (tested).
- **No provider address or login reaches a player** (rules 3 and 5): a
  title's poster, backdrop and stills are the server's own `/images/`
  addresses, fetched by the server as a logo is - never a picture whose
  address holds a login (tested), never this computer -; `direct_source`
  empty; every word plain text and cut.
- **One connection, counted** (the one-connection rule): every film and
  episode through a file session of the login's device - the account's
  limit holds, a full account is a 503, and the next title takes the one
  before's connection; a seek keeps its session. HEAD holds nothing and asks
  the provider nothing (tested).
- **The gate**: the output's own - home addresses, no web page, a Host of
  the home, a login per request (a wrong one counted towards the lock-out),
  the pictures on a budget of their own so a grid of posters is not a
  lock-out. The paths are read bounded, fuzzed (tests/test_fuzz_server_xtream.py).
- **Nothing kept**: an episode's number packs its series, season and place,
  so a player's saved episode plays after a restart without the server
  writing anything; one outside that shape is numbered in memory alone,
  at most 50 000.
- **Not yet, and written down:** the server's recordings are not offered;
  an episode outside the packed shape needs its series opened again after
  a restart.

## 13 December 2026 – desktop live TV on the paired home server

Codex reviewed the access changes, server session replacement, desktop
playback and the two Qt startup and settings fixes before pushing to testing.

- **Household visibility** expands to existing adult watch and record
  pairings. Status gives active live channel and device display names.
  Kids receive no activity list. Private entries expose no name, stream
  or broadcast ID. Other devices' session IDs, addresses, files, direct
  holds and administrative actions stay out of this new view. An adult
  with access from away can also read activity. The pairing hints explain
  the change. The desktop hides activity while the parental lock is shut.
- **Joining and changing channels** use the existing pinned TLS connection.
  Join checks the lineup and the current broadcast, even when a tuner is
  free. The temporary ID grants no authority. A separate POST route lets
  older servers refuse the request safely. Only explicit followers give
  way with a paired leader. The host checks control permission separately.
  Questions from the server use bounded text and choices. No new external
  service, saved credential or viewing history was added.
- **Checks** covered paired clients reading video over the relay before
  and after a channel change, a refused change, independent viewers,
  stale targets, private playback, child access, stopping while a reply is
  pending, and control with and without permission. The Qt changes resolve
  a flag before worker startup and keep a folder list inside its settings
  card. Linux tests covered concurrent first reads with PyQt 6.12 and
  window activation under headless Mutter. The macOS crash itself was
  not reproduced on a Mac.

## 13 December 2026 – idle player and source selection in TV mode

Codex reviewed the paired desktop's status requests, rendering, profile
boundaries and the source picker for issue #76 before pushing to testing.

- A visible idle player reads status and the hosting window over the
  existing pinned connection every five seconds. This makes household
  activity visible without opening a menu. No new destination, stream,
  artwork request or viewing history is involved. Private rows are
  excluded. The card clears on lock, offline mode and playback. A stale
  reply cannot restore a previous profile's titles. Programme titles use
  the bounded server text parser and plain text widgets.
- Join goes through the existing channel visibility and broadcast checks.
  TV mode lists saved source names and IDs, authenticates the chosen
  source through the desktop flow and discards stale catalogue results.
  No new credentials or permissions are stored.
- Window tests cover pairing, private and child visibility, late replies,
  selection after reordering, Join, clearing and restoring the player,
  remote cancellation, successful source changes and failed authentication.
- A local test on GNOME Wayland with PyQt 6.10.2 and 6.12.0 used two
  paired clients, the server API, an embedded player and a test video
  source. The source saw one request per channel. Join reused the first
  stream, the desktop followed a change, and the card cleared after the
  last viewer left and returned on the next broadcast.

## 13 December 2026 – joining a local copy and switching the server channel

Codex reviewed the desktop playback gate, the Me menu, the idle card and
the commands sent over the existing pinned home server connection.

- A different local playlist ID previously hid Join. A join across IDs
  requires a visible stream with the same ID and name in the active
  playlist. The live association stays in memory for that pairing,
  client and profile. It does not rewrite playlist IDs, credentials or
  recording settings. A matching channel is evidence for sharing that
  broadcast, not proof of account ownership. The server independently
  checks the device's lineup and the broadcast under its stream lock.
- A device name cannot authorize a channel change. The desktop checks
  the hosting window and the connection limit. Only a device with
  control can request a change, after an explicit choice with Cancel
  as the default. The profile, playback and server channel are checked
  again before sending the command. The host still enforces permissions
  and asks any recording questions. The read and command are separate
  requests, so two simultaneous controllers can still race.
- After a switch, the desktop joins only the requested broadcast.
  A failed check or a missing shared buffer cannot turn that join into
  a direct provider request. No new destination, permission, persistent
  identifier or dependency was added.
- Tests cover cancellation, late replies after Stop, a stale host channel,
  a failed count request, a mismatched title, watch-only access and spare
  connections. Local Wayland tests used two desktop windows, the paired
  API, a test video source and the actual confirmation dialog. With the
  test source counted as a provider, the old connection closed before
  the next channel opened. A change from the server also reached the
  joined client.

## 13 December 2026 – desktop playback controls and Music navigation

Codex reviewed the window, player, pairing, home server API and Music
changes against the security and privacy rules.

- The desktop sends playback commands only to its paired server over the
  existing pinned connection. The server checks `control` on each request.
  Admin includes it. A child, ordinary viewer or recorder cannot gain
  control by joining. The pairing dialog changes how the radios look and
  leaves the grants unchanged.
- Multiple controllers could act on stale information. The server now
  serializes their commands and rejects a conflicting version. The
  idle-only request checks the actual player, including a private or
  otherwise hidden play. Earlier servers may ignore those conditions.
  A local action on the hosting computer can still occur between a check
  and the command reaching the window.
- A confirmed switch can skip the next shared channel question only
  within that play. No setting, playlist field or replayed history entry
  grants consent. Server questions about recordings still apply. The
  transfer joins before stopping the host player and retains the session.
- Music uses the current playback item's origin and the existing library.
  Back history, selection and filter text stay in window memory. No new
  folder access, network destination, logging of titles or credentials,
  stored secret or dependency.
- Tests covered competing controls, stale commands, revoked access, hidden
  playback, session consent, and track selection. Two Linux desktop
  windows also played a local test stream through the paired API over
  both the home route and a simulated external route. Returning the
  picture to the server reused the client's stream.

## 13 December 2026 – recovering shared live TV and reporting the desktop window

Codex reviewed the paired API, live events, desktop player and Linux video
startup against the security and privacy rules.

- A busy window used to look like a server with no window. The observer
  now skips a failed read and keeps listening. Requests that need fresh
  window state fail with 503. They do not reuse an old title or authorize a
  change from stale state. A failed subscription frees its slot.
- A new event stream can receive a visible channel immediately. It uses
  the device's filtered view. The single-channel lookup applies the same
  source, category, hidden, adult and child profile checks as the lineup.
  Each logo still has an opaque ID and the logo endpoint checks access.
  Activity uses the status rules for private broadcasts and device names.
- A lost join reply could leave a second attempt competing with the
  session it created. Recovery uses a random identifier tied to one
  device and the exact request, held in memory only for the session.
  It never reissues the stream key. A repeat still needs a valid token,
  authorized channel and live broadcast. A command with a lost reply is
  checked by reading the host, never sent a second time automatically.
- The one-tuner path removes retired viewers and can return a device's own
  public session on the host channel. It grants no control and stops no
  other reader. Failed joins, probes and recovery of a followed channel
  must not start a parallel provider stream. Stop still cancels the pending
  action. A verified playlist match lasts only for the same client,
  profile, source and pairing.
- Linux can start the threaded renderer for a play in a hidden, already
  created window. It does not create a new native window. No device,
  network destination, stored secret or dependency was added. A failed
  status read logs the exception type only.
- Tests exercised real TLS requests, scope and privacy checks, a hidden
  Linux window, an interrupted status read, dropped replies and rejoining
  after a stale session. The phone requests used a test client. No iOS
  build or device was used for these tests.

## 13 December 2026 – live TV in a covered server window

Codex reviewed the video thread, the home server's GUI requests, event
replay and repeated requests for a live session.

- A skipped frame no longer waits for a display time. Visible frames keep
  their timing. The home server posts requests directly to the GUI event
  queue. Only the GUI thread touches widgets. A play or stop command still
  in the queue when its wait expires cannot run later.
- Reconnecting devices can receive a missed public channel with its event
  ID. Each event still passes through that device's lineup and privacy
  checks. A timeout reading filters discloses no channel. Logging, control
  permissions and the checks on children's devices are unchanged.
- On a single tuner, a duplicate live request can wait up to five seconds
  outside the session lock. Its in-memory entry belongs to the device and
  exact request and is removed when opening finishes. Recovery requires a
  public shared channel and the device's own live viewer. It returns no
  stream key and cannot take over another device's session. No additional
  provider connection, credential, destination or dependency is required.
- Tests covered a missed GUI signal, a late command, an event missed during
  reconnect, concurrent requests and the player joining an existing buffer.
  Linux playback tests used local media and paired TLS clients. The tests
  exercised the Apple clients' request format without running Apple apps.

### Idle playback, source matching and Linux audio

- The idle card requires a successful read under the existing profile and
  visibility checks. Only a controller can request the server picture. The
  existing idle-only command still rejects a competing or private play.
- The live account comparison uses the existing paired server and TLS pin.
  The request body contains a device-specific HMAC of the normalized
  account. The password is excluded. No tag appears in a URL, response,
  log or saved setting. A paired server that knows the token can test
  guesses about a provider and username. Pair only with a trusted server.
  The response names only served IDs and gives no additional rights.
  Tests cover wrong credentials, another device's tag, a stale reply and
  separately added copies of an account.
- Linux playback keeps the native driver order when libmpv offers the
  process-wide SDL audio fallback. The list excludes file outputs. Tests
  used synthetic local video, including two concurrent libmpv instances.
  No new network destination, external service, file permission or package
  is needed.

## 13 December 2026 – shared films, library posters and Music

- The window reports catalogue or library ids. The API resolves these
  for paired adult devices with watch access, checking private playback,
  served sources, hidden titles, category exclusions and folder access.
  The response contains no path, upstream URL or account credentials.
  The existing live channel field and control grants stay separate.
- Only the window's loopback player can advance the upstream read of
  a progressive Xtream MP4 or MKV. The player URL uses the relay's
  random secret, loopback Host check and cross-site refusal. The request
  uses the existing guarded source opener, certificate and VPN settings.
  A new seek supersedes the old connection. The paired endpoint has
  no upstream opener. It validates one range and an opaque playback id,
  rechecks the token and current playback during transfer, and reads only
  memory already received. The buffer holds at most 128 MiB per window.
  A recipient can retain bytes already delivered. A slow reader can lose
  the buffered window. Revocation cannot retract delivered content.
- Local art stays first. A paired library request can trigger a lookup
  with the server's configured TMDB key. Existing TMDB hosts, identifiers
  and title/year searches only. The client supplies no lookup text or
  destination. Redirects are off. Images are size limited, decoded and
  re-encoded. Home videos and private lookups are excluded. The response
  has neither the TMDB address nor the key. Disk reads are contained.
- Music layout and queue changes use the existing playback state with
  no new storage or network access. The server card uses the same
  profile checks while browsing during local playback.
- Tests cover hidden/private titles, children, stale ids, mismatched
  origins and keys, two viewers seeking with a single provider read,
  evicted data, the shared library, concurrent artwork requests, offline
  use and the music player. Synthetic video was also played in two
  desktop windows over pinned TLS in a virtual Wayland session.

## 13 December 2026 – following provider movies and server administration

- Reviewed the window, paired API, loopback player, file conversion and
  admin page. A process with a system HTTP proxy could send a loopback
  movie request to the proxy (medium). The player now disables that route
  on the local movie file only. Upstream requests keep the source route.
  The diagnostic logs a status and whether a proxy challenge was present,
  without headers, address or credentials.
- Join follows only authorised provider buffers. The client checks player,
  pairing and profile before using a reply. Resume stores only catalogue
  fields for a matching login and observes private viewing. No joined
  viewer opens the provider. Children and private titles remain excluded.
- File work limits are local, bounded and excluded from sync and backups.
  HLS launch and registration are serialised. Direct reads stay independent.
  The desktop approval dialog retains the one-use code and default denial.
  Only the first armed loopback request gets an independent dialog.
- The admin page shows active transfers and a volatile byte count. Names
  are rendered as text. No file paths or viewing history are added.
  Checked concurrent direct reads, a failed socket, private sessions,
  simultaneous admissions, stale callbacks and narrow browser layouts.
- A joined device can report progress for a current, visible buffer only.
  The server resolves the catalogue title and the authenticated device's
  selected profile. The request names neither. Checked missing viewer,
  children, private viewing, stale buffer and invalid positions.
- Local songs no longer write resume points. Existing music positions
  are ignored without rewriting the library. Audiobooks keep their place.

## 13 December 2026 – Music and local file casting

- Reviewed the shared-folder boundary, authenticated TLS API, playlist
  writes, media keys, album rows, cast source and player controls. Music
  sharing is off on upgrade. Only adult watch devices see it after the
  owner enables it. A playlist edit requires the selected server viewer.
  Lists with unavailable tracks are excluded, including their names.
  Local list keys and the share switch stay out of sync and backups.
- Files come only from the server's own bounded library walk. Check the
  shared root again before tags, covers, original audio and conversion.
  A device supplies opaque ids, never an input path, converter option
  or external image URL. Metadata is plain text. The server does no
  online music lookup. The server's existing TLS, playback keys, media
  byte accounting and conversion limits apply to these reads.
- A cast of a local song uses the player's current path, without provider
  options. A song list resolves only files in the local music index.
  The overlay moves with the player's surface even after a stop.
- Checked link swaps, disabled sharing, unauthenticated and child reads,
  missing viewer, stale edits, profile storage, seek ranges, keyed HLS
  revocation, actual AAC conversion, casting and eleven simultaneous
  file responses beside a live viewer on one IPTV connection. Physical
  receivers and the native iOS player still require device verification.

## 13 December 2026 – Local playback through libmpv

- With a lowercase HTTP proxy set, libavformat tried to send the local
  live buffer's address to that proxy. Bind the empty proxy option to each
  keyed player URL on 127.0.0.1, including a DVR reopen and library relay.
  Keep the upstream route, playlist guard and global proxy settings intact.
  Never retry the same local address without this option on a refusal.
- Checked a covered Wayland player, byte ranges, negative matches for
  ordinary hosts and refusal of file options during a buffer seek.

## 13 December 2026 – Music indexing status

- Reviewed the window, authenticated administration page and paired music
  routes. The scan reports counters and state flags only. No path, folder
  name, filename, tag, access key or additional outbound request is needed.
- The new status route uses the same adult watch and music opt-in checks
  as the catalogue. It does not open files, reserve a tuner or require a
  profile. A pending scan returns a page marked as in progress. Existing
  item checks still guard access to files, covers and playlists.
- Tested a blocked tag read during opt-in, unauthorized and child requests,
  revocation, missing and empty folders, and the administration page on a
  narrow display.

## December 2026 - following a seek in a joined movie

The optional seek counter belongs only to the current authorised provider
buffer and is bounded on both sides. A client checks playback, pairing and
profile again when the reply arrives. The existing player events confirm
the new playhead before the counter changes. The seek runs only on the joined
loopback relay, whose misses cannot open the provider. Local viewer actions
opt out for that title. Tested anonymous, child, private and expired-buffer
reads, concurrent viewers, stale replies and a viewer keeping their place.

## December 2026 - music favorites and playback controls

The paired music API checks sharing, adult access and the selected server
profile before reading its favorites. It maps only visible songs to opaque
ids. Writes resolve one shared track and preserve unshared entries. The
bounded list uses the playlist lock and is excluded from settings sync.
Tests cover authentication, child and hidden tracks, no selected viewer,
idempotent changes and a phone update while a local queue is playing.
The music sidebar reads the active profile’s lists as plain text and clears
them for child profiles. Picking a list leaves playback and the queue alone.
The playback controls and wrapping settings buttons invoke existing local
actions. Screenshot generation uses demo clips and a generated album.
No new external service, provider request or telemetry was added.

## December 2026 - Music artwork, compact queue and full-screen overlays

The existing online album art setting also applies to Music and the paired
cover route. No address or search term comes from an API parameter. A
shared track passes the same access checks as before. After a local miss,
only artist and album tags go to iTunes Search. Missing, path-like and
overlong tags are ignored. Offline and private playbacks suppress searches.
Search uses verified HTTPS, no redirects, a size and depth limit, bounded
concurrency, rate and caches, and no query in error logs. The match needs
both names and an HTTPS image on Apple's artwork host. A paired client
receives a size-limited, re-encoded JPEG. A mocked search and paired TLS
test exercise source precedence, disabling search and cache behaviour.

The queue preference is a local boolean. Its next-song label is plain
text. The channel info box follows geometry only. Subtitle direction uses
an mpv rendering option and local Unicode handling. Neither opens a stream
or changes the source subtitle file. Tested at different player sizes,
with both rewind rows, and with Swedish and Arabic subtitle tracks.

The server saves track metadata in the private app cache under the
server's keyed folder ID. The bounded index is only a hint for tags.
The current walk and on-disk containment check still decide which files
can appear. Cached cover paths are ignored. Sharing and profile checks
are unchanged. A restart test removes one song, changes another and
counts the reads. Desktop tests cover re-entering Music while the index
loads and toggling a star without playing or changing the selected track.
The buttons use the same local profile and paired favorites store.

## December 2026 - Music visualisers, shared favorites and folder limits

Reviewed changes to the authenticated music endpoints, profile storage,
shared file walking and playback. The legacy Star projection uses the
selected server profile under the same lock as desktop edits. Only current
shared song IDs appear on the wire. Checked replacement retains unshared
references, rejects stale revisions and enforces the favorites limit.
Reads leave stored playlists untouched. Child access stays disabled.

Only the local host sets scan limits. Invalid values fall back to bounded
defaults. Limits are excluded from sync and backups. Tests cover a single
large directory and mixed folders, including a rescan after raising a limit.
The metadata cache retains the 64 MiB bound and grants no access to files.
Music uses the existing fixed filter choices and file-local video margins.
Switching back to the cover restores the graph's audio track for that
song only. The compact channel header keeps the existing plain text
labels and action permissions. No new network source, permissions or
playback commands from clients.

## December 2026 - following the server player and stopping playback

Reviewed desktop follow, server commands, the shared library, DVR release
and the music overlay against the project rules. All network access stays
on the existing paired, pinned routes. A host change goes through the
visible catalogue and account checks or the authorised media relay. A
failed read never authorises a direct provider request. A paired viewer
can leave a session without control permission. Stopping the host requires
control on the server. The desktop confirms the title and checks identity
again. Conditional stops also check the target in the GUI to avoid stopping
a later channel or movie while the command waits. Existing unconditional
commands remain available to authorised clients.

Tests cover stale responses, changed sources, revoked control, hidden
playback, a stop between two plays, and an active recording. The server
folder marker never goes to the local file watcher. Display labels use the
existing plain text controls. The music overlay correction changes Qt paint
coordinates only. No new destination, logging of titles or credentials,
persistent relay addresses, or permissions.

## December 2026 - Swedish embedded subtitles on Linux

The Linux and Flatpak builds apply the same local patch to the pinned
mpv source. The change reads new converted text events tagged sv or swe,
validates UTF-8 before shortening the owned, NUL-terminated text in place
and skips mixed scripts outside the Latin and punctuation ranges. It
does not edit packet data, files or authored ASS tracks. The renderer
test used 18 embedded tracks including Arabic, Hebrew, mixed-language
text, periods, questions and an exclamation. The helper also ran on
100,000 generated inputs including malformed UTF-8 under AddressSanitizer
and UndefinedBehaviorSanitizer. No package version or trust root changed.

## December 2026 - session admission and provider title controls

Reviewed desktop controls, the file relay, window commands and viewer
admission. The paired API checks control on the server for TV, films and
episodes. Provider titles are resolved by catalogue IDs. Extra target
fields and supplied URLs are rejected. The server checks device rights
again after catalogue lookup. Window, profile and source checks still
apply. Conditional Stop checks the visible target and version. A failed
transfer can leave the host stopped if another player takes the last slot.

Viewer admission compares provider accounts even across different
playlist IDs. A competing viewer receives a generic refusal without a
title. A window change triggers a recheck of independent viewer streams.
File reads check admission again, including ranges and stream keys.
Already issued direct holds are accounting records. The server cannot
disconnect a third-party player using its own provider credentials.

The desktop verifies the session ID, media kind, source and title IDs,
then builds the file URL on its existing pinned connection. The embedded
player receives only the short-lived loopback relay address. No new
destination, credentials, data store or logging of URLs. Tests cover
role restrictions, rejected mixed targets, a competing viewer before
and after window playback, file ranges, replacement and cancellation.

## December 2026 - switching between provider titles and TV from desktop

Reviewed the desktop playback gates, follow polling and Play on server
menus. The desktop keeps the confirmed selection in memory for the paired
server, profile and source. It checks control permission, privacy, the
active account and the current window target before a switch. Live targets
must be visible. The server still enforces the paired device's rights and
the window version or idle condition. No new endpoint, credential, log
field or persistent state.

A missed reply triggers status reads only. The client joins the matching
shared channel or title through the existing pinned connection. A failed
switch cannot fall back to another provider stream. An independent file
session may have to end before the idle window can start TV on a single
connection. If another device starts playback in between, the idle check
protects that playback and the released file session stays closed.

Tests exercise a delayed movie after a menu command, TV double-click,
film and episode switches, stale responses, previews, cancellation,
lost replies, viewer restrictions and the independent file handover.

## December 2026 - desktop Join card during playback

Reviewed the activity card and stream strip. The desktop excludes its
own active relay by both source and channel ID while it owns the player.
The filter uses the existing permitted activity response and changes
neither server admission nor playback rights. No new requests for data,
credentials, destinations or stored fields. Tests cover Play, Join, Stop
here, refreshed activity and identical channel IDs on different sources.

## December 2026 - ordinary Play uses the paired server player

Reviewed desktop playback, the Join card and per-item menus. The existing
paired API enforces device control permissions, parental checks, target
IDs, window version and idle conditions. Only visible live rows can be
selected. A matched provider login can have multiple source IDs. A
different login stays independent. The per-item action uses a local object
identity, never a flag supplied by a playlist.

A fresh play can use local credentials when no server route connected.
No such fallback after a missing command reply, during Join or known
shared playback, or after an HTTP refusal. An unreachable machine cannot
prove what the provider is serving elsewhere during a network partition.
No new destinations, credential storage, URL logging or wire fields.

Tests cover viewing-only access, one and several slots, idle and active
window commands, all media transitions, delayed buffer identity, explicit
local playback, cancellation, unavailable routes and lost replies.

## December 2026 - independent AI review of 2.0.1 (testing ec387757)

The owner gave the review kit (`tools/review_kit.py --ref testing`, 26
parts, the app at ec387757 and the website at 54325272) to an independent
AI assistant. Its scores: 8 of 10 overall - 9 for installing updates,
encrypted sync and the first run; 7 for website statistics, local servers,
casting and the web player; 8 for the rest. It tested the ChaCha20-Poly1305
implementation against Python's cryptography (108 cases, all alike) and
the usage count's periods. Every entry of its register, checked against
the code:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| Downloads | A count of the account's connections that failed said "not crowded", so a download could take the account on a guess | medium | 2.0.1: counts that cannot be read count as full - the download waits or asks (`mw_downloads._dl_crowded`, tests/test_downloads_hold.py). A scheduled recording is left as it was: it goes ahead, since a recording the person set up and missed is the worse loss, and its connection is still counted |
| Music covers | Local files' shelves asked Apple's search with any words - a lone folder's name too - took its first hit and used the picture wherever it was; the music player's own search checked more | medium | 2.0.1: one search for both (`providers/album_art.search`): an artist and an album both, from a track's tags or a folder named "Artist - Album" - a lone folder name never sent -, nothing while offline or a playback is private, the album of those very words, its picture on Apple's host alone, a remembered one too (`cover_ok`); the album's name never in the log (tests/test_local_section.py) |
| Build chain | The Intel Mac build took whatever mpv conda-forge had and let an unlisted tag through with a warning | medium | 2.0.1: conda-forge's mpv pinned to a version packaging/build-inputs.json lists with its tag's commit; an unlisted or moved tag stops the build (tests/test_release_inputs.py) |
| Kids profiles | docs/SECURITY.md said a channel of another source is never played for a kids profile; the code plays one when that source's own lists, read for this profile, hold it | info | 2.0.1: the document says what the code does |
| Posters | When cleaning a title leaves nothing, the raw title is searched | low | Kept: it is the provider's own title as listed - a film named by a year alone ("1917", "2012") is found that way - never a value of the person's |
| Provider login | An Xtream login over plain http can be read on the way | high | Written down: the provider chooses http; the add-a-source form says so under the address (`SourceFields.plain_http`) |
| Settings | A readable copy of the settings holds usable logins | high | Written down (docs/SECURITY.md): files 0600 in a 0700 folder, said when that cannot be done; the system's credential store is not used - there is none on many Linux systems or for `--server` |
| Backups | A backup without logins still names the account and its server | medium | By design: what puts the source back; the file says the logins are out |
| Logs, reports | Masking depends on known values; free text in a report can name people | low / medium | Written down; the report is shown in full before Send and scrubbed with the person's own values |
| Updates | A host can hold back a fix; the first copy is trusted as it is | medium / high | Written down: only a newer signed release is taken; builds are not yet reproducible, said on the transparency page |
| Usage count | The count line says the month a copy was first started | low | Already on the transparency page, with the line itself |
| Private viewing | Turning it on cannot undo what was written; a buffer a recording or a cast holds can stay | medium | Already: a decision card offers to stop what keeps a buffer on the disk (`mw_privacy._private_ask_kept`) |
| Sync | The full sync code opens the copy; an earlier copy can be handed back | high / medium | Written down: the code is the key - a new code replaces it; a counter and a stale copy's question guard the rest |
| Watch together | A room code admits whoever has it; older clients' freshness | medium | A code is the invitation; since 1.6.12 a client without the protocol's proof is not taken at all |
| Home server | A WireGuard configuration holds the device's private key | medium | The configuration is made as a device is added and the server keeps only its public key; removing the device takes that out at once (`wg_keeper.add_device`, `remove_device`) |
| Sharing | Nerd's shared playlist sends a player to the source's own address, the login in it | high | Written down (docs/SECURITY.md, "The home network's servers speak plain http"); server mode passes the stream on without the login; the share's hint under Nerd now says so, in every language (testing 16e97dd2) |
| Home network | Plain http pages and the players' Xtream login on the home network; DLNA without a login; an admin's approval from away | medium | Written down: the paired API is TLS with a pinned key, the phone's requests are signed, DLNA and the Xtream login are the person's to turn on |
| Casting | A receiver chosen gets the stream's address, a login in it | high | Written down (docs/SECURITY.md, casting): a receiver fetches the stream itself; the app's converter is used where the stream needs it |
| Certificates | A source let play unchecked stays so | high | The person's answer for that source, shown on its page (Advanced) and turned off there |
| Website statistics | Visits stored with second-level times can be linked within a month | medium | Fixed on the website (9496c5ec, 7317bc20): a kept visit's start to the minute, its steps to the second from there; the visits kept to the second written again once; the privacy policy calls a visit pseudonymous for its 30 days, then only counts |
| Release signing | Losing the update key would let a changed build be signed | critical (hypothetical) | Written down: the key signs in its own step, the build jobs hold the build key alone |

No finding showed a login of the person's reaching dopeiptv.org, a way in
for a web page, or a played title leaving the app while viewing privately.

## December 2026 - CodeQL after 2.0.1 (main at 899a0657)

GitHub's default setup and the repository's own CodeQL workflow had both
been on, so the workflow's results were refused and its check showed red on
2.0.1's commit. With the default setup off, the workflow's analysis left 41
open alerts in the app's code. Each was checked against the code:

| Kind | Where | Done |
|------|-------|------|
| Logging a password (10) | `main_window`, `embedded`, `players`, `dvr_pool`, `mw_home_cast`, `server_autostart` | False positive: an address goes through `url_for_log` or `address_scheme`, a title through `for_log`; the rest are a device's name, a path or a reason word |
| Logging and storing a password (2) | `ctl.py` `show_login` | By design: `dopeiptv ctl` prints the login the person asked it for, to their own terminal |
| Path injection (10) | `server_rec.serve_file`, `server_transcode.wait_for`, `server_lineup`'s logo cache | False positive: a play's file name matches `NAMES` before it is used, in the play's own folder, links refused; a logo's id is one the server made itself (HMAC, `_LOGO_ID`, looked up in its own map), so its path stays in the logo cache |
| Sockets on every interface (10) | SSDP, mDNS, HDHomeRun, multicast, the cast receiver, the home server, NAT-PMP | By design: discovery and the home server listen on the network; who asks is checked on every request (AGENTS.md, rule 7) |
| Weak hashing (5) | `music_lists.song_id`, `server_devices.token_hash`, `home_gate.hashed_token`, Schedules Direct, NextPVR | A file's id is no secret; SHA-256 of a random 256-bit token needs no slow hash; Schedules Direct's API takes SHA-1 and NextPVR's login MD5 |
| Wide regex ranges (3) | `server_subtitles`, `server_subsonic`, `boxes` | False positive: control characters and what XML 1.0 cannot hold, on purpose |
| XML bomb (1) | `safe_xml.fromstring` | False positive: `refuse_dtd` refuses every DTD before the parse, so no entity can grow |

All 41 were dismissed with their reasons. The five kinds that only ever
found what the app does by design - this round and the two before it -
are no longer looked for (`.github/codeql/codeql-config.yml`,
`tests/test_codeql_workflow.py`); path injection, XML, command lines,
requests to addresses from outside and every other query still run.

## December 2026 - 2.0.2: reviews, the user agent's second try (testing 52e3d137, website 5fa0a465)

Before 2.0.2 the round's changes went to a separate AI reviewer, given the
code and the rules, not the conclusions: the app from v2.0.1 to 52e3d137 -
Rate dopeIPTV (`core/review.py`, `core/review_ask.py`, the dialog), the
403 asked once more as VLC (`core/agent_fallback.py`), the download queue's
order, the home server's pill and card - and the website's reviews,
questions from the site and the new admin pages. It scored the round 7/10
and found no XSS (the admin pages make every element with `textContent`
under a CSP of their own; the front page escapes a review's words and
name), nothing about who sends a review, and the app's request to
dopeiptv.org as rule 2 has it. Its two findings on the site were fixed
before the release, both on the service alone (website 4a07d1b8):

| Area | Finding | Severity (theirs) | Done |
|------|---------|-------------------|------|
| Website: reviews | The front page's average and count took in reviews nobody had read, so robots could move them without an admin ever showing one; an IPv6 sender counted by its /64 could spread over many | medium | Fixed: the rating counts only the reviews an admin has read, shown or hidden - hiding still never makes it look better, and one still waiting never moves it (`reviews.JUDGED`, `judged`; the privacy policy says so); a network's three a day count an IPv6 sender by its /48 (`asker.network`'s *v6*). A robot can still fill the day's 200 for others; the reviews wait unread and are deleted |
| Website: reviews | The work was checked and taken in two steps, with the review between them: the same work sent many times at once was taken many times, and a refused review left its work unspent | low-medium | Fixed: checked and taken in one step under the lock (`reviews.work_claim`), before anything is counted, spent whatever comes of the review; the notice of a new review no longer reads the file twice (`accept`'s *kept*). tests: `test_one_work_is_taken_once_whatever_comes_of_the_review`, `test_an_ipv6_senders_reviews_are_counted_by_its_48` |
| App: the second try as VLC | The status probe and its try as VLC go out as the app's plain requests, not through a source's own proxy, DNS or pinned certificate set in Nerd | low | Planned for the next release: the probe on the source's route, or no try while the source has one. The probe without the route was there before; the try adds one request like it, to the same server |
| App: one connection | The try as VLC can overlap the player's reconnect for a moment | low / info | Planned: the try only while no reconnect waits. It reads the answer's status alone and closes; the buffer itself never holds two |
| CodeQL | Five queries are off for the whole repository | info | Answered: the maintainer's choice after three rounds that found only what the app does by design (the CodeQL round above); the rules they stand for are held by `tests/test_security_rules.py` |
| Reviews | A review's name is something that says who asks | info | Answered: it is what the person types to be shown beside their words, optional, cleaned of addresses, and shown before Send; the privacy policy says it is kept |

## HLS detection at a transport stream address (#78)

Reviewed the path from the DVR's first response to the embedded player.
The check uses up to 4096 bytes already read. The refusal cache holds the hint as a
process-local hash of the source and address, so a channel id reused by
another account cannot select HLS by itself. No playlist text, key or
segment address is saved or logged by the check. The only new player option is the literal HLS
format for that load. The player still uses its usual address, bridge,
certificate checks and protocol restrictions. No new probe or external
service is involved. Tests cover malformed responses, ordinary M3U lists,
the number of requests before fallback and a channel change.

## What the player said while a stream started, in the log (#78)

Reviewed media/start_said.py and core/player_said.py. From a stream's load
to its first picture the player's core sends its warnings and errors, at
most 30 seconds; they reach the log only for a start that never got a
picture, and a start left within 8 seconds says nothing. mpv's words quote
the provider's addresses, so every word with an address in it is cut to
its scheme, host and file ending - never a login, path, file name or query
- and the words after it that look like a path, a login or a query become
"…", so an address cut short by a space, a quote or a control character
leaves nothing of itself behind (found by fuzzing, before it shipped). A
private start keeps no text, only how many messages there were. Messages
are read no further than 2000 characters, said on one line of at most 300,
at most 18 lines a start; who said it only as mpv's own module names look.
Nothing is sent anywhere and no connection is opened; the log stays this
user's own (core/log.py), and an error report scrubs it as before. The
core's one log level is now worked out in one place for its three ears.
Tests: tests/test_start_said.py (two fuzz targets, a linear-time check, a
real libmpv).

## XMLTV episode titles

Read only the first sub-title. Limit input before stripping markup, remove
controls and field separators, collapse whitespace and keep up to 120
characters. Index reads clean the field too. The guide reuses packed facts
and the existing parser process. Qt shows plain text and escapes menu
mnemonics. The phone remote uses textContent and keeps recording titles
separate. No new requests, destinations or playback changes.
Tests cover malformed text, old indexes, pooling, the UI and XMLTV fuzzing.

## Guide rows with programmes

The opt-in household filter examines schedules already in memory, inside
the channel selection passed to the board. It never adds channels outside
that selection. Restoring rows switches off this filter alone. No new
requests or changes to playback, guide matching or parental restrictions.
Tests cover time boundaries, headings, playing rows, text filtering and
restoring rows on desktop and TV.

## 19 December 2026 – desktop and home server review after 9afadc98

Codex and six parallel reviewers inspected the app, its tests and public
documentation. This was a targeted source review with local reproductions,
including controlled delays and simultaneous requests. It did not cover
every line, physical receivers, live subscriptions or the native Apple app.

- **Local privacy (medium).** A desktop could keep credentials and history
  from unselected categories in its sync file. Read and write now discard
  those categories, including old baselines read offline. Merging still
  needs the full household copy in memory. An upload already sent, the
  household copy and older backups are unaffected. A new child profile
  received by sync needs local setup before use. Existing profiles keep
  their choices. Changing profiles clears the previous music queue and
  pending lookups. Report failures require a choice before copying text.
  Old local conversations expire on read.
- **File integrity (medium).** Concurrent recordings could collide, and
  retention could delete a different file of the same name. Reserve each
  target exclusively, check ownership and wait for the writer before
  conversion or retention. Downloads use their own partial file and check
  size and any strong entity tag before appending. Only a digest of the tag
  goes into settings. A provider with no validator can still replace content
  without changing its size. Restore checks Qt write errors and attempts
  rollback across stores while protecting excluded subkeys. A failing
  device can prevent rollback.
- **Session isolation (medium).** A second source for the same login could
  obtain a second allowance. Count recognised accounts together while
  keeping channel identity, permissions and rewind history source-specific.
  Recheck conditional commands and reservations across asynchronous
  boundaries. Stopping invalidates delayed playback work. Stream addresses
  escape provider path components. The same account behind unrelated
  provider addresses may still be indistinguishable from separate accounts.
- **Availability (low).** Failed buffer writes, stale playback events,
  failed recording jobs and a renderer that has not finished shutting down
  require distinct handling. A stuck renderer can retain resources until
  exit. Tests use synthetic inputs, local HTTP and offscreen Qt.
- **Website (separate change).** Help search words are removed from new
  analytics events and ignored on receipt. Inactive rooms get periodic
  cleanup even without traffic. The proposed site changes have their own
  tests and transparency excerpts. An app update cannot deploy them or
  remove historical site data.

Regression coverage includes backup and download integrity, profile and
sync state, server sessions and recording, player lifetime, rewind and
the project-wide security rules. No new network destination, dependency,
update key or listening interface was introduced.

## 22 December 2026 - mpv 0.42's own network reader, and channel changes

- **Streams past the app's bridge (medium).** libmpv 0.42 can read http(s)
  with curl by itself. curl reads NO_PROXY, so where that is set the player
  went straight to the hosts it names, past the bridge that judges every
  connection. It is turned off on every core the app makes, and Nerd's own
  mpv options cannot turn it on (`tests/test_no_curl.py`,
  `tests/test_no_proxy_player.py`). Recording with a separate mpv program
  is not looked at in this round.
- **An old radio server's first line (info).** "ICY" at the start of an
  answer becomes "HTTP/1.0" in the bridge. Nothing else of it is changed,
  and where a connection may land is judged as before.
- **A device's own sessions (info).** On an account of one connection its
  newest channel ends its own unread ones. Another device's session never
  gives way, and an account that cannot be counted still opens nothing.

No new host, listening interface, stored value or dependency.

## 23 December 2026 - the window's film or episode told once it can be read

- **A device waiting for bytes that never come (info).** A paired device's
  read of the window's buffer is held only where the window reads now, not
  at the end of a stretch it has left, so it holds a connection for a
  shorter time there. Where the window reads, it is held while the window
  is paused, looked at each second: let go once the device leaves, is
  revoked or the title changes. Who may read, and that a device never starts a
  read at the provider, is as before (`tests/test_server_movie.py`).

No new host, listening interface, stored value or dependency.

## 23 December 2026 - a radio station beside a video

- **A second sound core that opens a network address (info).** A station
  beside a video is opened as the docked player opens one: only a network
  stream (`stream_address.refusal`), through the app's bridge, its
  certificate checked, none of a source's headers or proxy. A core that
  played a station is never used for a song (`tests/test_side_music.py`).
- **Private viewing and offline mode (info).** A station's entry in History
  goes through the same check as in the player, and offline mode turned on by
  hand stops it. Its name is in no new log line.
- **Refused moves in the log (info).** A paired device's refused move of the
  window's film is logged with its status and code alone.

No new host, listening interface or dependency. New settings hold a choice
and two volumes.

## 23 December 2026 - a new theme everywhere in the window

- **Colours alone (info).** Style sheets the window made for one theme are
  made again as the theme changes. No outside data, host, listening
  interface, stored value or dependency; playback is not touched
  (`tests/test_theme_change.py`).
- **A search's results after the guide changed (info).** A channel, a film or
  a series is acted on when only the guide is new since; a profile switched,
  the lock shut or a category hidden since still turns every pick down, and a
  programme's is found again (`tests/test_search_page.py`).
- **whisper.cpp's build (info).** The same pinned commit, checked before
  anything of it is built.
- **A recording's first connection (info).** The feed looks for a certificate
  the app cannot check only once its connection failed; when it does, what it
  decides is as before (`tests/test_recording_feed.py`).

## 23 December 2026 - Feedback's window, after 2.0.3

- **What a report hides (info).** A value whose letters are nowhere in the
  text is passed over before a pattern is made of it; every letter
  `re.IGNORECASE` takes for an ASCII one counts as it. The outcome is held to
  the very text the full search gives (`tests/test_report.py`).

No new host, listening interface, stored value or dependency.

## 23 December 2026 - WireGuard's port, Go 1.27.5 and cryptography 51.0.1

- **A held port was not always said (low).** wireguard-go brings its device up
  from a goroutine of its own too; when that one met the held port first, the
  server went on at a random free port that nobody was told. The port it
  really listens on is now checked, and anything else is "port in use"
  (`packaging/wireguard/main.go`, `listenPort`; tried 300 times in its test).
- **Go 1.27.5 (info).** Go's own security fix GO-2026-7038; the toolchain's
  zip checked against Go's checksum database before its SHA-256 was written.
- **cryptography 51.0.1 (info).** Older than two weeks, with OpenSSL 4.1.1 in
  its wheels. Still the server's key and certificate alone.

No new host, listening interface, stored value or dependency.

## 23 December 2026 - a search while a cast starts

- **A Chromecast taken from a starting cast (info).** A search for devices
  disconnected the very one a cast was connecting to. It is kept until the
  cast has begun or failed (`tests/test_cast_scan_while_starting.py`).

No new host, listening interface, stored value or dependency.

## 24 December 2026 - the whole code read again, after 2.0.3

Eleven parts, each read for faults by one AI reviewer, every fix read line by
line by another before it was merged. No critical or high finding. What
touched these rules:

- **A device let go kept reading (low, rule 7).** A paired device that was
  removed could read the recording or the song it had open to its end; the
  read now ends as the device is revoked, and a replaced token ends the plays
  the old one began.
- **A private channel could be inferred (low, rule 4).** A session told a
  paired app that a channel was the server computer's own while its window
  watched it privately. It is not said any more; what a device can still work
  out from the account being busy is written down in
  `docs/design/server-api.md`.
- **A picture or a guide naming a codec that takes forever (low, rule 5).**
  Text decoders whose time grows out of hand with their input are refused in
  an SVG and in a shared guide, before anything is decoded.
- **The words of paired devices and servers (info, rule 5)** are cleaned by
  one rule in one place (`core/outside_text.py`), where several had copies.
- **Too many guesses, wrongly (info, rule 7).** An Xtream player that asks for
  many things at once with the right login no longer counts as a guesser; the
  count for wrong ones is as before.
- **Services stopped by a name (info, rule 2).** The guard that keeps a
  source's login out of what goes to dopeiptv.org took the app's own constant
  addresses, or its own name, for one when the login was a word in them. Those
  alone are left out of the comparison; everything the app fills in is still
  looked through.
- **WireGuard (info).** Letting a device in or taking one out leaves the
  others' sessions alone, and an answer that comes too late is no longer
  taken for the next question's.
- **Lists (info, rule 4).** Recently added, Watch later and the downloads to
  come follow the parental lock; the first and the last hidden categories too.
- **Clear recent history left two traces (low, rule 4).** Nerd's stream health
  kept each channel's name and when it played, and podcasts where they were
  left. Both go with it now, for the time chosen.
- **Sync (info, rule 6).** The state file keeps short hashes of this computer's
  own entries, to tell what was removed here from what it never had. It stays
  on the computer, as readable as the settings; what is sent has not changed.
- **Builds (info, rule 10).** A source or a tool that could not be fetched is
  tried again; its listed hash or commit is checked each time, and a moved tag
  is refused at once. The second try of the Apple Silicon image has the same
  least privilege as the first.
- **Tests (info).** None can ask a real router to open a port.

No new host, listening interface or dependency, and nothing new is sent.

## 24 December 2026 - playback, casting and the home server's connections

The changes of the same reading that reach the picture or the sound, kept
apart from the others and each approved by the maintainer.

- **One connection (the fourth rule above all others).** Downloads, a cast
  that is starting, Test connection and a channel played past a home server
  that is gone are counted on the account from the moment they begin until
  they are over. A cast that is replaced or stopped while it starts is undone
  before anything else opens.
- **A server taken for ended (low).** Any address that refused said the paired
  server's program was gone, also another device's away from home. Only the
  address the server itself answered at says so now.
- **Private viewing (low, rule 4).** A song or a station begun privately came
  back from beside a video as an open playback, and was named in History, the
  statistics and the log. It keeps its mark.
- **Protected channels (info).** The list's preview asks the same gate as an
  ordinary play before it opens a channel.
- **The disk (info, rule 5).** A conversion for a TV ends when nobody reads
  it, and stops while there is still the room a recording leaves.

No new host, listening interface or dependency, and nothing new is sent.
Casting was tried against simulated receivers, not real ones.

## 24 December 2026 - everything changed since 2.0.3, read once more

A second reading, by reviewers who had not made the changes, of all that is
new since 2.0.3; an upgrade from it with large lists, several profiles and
two computers in sync; and every reader of outside data fuzzed for a minute
each. What was found that does not reach the picture is mended:

- **One connection (the fourth rule above all others).** A download beside a
  device on server mode stops before the app opens a connection of its own, not
  a second after; a connection test that is stopped counts until its
  connection is closed; external players still playing are counted after a new
  pairing.
- **Server mode started again by itself (low, rule 7).** Turned off, on and
  stopped at once - the window closing, or standby taking over - it could still
  start. A stop calls off a start that waits.
- **Private viewing (low, rule 4).** A channel played privately could ask the
  provider for its guide as a programme ended. It uses what is in memory alone.
- **Private viewing and AirPlay (low, rule 4, macOS).** After the disk had been
  nearly full, private viewing begun later left what was cast on the disk until
  the cast ended. It is removed as private viewing begins.
- **Answers from Trakt and Simkl (info, rule 5).** A malformed row is left out
  and counted, never an error that stops the whole; a list that could not be
  read whole removes nothing here and sends nothing there. Trakt's lists are
  read page by page, at most 500 pages.
- **Sync (info).** A code being tried is not kept until its first round has
  worked, and the one in use is not forgotten for it. What is sent has not
  changed.
- **The parental lock** holds in Watch later, on Home, in its list and count.
- **The login check for dopeiptv.org (info, rule 2).** It refused a source at a
  name under dopeiptv.org its own login, so the demo provider could not be
  read. Such a source gets its own login and no other; dopeiptv.org itself,
  where the services are, still gets none.
- **The longer fuzzing (info, rule 5).** Nothing hung, crashed or grew out of
  hand. One reader was wrong: a control character in a channel's name in an M3U
  list ended the line, and the rest of the name became the channel's address.
  Two tests asked for more than the readers promise and say so now: an HLS
  version at "http:" without a host, which the request refuses, and a stored
  device whose profile is "-", which no profile is, so it gets nothing.
- **What the translations promised (info).** In most languages the texts about
  pairing left out that adult devices see who is watching live TV and may join.
  All 26 were read against the English and say it.
- **What was watched, left on the disk (low, privacy).** Ending the session or
  stopping the app from outside ended it at once, and the rewind buffer's files
  stayed until the next start; `dopeiptv --server` left them too. Both delete
  them before they end.
- **A login that is a word of the source's address (info, rule 6).** The check
  that no picture's address holds a login read the host's name too: a user
  "demo" at demo.example lost every picture. The name of a host one of the
  person's sources is at is left out; the rest of the address, and every other
  host whole, is checked as before.
- **Pictures for paired devices (info, rule 5).** One that failed because its
  host was busy is fetched again after 8 seconds, three times at most before it
  is left alone for an hour, by the same guarded path as before. What the app
  itself refuses is never asked for again sooner.

No new host, listening interface or dependency.

## 25 December 2026 - HLS and FFmpeg's reconnect (#83)

- **Requests without end (low, rule 5).** A server that says no length and
  ignores ranges had FFmpeg before 9.0.3, and 9.1, ask for the same finished
  playlist thousands of times in ten seconds, with the source's login each
  time. An HLS playlist is opened without FFmpeg's reconnect on those versions,
  in the player, a recording, a cast and AirPlay (`core/ffmpeg_eof.py`). Left:
  an HLS channel whose address does not end in `.m3u8` or `.m3u` is not known
  as one before it opens, and keeps the reconnect.
- **The program asked its version (info, rule 8).** An argument list with no
  address in it, once for each program, ten seconds at most.

No new host, listening interface or dependency.

## 25 December 2026 - a cast's files, a paused film, an exit by an error

- **A cast's working files (info, rule 5).** The sweep of what a crash left
  took a running copy's too. The folder names its process; a running one's is
  left alone. A private cast's files were named so already.
- **A paused film (info, rule 1).** A film the person paused is not asked for
  again by itself after a failed try, so the account's one connection is not
  taken for something nobody watches.

No new host, listening interface or dependency.

## 26 December 2026 - the picture's easier scaling

- **What the graphics driver says (info, rules 1, 5 and 6).** The OpenGL's own
  name is read, compared with a fixed list and written in the log, cut to 60
  characters, only when it is on the list. It goes nowhere else, and nothing
  about what plays is kept.

No new host, listening interface or dependency.

## 26 December 2026 - the app's own player, for 2.1.0

mpv, FFmpeg, python-mpv and pychromecast are out of the app and its packages;
`player/` (dopeplayer) does what they did, inside the app's own process.

- **Broken files (info, rule 5).** 18 877 damaged copies of 19 small files -
  H.264, HEVC, AV1, VP8, VP9, MPEG-2, MPEG-4, MS-MPEG-4, WMV and MJPEG with
  fourteen sorts of sound, in TS, PS, MP4, Matroska, WebM, AVI, ASF, FLV and
  MOV - were each looked into, decoded and made over: bytes changed, cut out,
  repeated, files ended early. None crashed, hung or panicked. Written down as
  a limit: the decoders' fast paths are `unsafe` code, the player is young and
  no one outside the project has read it (`docs/SECURITY.md`).
- **No program on a stream (rule 8).** Recording, downloads, casts and server
  mode's copies start nothing, so no address, header or key is in an argument.
  What found and fed ffmpeg and mpv is gone, and `tests/test_without_mpv.py`
  fails if any of it comes back.
- **Where the player connects (rule 5).** Through the app's bridge, as before,
  for a source on the internet; protocols the bridge does not see are not
  followed from there (`net_bridge.follow_schemes`).
- **Certificates (rule 3).** The player checks them against the authorities the
  app hands it; a recording whose certificate no authority signed is refused,
  with a test. A Chromecast's own is not checked, as before: devices sign
  theirs themselves (`providers/castv2.py`; a message is at most 1 MB).
- **Builds (rule 10).** Rust's compiler and standard library are taken by
  SHA-256 (`packaging/build-inputs.json`), the player uses no crates, and each
  package's own check stops it if mpv or FFmpeg is in it.
- **Subtitles over AirPlay (rules 4, 7).** The Apple TV's bridge serves one more
  kind of file, `.vtt`, from the run's own folder, under the same token, to the
  same one receiver; watched privately it is in memory with the picture. What
  the TV shows lets go of the provider before the converter asks, so the
  account sees one connection.
- **Hardware decoding on Windows (rule 8).** `d3d11.dll` and `vulkan-1.dll` are
  loaded from the system's own folder alone. What the card is given is checked
  by the player's own reader of the stream first, buffer sizes are compared
  before they are filled, and a card that fails or hangs is left for the
  processor. The calls themselves have not been run on a real card.
- **VA-API on Linux (rule 8).** `libva.so.2` and `libva-drm.so.2` are asked of
  the system's own loader by name, and only once hardware decoding is on and
  Vulkan cannot decode the stream; the card is opened at `/dev/dri/renderD128`
  to `135` alone. The same reader checks the stream first, and the same rules
  hold for a card that fails or hangs. Not run on a real card either.

No new host or listening interface.

### The picture on the player's own thread

The player makes its own OpenGL context on the picture's window (EGL on X11 and
Wayland, WGL on Windows) and loads the system's `libEGL`, `libX11`,
`libwayland-egl` and `libwayland-client` for it by name, the libraries Qt already
uses. What it is handed is a native window's handle from the app itself, never
anything from outside. It lets go of a window before that window goes, and of a
player before that player closes. No new host, listening interface or input. Not
run on a real graphics card on Linux or Windows.

### The host is in the debug log before the app connects to it

macOS ended the app and its terminal for an address on its list of harmful sites,
and its own log hides which one. The debug log now has the host and port, never
the path or the login, before each of the app's own connections; "<private>"
while something plays privately. No new host, and macOS's block is left as it is.

### VideoToolbox's picture straight to the screen on a Mac

The player loads the system's OpenGL framework by its full path for one more call
(`CGLTexImageIOSurface2D`); the picture it hands over is VideoToolbox's own, its
size checked as before. No new host, listening interface or input. The player's
tests compare it point for point with the copied picture on an M1 Pro; interlaced
pictures take the way through memory.

### What the player says, while watching privately

A hunt through the new player's edges found that its events went to the log as they
were: a private playback's trouble named its server, though never the path or the
login. While something plays privately the addresses are now taken out first. No new
host or input. Every package now holds the licences.

### A night's hunt through the app with its own player

What was changed, looked at for these rules: a cast device that stops answering is
looked for again by mDNS on the home network, by its own id, and only a home address
is taken (`castv2.from_instance`), as in the first search. A `file://` address in a
playlist is opened as the path it names; what may be listed is judged before that and
as before - never from a source on the network, and a network share only at home, now
also where the share is written percent-escaped, since the path is decoded. A
file on a share is opened once more before the player opens it, to read only. The log's
words changed, and nothing new goes into it. No new host, listening interface or
dependency.

### Seven changes the maintainer chose, and the player's next round

A scheduled recording may now open a connection of its own beside what plays without
being asked for (the one exception to the one-connection rule, the maintainer's yes):
only where the account's limit is known and the app's own count leaves room, never
where it is full or unknown, and a source's page turns it off. The network reader asks
once more at the start of a file whose server only promises parts, after the first
connection is closed. A page a server sends in place of a film is looked at for its
first 4096 bytes, for a reason to say, and never shown. No new host, listening
interface or dependency.

### Sync's limits at dopeiptv.org

An address may ask ten times as often as before, since a mobile network puts many
households behind one, and a network write four times as much a day. What bounds the
disk is as it was: 2 MiB a slot, 5 GiB in all, a slot nobody reads gone after a week.
Each slot has a limit of its own now, counted only for requests with its credential, so
nobody else can use it up. Kept in memory for ten minutes, as the address is, and never
together with it. No new host or input.

### The playlists asked about beside a pair code

A person who adds a device is asked whether the playlists go along with their logins;
Yes turns on the switch *Playlists* that was there, No and Escape turn on nothing. They
travel in the sealed copy alone, as before, never in the pair code's package. A History
row from another device may lack its address, and is then played from the source it is
listed under by its id, never from an address the copy names. No new host or input.

### A Stalker portal's redirects

A portal that redirects lost the box's Cookie header - the MAC, its whole login - at
the first step, since the library drops it. The MAC and the token now go on with a
redirect to the same host name, whatever the port, never from https to http and never
to another host (`tests/test_stalker.py` asks both ways). The redirect itself is judged
as before (`core/dest_guard.py`). A portal's catalogue is no longer paged through by
features that look through it by themselves. No new host or input.

### The Mac's picture with Metal

A Core Animation layer of the system's in the picture's own view, drawn into by the
app's player alone. The new setting is one of two words, read as Metal when it is
anything else, and stays on this computer. No new host, input, file or dependency.

### A Mac's window that is covered

The app asks macOS whether its own window is seen, and tells it that the app is at
work so that it is not slowed down; the computer still goes to sleep as it is set to.
No new host, input, file or dependency.

### The computer awake while its server is used

A count of bytes the server already kept says whether a device is served; nothing of who
or what. The system's own programs and buses are asked, with fixed words and no title or
name in them. The person can always put the computer to sleep. No new host or input.

## December 2026 - the whole of 2.1.0 read before its release (testing)

Six readers, each with a part of what changed since 2.0.4: the stores,
recordings and services; providers and casting; playback; the rest of the
interface; old code; the texts. They looked for faults first, and for these
rules in what they read. What touched a rule:

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| One connection | A receiver that asked the cast bridge twice at once got two converters, each with a connection to the provider (proven on the bridge) | medium | One start at a time, a lock of the run's own |
| One connection | An archive recording could go on asking a server that had no more of it, the account counted as in use | low | It ends when its stretch does |
| Private viewing | A private cast larger than its room in memory was stopped partway | low | It waits below its room, and what the TV has passed goes first; the room is still never passed, and nothing goes to the disk |
| Casting | A cast stopped while its stream was looked into could still be opened, with the provider's address in the player | low | The cast is checked again before anything is opened |
| Disk | A spool of a cast was left for each time a TV came back; a half-made MP4 with a hidden name could stay for good | low | Each goes with its last reader, or before the next try |
| Downloads | A finished film's file is now named in the stored job | info | Used and deleted only inside the downloads folder, never through a link, never another download's |

Read without a finding: the token and the one receiver a cast is served to,
the limits on what the Chromecast and mDNS readers take, `net_bridge`,
`dest_guard`, the protocols a list may lead to, the window hand-over's
secrets, and the logging of the new recorder and downloads. Not read this
time: long runs, and the parts for Windows, which are untried on a real
computer.

## December 2026 - a test build's Apple Silicon .dmg added after it is out (testing)

GitHub often has no free Mac, so nightly.yml goes on trying once the test
build is published, and `add-mac` adds the file. That is a second place
where the update key signs, and the first that changes a test build people
can already have:

| Area | Question | Severity | Done |
|------|----------|----------|------|
| Signing | A list changed on GitHub meanwhile would be signed as ours | medium | `tools/nightly_add.py` first asks for dopeIPTV's own signature on it, that it names nothing but this version, and that the release is this very commit's; else nothing is signed |
| Signing | The key beside a token or a build's program | medium | One step has the key, runs `sign_sums.py` alone and has no token; the job builds and installs nothing |
| Updates | A run cut off between the list and its signature | low | The app refuses such a pair, so nothing wrong is installed; the step runs again even in a cancelled run, until what is there is what was signed |

The same steps, environment and rights build the .dmg as before; releases
are not touched (`tests/test_nightly_workflow.py`). No new host, secret or
dependency.

## December 2026 - recording on the server, look-alike channels, and three wishes (testing)

What a paired device may record, *Review channels*' proposals, With catch-up
among TV's categories, a download from the player's menu, and the highest
picture quality of YouTube and the like:

| Area | Question | Severity | Done |
|------|----------|----------|------|
| Home server | A device that may record can start work on the owner's computer and account | medium | Off for every device until the owner turns it on, on the server or as its admin; never for a kids device, a browser or a player's login; turned off, its open event streams end (`tests/test_server_api_rec.py`) |
| Look-alike channels | A provider's names could be made to join two stations, or to run away | low | A proposal is never applied by itself; names are cut to `TEXT_MAX`, a group to `PROPOSAL_MAX`; only digests and stream ids are kept, as before |
| Locks | With catch-up reads the whole list | low | Hidden and locked categories are left out as in All (`tests/test_catchup_row.py`) |
| One connection | A download asked for while its film plays needs a second connection | medium | The same question as everywhere: it waits until the account is free unless the person says otherwise (`tests/test_downloads_window.py`) |
| yt-dlp | A chosen quality goes into its arguments | info | One of four numbers of the app's own (`HEIGHTS`), anything else read as 1080 |
| Private viewing | The menu could offer to keep what is watched privately | low | It offers nothing then |

No new host, secret or dependency.

## December 2026 - HDR on HDR screens (testing)

A switch that hands a film in HDR to a screen that shows it as it is, and
what the screen gets said in Stats for nerds. No new host, secret, data kept
or sent, connection or dependency: the player is told on or off, and on a Mac
the system is asked how bright the screen can go. The choice is this
computer's, never synced or backed up (`tests/test_show_thread.py`). The test
runs' crash notes (`DOPEIPTV_SHARD_CRASH`) hold test names and code lines alone.

## December 2026 - a recording played in what a device plays (testing)

`POST recordings/<id>/play`, each recording's length and the recording a job
left, over the home server's API:

| Area | Question | Severity | Done |
|------|----------|----------|------|
| Home server | A play's address opens a recording without the token | medium | As a library file's: a key of 128 bits of its own, a wrong one counted as a wrong token; whether the device still sees the recording is asked again for each piece, and the play ends with the pairing, the recording or a new token; never a kids device (`tests/test_server_api_rec.py`) |
| Home server | Work a paired device can start | low | The library's own limits: one play a device, as many conversions as are allowed, none on a full disk; lengths are read one file at a time, once each |
| Paths and privacy | A job could name a file | low | Only an id, only of a recording the device sees; none for what plays privately, and subtitles only from the recording's own folder |

No new host, secret, data kept or sent, or dependency.

## December 2026 - Local files' library and its order (testing)

A show's extras with the show, no shelf made of a theme tune, covers found on
Windows, names in natural order, YouTube's SDR picture asked for while HDR is
off (#89, #91-#93). File names are read as from outside: a number in a name is
compared as text, never made an int (a name of 9,000 digits sorts at once),
and the episode tag's repeats are bounded (`tests/test_library_shows.py`). The
kept copy of the library is still checked field by field in TV mode. The
quality asked of yt-dlp is still a text of the app's own. The walk stops at
60,000 files instead of 20,000. No new host, secret, data kept or sent,
connection or dependency.

A picture's folder is resolved by itself, the others only for one whose links
lead elsewhere: a share that did not answer refused every picture on Windows.
What may be read is the same (`tests/test_library_shows.py`,
`tests/test_picture_safety.py`).

## December 2026 - YouTube's live streams above 1080p (testing)

The app writes the list of a live stream's pieces itself (`core/live_dash.py`):

| Area | Question | Severity | Done |
|------|----------|----------|------|
| Outbound | New requests of the app's own | low | Only for a live YouTube page the person opened with a quality above 1080p chosen: yt-dlp once more, then the first 8 KB of three pieces, to googlevideo.com over https, which the player reads anyway; through the app's guarded requests, none while offline |
| From outside | yt-dlp's formats and a piece's bytes | medium | Hosts, codecs and sizes held to what is known, addresses escaped in the list, numbers range-checked, every fault the 1080p stream; damaged samples tried (`tests/test_live_dash.py`) |
| Loopback server | Another account or a web page reading the list | low | A 192-bit key compared in constant time, Host checked, Origin and Sec-Fetch-Site refused, at most 16 connections, four lists kept in memory alone |

No new secret, data kept or dependency.

## December 2026 - an American channel's captions shown by the setting (testing)

CC1 without a language counts as English where English is asked for (#94).
A choice among the tracks the player lists; nothing new read, sent or kept.

## December 2026 - the player draws with Direct3D 11 on Windows (testing)

The picture's own window, the graphics card's own interface instead of OpenGL,
which takes over by itself; `DOPE_OPENGL` is read from the environment of the
person who starts the app. The WebM reader lets go of a half-read piece at a
seek, so bytes of the next are never read as the last one's. No new host,
secret, data kept or sent, or dependency (no crate).

## January 2027 - the Windows packages are signed (testing)

| Area | Question | Severity | Done |
|------|----------|----------|------|
| Who may sign | Another branch, a fork or a stolen secret signing in the company's name | high | No secret exists: GitHub's short-lived identity token, one trusted subject (the repository's and the owner's ids, environment `windows-signing`), let in from `testing` and `v*` alone |
| The build job | PyInstaller and pip's packages run where the identity can be asked for | medium | Left, as for the Mac: packages are pinned by SHA-256, and what signs updates is not in that job; said in `docs/SECURITY.md` |
| The signing tool | A program from the internet that signs | medium | jsign pinned by its SHA-256 (`build-inputs.json`), given an access token through its environment alone, never as an argument or in a log; not the build key nor the job's identity |
| Half done | An unsigned or soon invalid file shipped | medium | Windows itself checks state, name and timestamp of every file, the installed uninstaller too; anything else ends the build (`tests/test_win_sign.py`) |

Nothing in the app changed: no new host, data kept or sent by it, or dependency.

## January 2027 - going back in a web page's live stream (testing)

The rewind row over what the stream's own list names since it was opened: the
player asks the same host for the same pieces again. No buffer on disk, no new
host, second connection, secret, data kept or sent, or dependency.

## January 2027 - the format of the list of synced devices (testing)

The format and its rules alone, nothing in the app uses them yet. In the sealed
copy, so dopeiptv.org reads none of it. A random id, no hardware's; no host
name, which often holds a person's. Names from other devices are cleaned, cut
and shown as plain text. No new host, secret or dependency.

## January 2027 - who watches through this computer, in its window (testing)

Shown in the server's own window alone; nothing is sent, kept or logged - the
passing note of a device that comes is in no history either. What is
watched privately has neither name nor device, and nothing is named to a kids
profile, nor while the parental lock is shut or a profile is to be picked (looked
at again every two seconds). Device and channel names are painted as plain text.
No new host, secret or dependency.

## January 2027 - who may see the home server's recordings, and hidden ones (testing)

| Area | Question | Severity | Done |
|------|----------|----------|------|
| A right of its own | Any paired adult device could list and play every recording its lineup allowed | medium | `recordings` beside `watch`, off for a device paired now, asked on every route - the API, the web player, virtual channels - and each second of a read under way; never for a child's device or a login |
| Devices paired before | A right taken away given back by a restart | medium | Given once, marked in the settings; neither the mark nor the list is in a backup or synced |
| A hidden recording | Its title told by the job that made it, a shared folder, a kept listing or a different answer | medium | The job is left out, the library leaves it out and asks the file, and 404 says the same for deleted, hidden and never seen |
| Hidden, then edited or moved | The file there for a moment without the mark | low | The sidecar is replaced in one step, and put where the file goes first |

Left and said in `docs/SECURITY.md`: a recordings folder shared as a library
folder shows its files that are not hidden. No new host, secret or dependency.

## January 2027 - pictures of the home server's recordings (testing)

A frame is given under the right to see the recordings alone, asked again once
it is made, and a 404 is the same for deleted, hidden and never seen. Only
finished files of the listing are opened, one at a time, whatever is asked:
the queue and what failed are bounded, and a request waits two seconds at
most. A frame goes as its recording is deleted, and one older than the file
is made again, so a name used twice never shows the other recording. No new
host, secret or dependency.

## January 2027 - the dividers after full screen on a Mac (testing)

Read for the rules above: the window's frame is changed only once the mouse
button is up, and the pointer's moves are handed over inside the app until
macOS sends them. Nothing is sent, kept or read from outside; the log's new
line names a kind of widget and counts moves, never a title or an address.
No findings. Tried on a real Mac: the dividers can be dragged; macOS sent no
moves of its own there, so it is the handing over that does it.

## January 2027 - the shared folders' lists kept over a restart (testing)

| Looked at | What could go wrong | Severity | Done |
|-----------|---------------------|----------|------|
| The kept file | It names the person's files | low | In the cache's 0700 folder, 0600, never in a backup; gone as the folder is shared no more |
| A kept file somebody changed | A path outside the shared folder is served | medium | Size-limited, every row checked, a path must lie inside its folder, and a file is opened only after the same checks as before |
| A recording hidden since | Named from a list made before | medium | Hiding one takes every kept list away, and each listing and open asks the file as before |
| A folder that cannot be opened | Its path told to a device | low | Devices and the server's page get a number; the paths are in this computer's own window alone, and the log has the kind of error |

No new host, secret or dependency.

## January 2027 - what is downloaded shared by the home server (testing)

| Looked at | What could go wrong | Severity | Done |
|-----------|---------------------|----------|------|
| Turned on by itself | Downloads seen by every paired device after an update | medium | Off until the person turns it on, kids apart and off; never synced or in a backup |
| The parental lock | A device has no PIN to give, and would play a locked category's title | medium | Nothing of a locked category or one for adults is listed, whether the lock is open or not, nor through a folder shared around the downloads; read again as a category is locked |
| The sidecars | Words, numbers and file names somebody changed | low | Read by the downloads' own bounded reader, words cleaned and cut, pictures and files opened only inside the folder, no link |
| DLNA and the Xtream output | They show it too where they are on | info | As any shared folder: the same devices, said in the settings' words |

No new host, secret or dependency.

## January 2027 - who plays this computer's own files, in the server's window (testing)

The file a device reads of the shared folders and the recordings is known to
the server's own window (`core/file_watch.py`), as the channels are: one a
device, in memory, gone about a minute and a half after its last piece or as
the device stops. It is in no log, no history and no answer to a client or the
server's page, which go on saying only that a file is read. The rules of the
channels hold: private has neither name nor device, and nothing is named to a
kids profile or behind a shut parental lock. What a device plays of its own
files is not known, and not asked for. No new host, secret or dependency.

## January 2027 - how a channel's start through the server went, in the log (testing)

One line a session (`core/start_times.py`): milliseconds and megabytes, so a
slow change of channel says whether the provider, this computer, the network
or the device took the time. No channel, device or address, and no line for a
private stream. Nothing is sent anywhere. No new host, secret or dependency.

## January 2027 - subtitle files beside a video of this computer's (testing)

A video file's own folder is looked in for subtitle files named as it is, by
the rules the home server had (`core/subtitle_files.py`): plain files alone,
never through a link, 4 MB at most, 30 a video. They are read by the player
as one picked by hand is. Nothing of it is kept, and a private playback makes
no copy in the cache. No new host, secret or dependency.

## January 2027 - posters of a shared library that cannot be had just now (testing)

A device asking for a shared title's poster is told to ask again when the
folder or the picture's host does not answer, no longer that there is none. A
picture whose TMDB address this computer already knows is fetched without a
key, from the same host the transparency page lists, never offline, for what
plays privately or with artwork off. No new host, secret or dependency.

## January 2027 - genre, cast, rating and a wide picture for shared files (testing)

The page of a shared film or show carries what its NFO says of them, read by
the bounded reader there was, as plain text cut to length. What the NFO lacks
is asked of TMDB, which already was asked for its plot and poster: by the
title's id alone, its answer held to 4 MB and read as from outside, only with
TMDB on, never offline, for what plays privately, or for a video of one's own.
A wide picture is opened only inside the shared folder, never through a link,
and leaves as a picture made again. A device sees it of what it may see
alone. No new host, secret or dependency.

## January 2027 - TVmaze asked about a shared series (testing)

One new host kind: `api.tvmaze.com`, and `static.tvmaze.com` for its pictures.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| What is sent | A series' title (or the IMDb or TVDB id its NFO names) tells TVmaze what somebody has | low | Only for a series of the folders shared, as a paired device looks at it and the NFO and TMDB lack something; a switch of its own, nothing asked with the artwork source off, offline, or for what plays privately - asked again before each request; no key, account or name |
| What comes back | Words, numbers and addresses from outside | low | https, no redirect followed, 8 MB at most, plain words cut to length, pictures only from TVmaze's own host by a strict pattern and made again before they leave |
| Another show's words | A like name could bring the wrong series | info | Only the very name, and the year where one is known |

The transparency page names the two hosts when the version with it is
released. No new secret or dependency.

## January 2027 - the home server's files kept by a paired device (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| A file's ETag | Its size and time of change could be read from it | low | An HMAC of both and the path under the server's own key, 20 hex digits; told only to a device that may read the file |
| Subtitles without a play | Another way to the files beside a video | low | The same checks as a play's: the title must be one the device sees, the file a plain one inside the shared folder (a recording's in its own), never through a link, 4 MB at most; named by a number, never a path |
| "May download" | Could be taken for a protection | info | It is a rule the apps follow: a device that may watch a file can read it whole. The design says so, and that no text may claim more |

No new host, secret or dependency.

## January 2027 - the player goes down to a lighter quality sooner (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| One connection | A piece given up half way, and the lighter one fetched, could have meant two at once | medium | The first connection is closed before the other is asked for; measured on a slow network with and without the rewind buffer, never two open |
| Numbers from a list | The place to go on from is now counted from the age of the old list and its piece length | low | The length is held to 1-60 seconds and a piece's to an hour; a list that has lost the piece gives its oldest one |
| A server that sends slowly on purpose | It can make the picture go down in quality | info | So can any server by being slow; nothing but the quality changes, and it goes up again when the network allows |

No new host, secret or dependency.

## January 2027 - songs kept by a paired device (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| A song's ETag | The same as for films: its size and time of change could be read from it | low | The same HMAC under the server's own key; told only to a device that may read the song, never to a child's |
| Sizes in the lists | One more thing said of the files | info | Only of songs the device sees and can read whole; no path, no time of change |

No new address, host, secret or dependency.

## January 2027 - what is missing on the computer (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| A command to paste | It runs with the computer's password | medium | Made of the app's own fixed words alone: nothing of `/etc/os-release` but which of three known systems it is goes into it. The app never runs it |
| What is missing | Could tell computers apart if sent | info | Kept on this computer: not synced, not in a backup, in no report |

No new address, host, secret or dependency.

## January 2027 - the list of synced devices, and a finished file's place (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| A computer's name | Its host name often holds a person's | medium | Never read for this: "Linux", "Mac" or "Windows" until the person writes one, in the encrypted copy alone |
| Names from other devices | Whoever has the code writes them | low | Cleaned and cut as they are read, shown as plain text, at most fifty |
| Stopping sends one thing more | It could pass an earlier copy the site handed back off as the latest | medium | Nothing is put back into a copy older than one seen here; nothing but the own entry changes, and stopping never waits for it |
| Taken off the list | Could be taken for shutting a device out | medium | The question says that it has the code still, and that a new code shuts it out |
| When a file was finished | One more trace of what was watched, also of what was taken off the list | low | Under a hash, the newest 300, in the same store as the places: whatever clears those clears it; nothing in private viewing |

No new address, host, secret or dependency.

## January 2027 - the sooner change of quality with the rewind buffer on (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| One connection | A piece given up half way, as without the buffer | medium | Measured on a slow network with the buffer on: never two open |
| What is kept to go back in | Half a piece could have been left in it | low | Thrown away when the lighter one comes; going back over the change plays on without a stop |
| A recording under way | It could have had the beginning twice | medium | No piece is given up while a recording reads it |

No new address, host, secret or dependency.

## January 2027 - the series followed, synced (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| What is kept there | One more trace of what a person watches | low | In the encrypted copy alone, and only the provider's number of the series: no name, no picture, no address, no time of what was seen |
| Entries from other devices | Whoever has the code writes them | low | The form is checked, the rest passed over; the name comes from the person's own provider and is shown as plain text |
| A locked category | A series from another device does not say its category | medium | Not shown until its name is known, and not in Following while the lock is shut until its category is too |
| The provider | A device that gets many at once could ask much | low | The same check as before: one at a time, at most 60 a run, each at most every 2.5 hours once it answered |

No new address, host, secret or dependency.

## January 2027 - subtitle files of the same film, named otherwise (testing)

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| More files of a folder are read | A file nobody meant could be opened | low | Only the video's own folder, subtitle endings alone, plain files of at most 4 MB, never through a link, as those named like the video |
| Names from outside | A long or odd name could take time | low | At most 5 000 entries, four words of a name; 4 800 files take under 0.1 s, on a thread of its own |

No new address, host, secret or dependency.

## January 2027 - the whole app read through (testing)

Ten parts read at once - sync and stores, the library, the servers, recording, casting, the
window, playback, what comes from outside, settings, dead code - and two looks by an
independent AI through the review kit: one for faults (24 points, all held against the code),
one for security and privacy, which found no way in.

| Area | Finding | Severity | Done |
|------|---------|----------|------|
| The sound output's name (Linux) | ALSA reads more than a name there: `file:` and `tee:` write a file, and `file:'\|...'` starts a program. A script or pasted player settings from somebody else could set it | high | Only the forms ALSA's own list has are taken (`own_settings._only_an_output`), anything else refused. The player is to refuse them itself too |
| Server mode's sync | The sources with their logins went to the encrypted copy though *Playlists* was off in the window | high | The stored choice is followed (`server_sync.cats_of`). What was sent stays in the copy until the person deletes it: the changelog says how |
| A hidden recording | Served on by DLNA, TV logins and the browser; named in lists until the next walk and by its finished job; its mark lost to a full disk or a long description | high | One question, `server_library.may_read`, asked by every door each second; out of the lists at once; its information written whole or not at all |
| A file's play by its key | Read to its end after the device was removed or the folder no longer shared | medium | Asked each second, as for a download |
| A script's lines | Signs that show nothing ended a line: a command could stand in what looks like a comment | medium | Lines are what the editor shows (`own_words.lines_of`) |
| Locked categories | New episodes named in notifications, on Home and in the count; channels in *In use* | medium | One filter for all of them |
| A phone page left open | Kept the names of a category locked or hidden since, and after the lock shut again. They could not be played | low | The page's stamp follows the categories left out (`_phone_stamp`) |
| Words from outside as markup | A guide's, a channel's or a device's own words in the command palette, the channel number, the update window and the first-run guide | low | Plain words everywhere |
| A switch that asks first | In force while its question stood | low | Written once it is answered |
| Private viewing | A subtitle's copy or name could be left when the folder answered late; what a device played was named afterwards | medium | Decided as the play begins, and private to its end |
| The log | Titles, parts of addresses and playlist lines from casting and the connection test | medium | Facts and shortened addresses alone |
| Addresses from outside | A SAT>IP list and an OpenSubtitles link could lead home; this computer by its own public address; home addresses inside NAT64 | medium | Refused, in the app's own requests and in the bridge |
| Time | Gzip files of very many small members (guide, picture, sharing) took time with the square of their number; deep JSON ended a remote's request | medium | Linear (`core/gunzip.py`), read by `safe_json` |
| yt-dlp | What it had started went on after it was ended | low | Ended as a group. The Windows part is untried |
| Building a release | The Docker image went out before the files were signed; a missing file could be signed past; the Flatpak could lack its manifest; two tools were not pinned | medium | Waits for the signature, `tools/release_files.py`, `--require-key`, versions and a digest |
| A backup without a password | It did not say that names, servers and history can be read | low | Said before saving, and in docs/SECURITY.md |

Left, and known: an answer that trickles in has no limit on its whole time; most answers from
TMDB have no limit of their own on size. No new address, host, secret or dependency.
