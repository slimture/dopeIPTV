# dopeIPTV settings sync - the protocol

**License.** This document and its test vectors (`docs/sync-vectors.json`)
are dedicated to the public domain under
[CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/):
anyone may implement, copy or change them, for any purpose, without asking.
dopeIPTV's own code - `core/sync.py`, `core/sync_pair.py` and the rest - stays
under the GPL; nothing here needs it.

**Status.** Sections 1 to 13 describe what dopeIPTV 1.7.3 does today: the
app (`dopeiptv/core/sync.py`, `dopeiptv/core/sync_pair.py`,
`dopeiptv/ui/mw_sync.py`) and the service at dopeiptv.org (`donate/sync.py`,
`donate/sync_pair.py` and `donate/donate.py` on the `website` branch).
Sections 7.8 (1 January 2027) and 7.9 (2 January 2027) are agreed on and come
with the version after 2.1.1.
Section 14 is a **proposal** for a second implementation, marked as such;
section 15 lists the questions it leaves open. Where this text and the code
disagree, the code is what runs and the text is a bug.

**Test vectors.** `docs/sync-vectors.json` holds inputs and the outputs the
app's own code makes of them; `tests/test_sync_vectors.py` recomputes every
one on every CI run and fails if the file and the code ever disagree. An
implementation that reproduces the file reproduces the app (section 13).

