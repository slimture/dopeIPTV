# Stalker / Ministra portals - how dopeIPTV talks to them

**License.** This document and its examples are dedicated to the public domain under [CC0 1.0
Universal](https://creativecommons.org/publicdomain/zero/1.0/): anyone may implement, copy or change
them, for any purpose, without asking. dopeIPTV's own code - `providers/stalker.py` and the rest -
stays under the GPL; nothing here needs it.

**Status.** This describes what dopeIPTV 2.1.0 does: which requests it makes, what it reads from the
answers and what it does when they are wrong. It is not the portal vendor's specification. dopeIPTV
calls its portal support experimental, and its tests run against stand-in portals. The archive
(section 5.4) has **never been tried against a real portal**. Where this text and the code disagree,
the code is what runs and the text is a bug.

**Marks.** *Not done* marks something the app leaves out. *Known gap* marks a weakness in the app
that a new implementation may want to avoid.

Contents: [1 Overview](#1-overview) · [2 Notation](#2-notation) · [3 Login](#3-login) · [4 Lists and
guide](#4-lists-and-guide) · [5 Addresses that play](#5-addresses-that-play) · [6 Deviations between
portals](#6-deviations-between-portals) · [7 Requests and connections](#7-requests-and-connections)
· [8 Security and privacy](#8-security-and-privacy) · [9 Test answers](#9-test-answers)

---

## 1. Overview

A portal is **one HTTP endpoint** made for a set-top box. The app presents itself as such a box.

1. Find the endpoint beside the address the person typed (3.2).
2. **Handshake**: the box gives its MAC address in a cookie and gets a token.
3. **Profile**: the box sends the token and learns whether it is accepted.
4. Every later call is a `GET` with `type` and `action` in the query, the MAC in a cookie and the
   token in `Authorization`. Every answer is JSON in one envelope: `{"js": ...}`.
5. To play something, the app asks `create_link` for a short-lived address just before it plays.

The MAC address *is* the account: there is normally no user name or password.

## 2. Notation

- `itv/get_genres` means `type=itv&action=get_genres`.
- **js** is the value of the answer's `js` key.
- **Rows** are `js.data` when js is an object, else js itself when it is a list. Entries that are
  not objects are skipped. Anything else is no rows.
- **Text**: the value as text, trimmed; null is empty.
- **Number**: read from a number or from text (`"12"`, `12`, `"12.0"`), fraction dropped; anything
  unreadable is 0.
- **Flag**: true for `1`, `"1"`, `true`, `"true"`, `"yes"`, `"on"` (any case); everything else is
  false.
- **Id**: text, or a whole number when it is 1 to 18 decimal digits. Keep it exactly as sent for use
  in requests. An empty or missing id drops the row.
- **Not offered**: HTTP 400, 404, 405 or 501 - the portal has no such call, as opposed to one that
  is struggling.

## 3. Login

### 3.1 What the person gives

A portal address and a MAC address.

**MAC.** Written `00:1A:79:00:00:01` in every request: upper case, colons. Accepted as typed with
colons, dashes, spaces or dots, without separators, in any case. The dialog refuses anything that is
not 12 hex digits.

**Pasted text.** A provider's whole message may be pasted ("Portal: ... MAC: ..."). Only its first
4096 characters are looked through for links and the MAC. The rules:

- The **MAC** is the first run of six hex pairs joined by `:` or `-`. Twelve bare hex digits are
  *not* taken as a MAC here: a token looks the same.
- The **address** is the last `http(s)://` run whose path is a portal's. Trailing punctuation
  (`.,;:!?)]}`) is cut.
- Portal paths, from the server's root, in any case: `/c`, `/c/`, `/c/index.html`, `/c/index.htm`,
  `/portal.php`, `/server/load.php`, each also under `/stalker_portal`; and `/stalker_portal`
  itself.
- With a MAC in the same text, two more count: the bare server address, and those endings under any
  other folder (`/portal/c/`).
- An address with `username` or `password` in its query is not a portal's.

### 3.2 From the typed address to the API

1. Trim. Put `http://` in front when there is no scheme.
2. Drop the query and fragment. Take slashes off the end of the path.
3. If the path ends in `/portal.php` or `/server/load.php`, that exact address is the **first**
   candidate; cut the ending off the path. Otherwise cut a trailing `/c`, `/c/` or `/c/<one name>`.
4. What is left is the base. If it ends in `/stalker_portal`, the bases are *with it*, then *without
   it*. Otherwise they are *as it is*, then *with `/stalker_portal` added*.
5. For each base, in order: base + `/portal.php`, then base + `/server/load.php`. No address is
   tried twice.

| Typed | Tried, in order |
|---|---|
| `http://portal.example:8080/c/` | `/portal.php`, `/server/load.php`, `/stalker_portal/portal.php`, `/stalker_portal/server/load.php` |
| `portal.example/stalker_portal/c/index.html` | `/stalker_portal/portal.php`, `/stalker_portal/server/load.php`, `/portal.php`, `/server/load.php` |
| `http://portal.example/stalker_portal/server/load.php` | `/stalker_portal/server/load.php`, `/stalker_portal/portal.php`, `/portal.php`, `/server/load.php` |

Scheme, host and port stay as typed. *Not done*: https is not tried for an address typed with http,
nor another port.

The **root** is the endpoint without `/portal.php` or `/server/load.php`. The `Referer`, the logos
and relative pictures hang off it.

The candidates are tried **one at a time** with a handshake. The first whose answer has a non-empty
`js.token` is the endpoint. It is kept for the session and tried first at the next handshake.

| What a candidate answers | What happens |
|---|---|
| JSON without a token, no JSON, 404 or another HTTP error | next candidate |
| 401, 403 or "Authorization failed" | remembered as refused; next candidate |
| no connection, or a timeout | stop: the host is down, and so is every path on it |
| none gave a token, one refused | "wrong login" |
| none gave a token, none refused | "unexpected response" |

**Backup addresses** (optional; an expert setting, at most 10). When the host cannot be reached or
answers 5xx, the handshake goes on with the next address and its own candidates. A refusal, a 404 or
a read timeout never moves on. The address that answers is remembered for that source.

### 3.3 Headers on every API call

| Header | Exact value |
|---|---|
| `User-Agent` | `Mozilla/5.0 (QtEmbedded; U; Linux; C) AppleWebKit/533.3 (KHTML, like Gecko) MAG200 stbapp ver: 2 rev: 250 Safari/533.3` |
| `X-User-Agent` | `Model: MAG250; Link: WiFi` |
| `Referer` | the root + `/c/`, e.g. `http://portal.example/stalker_portal/c/` |
| `Cookie` | `mac=00:1A:79:00:00:01; stb_lang=en; timezone=UTC` |
| `Authorization` | `Bearer <token>` - on every call but the handshake |

- The reason for the box's identity: portals serve nothing to a player they do not know, and some
  check the firmware that `get_profile` reports.
- The colons in the cookie's MAC are **not** percent-encoded.
- `timezone=UTC` matters: it is why times sent as plain text are read as UTC (4.5).
- Cookies a portal sets itself are not sent back: the fixed `Cookie` header above is used instead.
- The person may replace the user agent for one source (an expert setting).

Every call is a `GET` and has **`JsHttpRequest=1-xml`** in its query, after the call's own
parameters.

### 3.4 Handshake

`stb/handshake`, without `Authorization`:

| Parameter | Value |
|---|---|
| `token` | empty |

From js: `token` (text, needed) and `random` (text, optional, used once in the profile call).
Nothing else is read. *Not done*: the old token is not offered again, and no `prehash` is sent.

### 3.5 Profile

`stb/get_profile`, with the new token, straight after the handshake:

| Parameter | Value |
|---|---|
| `hd` | `1` |
| `ver` | `ImageDescription: 0.2.18-r23-250; ImageDate: Fri Jan 15 15:20:44 EET 2016; PORTAL version: 5.6.1; API Version: JS API version: 343; STB API version: 146; Player Engine version: 0x58c` |
| `num_banks` | `2` |
| `sn` | empty |
| `stb_type` | `MAG250` |
| `image_version` | `218` |
| `video_out` | `hdmi` |
| `device_id`, `device_id2`, `signature` | empty |
| `auth_second_step` | `1` |
| `hw_version` | `1.7-BD-00` |
| `not_valid_token` | `0` |
| `metrics` | only when the handshake gave a `random`: the JSON text `{"mac": "<MAC>", "sn": "", "model": "MAG250", "type": "STB", "uid": "", "random": "<random>"}` |

**Serial, device ids and signature are never made up or asked for**: they go out empty. A portal
that ties an account to them will refuse the app; there is no setting for them.

**Is the box accepted?** Checked in this order. Any hit is "wrong login":

| js | Meaning |
|---|---|
| not an object, or empty | no profile |
| `blocked` is a true flag | the box is blocked |
| `status` as a number is not 0 | not active |
| `id` is present but empty, null or 0 | the portal does not know this box |

`block_msg`, else `msg`, holds the portal's own words. They go to the log with the MAC and token
masked, and are not shown to the person.

Also read: `max_connections` (number; 0 or missing is "not known"), `login` (shown as the account's
name), `default_timezone`, and an end date (3.6).

**Login and password.** *Not done*: some portals want a user name and a password after the profile.
The app has no fields for them and never makes such a call. That account cannot log in.

### 3.6 Account

`account_info/get_main_info`, no parameters. Optional: a failure leaves the account without details
and breaks nothing.

- `max_connections`: number; above 0 it wins over the profile's.
- **End date**: the first that can be read of `end_date` and `expire_billing_date` here, the same
  two in the profile (there `expire_billing_date` first), and last **`phone`** here. That is no
  mistake: `phone` is a favourite place for providers to write the end date.

An end date is a Unix time (digits, more than 100000000), or text in one of these forms, read in
this computer's own time zone:

`2027-01-31 12:00:00` · `2027-01-31 12:00` · `2027-01-31` · `31.01.2027 12:00` · `31.01.2027` ·
`31/01/2027` · `January 31, 2027, 12:00 am` · `January 31, 2027 12:00 am` · `January 31, 2027` ·
`Jan 31, 2027` · `31 January 2027`

Anything else (`0000-00-00 00:00:00`, "Unlimited") is "no end date".

*Known gap*: a real phone number in `phone`, written with digits alone (`0123456789`), is read as a
Unix time, and the account looks expired. A new implementation should take only the written forms
from `phone`.

The person is told from 7 days before the end, once a day at most, from the login's own answer: the
**profile's** end date, never one that only `get_main_info` gives. An end in 2100 or later is taken
as a placeholder.

### 3.7 When the token is refused

A token's lifetime is not known and not guessed. It is **renewed only when a call is refused**, and
kept in memory only: each start of the app logs in anew, at its first call.

Refused means any of:

- HTTP 401 or 403;
- a body that is not JSON whose first 300 characters (of its first 1200 bytes) match, in any case,
  "authorization failed", "authorisation failed", "unauthorized" or "unauthorised";
- a JSON object **without** a `js` key whose `text` (or, when that is empty, `error`) matches the
  same.

Then: one new handshake and profile, and the same call **once** more. Refused again, it is "wrong
login". No further retry.

Only one thread logs in at a time. One that finds the token already renewed by another uses that
one, so ten refused calls make one handshake.

*Not done*: there is no keep-alive. The app never sends a real box's periodic `watchdog` call.
Whether a portal ends an idle session for that is not verified; if it does, the renewal above covers
it.

### 3.8 Time limits and failures

| Call | Read limit |
|---|---|
| handshake | 15 s |
| profile | 20 s |
| `get_all_channels` | 60 s |
| a page of any paged list | 30 s |
| other calls | 20 s |
| all behind one play link (5.2) | 8 s together |
| all `create_link` calls for one archive programme | 15 s together |

Connecting may take 10 s; inside a shared budget 5 s, or what is left. With under 0.5 s left nothing
is sent.

- **Cooldown.** After a failed connection or a timeout, every call to that portal fails at once for
  **30 seconds**, without touching the network.
- An HTTP error (5xx, 404) is not retried by itself.
- *Known gap*: a `create_link` that is merely slow (over 8 s) starts the cooldown too, so lists and
  guide pause for 30 s.

## 4. Lists and guide

### 4.1 Paging

`get_ordered_list` (all kinds) and `epg/get_simple_data_table` come in pages. The parameter is
**`p`, from 1**. js is:

| Field | Type | Meaning |
|---|---|---|
| `total_items` | number or text | rows in all; may be missing |
| `max_page_items` | number or text | rows per page; 14 is common |
| `data` | list | this page's rows |
| `cur_page`, `selected_item` | | not used |

Pages are asked for one after the other, never in parallel. Stop when the first of these is true:

1. the page has no rows;
2. its first row has the same `id` and `name` as the first row of a page read before (the page is
   thrown away: some portals ignore `p` and answer page 1 for ever);
3. js was a bare list, not an object: that is the whole answer;
4. `total_items` is above 0 and that many rows are in;
5. `total_items` is missing or 0, `max_page_items` is above 0, and the page had fewer rows than
   that;
6. the cap: **200** pages for a list, **20** for a series' seasons or episodes, **10** for one day
   of the guide. The rows so far are kept.

"Not offered" on a later page ends the list with the rows so far; on the first page it is an error,
handled by the caller. Any other failure fails the whole list, and the last good copy is used (7.2).

### 4.2 Live channels

**Genres** - `itv/get_genres`, no parameters. Each row: `id` (text) and `title`, else `name`, else
the id. The row with id `*` is the portal's own "All" and is left out: the app has its own.

**Channels** - first `itv/get_all_channels`, no parameters: every channel in one answer. If it is
not offered or gives no rows, the pages instead:

`itv/get_ordered_list` with `genre` (a genre's id, or `*`), `fav=0`, `sortby=number`, `p`.

With `get_all_channels`, a genre is filtered in the app: no request per genre.

| Field | Read as | Notes |
|---|---|---|
| `id` | id | needed |
| `name` | text | `?` when empty |
| `number` | number | 0 or missing: the place in the list |
| `cmd` | text | kept as it is, for `create_link` |
| `cmds` | list | only when `cmd` is empty: the first entry's `url` |
| `tv_genre_id` | text | the genre |
| `logo` | text | see 4.6 |
| `xmltv_id` | text | the guide id for an XMLTV guide |
| `censored` | flag | for adults |
| `tv_archive`, `archive`, `enable_tv_archive` | flag | any one true: the channel has an archive |
| `tv_archive_duration` | number | its depth in **hours** |

The archive's depth is rounded up to whole days: 36 hours is 2. A flag with no depth is 1 day. **A
depth without a flag is no archive**: portals fill that column in for every channel.

### 4.3 Films

**Categories** - `vod/get_categories`. As genres, `*` left out.

**A category's titles** - `vod/get_ordered_list`:

| Parameter | Value |
|---|---|
| `category` | the category's id, or `*` for all |
| `genre` | `*` |
| `sortby` | `added` |
| `fav`, `hd`, `not_ended` | `0` |
| `abc`, `years` | `*` |
| `p` | the page |

| Field | Read as | Notes |
|---|---|---|
| `id` | id | needed |
| `name`, else `o_name` | text | `o_name` is the original title |
| `cmd` | text | for `create_link`; often `/media/<id>.mpg` |
| `is_series` | flag | true: a series (4.4), not a film |
| `category_id` | text | missing: the category asked for |
| `description`, `director`, `country`, `age` | text | |
| `actors`, `genres_str` | text | names in one string |
| `year` | text | |
| `time` | number | length in **minutes** |
| `rating_imdb`, `rating_kinopoisk`, `rating` | text | the first above 0; `N/A` is none |
| `screenshot_uri`, else `cover`, else `poster` | text | picture, see 4.6 |
| `added` | time | Unix time, or text read as UTC |
| `censored` | flag | for adults |

There is no call for one film: its details are those of its row. The container is guessed from the
ending of `cmd`'s path (mkv, mp4, avi, mov, m4v, webm, ts, flv), else mp4. It is only a hint; the
link decides.

*Not done*: the app never uses a portal's own search or favourites.

### 4.4 Series, seasons and episodes

**Where series live.** Ask `series/get_categories` once per list-cache period. If it gives at least
one category other than `*`, the portal has a series module and `type=series` is used for
categories, titles, seasons and episodes. If it is not offered, is not JSON, is refused or gives
nothing, the series are **among the films**: `type=vod`, the same categories and the same pages,
with `is_series` true on the row.

Titles are asked for and read as films. Every row of the series module is a series. A row may carry
**`series`**, a list of episode numbers (`[1, 2, "3"]`; entries that are not above 0 are dropped).

**Opening a series.** Portals keep episodes in three ways. Let *M* be the module, *S* the series'
id:

| Form | How it is seen | Episodes |
|---|---|---|
| **A** numbers on the series | its row's `series` is not empty | those numbers, as season 1. No request. |
| **B** numbers on the seasons | a season row's `series` is not empty | those numbers, in that season |
| **C** seasons, episodes, files | neither | a list per season, then the files |

For B and C, the seasons: *M*`/get_ordered_list` with `movie_id=S`, `season_id=0`, `episode_id=0`,
`p`. A row is a **season** when `is_season` is a true flag, or when it has a non-empty `series`,
`is_series` is not true and its `id` is not *S*. (Without that last test, a portal that ignores
`movie_id` and answers a page of ordinary titles would look like seasons.)

- Name: `name`, else `season_name`.
- Number: `season_number`, else the first digits in the name, else its place in the list from 1.

For C, a season's episodes: the same call with `season_id` the season row's `id`. A row is an
**episode** when `is_episode` is a true flag or it has a `series_number` key.

| Field | Read as |
|---|---|
| `series_number`, else `episode_number`, else its place | the number |
| `id`, `name`, `description`, `cmd` | text |
| `time` | minutes |
| `screenshot_uri`, `added` | as for films |

An episode with a `cmd` of its own plays with it. One without has its **files** one step down: the
same call with `season_id` and `episode_id` set to the season's and the episode's ids, `p=1`, only
when it is played. The first row with a non-empty `cmd` is played. Only that page is read.

A step that is not offered, or not JSON, gives an empty list, not an error.

**Ids for numbered episodes.** In A and B an episode has only a number. The app needs a stable
numeric id (it marks watched episodes by it), and makes:

    series id x 10000000 + season (999 at most) x 10000 + number (9999 at most)

Series 500, season 1, episode 2 is `5000010002`. For a series id that is not a number, the CRC-32 of
its UTF-8 text with the top bit cleared takes its place. This is the app's own id: never send it to
the portal.

### 4.5 Guide

**Short** - `itv/get_short_epg`: `ch_id` (the channel's id) and `size` (how many: 24 for the detail
panel, 4 for a reminder's check, 8 by default).

**One day** - `epg/get_simple_data_table`: `ch_id`, `date` (`YYYY-MM-DD`, in UTC) and `p`, at most
10 pages. When today's table is not offered, not JSON or empty, the short guide with `size=24` is
asked instead.

| Field | Read as | Notes |
|---|---|---|
| `id` | text | the programme's id; the archive needs it |
| `real_id` | text | `<channel id>_<start>`; a second archive key |
| `name`, `descr` | text | |
| `start_timestamp`, `stop_timestamp` | number | Unix time; used first |
| `time`, `time_to` | text | when the above is missing; **UTC** |
| `duration` | number | seconds; the end when both ends are missing |
| `mark_archive` | flag | the programme is in the archive (5.4) |
| `cmd` | text | some portals: the programme's own archive command |

Text times: `YYYY-MM-DD HH:MM:SS`, `YYYY-MM-DD HH:MM`, `YYYY-MM-DD`, or digits alone as Unix time. A
row without a start is dropped. Two rows with the same start: the first stays. Rows are sorted by
start.

**XMLTV.** A portal rarely serves it: none is asked for. The person may give a guide address of
their own; `xmltv_id` and the name match channels to it.

### 4.6 Pictures

| Value | Address |
|---|---|
| has `://` | as it is |
| a logo without any `/` (`101.png`) | root + `/misc/logos/320/101.png` |
| begins with `/` | scheme, host and port + the value |
| anything else | root + `/` + the value |

## 5. Addresses that play

### 5.1 A cmd is a name, not an address

A row's `cmd` tells a box which player to use and what to play: `ffmpeg http://localhost/ch/101_`,
`auto /media/1.mpg`. The address on `localhost` only **names** the channel: it plays nowhere.

To read an address out of a cmd: trim; if there is a space and the first word holds no `://`, drop
the first word, whatever it is (`ffmpeg`, `ffrt`, `auto`...).

**No channel is played straight from its `cmd` first.** `create_link` is always asked, also when the
cmd already looks like a real address. The cmd is **sent to the portal as it came**, player word and
all.

### 5.2 create_link

`<type>/create_link`:

| Parameter | Value |
|---|---|
| `type` | `itv` for a channel; `vod` for a film **and for every episode**, also from the series module; `tv_archive` for the archive |
| `cmd` | see below |
| `series` | the episode's number in forms A and B; else empty |
| `forced_storage` | empty |
| `disable_ad`, `download`, `force_ch_link_check` | `0` |

| To play | `cmd` | `series` |
|---|---|---|
| a channel | the row's `cmd` | |
| a film | the row's `cmd`; when it is not known, `/media/<film id>.mpg` | |
| an episode, form A | the **series'** `cmd` | its number |
| an episode, form B | the **season's** `cmd` | its number |
| an episode, form C | its own `cmd`, else its first file's | |

The answer's address is `js.cmd` (or js itself when it is text), read as in 5.1. It must be
`scheme://...` without any space. `js.error` (such as `nothing_to_play`) is only logged.

- **No address, or the call failed**: if the row's own cmd, read as in 5.1, is http(s) on a host
  that is not empty, `localhost` or `127.0.0.1`, that is played. Otherwise there is no address and
  nothing plays.
- **A relative address** (`/media/1.mpg`) in the answer is *no address*: it is not resolved against
  the portal.
- **An address on `localhost`** in the answer is refused for a portal on the internet (8.2), so
  nothing plays; the row's cmd is not tried then.
- *Known gap*: a box's options after a **live or film** address (`http://... position:0`) make it
  "no address", as it holds a space. Only the archive takes them off (5.4). A new implementation
  should take them off everywhere.
- The person's choice of TS or HLS does not reach the portal: it chooses.

### 5.3 How long a link holds

It is not known, and differs. The app assumes **seconds**, and that the play token in it is **often
good once**. So:

- Ask as late as possible: when play is pressed, never when the list is drawn.
- One link is shared for **30 seconds** by those who ask for the same title at the same moment
  (player, recorder, cast).
- After no link came, the same title is not asked for again for 5 seconds.
- A scheduled recording stores **no address**, only the source and channel id. It asks when it
  starts and gives up after 30 seconds.
- What a title needs to play (`cmd`, `series`, or the ids of form C) is kept on disk for the last
  3000 films and episodes, so Continue watching works in a later session without opening the lists.
  The link itself is not kept.

**When a live stream ends or fails**, the kept link is thrown away first and a new one is asked for.
The person can turn automatic reconnecting off.

| Player | Tries |
|---|---|
| main player | 2 quick ones (after 0.3 s for a drop, 1.5 s for an error), then every 15 s; when a try fails for good, the next come after 15, 30 and then 60 s |
| multiview cell | after 1, 2, 4, 8, 15 and then every 30 s; from the start again once it has played for 20 s |

With the app's rewind buffer on, the buffer itself first tries the **same** address again (up to 5
failed tries in a row); the table's tries come after that. With a link that is good once those first
tries are wasted: a new implementation should ask for a new link at once. The app does not ask for a
new link by itself for a film or an episode that broke off; pressing play does, once the 30 seconds
are over.

The stream is opened **without** the portal's headers: no MAC cookie, no token, no box user agent,
only the app's own (`dopeIPTV/1.0`, or another common player's where the server refuses it). What a
portal's stream server needs is expected to be in the link.

### 5.4 Archive (catch-up)

A portal keeps its archive **by programme**, not by time. Tested against stand-ins only.

**Find the programme** for a moment *start*, or for a programme (*start* to *stop*) picked in
another guide:

1. Read that channel's day table (4.5) for the UTC day of *start*; if nothing fits, the day before
   (it began before midnight), then the day after (the portal dates its days in its own time zone).
   Never a day after today.
2. A programme without an end runs to the next one's start.
3. Without *stop*: the one on at that moment (start included, end not). With *stop*: **the one that
   overlaps most**, so a guide a few minutes off still finds the right one. If the span crosses
   midnight UTC and the match does not cover it all, the next day's rows are compared too.

No such programme: no link, and `create_link` is not asked.

**Ask** `tv_archive/create_link` with, in turn, until one gives an address:

1. the programme's own `cmd`, when it has one;
2. `auto /media/<id>.mpg`;
3. `auto /media/<real_id>.mpg`, when that differs.

`mark_archive` false does not stop the question: a programme still on air is not marked yet, and
some portals never mark one.

**Read the answer** as in 5.1, then take a box's options off the end: words like `position:0` or
`media_len:3600` (letters or `_`, a colon, no `//` after it). Spaces left inside become `%20`. The
archive link is never kept: each play and each jump asks for a new one.

**Play.** The link begins at the *programme's* start. To begin at *start*, seek that many seconds
into it. When it ends:

- within 10 s of its start: it was refused, not played;
- over 300 s before the programme's end: cut off; ask again for the same programme and go on from
  where it stopped;
- otherwise: go on with the next programme - or live, when the one that ended did so less than 90 s
  ago.

An answer that comes after the person has pressed Stop or chosen something else is thrown away. If
the network failed, say so: that proves nothing about the archive, and the channel must not be
marked as having none.

**The archive's list.** The day tables for today and up to 7 days back. If any row is marked
`mark_archive`, rows marked as *not* archived are left out; if none is, all stay. An empty result
falls back to today's table, then the short guide.

*Not done*: a portal's archive in multiview or cast to a TV.

## 6. Deviations between portals

| Deviation | What the app does |
|---|---|
| The API is at one of four paths | tries them in order (3.2) |
| Ids, numbers and flags as text or numbers | reads both (2) |
| js is a list, or an object with `data` | reads both |
| js is `false`, `null`, `[]` or missing | no rows, no address; not an error (7.2 keeps the old list) |
| An expired token is said with 401, 403, plain text or JSON without `js` | all four renew it (3.7) |
| An expired token is said **inside** `js` (`{"js": {"error": ...}}`) | *Known gap*: not seen as a refusal; reads as no rows or no address |
| HTML or other text with status 200 | not JSON: an error for that call; at the handshake, the next path |
| JSON sent as `text/html`, or without a charset | the content type is ignored; without a charset, UTF-8 (or what the first bytes say) |
| No `get_all_channels` | pages per genre |
| `p` is ignored | the repeated page is seen and ends the list |
| `total_items` missing or wrong | ends on a short, an empty or a repeated page |
| No series module | series among the films |
| `movie_id` is ignored | the rows are not taken for seasons |
| Seasons and episodes in three forms | all three (4.4) |
| Episode rows with neither `is_episode` nor `series_number` | not seen as episodes |
| The channel's command only in `cmds` | the first one's `url` |
| No day table | the short guide |
| Times only as text | read as UTC, which the cookie asks for |
| Days dated in the portal's time zone | the days on both sides are looked in |
| Archive keyed by id, `real_id` or its own `cmd` | all three, in turn |
| Archive depth in hours, flagged in three ways | 4.2 |
| A film's name sent as a number (`1917`) | read as text |
| The end date in `phone` | read last (3.6) |

## 7. Requests and connections

### 7.1 One stream at a time

Assume **the account allows one stream**, as nearly every account does.

- Nothing opens a second one by itself. A feature that needs one is off until the person turns it
  on, and asks first when the limit is full or not known.
- The limit is `max_connections` when the portal gives it; the person may set their own. It is
  counted per account: scheme, host, port and MAC. Two sources with the same ones share it.
- One exception: a scheduled recording may start by itself beside playback where the limit is known
  and leaves room.
- Recording what is already playing uses the same connection.

API calls are ordinary short requests, apart from the stream. Whether a portal counts a
`create_link` that is never played is not verified; the app avoids making any.

### 7.2 Caching

| What | Kept |
|---|---|
| Genres, categories, channels, each category's titles, which series module | 5 minutes, in memory and on disk (one file per list, readable by this user only) |
| Seasons and episodes | by the client, not at all; what plays them is (5.3) |
| Short guide and today's table | by the client, not at all |
| Day tables for the archive | today's 5 minutes, earlier days 30 minutes; memory only |
| A play link | 30 seconds; an archive link never |
| Token and endpoint | the session, in memory |

- **Refresh** makes the next call of each list ask again.
- When a list cannot be fetched, the **last good copy** is served, however old: a portal that is
  down gives slightly old lists, not empty ones. A "wrong login" is the exception: it is shown.
- When a list that had rows is answered **empty**, the old copy stays until the portal has answered
  empty for 24 hours: a busy portal answers `[]` to everything.
- The same list asked for by several at once is fetched once; the others wait for that answer.

### 7.3 What keeps the number of requests down

A portal's catalogue comes 14 rows at a time: hundreds of requests for all of it.

- **Never page through the catalogue by yourself.** Films and series are fetched for the category
  the person opens. The Test button logs in and reads the channels, not the films. Search across
  sources, the phone remote and the command palette use only lists already fetched, and say that the
  result is partial. A portal's films and series are not exported to other programs and not served by the
  app's home server.
- Pages of one list are fetched one at a time.
- Choosing a channel asks for its guide: the short one and today's table. While the person runs
  through the list (rows less than 150 ms apart) only the row they stop on is asked for.
- A part the person has turned off for the source (TV, films or series) is never asked for.
- The network is never waited for on the thread that draws the window.

*Known gaps*, which a new implementation should do better:

- There is no fixed cap on how many *different* calls run at once, and no delay between pages.
- "All" among films or series reads up to 200 pages. So do some features when that list is not kept
  already: an actor's other titles, a "watch together" lookup, the row of popular titles and TV
  mode's search.
- A refused box is not remembered as refused: every later call tries the handshake and the profile
  again.

## 8. Security and privacy

A portal's answers are from outside and are treated as **hostile**.

### 8.1 Reading answers

- An answer larger than **512 MiB** unpacked is not read further (32 MiB is the app's limit for
  other services). A phone or TV will want less.
- JSON nested deeper than **200** levels is not JSON.
- Only the first bytes of a non-JSON answer are looked at (3.7), never the whole of it.
- Every field is read by the rules in section 2: a wrong type gives an empty value, never a crash.
  Digits longer than 18 are no id and no time.
- No pattern that can take quadratic time on a long run of spaces: the archive's trailing options
  are taken off a word at a time for that reason.
- Text from the portal is shown as plain text, never as markup.
- https certificates are checked.

### 8.2 Where an address may lead

An address in an answer is the portal's word, not the person's. For a portal **on the internet**
(its own address is public), a stream address:

- must be one of `http`, `https`, `rtsp`, `rtsps`, `rtmp` (and its variants), `rtp`, `srtp`, `udp`,
  `mms` (and its variants), `srt`, `rist` - no file, no network share, no raw socket, no filter
  graph or edit list;
- must have a host, hold no control characters and not begin with `-`;
- must **not name this computer** - `localhost`, `127.0.0.0/8`, `::1`, `0.0.0.0`, however it is
  spelt (`0x7f000001`, `127.1`, an IPv4 address inside an IPv6 one) - **nor a link-local host or a
  cloud's metadata service** (`169.254.0.0/16`, `fe80::/10`);
- must not name a device on the **home network** (a private address, a name without a dot or ending
  in `.local`, `.lan` and the like), unless the person has allowed it for that source.

Two exact forms are let through: a multicast relay at home,
`http://<private address>:<port>/udp/<group>:<port>`, and a local AceStream engine,
`http://127.0.0.1:6878/ace/...`.

A portal **on the home network** may name home addresses. Picture addresses follow the same rules
about hosts. A refused address is no address: the channel stays in the list and does not play. The
log says why, never the address.

A name is judged as written here. Then, for every request **the app itself** makes, the address it
really connected to is judged before a byte is sent: a public name that leads to this computer or a
link-local host is refused, also when its DNS answer changes in between. A picture's public name may
not lead to the home network either.

### 8.3 Redirects

Ordinary API redirects are followed, each looked at first, by name and by what the name resolves to:

- only to http or https, and only to an address with a host;
- never from the internet into the home network (the same host again is allowed);
- never to this computer or a link-local host, unless it came from that very kind.

*Known gap*: the app's HTTP library drops the `Cookie` header on a redirect (and `Authorization`
when the host changes). The redirected request then has **no MAC**. A portal that redirects http to
https can fail that way until the person types the https address. A new implementation should put
the cookie back when the redirect stays on the same host, and never send the MAC or the token to
another host.

### 8.4 Secrets

The **MAC is the login** and the **token** a session. A **play link** often holds both the MAC and a
play token.

- None of them may be in a log, a crash report or an error message. The app registers the MAC as a
  secret before its first request - as written, in lower case and percent-encoded
  (`00%3A1A%3A79%3A00%3A00%3A01`) - and the token once the profile is accepted. Error texts are
  masked too: a network library's message holds the whole address.
- In a logged address, `mac`, `token` and `play_token` are masked by name.
- Log `type/action`, host, status, time and size - not whole addresses.
- Lists and what plays a title are kept on disk readable by this user only: a `cmd` may hold the MAC
  or a token.
- What plays privately is kept nowhere, and channels, programmes and times are left out of the log.
- The MAC goes to the portal alone, never to another service.
- With plain http, everyone on the way can read the MAC. That is the provider's choice; prefer https
  when the portal has it.

## 9. Test answers

Everything here is invented: host `portal.example`, MAC `00:1A:79:00:00:01`, channels, titles,
tokens. Times: `1768500000` is 2026-01-15 18:00:00 UTC.

A stand-in portal answers on `/stalker_portal/server/load.php`, 404 on every other path, and 401 to
a call without a known token. It should also be able to expire a token on demand and to wait before
it answers.

### 9.1 Handshake

```http
GET /stalker_portal/server/load.php?type=stb&action=handshake&token=&JsHttpRequest=1-xml HTTP/1.1
Host: portal.example
User-Agent: Mozilla/5.0 (QtEmbedded; U; Linux; C) AppleWebKit/533.3 (KHTML, like Gecko) MAG200 stbapp ver: 2 rev: 250 Safari/533.3
X-User-Agent: Model: MAG250; Link: WiFi
Referer: http://portal.example/stalker_portal/c/
Cookie: mac=00:1A:79:00:00:01; stb_lang=en; timezone=UTC
```

```json
{"js": {"token": "EXAMPLETOKEN0001", "random": "examplerandom01"}}
```

Later calls look the same, with one more header:

```http
Authorization: Bearer EXAMPLETOKEN0001
```

### 9.2 Profile

Accepted:

```json
{"js": {"id": "7", "name": "Example box", "status": 0, "blocked": "0", "login": "",
  "max_connections": "1", "default_timezone": "Europe/London",
  "expire_billing_date": "0000-00-00 00:00:00"}}
```

Blocked (wrong login):

```json
{"js": {"id": "7", "status": 0, "blocked": "1", "block_msg": "This device is blocked"}}
```

Not known (wrong login):

```json
{"js": {"id": null, "name": ""}}
```

### 9.3 Account

```json
{"js": {"mac": "00:1A:79:00:00:01", "phone": "January 31, 2027, 12:00 am"}}
```

### 9.4 Genres

```json
{"js": [
  {"id": "*", "title": "All"},
  {"id": "1", "title": "News"},
  {"id": "2", "title": "Sports"}]}
```

Expected: two genres, `1` and `2`.

### 9.5 All channels

```json
{"js": {"total_items": 4, "data": [
  {"id": "101", "name": "Example News", "number": "1",
  "logo": "101.png", "cmd": "ffmpeg http://localhost/ch/101_", "tv_genre_id": "1",
  "xmltv_id": "news.example", "censored": "0", "enable_tv_archive": 1, "tv_archive_duration": "36"},
  {"id": 102, "name": "Example Sport", "number": 2, "logo": "http://portal.example/logos/102.png",
  "cmd": "", "cmds": [{"url": "ffmpeg http://localhost/ch/102_"}], "tv_genre_id": "2",
  "xmltv_id": "", "enable_tv_archive": "0", "tv_archive_duration": "168"},
  {"id": "103", "name": "Example Direct", "number": "3", "logo": "",
  "cmd": "ffrt http://portal.example/direct/103.ts", "tv_genre_id": "1"},
  {"name": "A row without an id"}]}}
```

Expected: three channels. 101 has 2 days of archive; its logo is
`http://portal.example/stalker_portal/misc/logos/320/101.png`. 102 has none in spite of its depth.
If `create_link` fails, 103 still plays from its cmd; 101 and 102 do not.

### 9.6 A paged list

`vod/get_ordered_list`, `category=10`, `p=1`:

```json
{"js": {"total_items": 3, "max_page_items": 2, "cur_page": 1, "data": [
  {"id": "201",
  "name": "Example Film One", "o_name": "Example Film One", "description": "An invented film.",
  "actors": "A. Actor, B. Actor", "director": "C. Director", "genres_str": "Drama", "year": "2020",
  "time": "95", "rating_imdb": "7.4", "screenshot_uri": "/stalker_portal/screenshots/201.jpg",
  "cmd": "/media/201.mpg", "added": "2026-01-02 03:04:05", "is_series": "0", "censored": "0",
  "category_id": "10"},
  {"id": "202", "name": "Example Film Two", "cmd": "/media/file_202.mkv", "rating_imdb": "N/A",
  "is_series": 0, "category_id": "10"}]}}
```

`p=2` - three rows are in, so there is no `p=3`:

```json
{"js": {"total_items": 3, "max_page_items": 2, "cur_page": 2, "data": [
  {"id": "203",
  "name": "Example Old Show", "cmd": "/media/203.mpg", "is_series": "1", "series": [1, 2, "3"],
  "category_id": "10", "time": "45", "year": "2019"}]}}
```

Expected: films 201 and 202, and one series, 203, of form A.

Two more tests: answer page 1 whatever `p` is, without `total_items` (the app must stop after the
second request with two rows), and answer `p=2` with 404 (it must keep page 1).

### 9.7 create_link

A channel (`type=itv`, `cmd=ffmpeg http://localhost/ch/101_`):

```json
{"js": {"id": "101", "error": "",
  "cmd": "ffmpeg http://portal.example/play/live.php?mac=00:1A:79:00:00:01&stream=101&play_token=EXAMPLEPLAY01"}}
```

A film (`type=vod`, `cmd=/media/201.mpg`, `series` empty):

```json
{"js": {"id": "201", "error": "",
  "cmd": "auto http://portal.example/play/movie/201.mkv?token=EXAMPLEPLAY02"}}
```

Episode 2 of series 203 (`type=vod`, `cmd=/media/203.mpg`, `series=2`):

```json
{"js": {"id": "203", "error": "",
  "cmd": "ffmpeg http://portal.example/play/series/203/2.mkv?token=EXAMPLEPLAY03"}}
```

The archive (`type=tv_archive`, `cmd=auto /media/9001.mpg`):

```json
{"js": {"id": "9001", "storage_id": 1, "error": "",
  "cmd": "auto http://portal.example/archive/9001.ts?token=EXAMPLEPLAY04 position:0 media_len:3600"}}
```

Expected: `http://portal.example/archive/9001.ts?token=EXAMPLEPLAY04`.

No link:

```json
{"js": {"id": 0, "cmd": "", "error": "nothing_to_play"}}
```

### 9.8 Short guide

`itv/get_short_epg`, `ch_id=101`, `size=2`:

```json
{"js": [
  {"id": "9002", "ch_id": "101", "name": "Example Evening News", "descr": "Invented news.",
  "time": "2026-01-15 18:00:00", "time_to": "2026-01-15 19:00:00", "start_timestamp": 1768500000,
  "stop_timestamp": 1768503600},
  {"id": "9003", "ch_id": "101", "name": "Example Weather", "descr": "",
  "time": "2026-01-15 19:00:00", "time_to": "2026-01-15 19:30:00"}]}
```

Expected: the second starts at `1768503600`, from its text read as UTC.

### 9.9 Full guide

`epg/get_simple_data_table`, `ch_id=101`, `date=2026-01-15`, `p=1`:

```json
{"js": {"total_items": 3, "max_page_items": 10, "cur_page": 1, "selected_item": 0,
  "data": [
  {"id": "9001", "real_id": "101_1768496400", "ch_id": "101",
  "name": "Example Documentary", "descr": "An invented documentary.", "time": "2026-01-15 17:00:00",
  "time_to": "2026-01-15 18:00:00", "duration": 3600, "mark_archive": 1,
  "start_timestamp": 1768496400, "stop_timestamp": 1768500000},
  {"id": "9002", "real_id": "101_1768500000", "ch_id": "101", "name": "Example Evening News",
  "descr": "Invented news.", "duration": 3600, "mark_archive": 0, "start_timestamp": "1768500000",
  "stop_timestamp": "1768503600"},
  {"id": "9003", "real_id": "101_1768503600", "ch_id": "101", "name": "Example Weather",
  "descr": "", "time": "2026-01-15 19:00:00", "time_to": "2026-01-15 19:30:00", "duration": 1800,
  "mark_archive": 0}]}}
```

Archive tests on this table: the moment `1768497000` is programme 9001, 600 seconds in. The span
`1768496580` to `1768500180` (three minutes late) is 9001 too, 180 seconds in. The commands asked
for it are `auto /media/9001.mpg`, then `auto /media/101_1768496400.mpg`.

### 9.10 Series module, seasons, episodes, files

`series/get_categories`:

```json
{"js": [{"id": "*", "title": "All"},
  {"id": "20", "title": "Shows"}]}
```

`series/get_ordered_list`, `category=20`:

```json
{"js": {"total_items": 1, "max_page_items": 14, "data": [
  {"id": "500", "name": "Example New Show",
  "description": "Invented.", "cmd": "", "category_id": "20", "year": "2024"}]}}
```

Seasons - `movie_id=500`, `season_id=0`, `episode_id=0`:

```json
{"js": {"total_items": 2, "max_page_items": 14, "data": [
  {"id": "501", "name": "Season 1",
  "is_season": true, "season_number": "1"},
  {"id": "502", "name": "Season 2", "is_season": true, "series": [1, 2],
  "cmd": "/media/season_502.mpg"}]}}
```

Episodes of season 1 - `movie_id=500`, `season_id=501`, `episode_id=0`:

```json
{"js": {"total_items": 2, "max_page_items": 14, "data": [
  {"id": "601", "series_number": "1",
  "name": "Pilot", "is_episode": true, "time": "44"},
  {"id": "602", "series_number": "2", "name": "Second", "time": "44", "is_episode": true,
  "cmd": "/media/file_602.mkv"}]}}
```

Files of episode 601 - `movie_id=500`, `season_id=501`, `episode_id=601`:

```json
{"js": {"total_items": 1, "max_page_items": 14, "data": [
  {"id": "701", "is_file": true,
  "cmd": "/media/file_701.mkv"}]}}
```

Expected: season 1 has episodes 601 (plays `/media/file_701.mkv`) and 602 (plays
`/media/file_602.mkv`), season 2 has two numbered episodes with the app's own ids `5000020001` and
`5000020002`, both played with `cmd=/media/season_502.mpg` and `series` 1 or 2. The files are asked
for when 601 is played, not before.

### 9.11 Wrong answers

An expired token, status 200 and no JSON. Expected: one new handshake and profile, then the same
call once more:

```text
Authorization failed.
```

The same as JSON without `js`, and the same again as status 401 with an empty body:

```json
{"error": "Authorization failed"}
```

HTML instead of JSON, status 200. Expected at the handshake: the next path is tried. For a list: the
kept copy, else an error. For a link: the row's own address if it is a real one:

```html
<html><body><h1>Example maintenance page</h1></body></html>
```

Nothing. Expected: no rows and no address, no crash, no new login; a list kept from before stays:

```json
{"js": false}
```

A link that leads inward. Expected from a portal on the internet: refused, nothing plays, nothing is
sent there:

```json
{"js": {"id": "101", "error": "", "cmd": "ffmpeg http://localhost/ch/101_"}}
```

A handshake without a token. Expected: the next path, then "unexpected response":

```json
{"js": {"token": ""}}
```