Contents: [1 Overview](#1-overview) ·
[2 Notation](#2-notation) ·
[3 The sync code](#3-the-sync-code) ·
[4 Derived values](#4-derived-values) ·
[5 The service](#5-the-service) ·
[6 The sealed copy](#6-the-sealed-copy) ·
[7 The document](#7-the-document) ·
[8 A round](#8-a-round) ·
[9 Merging](#9-merging) ·
[10 Applying a copy](#10-applying-a-copy) ·
[11 Settings that wait for the person](#11-connection-settings-that-wait-for-the-person) ·
[12 The pair code](#12-the-pair-code) ·
[13 Privacy, security, vectors](#13-privacy-security-and-the-vectors) ·
[14 Proposal: a second implementation](#14-proposal-a-second-implementation) ·
[15 Open questions](#15-open-questions) ·
[Appendix: the settings lists](#appendix-the-settings-lists-in-173)

---

## 1. Overview

A household's computers keep the same favourites, settings, playlists and
watch history through dopeiptv.org without an account.

- One secret, the **sync code**: 32 random bytes made on the first computer
  and typed (or handed over with a short **pair code**, section 12) on the
  others.
- From it, with HKDF, three values: the **slot** (where the site keeps the
  copy), the **key** (what the copy is encrypted with) and the
  **credential** (what every request to the slot carries). The site never
  sees the code or the key.
- The **copy** is one JSON document of entries, each with a time. It is
  compressed, encrypted and authenticated (ChaCha20-Poly1305) on the
  computer, and the site keeps only the sealed bytes.
- A **round**: fetch the copy, bring this computer's own copy up to what it
  has now, merge the two entry by entry (the later time wins), put the
  result back if it changed, and apply it here. Two computers writing at
  once are told apart by a version number; the slower merges again.

## 2. Notation

- Bytes are written as lowercase hexadecimal; text is UTF-8.
- A **time** is a whole number of seconds since 1970-01-01T00:00:00Z.
- **JSON** is RFC 8259. **Canonical JSON** is defined exactly in
  [6.3](#63-canonical-json); it matters in two places only (a tie in the
  merge, and a source's fingerprint).
- **HKDF** is HKDF-SHA256 (RFC 5869). **PBKDF2** is PBKDF2-HMAC-SHA256
  (RFC 8018). **ChaCha20-Poly1305** is the AEAD of RFC 8439 (12-byte nonce,
  16-byte tag appended to the ciphertext). **base64** is RFC 4648's standard
  alphabet with `=` padding; **base32** is RFC 4648's `A`-`Z`, `2`-`7`.
- "Must" means an implementation that does otherwise breaks the household's
  sync or its privacy.

## 3. The sync code

**Made:** 32 bytes from a cryptographically secure random generator.

**Shown:** the 32 bytes in base32, upper case, without padding - 52
characters - in groups of four joined by `-` (13 groups):

    AAAQ-EAYE-AUDA-OCAJ-BIFQ-YDIO-B4IB-CEQT-CQKR-MFYY-DENB-WHA5-DYPQ

**Read back** (typed or pasted), in this order:

1. Upper-case the text; keep only letters and digits (every other
   character - dashes, spaces, line breaks - is dropped).
2. Read `0` as `O`, `1` as `I` and `8` as `B`.
3. The result must be exactly 52 characters, each in the base32 alphabet.
4. Decode it (with `====` as padding). The 52 characters carry 260 bits; the
   last 4 must be zero - that is, encoding the 32 bytes again must give the
   same 52 characters. Anything else is not a sync code.

The app shows a code masked as its first and last groups:
`AAAQ-••••-••••-…-DYPQ`. The code is the whole key to the household's copy:
an implementation must keep it with its other secrets (a keychain), never
in a log or a crash report, and never send it anywhere.

Vectors: `sync_code`, `sync_code_parsing`.

## 4. Derived values

    salt = "dopeIPTV sync v1"            (16 bytes of ASCII)
    slot       = hex( HKDF(ikm = code, salt, info = "slot", 32) )   64 chars
    key        =      HKDF(ikm = code, salt, info = "key",  32)     32 bytes
    credential = hex( HKDF(ikm = code, salt, info = "auth", 32) )   64 chars

`code` is the 32 bytes; `hex` is lowercase. Each value comes from its own
label, so knowing one says nothing of the others. The site keeps, of the
credential, only `sha256(credential)` - the SHA-256 of the 64 ASCII
characters, as lowercase hex.

Vectors: `sync_code` (code, slot, key, credential and its SHA-256),
`hkdf_sha256` (RFC 5869 A.1, to check an HKDF itself).

## 5. The service

### 5.1 How the app asks

- **Base:** `https://dopeiptv.org/sync/`; one slot is
  `https://dopeiptv.org/sync/<slot>`.
- **https to dopeiptv.org only**, the certificate checked against the
  system's authorities. Any other host, or plain http, is refused before a
  connection is made.
- **No redirect is ever followed**: a 3xx answer is a failure. A copy goes to
  the slot named, or nowhere.
- **Timeout:** 20 seconds per request.
- **Headers**, and nothing else that could tell people apart:

  | Header | Value |
  |---|---|
  | `User-Agent` | `dopeIPTV/<version>` (the desktop: `dopeIPTV/1.7.3`) |
  | `Content-Type` | `application/json` |
  | `X-dopeIPTV-Build` | `official`, `source` (run from a checkout) or `modified` |
  | `X-Sync-Auth` | the credential (section 4) |

- **A modified build asks nothing.** The desktop checks its own signed build
  manifest and, when its code was changed, never calls the service. The site
  answers a request that says `X-dopeIPTV-Build: modified` with `403`
  `{"error": "unofficial_build", "message": "..."}`; a missing header (older
  apps) or an unknown word is served.

### 5.2 Endpoints

The slot in the path must be 64 lowercase hex characters, else `404
{"error": "not found"}`. `X-Sync-Auth`, when present, must be 64 lowercase
hex characters, else `400 {"error": "auth"}`. Every answer is
`application/json` with `Cache-Control: no-store`.

**`GET /sync/<slot>`**

| Status | Body | Meaning |
|---|---|---|
| 200 | `{"version": int, "t": int, "blob": base64}` | the sealed copy, its version (1, 2, ...) and when it was written |
| 404 | `{"error": "none"}` | nothing under this slot |
| 403 | `{"error": "refused"}` | the slot is bound and the credential is missing or wrong |

**`PUT /sync/<slot>`** with body `{"version_seen": int, "blob": base64}`:
the copy is kept as the next version only if `version_seen` is the version
kept now (0 for none yet).

| Status | Body | Meaning |
|---|---|---|
| 200 | `{"version": int, "t": int}` | kept; the new version |
| 409 | `{"error": "conflict", "version": int, "t": int, "blob"?: base64}` | another computer wrote since `version_seen`: its copy (absent when the slot has none) |
| 400 | `{"error": "version_seen" \| "blob" \| "body" \| "auth"}` | `version_seen` not a whole number of 0 or more; `blob` not base64 or under 29 bytes decoded; no JSON object |
| 403 | `{"error": "refused"}` | bound to another credential |
| 413 | `{"error": "too big", "most": 2097152}` | more than 2 MiB decoded |
| 429 | `{"error": "slow down"}` | a limit below |
| 503 | `{"error": "not stored"}` | the disk failed |
| 507 | `{"error": "full"}` | a new slot while the service is full (a slot there already can still be written) |

**`DELETE /sync/<slot>`** → `200 {"deleted": true | false}`, or `403`.

### 5.3 The credential binds the slot

The first `PUT` that carries a credential binds the slot to its SHA-256.
From then on a `GET`, `PUT` or `DELETE` without that credential is answered
`403`, compared in constant time. A slot written only by apps up to 1.6.8
(which send none) stays unbound, and readable and writable without one,
until an app that sends one writes it. An implementation must send the
credential on every request.

### 5.4 Limits and retention

Per asking address (an IPv6 address counts by its /64), in the service's
memory only: 1200 requests in 10 minutes; 300 `PUT`s and `DELETE`s in 10
minutes; 100 new slots a day; and per network (an IPv4 /24, an IPv6 /64) 512
MiB written a day. Per slot: 120 requests in 10 minutes, 60 of them `PUT`s,
counted only when they carry the slot's credential. (The address's room is
for the many households a mobile network puts behind one.) All slots together may take 5 GiB; past it a new slot is
refused (`507`) while slots already there may still be rewritten, and grow
only until 1.5 times that.

A slot nobody has read or written for 180 days is deleted. A slot written
once (version 1) and never read back is deleted after 7 days. A read moves a
slot's time on (the first read at once, later ones at most once a day). The
web server does not log `/sync/` requests.

The web server before the service has limits of its own, and its refusals
have an HTML body instead of the JSON above: `429` for more than 120
requests a minute from one address (with room for a short burst) or more
than 8 `PUT`s from it at once, `413` for a body over 3 MB. Judge a refusal
by its status code alone, and read the body only of an answer whose body
you need. It holds for `/sync/pair/` too.

### 5.5 How the desktop reads the answers

`401`/`403` → refused (the slot is another code's, or the app is too old);
`413` → too big; `507` → full; `429`, `502`, `503`, `504` → busy (try again
later); a `GET`'s `404` → nothing there; anything else, or no answer → the
network. A body that is not the JSON above, or a blob that is not strict
base64, is a copy that could not be read.

## 6. The sealed copy

### 6.1 Bytes

    blob = 0x01 || nonce || ChaCha20-Poly1305(key, nonce, plaintext, aad)

    format     1 byte, 0x01
    nonce      12 random bytes, new for every seal
    ciphertext as long as the plaintext
    tag        16 bytes
    aad        "dopeIPTV sync v1" || 0x01     (17 bytes: the label and the format byte)

A sealed copy is at least 29 bytes and at most 2 MiB (2 097 152 bytes); the
desktop refuses to send a larger one.

### 6.2 Plaintext

The plaintext is the document (section 7) as canonical JSON (6.3), encoded
UTF-8, compressed with **zlib** (RFC 1950: a two-byte header, DEFLATE, the
Adler-32 of the uncompressed text). The desktop compresses at level 6; a
reader takes any valid zlib stream. Inflated, a copy may be at most 64 MiB
(67 108 864 bytes); a larger one is refused as unreadable.

### 6.3 Canonical JSON

Exactly what Python's `json.dumps(value, sort_keys=True,
separators=(",", ":"), ensure_ascii=False)` writes:

- **No whitespace** between tokens.
- **Object keys sorted by Unicode code point** - not by UTF-16 code unit,
  and not by any locale. (U+FF21 `Ａ` sorts before U+1F600 `😀`; in UTF-16
  order it would come after.)
- **Strings:** `"` as `\"`, `\` as `\\`; U+0008 `\b`, U+0009 `\t`, U+000A
  `\n`, U+000C `\f`, U+000D `\r`; every other U+0000-U+001F as `\u00XX` in
  lowercase hex. Everything else - U+007F, U+2028, `/`, every non-ASCII
  character - as itself, in UTF-8.
- **Numbers:** an integer in plain decimal, any size. A number with a
  fraction or exponent as Python's `repr` writes it - the shortest text that
  reads back to the same IEEE double, with an exponent when it is below
  1e-4 or at least 1e16: `1.0`, `0.1`, `100.0`, `1e+16`, `1e-07`,
  `2.5e-05`.
- `true`, `false`, `null`.

Vectors: `canonical_json`.

### 6.4 Opening a copy

In this order; each failure is "unreadable" unless it says "newer":

1. An empty blob - unreadable.
2. A format byte above 1 - **newer** (a later app made it).
3. A format byte other than 1, or fewer than 29 bytes - unreadable.
4. The tag does not check out with the key, nonce and aad - unreadable.
5. Not zlib, or more than 64 MiB inflated - unreadable.
6. Not UTF-8, not JSON, or nested deeper than 200 levels - unreadable.
7. Not an object whose `"c"` is an object - unreadable.
8. `"v"` is read as a whole number (missing, `null`, `0` or `false` count
   as 0; a number's fraction is cut off; a text of digits is read as its
   number); anything else - unreadable; above 1 - **newer**. A writer always
   writes `1`.
9. Then, of each category in `"c"` whose value is an object, only the
   entries kept that are objects with a whole number `"t"` and either a
   `"v"` key or `"d": 1`. Anything else is dropped silently.

Vectors: `seal` (byte for byte), `unseal_refusals`.

## 7. The document

    {"v": 1, "c": {"<category>": {"<entry id>": <entry>, ...}, ...}}

    entry = {"t": <time>, "v": <any JSON>}     a value
          | {"t": <time>, "d": 1}              a tombstone: removed at that time

- **Categories:** `favorites`, `settings`, `sources` (the playlists, with
  their logins) and `history` (watch history and resume points). Each
  computer chooses which it syncs; the default is favourites and settings.
  `~` holds the copy's own facts (7.1). The code grants access to the
  complete copy. Category choices govern what the desktop uses and
  records in its local sync file. The welcome wizard's Bring step can
  also select sources and history shared by the other computer.
- **An implementation must keep every category and entry it does not
  understand**, merge it as any other and send it back. The desktop does:
  that is how a later version's entries survive an earlier version's
  rounds.
- **Time 0** marks a value a computer had before it joined: it loses to any
  other time (section 9).

### 7.1 The `~` category

| Entry | Value | Meaning |
|---|---|---|
| `"n"` | `{"t": n, "v": n}` | the counter: one more on every upload (8.1, step 8) |
| `"s"` | `{"t": s, "v": s}` | when the copy was put there; counted only from 1 577 836 800 (2020-01-01) |

Both are sealed with the rest: the site can hand back an earlier copy, never
make one look newer.

- `counter(doc)` = `~`'s `"n"` value when it is a whole number, else 0.
- `saved_at(doc)` = the later of `~`'s `"s"` value (when it is 2020 or
  later) and the highest `"t"` of any entry in any other category,
  tombstones included; 0 when that is before 2020.
- `age_days(saved, now)` = whole days from `saved` to `now`, 0 for no time
  or a time ahead.
- A copy is **stale** when `saved > 0` and `age_days > 30`.

Vectors: `freshness`.

### 7.2 Entry ids

Settings are named by the setting's own name (7.4). Every other entry id is
a JSON array of strings written as Python's `json.dumps(parts,
ensure_ascii=False)` writes it - **a comma and one space between items**,
no other whitespace, strings escaped as in 6.3:

    ["48d520a0d2594914d843", "chan", "i", "all", "12345"]

A number among the parts (a provider's id) is written as its decimal text.
Two implementations must make byte-identical ids, or the same thing becomes
two entries.

Vectors: `entry_ids`.

### 7.3 A source's tag

Favourites, history and the series followed name the source they belong to by its
**fingerprint**, the same on every computer whatever the playlist's id
there:

    fp = first 20 hex characters of
         sha256( canonical_json([kind, server, username, mac]) )

    kind     = the playlist's kind, or "xtream" when it has none (as stored, not changed)
    server   = its address: spaces at both ends removed, every trailing "/" removed, lower-cased
    username = its user name, spaces at both ends removed ("" for none)
    mac      = a portal's MAC, spaces at both ends removed, upper-cased ("" for none)

The password is not part of it. The whole address is lower-cased, its path
and query too. The kinds are the desktop's words: `xtream`, `m3u`,
`stalker`, `enigma2`, `tvheadend`, `hdhomerun`, `vdr`, `dvbviewer`,
`nextpvr`, `mythtv`, `satip`, `jellyfin`, `emby`, `plex`.

The **tag** is the fingerprint for the household's first profile (id `me`),
and `<fp>@<profile id>` for any other profile. `*` is the tag of what
belongs to no source: radio stations and web streams.

Vectors: `source_fp` (the second vector is the first account typed
differently, with the same fingerprint).

### 7.4 `settings`

| Entry id | Value |
|---|---|
| a setting's name (`theme`) | its value as text |
| `keyboard_shortcuts@<system>` | the keyboard shortcuts of one system, as text |
| `profiles/<profile id>/<name>` | another profile's own setting, as text |
| `profile/<profile id>` | a household profile: canonical JSON text of `{"colour", "emoji", "kids", "name"}` |

- Values are text: `true`/`false` for a switch, a number as its decimal
  text. A setting removed here is a tombstone.
- A setting syncs only when its name is on the allow-list and not caught by
  the deny-list (the [appendix](#appendix-the-settings-lists-in-173)). A
  receiving computer applies only the settings it syncs itself; others are
  kept in the copy, unapplied and never removed by it.
- **Keyboard shortcuts** sync only between computers of one system:
  `<system>` is `macos`, `windows`, `linux`, or another system's own name
  without its trailing digits (`freebsd`). A computer applies its own
  system's entry and leaves others alone; an entry `keyboard_shortcuts`
  without a system is nobody's.
- **Profiles** are added or renamed by sync, never removed; a profile's PIN
  never syncs. Another profile's settings are applied only on a computer
  that has that profile.

Vectors: `settings_entries` (a setting's id on each system),
`setting_of` (which setting an id is here, `null` for one left alone).

### 7.5 `favorites`

For each tag (7.3) and kind:

| Entry id | Value |
|---|---|
| `[tag, kind, "g", folder]` | `1`: the folder exists (the default folder is `all`) |
| `[tag, kind, "i", folder, item id]` | the item: the provider's row as listed, a JSON object holding its id under the kind's id field |
| `[tag, kind, "o", folder]` | the item ids of the folder in order, each as text (`"12345"`, never a number), only with two items or more |
| `[tag, kind, "c", folder]` | the folder's look: an object of `accent`, `icon` (older apps: `color`, `bgcolor`), below |

| Kind | Tag | Id field |
|---|---|---|
| `chan` (live channel) | a source's | `stream_id` |
| `movie` | a source's | `stream_id` |
| `series` | a source's | `series_id` |
| `radio` | `*` | `stationuuid` (radio-browser.info's) |
| `web` (a web stream) | `*` | `url` |

A removal travels as a tombstone, so favourites behave as a union in which
a removal wins when it is later.

**A folder's look.** Both parts may be missing or `""` (none). What a reader
does not know it shows as none, and leaves in the copy.

- `accent` is a **name**, not a colour value: `blue`, `purple`, `teal`,
  `green`, `orange`, `pink`, `red`, `gold`, `indigo`, `mint`. Each app draws
  it in its own shade.
- `icon` is a name - `star`, `heart`, `sport`, `trophy`, `news`, `kids`,
  `film`, `tv`, `music`, `camera`, `globe`, `flag`, `home`, `book`, `food`,
  `plane`, `leaf`, `game`, `smile`, `moon` - or **one emoji** the person
  typed: at most 16 code points, no ASCII among them.
- `color` and `bgcolor` (`#rrggbb`) are older apps'; the desktop reads seven
  known ones as the accent they were and never writes a new one. Keep them
  as they came.

### 7.6 `history`

| Entry id | Value | Its time |
|---|---|---|
| `[tag, "h", kind, key]` | a watched title: `{"name", "stream_icon", "_url", "_key", "_kind", "_watched_at", ...}` | when it was watched |
| `[tag, "r", "<group>:<key>"]` | a resume point: `{"pos", "dur", "ts", "item"?, "ctx"?}` | its `ts` |

- `kind` is the title's (`live`, `movie`, `episode`, ...); `key` the provider's
  id of it (an episode's own id for an episode). Titles of the kinds
  `local` and `recording` - files of one computer - never sync.
- `_watched_at` is the computer's **local time without an offset**, as
  Python's `datetime.isoformat()` writes it: `2026-01-01T01:00:00.000000`.
  The desktop orders History by this text, so an implementation must write
  it in exactly this form.
- `_url` can hold a login (an Xtream address has the password in its path):
  it is encrypted like everything else, and an implementation must treat it
  as a secret. **It may be left out**, and an implementation that does not
  need it should: it carries the login along even where `sources` is off.
  The desktop then makes the address itself, from the tag's source, `_kind`,
  `_key` (`stream_id` for a channel) and `container_extension` - from 2.1.0;
  2.0.4 and older list such a title, but only a channel with `stream_id`
  plays there, from Home.
- **What a title needs:** `name`, `_kind` (`live`, `movie`, `episode`),
  `_key` as the provider sent it (a number stays a number) and
  `_watched_at`; for a channel `stream_id` too (with `num`, `tv_archive` and
  `tv_archive_duration` its catch-up is there when it is played again); for
  a film and an episode `container_extension` (`mp4` where it is missing,
  which many providers refuse); for an episode `_series_ctx`, an object as
  `ctx` below - without its `series_id` the desktop lists it as a film.
  `category_id` (in `_series_ctx` for an episode) lets a parental lock leave
  the title out: write it where it is known. `stream_icon` is its picture.
- Resume points sync for the groups `vod` and `episode` only. `pos` and
  `dur` are whole seconds; a point is kept past the first minute and short
  of 95 % of the length; `ts` is a whole number of seconds, always. A point
  without `item` is kept and used, but not shown under Continue watching.
  - `item`, what the Continue row shows and plays, each field only where it
    is known: `name`, `title`, `stream_id` (a film), `id` (an episode; both
    the provider's), `series_id`, `container_extension`, `stream_icon`,
    `cover`, `category_id`, `season`, `episode_num`, `_tmdb_id`, `_key`,
    `_url` (may be left out, as above), `_ms_id` (a media server's own id).
    An episode's `name` is its own, without the series' in front.
  - `ctx`, an episode's series: `series_id`, `name`, `title`, `cover`,
    `stream_icon`, `category_id`, `_tmdb_id`. The series' name is `name`
    (`title` where the provider only has that).
- Per tag: the newest 300 titles and the newest 300 resume points.

### 7.7 `sources`

| Entry id | Value |
|---|---|
| `["s", id]` | a playlist: an object with `"id"` equal to the entry's id, and `name`, `kind`, `server`, `username`, `password`, `mac`, `epg_url`, `refresh`, `options` (an object) as the desktop keeps them |
| `["o"]` | the playlists' ids in the person's order |

The id is the desktop's own: 8 lowercase hex characters (`a1b2c3d4`), or
`default` for a playlist made by a version before playlists existed. The
same playlist added by hand on two computers has two ids; the fingerprint
(7.3) tells them for one, and the later change of either reaches the other.
The options are the desktop's own; two that a person may be asked about
(section 11), both text: `backup_servers`, one address a line, and `headers`,
one `Name: value` a line. In both, empty lines and lines that start with `#`
say nothing. Either can hold a login: show the address without it.
The playlists' logins are here: this category is off unless the person
turns it on. Some of a playlist's `options` are never taken unasked
(section 11).

### 7.8 `devices`

The devices that sync with this code, for the person to see. Agreed on 1
January 2027; versions up to 2.1.1 do not know the category and keep it as
any other they do not know. It goes along whenever sync is on, and is not
among the categories a person chooses.

| Entry id | Value |
|---|---|
| 16 lowercase hex characters | `{"n": name, "k": kind, "p": platform, "a": the app's version}`, all text |

- **The id** is 8 bytes from a secure random generator, made when the device
  starts or joins, and a new one with a new code. It is kept on the device
  alone - in no backup, in no other kind of sync, but kept when a backup is
  put back on the same device - so that two devices never have one. Never
  anything of the hardware's, the system's or a store's.
- **`n`**: at most 40 Unicode code points. Until the person writes one: the
  kind, the model or the system's own name ("Linux", "Mac", "Windows"), never the computer's host name nor the name the system
  has for the device, which often hold a person's name.
- **`k`**: `phone`, `tablet`, `tv`, `computer`, or `server` for a home server
  without a window.
- **`p`**: `ios`, `ipados`, `tvos`, `android`, `androidtv`, `linux`, `macos`
  or `windows`.
- **`a`**: at most 20 code points.

**Writing.** A device writes its own entry, in a round that runs anyway and
never for its own sake, by the first of these that fits the merged copy:

1. Its entry is missing: written with the time now - never 0, for a device
   that just joined too.
2. Its entry, a value or a tombstone, is more than 86 400 s ahead of now (a
   clock was wrong): the device takes a new id and writes that one with the
   time now; the old entry, when it is a value, gets a tombstone with its
   time + 1.
3. Its entry is a tombstone, has another value, or is 86 400 s old or more:
   written with the time `max(now, old time + 1)`.
4. Otherwise nothing is written, so that the list alone never makes devices
   send and fetch the copy.

What the person does is the exception: a name just written, or a device just
taken off, may start a round at once.

**Taking one off.** The person can take another device off the list: a
tombstone with the time `max(now, old time + 1)`. It shuts nobody out - the
device has the code and writes itself in again at its next round (3) -, and
the app says so; a new code does (8.4). A device that stops syncing writes its
own entry so in a last round. That round failing never keeps anyone from
stopping.

**Reading.** The entries are another device's words. An id of another form,
or a value that is no object, is passed over. `n` and `a` are plain text:
characters of the categories Cc, Cf, Cs, Co, Zl and Zp are taken out, every
run of spaces is one space, none at the ends, then cut to their length; what
is no text is empty. A `k` or `p` that is not known is none. Members not
known are left as they are in the copy. A time ahead counts as now.

This device is shown first, then the one seen last first (at the same time by
id), at most 50. Under 48 hours is "Recently", for the time can be a day old;
after that the whole days since, or the date. One not seen for long is still
shown: it has the code. The app says that devices with an older version are
not in the list.

Vectors: `devices_write`, `devices_leave`, `devices_read`.

### 7.9 `follows`

The series a person follows, to hear of their new episodes. Agreed on 2
January 2027; versions up to 2.1.1 do not know the category and keep it as
any other they do not know. It goes along with `favorites`: on where that is
on, off where it is off, no switch of its own.

| Entry id | Value |
|---|---|
| `[tag, "series", series id]` | `1`: the series is followed |

`tag` is the source's (7.3), a profile's with `@` and its id; the series id is
the provider's, as decimal text (7.2, 14.2). Following no more is a
tombstone.

- **Written only when the person begins or stops following.** Never when the
  provider is asked, an episode comes out or a series is opened: what has
  been seen, and how many episodes there are, is each device's own and not in
  the copy. An entry that came from another device is not sent again as a
  change made here (8.2).
- **A series that came from another device gives no notices for what is out
  already.** The receiver asks the provider about it, takes what is listed
  then as known, and tells only of what comes after. An empty or failed answer
  is no such look.
- The entry holds no name, picture or category. The receiver takes them from
  the provider's answer or its own list. Until it has a name, the series is
  not shown; where a parental lock is shut, not until its category is known.
- **A receiver that lacks the source, or does not find the series there,**
  shows nothing, says nothing, and leaves the entry in the copy. It writes no
  tombstone for it.
- Hidden and locked categories and kids profiles hold for these series as for
  any other series.
- The last one wins: one device that stops following, and one that begins
  later, leave the series followed (9.1). A newcomer's own are added to the
  copy's with the time 0 (8.2).
- A reader passes over an id of another form, and keeps it. A value other than
  `1` is followed all the same; it may hold more in a later version, so a
  device that did not change the series leaves the value as it came.

Vectors: `entry_ids` (the three that name `follows`), `merge`.

## 8. A round

### 8.1 The steps

What a computer keeps between rounds (beside its settings, never in the
shared settings, readable by its user alone): the slot, the last copy it
merged (`mine`, with the times), the version it saw, and the flags *fresh*
(joined, not yet synced), *joining* (the slot must exist already), *seen*
(the categories it has synced), *bound* (it has written the slot with
its credential), *had* and *known* (8.2: what this computer itself had when
it last looked, and which sources, profiles and settings it had then).

1. **Fetch:** `GET` the slot. `404`: when *joining*, stop - nothing is under
   this code (most likely a typo); the code is not kept. Otherwise start
   from an empty copy, version 0.
2. **Open** it (6.4).
3. **Freshness:** when *fresh*, a copy is there and it is stale (7.1), stop
   before anything is merged, sent or applied, and ask the person: "This
   copy was last saved N days ago - another computer may have a newer one.
   Use it anyway?" (No is the default; on No sync stays off.) A Yes runs the
   round again without this step.
4. **Older?** When `counter(copy) < counter(mine)`, the site handed back an
   earlier copy than one this computer has seen: go on (the merge keeps
   this computer's newer entries), put the result back, and say so.
5. **Stamp** a copy of `mine` with what this computer has now (8.2).
6. **Merge** the fetched copy and the stamped one (section 9) and
   **prune** the result (9.2).
7. **Done without sending** when a copy was there, the merged result's
   canonical JSON equals the fetched copy's, *bound* is set, and the copy's
   own `~` `"s"` is no older than 7 days.
8. **Count and seal:** set `~` `"n"` to `max(counter(merged), counter(mine)) + 1`
   and `~` `"s"` to now; seal (6.1). Over 2 MiB: stop, too big.
9. **Send:** `PUT` with `version_seen` = the version fetched (0 for none).
   `200`: done, the new version. `409`: the answer's copy (none when it
   has no blob, version 0 then) is the fetched copy now - repeat steps 3
   (when *fresh*) and 5 to 9 with it. At most four sends in all, then
   stop: busy.
10. **Apply** the merged copy here (section 10) and keep it as `mine` - but
    for a category the person changed while the round ran, keep the stamped
    one (the next round sends it). Note in *had* and *known* what is here
   now (8.2). Clear *fresh* and *joining*; set *bound*
    when the round sent; add the round's categories to *seen*.

### 8.2 Stamping

`mine` also holds what this computer never had: the favourites of a source
it lacks, a setting only a newer version syncs. **"In `mine`, not here" is
therefore not "removed here".** Beside `mine` a computer keeps *had*: every
entry it had itself when it last looked - after a round, as it closed -,
each with a hash of its value; and *known*: which sources (tag and the
playlist's id here), profiles and settings it had then. What the person did
here is the difference between *had* and now. (The desktop's own; nothing of
it is in the document. Versions up to 2.0.3 compared with `mine` alone and
sent removals nobody made.)

First, whatever is **new to this computer since it last looked** - a source
added by hand, one taken out and added again (another id), one whose address
changed (another tag), a profile, a setting an update is the first to sync -
is put in *known*, and its values here in *had*, as they are: it takes what
the others have and removes nothing. The desktop does this as it starts too,
before the person can change anything.

Then, for each category this computer syncs, compare what it has now with
`mine` and *had*:

- **The same value** as in `mine` (equal canonical JSON) - unchanged.
- **Another value than in `mine`, but the one in *had*** - not changed here:
  the copy's stands, a tombstone too. Only where the fetched copy has no
  such entry at all is it new to everyone, with the time `now`.
- **History:** the entry's time is its own - when it was watched, or the
  resume point's `ts` - and an entry is not written when `mine` has it with
  a later time (it was removed or changed later elsewhere).
- **A new or changed value** - other than in *had* - gets the time `max(now, old time + 1)` (`now`
  for a new one): an entry's time only ever grows.
- **A value that is gone** - in `mine` and in *had*, not here now - becomes
  a tombstone
  `{"t": max(now, old time + 1), "d": 1}`, but only when it is this
  computer's to remove (8.3), and not a history title that merely fell off
  the end of a full list (one at or before the oldest title this computer
  still keeps, while its list holds 300).
- **The playlists' order** counts as unchanged when it names the same
  playlists in the same order by fingerprint, whatever their ids.

**A newcomer** loses where it differs and removes nothing. When a computer
joins (*fresh*), when it turns on a category the copy already has, or for
this system's keyboard shortcuts the first time it syncs them, its own
values in it get the time 0 and no tombstones are made there. **History is
the exception:** its entries keep their own time (when it was watched, the
resume point's `ts`) for a newcomer too, so the newest of each title wins
whoever had it; no tombstones are made there either. What the
others had wins where both differ; the rest is added.

**A state without *had* and *known*** (kept by a version up to 2.0.3) counts
as everything being new to this computer: all that is here as it starts is
noted as had, nothing is removed or sent for it, and what the person removes
from then on is removed. Those versions put a removal in `mine` as they
closed, so what `mine` has and this computer lacks at that start is what it
never took. One removal can be lost: one made in a version up to 2.0.3 that
was killed before its next round - the thing comes back, once.

**What applying changed.** Where a computer takes a value in another form
than the copy has it - a folder's `o` order completed with the titles two
computers filed, a `g` entry for a folder that has items - its own form
counts as changed here and goes back with the next round.

A computer should also stamp at the moment it closes (no network), so the
times of its last changes are when they were made, not when the next round
found them. The same after a round that got no answer: with the time it was
tried. Where the answer to a `PUT` was lost, the copy may be there all the
same: keep the stamped one as `mine` (and *had*, *known* with it), or what is
removed here before the next round comes back.

### 8.3 What a computer may remove

A tombstone is made only for an entry this computer had itself (*had*, 8.2)
and that is its own:

- `settings`: a setting it syncs itself; another profile's only when it has
  that profile; never a `profile/` entry.
- `favorites`: the tag `*`, and the tags of its own sources (with its
  profiles).
- `history`: the tags of its own sources.
- `follows`: the tags of its own sources (with its profiles).
- `sources`: any playlist - but not another computer's entry for a playlist
  this computer has under an id of its own (the same fingerprint). Taken
  out here, a playlist goes under every id the copy has it by.

Everything else not found here is another computer's and stays.

### 8.4 Starting, joining, a new code, stopping

- **Start** (the first computer): a new code; *seen* is every category
  chosen (its data is the start, not a newcomer's); not *fresh*.
- **Join** (a code typed, or one a pair code brought): *fresh* and
  *joining*.
- **A new code** (one may have been seen): `DELETE` the old slot, then
  start under the new code; the other computers join again with it.
- **Stop:** forget the code and `mine`; `DELETE` the slot only when the
  person asks.
- **After a backup is put back over everything**, the next round is
  *fresh* again, of whatever slot the restored settings name.
- **Unbound:** while not *bound*, step 7 never skips the send, so the first
  round binds the slot to the credential.

### 8.5 When rounds run (the desktop)

20 seconds after the window opens; when a change has rested for 30 seconds
(looked for every 15 seconds); otherwise every 30 minutes; never in the
first 20 seconds of a stream; not while offline mode is on. After a failure
it waits 1, 2, 5, 15, then 30 minutes; a failure that waiting will not mend
(refused, newer, unreadable, too big, full) waits 30 minutes. Another
implementation should stay within these, and must stay within the limits in
5.4.

## 9. Merging

### 9.1 The rule

Two documents merge category by category and entry by entry: every category
and entry of either is kept, and where both have the same id the entry that
**wins** is kept:

- the higher `"t"` wins;
- at equal `"t"`, the entry whose canonical JSON (6.3) - the whole entry
  object, `{"t": ..., "v": ...}` or `{"d": 1, "t": ...}` - is greater,
  compared by Unicode code point, wins.

The merge does not depend on the order of its two sides, and merging the
result with either side changes nothing. One consequence: at the same time
a value beats a tombstone (`{"d"` sorts before `{"t"`).

Vectors: `merge` (each also checked with its sides swapped).

### 9.2 Pruning

After every merge:

- A tombstone older than 400 days goes, in every category. (A computer away
  for longer can bring a removed thing back.)
- In `history`, per tag and per kind of entry (`h` titles, `r` resume
  points): when 300 or more are values, only the newest 300 by time stay,
  and with the rest every tombstone older than the oldest one kept.

## 10. Applying a copy

What the desktop does with a merged copy, in this order: playlists,
settings, favourites, history, the series followed. Another implementation does the same in its
own data, for what it understands, and must keep the rest in its copy.

The desktop merges the complete document for upload. In its own
`sync-state.json` it drops known categories switched off here. It keeps
unknown categories and the counter. This also applies when loading an
older local file. Switching a category off clears its local sync baseline
and, for sources, any pending connection review. The person's playlists,
history and other local stores stay as they are. Other computers retain
their data. On opting back in, this computer joins that category afresh.

- **A category changed here while the round ran** is not applied this time;
  the next round takes it.
- **Settings:** each setting this computer syncs (7.4) set to the copy's
  text, or removed for a tombstone; profiles added or renamed (a name taken
  here gets a number), never removed, the PIN this computer's own.
  A newly imported kids profile waits for a grown-up to review its
  allowed categories and save the profile here. PINs, allowed categories
  and this pending state stay local.
- **Playlists:** one the copy removed is removed here - but never the one in
  use, which is kept: it was not changed here, so its tombstone stays in the
  copy, and it goes once it is no longer in use. One the person edits or
  adds again comes back for everyone; one changed in the copy is changed here (the newer of
  the copy's entry and a twin's - the same fingerprint under another id);
  one new is added, under the copy's id unless a playlist here has it; the
  order is the copy's, by fingerprint. The connection settings of section 11
  are held back.
  When two computers each had a different provider's playlist under the
  legacy id `default`, the joining one's keeps its own under a new id in the
  copy and the other's is added beside it (the next round runs soon after).
  A playlist whose address this round changed has a new tag: when favourites
  or history were here under the old one, they are left as they are this
  round, and the next one puts them together with the copy's under the new.
- **Favourites:** each tag and kind rebuilt from the copy's entries for it:
  the folders from their `g` and `i` entries, the items in the order of the
  folder's `o` entry, else by their entry's time and id; the folders' looks
  from `c`.
- **History:** this computer's own files and recordings kept, the copy's
  titles added, all ordered by `_watched_at` (newest first) and cut to 300;
  resume points of `vod` and `episode` replaced by the copy's, the others
  kept.
- **The series followed:** what the copy has more is followed here, what it
  has as a tombstone is followed no more; what this device knows of the
  others' episodes stays as it is (7.9).

## 11. Connection settings that wait for the person

A playlist's options that send its connections elsewhere are worth more to
whoever holds the sync code than anything else in the copy: changed there,
every stream of the playlist would go where they say. So they are never put
in place by a round. The options, as the code lists them (`backup.RISKY_SOURCE`),
each with what is one setting with it:

| Option | Taken together with |
|---|---|
| `proxy`, `headers`, `rewrite`, `udpxy`, `backup_servers`, `tls_unchecked`, `conn_limit`, `rec_more`, `home_addresses` | - |
| `catchup_template` | `catchup_mode` |
| `dns_url` | `dns` |
| `cert_pin` | `cert_pin_for` (a difference in either holds both back) |

- For each playlist the copy has, an option counts as different when its
  text, spaces at both ends removed, differs from this computer's; a
  missing, empty or false option is `""`; a value that is no text compares
  as its canonical JSON.
- Where one differs, the rest of the playlist is taken as ever and these
  stay as they are here; **a playlist new here comes without them**. The
  copy's values wait, and the person is asked once: **Apply** stores them;
  **Keep mine** forgets them, and this computer's values then go out as the
  newer change - the others are asked the same.
- While they wait, this computer's own copy of the playlist carries the
  copy's values, so its own are not sent as a change meanwhile. A newer
  value from the copy takes the waiting one's place; one the copy no longer
  has, or this computer now has itself, is forgotten.
- An `options` that is no JSON object is never stored.
- Only which settings wait is logged, never a value (a proxy can hold a
  login).

**An implementation must never apply any of these from a copy without the
person's explicit answer.**

## 12. The pair code

A short one-time code that hands the sync code to a new computer, so nobody
copies 52 characters by hand. The computer that syncs seals its sync code
under a key from the short code and leaves it at the site for ten minutes;
the new computer, given the short code, takes it once.

### 12.1 The code

- **Alphabet:** `23456789ABCDEFGHJKMNPQRSTUVWXYZ` - 31 characters, no `0`,
  `O`, `1`, `I` or `L`.
- **Made:** 10 characters, each chosen uniformly by a secure random
  generator - about 49.5 bits. **Shown** as two groups of five:
  `K7PQM-2XDH9`.
- **Read back:** upper-case, keep only letters and digits, and the result
  must be exactly 10 characters of the alphabet (no look-alikes are mapped).
  A text that reads as a sync code (section 3) is a sync code, never a pair
  code.

Vectors: `pair_code_parsing`.

### 12.2 Derived values

    seed = PBKDF2(password = the 10 characters as ASCII, without the dash,
                  salt = "dopeIPTV sync pair v1", iterations = 600000, length = 32)

    pair slot  = hex( HKDF(ikm = seed, salt = "dopeIPTV sync pair v1", info = "slot", 32) )
    key        =      HKDF(ikm = seed, salt = "dopeIPTV sync pair v1", info = "key",  32)
    credential = hex( HKDF(ikm = seed, salt = "dopeIPTV sync pair v1", info = "auth", 32) )

Vectors: `pair_code` (the stretched seed too).

### 12.3 The package

    package = 0x01 || nonce || ChaCha20-Poly1305(key, nonce, sync code (32 bytes), aad)

    aad = "dopeIPTV sync pair v1" || 0x01 || pair slot as 64 ASCII characters

Exactly 61 bytes. Binding the slot into the aad means a package moved under
another slot does not open. Opening: the length must be 61 and the first
byte 1, the tag must check out, and the plaintext is the 32 bytes of the
sync code.

Vectors: `pair_package`.

### 12.4 Endpoints

Under `https://dopeiptv.org/sync/pair/`, asked exactly as in 5.1. Every
request must carry `X-Sync-Auth` (64 lowercase hex) or is answered `400
{"error": "auth"}`; the slot must be 64 lowercase hex characters, else
`404`. A slot answers only to the credential its `PUT` came with - to any
other exactly as to a slot it does not keep.

| Request | Answers |
|---|---|
| `PUT /sync/pair/<slot>` `{"blob": base64}` | `201 {"ttl": 600}` · `409 {"error": "taken"}`: a package is kept there already · `400 {"error": "blob"}`: not 29 to 256 bytes decoded · `413` · `429` · `503 {"error": "full"}`: 10 000 packages kept at once |
| `GET /sync/pair/<slot>` | `200 {"blob": base64}` - **once**: the package is gone after it · `404 {"error": "none"}` |
| `GET /sync/pair/<slot>/state` | `200 {"state": "waiting" \| "taken"}` · `404` (run out, taken back, or never there) |
| `DELETE /sync/pair/<slot>` | `200 {"deleted": true \| false}` |

A package is kept **in memory only, at most 600 seconds** from its `PUT`,
taken or not, and gone from memory within a minute of that; a restart of
the service forgets every one. Limits, per address: 1200 pair requests in 10
minutes and 100 packages handed over a day. `410` is read as `404`.

### 12.5 The flow

**The computer that syncs** (Settings > Sync > Add another computer):

0. When `sources` is off here and there is a playlist to take along, ask
   first whether the playlists should go along with their logins, saying
   that they are sent encrypted. **Yes** turns `sources` on and finishes a
   round before the code is made, so they are in the copy the new device
   gets; a round that fails makes no code. **No** says that the provider is
   added on the new device by hand. (From 2.1.0.)
1. Make a code; derive its pair slot, key and credential; seal the sync
   code (12.3); `PUT` it. On `409`, make a new code - at most three, then
   give up (busy).
2. Show the code and how long it still works (600 seconds from the `PUT`).
3. Every 5 seconds, `GET .../state`: `taken` - the other computer has it;
   `404` - it ran out.
4. When the person closes the window before it was taken: `DELETE`.

**The new computer** (where a sync code is typed, or the first-run guide's
Bring step):

1. Read the code (12.1); derive (12.2); `GET` the package. `404`: no
   package under it - mistyped, used, or run out.
2. Open it (12.3) and **join** with the sync code exactly as if it had been
   typed (8.4): fresh, joining, and the staleness question (8.1, step 3).

## 13. Privacy, security and the vectors

**What dopeiptv.org learns:** a slot, the SHA-256 of its credential, the
sealed copy's size, when it is read and written, the address each request
comes from (held in memory for the limits only), and the app's version and
build kind. For a pair code: a pair slot, its credential's hash and a
61-byte package, for ten minutes.

**What it cannot do:** read a copy or a package (the keys come from codes
it never sees); change one unnoticed (the tag); make an earlier copy look
newer (the counter and the saved time are sealed); tell who someone is (no
account, name or address goes along; a slot is a hash of a random code).

**What is left:**

- The sync code is the whole key: whoever has it reads and writes what
  syncs, playlists' logins and watch history included where those are
  turned on. A code that may have been seen is replaced (8.4).
- The site can withhold a copy, lose it, or hand a computer that joins an
  earlier copy from within the last 30 days without a question.
- While a pair package waits, the sync code in it is guarded by the pair
  code's 49.5 bits and 600 000 rounds of PBKDF2, not by its own 256 bits: a
  site that broke its word and kept a package could try codes against it.
  Each try costs the 600 000 rounds - of the order of a thousand years of
  one of today's graphics cards for one package. Whoever sees the pair code
  within its ten minutes can join.

**The vectors** (`docs/sync-vectors.json`), each an `in` and the `out` the
app's code makes of it:

| Section | What it fixes |
|---|---|
| `constants` | every label, salt, size, limit and time this document names |
| `sync_code`, `sync_code_parsing` | code → shown form, slot, key, credential and its SHA-256; typed forms that read and that do not |
| `hkdf_sha256`, `chacha20_poly1305` | RFC 5869 A.1 and RFC 8439 2.8.2, to check the primitives themselves |
| `canonical_json`, `entry_ids`, `source_fp` | the exact texts ties, ids and fingerprints are made of |
| `settings_entries`, `setting_of` | settings ids per system, and what a computer leaves alone |
| `seal`, `unseal_refusals` | a copy byte for byte, and what is refused and why |
| `merge`, `freshness` | the merge and the counter, saved time and staleness |
| `devices_write`, `devices_leave`, `devices_read` | what a device writes of itself, one taken off, and the list as it is shown (`days` null: "Recently") |
| `pair_code`, `pair_code_parsing`, `pair_package` | the pair code's values and its package byte for byte |
| `m3u_channel_ids` | the M3U channel ids of section 14 (computed by the desktop today) |

One value depends on the machine and not the protocol: two zlib builds may
compress the same text differently. The `seal` vectors therefore give the
compressed bytes that were sealed (`compressed_hex`); an implementation
checks that they inflate to the canonical JSON, and that sealing *those*
bytes with the vector's key and nonce gives `sealed_hex`.

### 13.1 Notes for an implementation on Apple's platforms

- **HKDF:** CryptoKit's `HKDF<SHA256>.deriveKey(inputKeyMaterial:salt:info:outputByteCount:)`
  is RFC 5869's.
- **ChaCha20-Poly1305:** the bytes after the format byte are exactly
  CryptoKit's *combined* form (nonce, ciphertext, tag):
  `ChaChaPoly.SealedBox(combined: blob.dropFirst())`, opened with the aad of
  6.1 (or 12.3).
- **PBKDF2:** CommonCrypto's `CCKeyDerivationPBKDF` with
  `kCCPRFHmacAlgSHA256`.
- **zlib:** the Compression framework's `COMPRESSION_ZLIB` is raw DEFLATE
  (RFC 1951), without zlib's header and trailer. Reading, skip the two-byte
  header (and check the four-byte big-endian Adler-32 at the end); writing,
  put `78 9c` before and the Adler-32 of the uncompressed text after. Or use
  the system's libz.
- **JSON:** `JSONSerialization` and `JSONEncoder` neither keep a number's
  form (`1.0` comes back as `1`) nor sort keys by code point. Keep every
  value you did not change exactly as it came - a JSON value type that holds
  a number's text - and write canonical JSON (6.3) with an encoder of your
  own, checked against the vectors. A value written back in another form is
  a change: both sides would stamp it again on every round.
- **Redirects:** refuse them (`URLSessionTaskDelegate`'s
  `willPerformHTTPRedirection`, answered with `nil`).
- **Randomness:** `SecRandomCopyBytes` for codes and nonces.

---

## 14. Proposal: a second implementation

**Everything in this section is a proposal for the maintainer to approve.
Nothing here is built.**

The Apple apps (closed source, Swift) are to join a household's sync from
this document alone. Sections 1 to 13 are enough to read and write a copy;
what is not yet settled is **how the two sides name the same thing**, and
**how an Apple device gets the code safely**.

### 14.1 The same source on both sides

*Today.* The desktop names a source in favourites and history by its
fingerprint (7.3) - its kind, address, user name and MAC - and a playlist in
`sources` by its own id (8 hex). The Apple app keeps a random UUID per
account. A favourite the Apple app wrote under its UUID would be kept by the
desktop (it is not the desktop's to remove: 8.3) but never shown, and the
reverse: the two would never meet.

*Proposed.*

1. **On the wire, a source is its fingerprint**, computed exactly as 7.3 in
   every implementation. The Apple app keeps its UUID for itself and a map
   from UUID to fingerprint; every favourite and history entry it writes
   carries the fingerprint (with `@<profile id>` for a profile other than
   `me`).
2. **The kind words are the desktop's** (7.3). An Xtream account is
   `xtream`, an M3U list `m3u`, a portal `stalker` - never a word of the
   Apple app's own.
3. **The address is kept as given.** The fingerprint lower-cases the address
   and drops trailing slashes, and nothing else: `http://host` and
   `http://host:80` are two sources. An account the Apple app takes from
   `sources` keeps the `server` text the copy has; one the person types is
   stored as typed. (A stricter normal form is open question 1.)
4. **In `sources`**, the Apple app keeps the id of every playlist it took
   from the copy, as opaque text, and gives a playlist it adds a new id of 8
   lowercase hex characters from a secure random generator, unused in the
   copy - never its UUID. It writes the playlist fields of 7.7 that it
   knows, and keeps every field it does not know exactly as it came.

### 14.2 The same title on both sides

| Source kind | A channel | A film | A series / an episode |
|---|---|---|---|
| Xtream | `stream_id` | `stream_id` | `series_id` / the episode's `id` |
| Stalker portal | the portal's channel id | the portal's id | the portal's ids |
| Media servers, boxes | the server's own item id | the same | the same |
| M3U | the stable channel id below | - | - |

The ids are the provider's, the same on every device; written in entry ids
as decimal text (7.2), and kept in the item object as the provider sent
them (a number stays a number).

**An M3U channel** has no id of its own. The desktop makes one from the
channel itself (`core/m3u_ids.py`), the same on every computer and after the
provider adds, removes or reorders channels. The Apple app computes it the
same way:

    key   = guide id (tvg-id, spaces at both ends removed)
            + U+001F
            + the channel's name with every run of whitespace made one space,
              spaces at both ends removed
    name  = the text after the comma of #EXTINF (spaces at both ends removed),
            else tvg-name, else "?"

    For the channels in list order, n = how many channels before it had the same key:
        id = 2^30 | (CRC-32(UTF-8 of key + U+001F + decimal n) & (2^30 - 1))
    If that id was given to an earlier channel, take the next free one:
    id + 1 (within the same 2^30 range, wrapping to 2^30), until one is free.

(CRC-32 is zlib's, ISO-HDLC.) Ids at or above 2^30 are stable; an id below
2^30 is a channel's place in an older desktop's list - it cannot be resolved
reliably, and the Apple app should leave such entries alone. Vectors:
`m3u_channel_ids`.

### 14.3 Settings and the rest

- The Apple app applies only settings whose name and value form it shares
  with the desktop, and keeps every other settings entry untouched.
- Its own settings, if it syncs any, go under a prefix the desktop does not
  use (`apple.<name>`): the desktop then keeps them without applying or
  removing them (the `setting_of` vector shows `apple.example_setting` left
  alone). The prefix is open question 3.
- It never writes a `keyboard_shortcuts@...` entry, nor a profile's PIN, and
  never removes a `profile/` entry.
- It follows section 8 to the letter where it touches the copy: the
  newcomer's rules, the freshness question, the counter, the domain of what
  it may remove, the 300-entry caps, held-back connection settings
  (section 11), and the limits of 5.4.
- It sends `User-Agent: dopeIPTV-<platform>/<version>` and
  `X-dopeIPTV-Build: official` only from a build the project published
  (open question 4).

### 14.4 How an Apple device joins

1. **By QR from the desktop.** Settings > Sync > Add another computer shows
   the pair code (section 12) also as a QR code. Its content is plain text,
   `dopeiptv-pair:K7PQM-2XDH9` - deliberately no URL scheme a system routes
   to an app, so no web page or other app can hand a device a code; only
   the app's own scanner reads it. The iPhone or iPad scans it and joins
   through the pair flow (12.5). The QR holds the short code, never the
   sync code: a photo of the screen is worth nothing after ten minutes or
   one use.
2. **An Apple TV, through the person's own iCloud Keychain.** An Apple TV
   has no camera. Once an iPhone or iPad has joined, it offers "Use on my
   other Apple devices": the sync code goes into the iCloud Keychain as a
   synchronizable item (`kSecAttrSynchronizable`, in an access group of the
   project's apps, `kSecAttrAccessibleAfterFirstUnlock`). The Apple TV, on
   the same Apple account, finds it there and joins. iCloud Keychain is end
   to end encrypted, but it is a new place the sync code lives: it is offered,
   off by default, and said in the privacy policy.
3. **Typed.** The pair code can always be typed with a remote (or the
   iPhone's keyboard through the system's remote), as on a computer.
4. **Stopping on one device** forgets the code there; a new code made on
   any device shuts every device out until it joins again (8.4).

## 15. Open questions

1. **A stricter source fingerprint?** Should a second version normalise the
   address (default ports, an IDN as punycode, a scheme's case) so that the
   same account typed two ways is one source - and how would old entries
   move over?
2. **A source of the household.** Should `sources` carry the fingerprint in
   each playlist entry, so an implementation that never uses the playlist
   ids still finds them?
3. **The prefix for an implementation's own settings** (`apple.`?) and
   whether any setting should be shared between the desktop and the Apple
   apps from the start (`language`, `theme`, the subtitle choices).
4. **What the Apple apps send**: the `User-Agent` word, and whether the site
   counts their requests apart (their build kind is not checked by a signed
   manifest as the desktop's is).
5. **iCloud Keychain** for the sync code (14.4, step 2): acceptable, or only
   the pair code typed or scanned on each device?
6. **Watch history across platforms**: `_url` and `_watched_at` are the
   desktop's forms. Should a version 2 of the history entries carry a
   platform-neutral time (seconds) and no address?
7. **Format 2.** None of the above needs one; if one is ever made, should
   the copy carry which implementation and version wrote it (a field
   outside the merge) to help reports?

---

## Appendix: the settings lists in 1.7.3

A setting syncs when its name is on the allow-list, or starts with an
allowed prefix, and is caught by none of the deny rules; another profile's
own setting (`profiles/<id>/<name>`) syncs when `<name>` would. The code's
lists (`core/sync.py`: `SETTINGS_ALLOW`, `SETTINGS_ALLOW_PREFIX`,
`SETTINGS_DENY`, `SETTINGS_DENY_PREFIX`, `_DENY_PARTS`) are the truth and
change between versions; this is them in 1.7.3.

**Allowed names:** `accent`, `accent_custom`, `aspect_mode`, `audio_lang`,
`auto_reconnect_live`, `autoplay_next_episode`, `autoplay_preview`,
`cache_secs`, `category_flags`, `category_order`, `check_updates`,
`corner_style`, `detail_cast`, `epg_delay_min`, `epg_upcoming_count`,
`fav_cat_folded`, `fav_folder_order`, `films_view`, `follow_notify`,
`guide_now_line`, `hide_upcoming_prompt`, `just_the_list`,
`keyboard_shortcuts` (per system, 7.4), `language`, `live_rewind_minutes`,
`metadata_source`, `mitt_folders_view`, `music_art_online`,
`mv_autohide_secs`, `mv_cells`, `mv_conflict_mode`, `mv_frameless`,
`mv_new_unmuted`, `mv_on_top`, `mv_remember_geo`, `mv_seek_step_min`,
`mv_stop_docked`, `nextup_lead_secs`, `place_row_films_continue`,
`place_row_films_favs`, `place_row_local_continue`, `place_row_radio_favs`,
`place_row_rec_now`, `place_row_series_continue`, `place_row_series_favs`,
`place_row_tv_favs`, `place_row_tv_recent`, `places_folded`,
`places_hidden`, `popular_movies`, `popular_series`, `poster_size`,
`radio_report_clicks`, `replay_delay_min`, `seek_step`, `sort_order`,
`start_place`, `stream_format`, `sub_background`, `sub_color`, `sub_lang`,
`sub_lang2`, `sub_live`, `sub_mode`, `sub_scale`, `theme`,
`theme_follow_system`, `theme_light`, `tv_density`, `tv_size`,
`tvmaze_series`, `ui_scale`,
`video_deinterlace`, `video_sharpen`, `video_tonemapping`, `view_density`,
`view_grid`.

**Allowed prefixes:** `nav_color_`, `nav_bg_`.

**Denied names:** `active_playlist`, `cast_devices`, `cast_last_device`,
`cast_pause_gb`, `desktop_entry`, `docked_video_height`,
`feedback_tickets`, `force_x11`, `hdr_screen`, `hwdec_mode`, `hwdec_suggested`,
`live_rewind_space_gb`, `local_dirs`, `local_open_dir`,
`mitt_folder_order`, `mpris`, `mv_geometry`, `os_api_key`, `os_password`,
`os_username`, `parental_pin_hash`, `parental_salt`, `password`,
`playlists`, `popout_geometry`, `rec_mp4_pending`, `recording_jobs`,
`recordings_dir`, `server`, `splitter_state`, `tmdb_api_key`, `username`,
`viewing_stats`, `volume`, `watch_later_order`, `window_geometry`.

**Denied prefixes:** `sync_`, `trakt_`, `simkl_`, `kodi_`, `discord_`,
`downloads_`, `nerd_`, `selfupdate_`, `update_`, `donate_`, `feedback_`,
`parental_`, `resume_positions`, `favorites`, `movie_favorites`,
`series_favorites`, `history`, `category_overrides`, `channel_overrides`,
`followed_series`, `ts_broken/`, `ts_depth/`, `sort::`.

**Denied wherever in the name** (any case): `geometry`, `splitter`, `_dir`,
`path`, `token`, `password`, `secret`, `private`.
