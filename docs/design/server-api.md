# dopeIPTV's server as the household's hub - design and API

**Status: approved by the maintainer on 6 December 2026, with the
decisions in section 18; built in the steps of section 17. Steps 1 to
4, 6 and 7 are built, step 5 but for a few parts it names, and of step 8
the pairing QR and DNS-SD (section 17 says where each went its own way);
nothing else marked *Proposed* is built yet.** This document is dedicated to the public domain
(CC0 1.0): anyone may implement the API from it; dopeIPTV's code stays
GPL. Sections marked *Today* describe dopeIPTV 1.7.3 and
the Docker image of server mode (`docs/DOCKER.md`).
Where a *Today* sentence and the code disagree, the code is what runs.

The API this document proposes is meant to be **open from its first
release**: anyone - the Apple apps (closed source, Swift), an Android TV
app, a script, a dashboard - should be able to implement a client from this
document alone. Its request and answer formats are therefore written out in
full (section 8), and the security they rest on is part of the design, not
an addition to it.

Contents: [1 Goals](#1-goals-and-the-simplicity-rule) ·
[2 Today](#2-today-what-server-mode-is) ·
[3 Principles](#3-principles) ·
[4 The shape](#4-the-shape-two-listeners-one-server) ·
[5 Identity and TLS](#5-the-servers-identity-and-tls) ·
[6 Devices, tokens, scopes](#6-devices-tokens-and-scopes) ·
[7 Pairing](#7-pairing) ·
[8 The API](#8-the-api) ·
[9 Watching through the server](#9-watching-through-the-server) ·
[10 Recordings and rules](#10-recordings-and-series-rules) ·
[11 Status, events, metrics](#11-status-events-and-metrics) ·
[12 Xtream output](#12-the-xtream-compatible-output) ·
[13 Clients](#13-clients) ·
[14 Privacy](#14-privacy) ·
[15 What stays as it is](#15-what-stays-exactly-as-today) ·
[16 Threat model](#16-threat-model) ·
[17 Build order](#17-build-order) ·
[18 Decisions](#18-decisions-6-december-2026)

---

## 1. Goals and the simplicity rule

*Proposed.* dopeIPTV's server - `dopeiptv --server` on a NAS, a Raspberry
Pi or in Docker, or the desktop app with server mode on - becomes the
household's hub:

1. **The desktop app as the server's remote.** It finds and pairs with a
   server on the home network. Once paired:
   - **Record on the server** is what Record does; recording here stays one
     click away.
   - The server's recordings are listed in Recordings and played from it.
   - Series rules can live on the server, which records them while every
     computer is off.
   - The server's state is in sight: tuners in use, what records and is to
     come, the disk.
   - Its settings are changed from the app (with the right to).
   - **Household members watching the same channel share one provider
     connection** through the server's restream - from the desktop too, not
     only from TVs.
2. **Later clients on the same API:** the phone remote as a native app, the
   Apple apps, a web player in the server, an Android TV app.
3. **An Xtream-compatible output**, so a third-party IPTV player
   can log in to the server as to a provider.
4. **An open, documented API** (`/api/v1`) from day one, so enthusiasts can
   build on it; `/metrics` for Prometheus and an event stream (SSE) for
   automation; a command-line client, `dopeiptvctl`.
5. **Per-device tokens**, each revocable from the server.
6. **Reachable only from the home network or the person's VPN** - never
   port-forwarded. A built-in WireGuard is planned later (its own design).

**The simplicity rule.** For a person without a server, none of this shows:
no menu, no page, no search on the network, no new setting. What appears
before pairing is one way in (open question 6 asks where); everything else
appears once a server is paired. The server's side is off unless server
mode is on, as it is today.

## 2. Today: what server mode is

### 2.1 How it runs

| | |
|---|---|
| In the window | Settings > Home server > This computer as the server (`nerd_server`, off by default; `ui/set_home_run.py` - under Nerd up to 1.7.3, its details still Nerd > Remote and automation > Server for the home); `ui/mw_server.py` is its host |
| Without a window | `dopeiptv --server` (`headless.py`): QtCore only, no widget; `--port N`, `--no-discovery`; SIGINT/SIGTERM end every recording, then the server; one with a minute or more left goes on at the next run, or in the window |
| In Docker | the official .deb in an image (`packaging/docker/Dockerfile`), uid 1000, `/config`, `/cache`, `/recordings`, `--network host` recommended; the page's address is in `docker logs`, a browser there allowed by its code with `docker exec -it dopeiptv dopeiptvctl page` (`docs/DOCKER.md`). A source comes in by the sync pair code or a backup - described there, still to be built |

Either way it serves the household's sources and settings, never a
profile's own (`services/home_server.py`).

### 2.2 What it serves, and to whom

**Port 3675** (TCP, HTTP/1.0, all interfaces; `nerd_server_port`) and
**UDP 65001** (the HDHomeRun discovery).

| Path | Token | For |
|---|---|---|
| `/t/<token>/discover.json`, `lineup.json`, `lineup_status.json`, `device.xml`, `lineup.post`, `auto/v<n>` | the playlist token, in the path | Plex, Jellyfin, Emby, Channels as an HDHomeRun tuner |
| the same without `/t/<token>` | none - only for the devices let in without it (`nerd_server_open`: nobody by default; listed addresses; or every device on this computer's own networks, what 1.6.0-1.6.8 did) | a media server that cannot take a path (Plex) |
| `/playlist.m3u`, `/xmltv.xml` (`/guide.xml`), `/stream/<source>/<stream>` | the playlist token (or the admin token) | VLC, Kodi, a TV's IPTV app |
| `/` (the page), `/api/status`, `/api/settings` (GET, POST), `/api/categories?source=` | the admin token (`nerd_server_admin_token`) | the server's page in a browser |

- **Tokens** are 192 bits from `secrets` (`secrets.token_urlsafe(24)`),
  kept in the settings file (0600 in a 0700 folder), never synced or in a
  backup. A request brings one as `Authorization: Bearer`, an
  `X-Dopeiptv-Token` header or `?token=` (`core/home_gate.given_token`);
  every comparison is constant-time against every token that opens that
  door (`home_gate.token_ok`). The playlist token opens the playlist, the
  guide and the streams; it never opens the page or its `api/`.
- **The gate** (`core/home_gate.py`, shared with the phone remote and the
  remote API): only this computer or a home address - loopback, every
  private IPv4 range, link-local, IPv6 ULA - never a public one
  (`at_home`). A wrong token counts towards a 10-minute lock-out after 10
  in a minute, never for this computer or a web page, and a 401 waits a
  quarter of a second (`RateLimiter`, `wrong_token`). The tuner endpoints
  without a token are refused to a web page (`cross_site`: `Sec-Fetch-Site`,
  `Origin`), under a Host that is not the home's (`host_ok`: DNS rebinding),
  and asked at most 10 times a second per address (`TUNER_RATE`).
- **Every answer:** `Cache-Control: no-store`, `nosniff`, `no-referrer`,
  `X-Frame-Options: DENY`, and `X-dopeIPTV-Server: window | headless`.
  At most 256 connections at once and 64 per address
  (`core/exclusive_bind.py`); a client that takes or sends nothing for 60
  seconds is let go (30 for a stream); a body is at most 64 KiB.
- **What is served:** the sources chosen (else the active one), in each the
  categories chosen; never a hidden, locked or adult category (unless
  `nerd_server_adult`), nor a channel hidden by hand; a logo with a login
  in it left out (`services/share.public_logo`).

### 2.3 One connection per channel

`core/restream.py`: a channel is fetched once into a rewind-buffer session
and every viewer reads it from about 3 seconds behind live. A viewer more
than 20 seconds behind is dropped; the connection is kept 10 seconds after
the last viewer leaves (at once when another channel needs the tuner).
Never more channels at once than a source allows - the account's limit,
else one, or what the person set - nor the server's total. The app's own
use counts first: when the window hosts the server, its player takes the
connection of a channel nobody watches, else of the one with the fewest
viewers (`Restreamer.make_room`); a scheduled recording takes only a
channel nobody watches - a device watching is never cut off for it. A
device's request that would need one more connection is refused - `503`,
and to a tuner client `X-HDHomeRun-Error: 805 All Tuners In Use` or `807 No
Video Data`.

### 2.4 Recordings without a window

`services/server_recorder.py`: `dopeiptv --server` records the household's
scheduled recordings (`recording_jobs`) and series rules
(`series_rules_<source>`) while no window runs; each job is claimed by
exactly one recorder (`core/rec_claims.py`). A recording waits when the
account is full (and fails at its stop time, `NO_ROOM`), rides the
restream's buffer when a device watches that channel, and looks through
each source's guide on disk every 20 minutes for its series rules. The
page shows what records, waits and comes next (`api/status`'s
`recordings`); a recording of what the window plays privately is unnamed
there.

### 2.5 What it keeps and says

No request log (`log_message` is silent). Log lines name titles through
`privacy.for_log` and addresses without logins (`redact_url`). The page's
`api/status` today:

```json
{
  "in_use": 1, "tuners": 2,
  "channels": [{"source": "a1b2c3d4", "source_name": "Example", "stream": "12345",
                "name": "Channel One HD", "private": false, "state": "streaming",
                "connections": 1, "shared": false, "since": 420,
                "viewers": [{"client": "192.168.1.31", "since": 400, "mb": 210.4}]}],
  "addresses": {"tuner": "http://192.168.1.20:3675/t/…", "tuner_tokened": "…",
                "playlist": "…", "guide": "…", "page": "…"},
  "recordings": {"now": [], "next": [], "more": 0}
}
```

### 2.6 What today's design leaves for this one

- Every device that holds the playlist holds the same token, and it is in
  the playlist's addresses on plain http: one device cannot be shut out
  alone, and a reader of the home network's traffic can use it
  (`docs/SECURITY.md`, "The home network's servers speak plain http").
- Nothing lets an app *change* what the server records, or play its
  recordings.
- The desktop app does not know a server is there: its player and the
  server's restream can hold two connections for one account.

## 3. Principles

*Proposed.* AGENTS.md's rules, applied to this design:

1. **One connection.** The server is the one place that counts every
   connection of the household's accounts it serves. A request that needs
   one more than allowed is refused with who holds them, never served
   beyond the limit; nothing pre-empts what a device watches without the
   person saying so (section 9).
2. **Home only.** The new listener admits exactly whom today's gate admits
   (`home_gate.at_home`), plus the networks the person lists for their VPN
   (Nerd's other networks). Never UPnP, never port-forwarding advice.
3. **Every client is a paired device** with a token of its own: 256 bits,
   kept on the server only as its SHA-256, revocable alone.
4. **TLS with the server's own key, pinned at pairing.** Someone who reads
   the home network's traffic reads nothing of the API. Pairing binds the
   pin to a code the person carries from the server to the device, so
   someone who can change that traffic cannot put their own key in its
   place.
5. **Nothing leaves.** Pairing, discovery and the API are on the home
   network. The server contacts nothing new; the transparency page gains no
   host.
6. **Everything from outside is hostile:** request bodies, a device's name,
   a provider's names shown to a client, the Xtream login. Size-limited,
   parsed with the safe helpers, numbers range-checked, never markup.
7. **Private viewing holds across devices** (section 14).
8. **What exists stays:** the HDHomeRun tuner, the playlist and guide, the
   page, the phone remote and the remote API work exactly as today
   (section 15).

## 4. The shape: two listeners, one server

*Proposed.*

```
                  home network / the person's VPN
   Plex, Jellyfin, VLC, Kodi          dopeIPTV apps, dopeiptvctl, scripts
   IPTV apps (Xtream), Prometheus     (paired devices)
            │                                   │
     http :3675 (as today)              https :3676 (new)
            │  + /metrics (opt-in)              │  /api/v1/...
            │  + Xtream output (opt-in)         │  pinned TLS, device tokens
            └──────────────┬────────────────────┘
                     HomeServer (services/home_server.py)
          restream · recorder · guides · lineup · devices · pairing
                           │
                 the providers (as today)
```

- **Port 3675, plain http, unchanged.** Media servers and players cannot
  take a self-made certificate; their endpoints stay exactly as they are.
  Two opt-in additions only: `/metrics` and the Xtream output.
- **Port 3676, https only: the API** (`/api/v1/...`). Its own port rather
  than TLS sniffed on 3675: simpler to reason about, to test and to
  firewall (open question 2). `nerd_server_api_port`; in Docker's bridge
  mode it is published beside 3675.
- **Both are one `HomeServer`**, so the API sees the same lineup, restream,
  recorder and limits as the tuner.
- **Discovery** (section 7.6): an answer to a UDP question on 3676, and
  DNS-SD `_dopeiptv._tcp` over mDNS; a typed address always works (a VPN
  carries neither).

## 5. The server's identity and TLS

*Proposed.*

- **Server id:** 16 random bytes made once, shown as 32 hex characters
  (`nerd_server_id`). Not a secret; it names the server to its devices and
  salts its pairing codes.
- **Key:** an ECDSA P-256 key made at the first start of the API, kept in
  `server-tls/key.pem` beside the settings (0600, the folder 0700), never
  synced, never in a backup by default (open question 9).
- **Certificate:** self-signed X.509 v3 over that key: subject
  `CN=dopeIPTV server <first 8 of the server id>`, SAN
  `DNS:<server id>.dopeiptv.invalid`, valid 825 days, made again with the
  same key 30 days before it ends.
- **The pin is the key, not the certificate:** `F = SHA-256 of the
  certificate's SubjectPublicKeyInfo (DER)`, written `sha256/<base64>`.
  Clients pin `F` and ignore the certificate's names, dates and issuer - a
  renewed certificate keeps every pairing. A new key (a reinstall without
  `/config`, a key replaced on purpose) means every device pairs again.
- **TLS:** Python's `ssl` (OpenSSL) serves it; TLS 1.3 preferred, TLS 1.2
  allowed with ECDHE and AEAD suites only (older Android TV boxes); no
  compression, no renegotiation, no session tickets across restarts. The
  handshake runs on the connection's own thread with a time limit, never on
  the accepting one.
- **Making the key** is the one new piece of cryptography: Python's `ssl`
  cannot make keys. AGENTS.md rule 9 asks for a written design, test
  vectors and a line on the transparency page; open question 1 asks which
  way: P-256 in plain Python (made once; every connection's signing is
  OpenSSL's), the `cryptography` package as a new dependency, or Ed25519
  with the plain-Python `core/ed25519.py` (which clients may not accept in
  TLS).

## 6. Devices, tokens and scopes

*Proposed.*

### 6.1 A device

Kept in the server's settings (`nerd_server_devices`, a JSON list; never
synced: sync denies `nerd_`; never in a backup):

```json
{"id": "d_7f3a9c2e1b4d5a60", "name": "Living room Apple TV", "kind": "apple-tv",
 "scopes": ["watch"], "kids": false,
 "token_sha256": "9b1c…64 hex…", "created": 1767225600, "seen": "2026-12-06"}
```

- `id`: `d_` and 16 hex characters from `secrets`.
- `name`: what the device said, as the person may change it; at most 64
  characters, control characters removed, always shown as plain text.
- `kind`: `desktop`, `phone`, `tablet`, `apple-tv`, `android-tv`, `web`,
  `cli`, `xtream`, `metrics`, `browser`, `other`. `browser` is only ever
  made by the web player - a browser allowed to watch (22.2) or paired
  with a code there (22.3): a device that names it pairing over the API is
  kept as `other`.
- `seen`: the **day** it last asked, nothing finer, and no address.

### 6.2 The token

- 32 bytes from `secrets`, given to the device **once**, at pairing, as
  `dpt1_<base64url without padding>` (48 characters; the prefix lets a
  secret scanner find a leaked one).
- The server keeps only `SHA-256(token text)`; a request's token is hashed
  and looked up, the hash compared with `hmac.compare_digest`. A stolen
  device list opens nothing.
- Sent **only** in `Authorization: Bearer <token>`. The API never takes a
  token in a query string or a cookie - a query is logged by proxies and
  kept in histories, and a cookie is sent by a browser for a web page. (The
  one exception is a stream's own short-lived key, 9.2.)
- A device can replace its token (`POST /api/v1/devices/self/token`: the
  old one stops at once, and with it every session, event stream and
  library play it began - a play's files open by the key in their path, so
  they end too). The admin revokes a device on the server's page,
  from a paired app or with `dopeiptvctl devices revoke`: its token and every
  session and event stream it holds end at once.

### 6.3 Scopes

| Scope | Opens |
|---|---|
| `watch` | the server's info; sources (names and kinds), categories, channels, guide; watching (its own sessions); status including current live channels for adult pairings |
| `recordings` | beside `watch`: the recordings' list and playing them, the jobs and the series rules read - "May see recordings", off where a code is made, never a child's device |
| `record` | `watch` and `recordings`, and scheduled recordings and series rules (make, change, cancel), the event stream |
| `admin` | `record`, and deleting and hiding recordings, the server's settings, devices and pairing codes, everyone's sessions (and stopping one), the full status with the devices' names |
| `metrics` | `/metrics` alone |
| `xtream` | the Xtream output alone (section 12) |
| `control` | beside one of the first three: changing the channel the server's own window plays (9.4) - "May control what plays on the server computer", ticked by default where a code is made, never a child's device |

"May record on the server" is changed for each device after pairing by an
admin (`PATCH /api/v1/devices/<id>` `{"record": true|false}`, the device list
in Settings, `dopeiptvctl devices record <ID> on|off`): `record` in place of
`watch`, or back. `422` for a kids device, a web browser, a login or an
admin. The device reads it from `GET /api/v1/info`'s `device.scopes`,
without pairing again; its event streams end, to be opened anew. What it
scheduled stays when the right is taken away.

"May see recordings" is changed the same way (`{"recordings": true|false}`,
`dopeiptvctl devices recordings <ID> on|off`), at once, without pairing
again. `422` for a kids device, a login, and a device with `record` or
`admin`, which sees them anyway; a web browser may have it. `recordings` is
told in `scopes` beside `watch` alone - never beside `record` or `admin`. A
device whose `record` is taken away keeps seeing the recordings where it did
before. Each adult device paired before this right existed was given it once,
as the server first ran with it. A client shows the recordings where
`capabilities` names `recordings`, and reads `info` again on a `403 scope`.

"May download" is no scope but a field of the device, `download`, told in
`info`'s `device`, `devices/self` and the list: whether its app offers to
keep films, episodes, videos, recordings and music (20.7) to play without the server. An
admin changes it for each device (`{"download": true|false}`, `dopeiptvctl
devices download <ID> on|off`), a child's too; always `true` for an `admin`,
always `false` for a web browser or a login (`422` for the three). On from
the start, a kids device's off. It is a rule the apps follow, **not a protection**:
what a device may watch it can read whole anyway, so the server refuses
nothing by it, and no text may say that it does. A client offers downloads
where `capabilities` names `downloads` and `download` is `true`; no field is
a server too old, and no downloads. What an app has kept already when it is
turned off stays on the device.

`watch` ⊂ `record` ⊂ `admin`; `admin` holds `control` too; `metrics` and
`xtream` open nothing else.
A device marked **kids** gets what a TV in a child's room gets today and
less: never an adult or locked category, whatever `nerd_server_adult` says;
no recordings unless the admin allows them (open question 3).

## 7. Pairing

*Proposed.* The person carries a secret from the server to the device - a
code they read, or a QR code they scan. The device proves it knows the code
**over the TLS connection it has**, bound to the key it sees, and the server
proves it knows the code too. Someone in between, with their own key, can do
neither.

### 7.1 Pairing by code (built first)

**On the server** (its page, a paired app with `admin`, or
`dopeiptvctl pair new`): *Pair a device* - the person picks the scopes (and
kids) - and the server shows:

```
K7PQM-2XDH9        valid for 10:00         [QR]
```

- The code: 10 characters of `23456789ABCDEFGHJKMNPQRSTUVWXYZ` (the
  alphabet of sync's pair code: no 0/O, 1/I/L), about 49.5 bits, in two
  groups of five; read back as sync's pair code is (upper-cased, letters
  and digits only).
- **One code at a time**: a new one replaces the one before. It lives 10
  minutes, opens one pairing, and is gone after **3 wrong proofs** (7.2).
  Kept in memory only. One pairing code at a time whoever makes it: a new
  code, from the page or `dopeiptvctl pair new` (or a paired `admin`),
  voids the previous one - they all go through the API's one pairing
  (`ApiServer.new_pairing`; tests/test_server_admin.py).

**On the device:** *Connect to a server*, pick it from the ones found (or
type its address), type the code.

### 7.2 The exchange

```
code      the 10 characters, without the dash, as ASCII
sid       the server id's 16 bytes
F         SHA-256 of the SubjectPublicKeyInfo of the certificate on this connection
          (the device: the one it sees; the server: its own)

seed      = PBKDF2-HMAC-SHA256(code, salt = "dopeIPTV server pair v1" || sid,
                               iterations = 600000, length = 32)
k_device  = HKDF-SHA256(seed, salt = "dopeIPTV server pair v1", info = "device", 32)
k_server  = HKDF-SHA256(seed, salt = "dopeIPTV server pair v1", info = "server", 32)
```

The salt carries the server id, so no work done against one server's codes
helps against another's. Text labels are ASCII; "canonical JSON of device"
is the `device` object as `docs/SYNC_PROTOCOL.md` 6.3 writes it, in UTF-8;
the device id in `p_s` is its ASCII text; nonces and proofs travel as
base64 (the flavours below). These are the primitives sync's pair code uses
(`core/sync_pair.py`), under labels of their own; the test vectors follow
the exchange (AGENTS.md rule 9).

```
device                                                  server
  │  TLS (certificate not trusted yet; F_d noted)          │
  │── GET /api/v1/info ───────────────────────────────────▶│
  │◀── {"server": {"id": sid, "name": …}, "pairing": …} ───│
  │                                                         │
  │  n_d = 32 random bytes                                  │
  │  p_d = HMAC-SHA256(k_device, "pair-request" || F_d ||   │
  │        sid || n_d || SHA-256(canonical JSON of device)) │
  │── POST /api/v1/pair {nonce: n_d, device, proof: p_d} ──▶│
  │                                    with its own F_s:    │
  │                                    p_d checks out?      │
  │                                    no: 401, a wrong     │
  │                                    proof counted        │
  │                                    yes: device made,    │
  │                                    token T, code spent  │
  │       n_s = 32 random bytes; p_s = HMAC-SHA256(k_server,│
  │       "pair-answer" || F_s || sid || n_d || n_s ||      │
  │       the new device's id)                              │
  │◀── 201 {device_id, token: T, scopes, nonce: n_s, ──────│
  │         proof: p_s, server}                             │
  │  p_s checks out with F_d?                               │
  │  yes: pin F_d, keep T in the keychain                   │
  │  no:  forget T, say "this is not the server whose code  │
  │       you typed", stop                                  │
```

- **Someone in between** (their key `F_m`): the device's proof is over
  `F_m`; the server checks it over `F_s` and refuses. They cannot make the
  server's proof either. What they can do is try codes against the proof
  they saw, offline: each try costs 600 000 rounds of PBKDF2, and the code
  is dead after 10 minutes - by `docs/SECURITY.md`'s own measure for sync's
  pair code, a graphics card works for millennia to find one.
- **A fake server** (announcing itself on the network) does not know the
  code shown on the real server's page: it cannot make `p_s`, and the device
  refuses whatever it answers. The device trusts **nothing** in the answer -
  not even keeps the token - before `p_s` checks out.
- **Guessing online:** 3 wrong proofs end the code, one code at a time, and
  every wrong proof counts towards the address's lock-out.

**Base64, which flavour where.** Every base64 in pairing is RFC 4648's,
in one of two forms, never mixed:

| Where | Form | 32 bytes are |
|---|---|---|
| `nonce` and `proof` in `POST /api/v1/pair`'s body and its answer | section 4, the standard alphabet (`+` `/`) **with** `=` padding | 44 characters |
| F in the QR (7.3) | section 5, the URL-safe alphabet (`-` `_`) **without** padding | 43 characters |
| a pin as the server's page and `dopeiptvctl` write it, `sha256/<…>` | section 4 with padding, as in the body | 44 characters |

The server reads the body's strictly (`core/server_pair.unb64`): exactly
44 characters of the standard alphabet with its padding, no whitespace or
line break, no URL-safe character, no missing `=` - anything else is
`400 bad_request` and counts as no try. A device writes them so and reads
the answer's the same way (`answer_ok`).

#### Test vectors

Made by the app's own code (`core/server_pair.py`: `keys`,
`device_proof`, `server_proof`, `canonical`, `b64`, `b64url`), and
`tests/test_server_api_doc.py` reads the block below and holds every line
of it to that code, so the two cannot drift. Bytes are hex unless the name
ends in `_b64` (section 4, padded) or `_b64url` (section 5, unpadded).
`F` here is a stand-in - SHA-256 of the ASCII text of `F_of` -; a real F is
SHA-256 of the certificate's DER SubjectPublicKeyInfo
(`core/server_identity.pin_of`). The nonces are the bytes 0 to 31 and 32 to
63. `device2` - a key more, `"` escaped, `/` and every non-ASCII character
as itself - checks a canonical-JSON writer: its `_utf8` line is the bytes
hashed. A JSON writer that escapes `/` as `\/` (Apple's
`JSONSerialization` and `JSONEncoder` do, unless given
`.withoutEscapingSlashes`), writes `Å` as `\u00c5`, or puts the keys in
any order but code point's makes another hash, and the server refuses the
proof - check a writer on `device2` before trusting it.

<!-- vectors: pairing v1 -->
```text
code            = K7PQM-2XDH9
code_ascii      = K7PQM2XDH9
sid             = 3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6
F_of            = the server's SubjectPublicKeyInfo
F               = acb9f5e449af40426608f574deb1bb6ae12a32cac0050fb01d214ddb0e77bf22
F_b64url        = rLn15EmvQEJmCPV03rG7auEqMsrABQ-wHSFN2w53vyI
seed            = a92bfe94e122765acef1d228c2ac92de11cf562a66032e438487e664338ca9c4
k_device        = 40f224f1343a6059b0d772ce83df1082ec72d85fcbef8984ee1d99a58a02efa6
k_server        = 3d79201146c48cd0ee8276b5ea3d7ac5f6320d832428810512fa0cdd092dadf8
device          = {"kind":"apple-tv","name":"Living room Apple TV"}
device_sha256   = 86d65f40dc8bf6b6e45c543dda62cfbf83fb5ecc2c4e4c2c43a50f16a8e7091b
n_d             = 000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f
n_d_b64         = AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=
p_d             = e61b4bf09513363491a52ef20ef8a7c07e5b0249b3632e076145092466ccd8d0
p_d_b64         = 5htL8JUTNjSRpS7yDvinwH5bAkmzYy4HYUUJJGbM2NA=
device_id       = d_7f3a9c2e1b4d5a60
n_s             = 202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f
n_s_b64         = ICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8=
p_s             = d38dd40a26eb90aafe8e70a1363b12dedbd742a452a7517991af8e0b11eab4a3
p_s_b64         = 043UCibrkKr+jnChNjsS3tvXQqRSp1F5ka+OCxHqtKM=
device2         = {"app":"1.0","kind":"apple-tv","name":"Åsa's \"TV\" / vardagsrum 📺"}
device2_utf8    = 7b22617070223a22312e30222c226b696e64223a226170706c652d7476222c226e616d65223a22c38573612773205c2254565c22202f207661726461677372756d20f09f93ba227d
device2_sha256  = 7804d714306277c6936d199ba084e7e815b303b0205d799583602b9a28b98020
p_d2            = 367f38e6f2001b4978656b2b3b455d55a5901e14f82559191027338e3d796932
p_d2_b64        = Nn845vIAG0l4ZWsrO0VdVaWQHhT4JVkZECczjj15aTI=
```

So the request for `device` is

```json
{"nonce": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
 "device": {"name": "Living room Apple TV", "kind": "apple-tv"},
 "proof": "5htL8JUTNjSRpS7yDvinwH5bAkmzYy4HYUUJJGbM2NA="}
```

Its own key order and spacing do not matter: the proof is over the
canonical JSON of the `device` object as it arrives, which the server works
out again.

### 7.3 Pairing by QR

The QR code the server shows beside the code holds, as plain text,

```
dopeiptv-server:<server id>:<F as base64url>:<code>:<address:port>[,<address:port>…]
```

**Deliberately no URL scheme** a system hands to an app: no web page, mail
or other app can bring a device a pairing. Only the app's own camera scanner
reads it. A device that scans it checks, **before sending anything**, that
the certificate it is shown has the key `F`; then the exchange of 7.2 runs
as above. Someone in between is shut out by the pin itself, not by the
code's strength.

*Built* (`core/server_pair.qr_text`, `read_qr`). Its parts exactly, for
anyone reading it:

- `<server id>`: the 32 lower-case hex digits of `info`'s `id`;
- `<F as base64url>`: RFC 4648's URL-safe base64 **without padding**, 43
  characters (the same 32 bytes as `sha256/<base64>`);
- `<code>`: the code's **ten characters without the dash**, upper case
  (the code as 7.2 hashes it);
- `<address:port>`: the home addresses the API answers on - the address
  of the interface the default route leaves from first, then the other
  IPv4 ones, then unique local IPv6 in brackets (`[fd12:3456::20]:3676`),
  never loopback, a public, carrier NAT or link-local IPv6 address, nor one
  of a container's or virtual machine's bridge or a tunnel (`docker*`,
  `br-*`, `virbr*`, `veth*`, a VPN's) - at most three, comma-separated; an
  IP address, never a name.

```
dopeiptv-server:3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6:AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8:K7PQM2XDH9:192.168.1.20:3676,[fd12:3456::20]:3676
```

The server shows it beside the code where it shows the code - its page
opened on loopback (a picture made on the server, `img-src data:`), and
`dopeiptvctl pair new` (drawn in the terminal) - and `POST /api/v1/pairings`
answers it as `qr`: `null` when the server has no address at home to name
(an API on loopback alone, a computer on no home network), where the
device types the address and the code.

### 7.4 Pairing by request (the reverse, built later)

For a device on which typing is hard and that has no camera, and for the
admin who wants to approve rather than hand out codes:

1. The device: `POST /api/v1/pair/requests {"device": …, "commit": SHA-256(n_d)}`
   → `202 {"request": "<id>", "nonce": n_s, "expires": …}`.
2. The device: `POST /api/v1/pair/requests/<id>/reveal {"nonce": n_d}`.
3. Both show the same six digits:
   `SAS = (first 8 bytes of SHA-256("dopeIPTV server pair sas v1" || F || sid || n_d || n_s), as a big-endian number) mod 1 000 000`,
   written `123 456` - the device with its `F_d`, the server's page (and
   every paired app with `admin`) with its own `F_s`, beside the device's
   name, kind and address.
4. The admin compares and approves, choosing the scopes, or refuses.
5. The device waits (`GET /api/v1/pair/requests/<id>?wait=25`, a long poll)
   and gets its token once, then pins `F_d`.

The device commits to its nonce before it sees the server's, so someone in
between cannot pick nonces that make the digits agree on both sides: one
chance in a million per try. At most 4 requests wait at once, one per
address, each 10 minutes; nothing is ever approved by itself. This is the
weaker flow - it leans on the admin really comparing the digits - and it
comes after the code.

### 7.5 What pairing never does

- Pair from a link (`dopeiptv://…`, a web page, a mail).
- Send the code, the token or anything secret over plain http.
- Approve a device by itself, or trust a device's own word for its scopes.
- Pair from an address the gate does not admit.

### 7.6 Finding the server

- **UDP question:** a client sends
  `{"dopeiptv": "discover", "v": 1}` to the broadcast address on UDP 3676;
  a server with the API on answers, to home addresses only and at most a
  few times a second, `{"dopeiptv": "server", "v": 1, "id": sid, "name":
  "…", "api": 3676}`. Nothing secret - and nothing in it is trusted:
  pairing proves the server. The name is the server's own (8.4's `info`:
  the one its admin gave it on the server's page, "dopeIPTV" by default),
  cut where JSON's escapes would make the answer larger than the question.
- **A network split in VLANs:** a broadcast does not cross to another part
  of the network, so Find reaches Nerd's other networks (Nerd > Network >
  Other networks) by asking each of their addresses the same question by
  unicast - only while Nerd is on, home addresses alone, at most 2048, a
  few dozen at a time, cancelable (`core/server_find.search`'s *unicast*);
  Bonjour (DNS-SD below) needs the router's mDNS reflector or repeater to
  cross. A typed address always works.
- **A server at a new address** (its router gave it another): when no way
  answers, the desktop asks the same question by itself, at most once a
  minute and never making a request wait (`core/server_link._seek_moved`),
  tries only the answers that name its server's id, and takes one only
  when the stored pin checks out there and `/info` - asked without the
  token - names that id. The new address is kept with the pairing.
- **DNS-SD:** `_dopeiptv._tcp.local` with `id` and `api` in its TXT record.
  The Apple apps need it: iOS lets an app browse Bonjour with the local
  network permission, while sending a broadcast needs an entitlement Apple
  grants on request. The server answers mDNS questions for its own
  service only (a small responder beside `providers/mdns.py`'s reader;
  decision 12). *Built* (`services/server_mdns.py`): while the API runs,
  for server id `3f9c0b5e…` and the API on 3676,

  ```
  _dopeiptv._tcp.local.                   PTR   dopeIPTV 3f9c0b5e._dopeiptv._tcp.local.
  dopeIPTV 3f9c0b5e._dopeiptv._tcp.local. SRV   0 0 3676 dopeiptv-3f9c0b5e.local.
  dopeIPTV 3f9c0b5e._dopeiptv._tcp.local. TXT   "id=3f9c0b5e…" "api=3676"
  dopeiptv-3f9c0b5e.local.                A     the server's home IPv4 addresses
  dopeiptv-3f9c0b5e.local.                AAAA  its unique local and link-local IPv6 ones
  ```

  The instance is named by the server's own name - "dopeIPTV" unless its
  admin gave it another on the server's page, cut to fit one label of 63
  bytes - and the server id's first eight digits, the host by those digits
  alone; never the computer's name - a device without a token learns that
  name and the id, as from the UDP answer and `info` - and the TXT record
  holds `id` and `api` alone. Renamed while the API runs, the old
  instance's PTR, SRV and TXT are said goodbye to (TTL 0) and the new
  instance announced; the host's records stay. Only these questions are answered
  (PTR or ANY for the service, SRV and TXT for the instance, A and AAAA
  for the host; no service enumeration), and only from a sender inside
  one of this computer's own home networks - the network of one of its
  own RFC 1918, link-local or unique local addresses, never a container's
  or virtual machine's bridge nor a tunnel, a link-local IPv6 sender only
  on an own interface - or among Nerd's other networks; never any other
  private address (a VPN's peer, a network behind a router). On Linux its
  sockets hear only the groups they joined themselves (`IP_MULTICAST_ALL`
  and `IPV6_MULTICAST_ALL` off). An answer holds the addresses of the
  interface the question came in on alone (an IPv6 asker's by its
  interface index); paced per asker and in all, a record kind multicast
  on an interface at most once a second and never on an interface not
  known; a QU question is answered to its asker, a resolver asking from a
  port other than 5353 ("legacy", RFC 6762 6.7) with its id, its question
  as it was sent and TTLs of ten seconds, in 512 bytes at most (address
  records trimmed, else TC). A packet is read no further than its
  questions. UDP 5353 is shared with the computer's own responder (avahi,
  Bonjour); the server announces itself twice as it starts, each
  interface with its own addresses, and says goodbye (TTL 0) as it stops;
  off with `--no-discovery` and with the API, and with the API on
  loopback alone. No probing for its names: a name made from 32 random
  bits of the server id is taken to be its own. The honest limit of
  sharing the port on Linux: with avahi bound under another account, a
  datagram sent to this computer's port 5353 by unicast reaches one of the
  two sockets - the one bound last, the server's when it started after
  avahi - so while dopeIPTV runs avahi may miss the unicast replies to its
  own unicast questions; multicast reaches both, and the server never
  answers for any name but its own.
- **A typed address** always works - over a VPN, where neither of the above
  goes.
- **Asked, never by itself:** a client searches when the person presses
  *Find* (AGENTS.md rule 1), as "Find on my network" does today.

## 8. The API

*Proposed.* `https://<server>:3676/api/v1/`, JSON, UTF-8.

### 8.1 Conventions

- **Versions.** `v1` changes only by adding: new endpoints, new fields, new
  values of an enumeration a client must treat as unknown. A client ignores
  fields it does not know. A breaking change is `v2`, served beside `v1`
  for at least two releases. `GET /api/v1/info` lists the versions and the
  server's capabilities.
- **Requests.** Reading is `GET`; anything that changes something is
  `POST`, `PATCH` or `DELETE`. A body is a JSON object of at most 64 KiB,
  `Content-Type: application/json`; anything else is `415`. Numbers are
  range-checked; text is length-limited and stripped of control characters;
  nesting is limited (`core/safe_json.py`).
- **Ids** are opaque text: a client never builds one, only passes back what
  it was given.
- **Times** are whole seconds since 1970-01-01 UTC.
- **Lists** are pages: `?limit=` (1-500, default 100) and `?cursor=` from
  the last answer's `next` (`null` at the end). A cursor holds the list's
  version; a list that changed answers `410 cursor_expired`, and the client
  starts again. A cursor, like an id, is opaque (today URL-safe base64
  without padding - never to be read).
- **The query** is percent-decoded before it is read; each name counts
  once (the first), at most 16 names, the whole query at most 2048
  characters as sent (`414` past it), and a value is cut to 128 characters
  - all but `streams` (8.4), which is read whole.
- **Every answer:** `Cache-Control: no-store`, `X-Content-Type-Options:
  nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`,
  `X-dopeIPTV-Server` - a logo's `Cache-Control` its own (below).
- **ETag.** Every `GET` answered `200` with JSON - a list, the guide, a
  session, `info`, `status` - carries a strong `ETag`: `"`, the first 32
  hex digits of SHA-256 of the body exactly as sent, `"`. `If-None-Match`
  holding that tag - among at most 16, comma-separated, each compared
  exactly (no `W/` form, no `*`) - answers `304` with the same headers and
  no body. `no-store` stays: nothing in between keeps a copy; a client that
  keeps one itself asks again with its tag. The tag is of the body, so an
  answer that names the time changes with it: the guide asked without
  `from` takes `from` as now and has a new tag every second - a client that
  wants its `304`s sends `from` and `to` itself, rounded (to the half hour,
  say). The same `/guide` question with both gives the same bytes until the
  guide's copy on disk, its texts or the lineup change, and its `304` is
  decided from those before the body is made (not for a kids device).
- **gzip.** A list's or the guide's answer of 1 KB or more is sent with
  `Content-Encoding: gzip` when the request's `Accept-Encoding` takes it,
  on both listeners, with `Vary: Accept-Encoding`; the tag is the
  uncompressed body's either way. Only answers that hold no secret are
  compressed - categories, channels, the guide, films' and series' lists -
  never `info`, a pairing or a session, so the size of a compressed answer
  can never tell anything of a secret beside text a request put in it.
- **A logo** (`GET /api/v1/logos/<id>`, or `HEAD` for its head alone) is
  `image/png` with `Cache-Control: private, max-age=86400` and a strong
  `ETag` of its bytes by the rule above (the first 32 hex digits of their
  SHA-256, quoted); `If-None-Match` holding it answers `304` with the same
  headers and no body. Its address names its picture - the id is 20 hex
  digits of an HMAC of the source, the channel and the provider's logo
  address, keyed from the server's own key, so a new logo address is a new
  id and a server made again has new ids. A client keeps a logo a day and
  asks again after that with its tag - the picture unchanged, a `304`; the
  server fetches its own copy again once it is seven days old, and a
  provider's new picture at the same address is a new tag.
- **Connections.** HTTP/1.1, kept alive between requests unless either
  side says `Connection: close`. A connection is **idle** while it waits
  for the next request: after `IDLE_S` (30 s) of that the server closes it
  - nothing is lost, the client opens another. Within a request, each read
  or write may wait `ANSWER_S` (60 s); the TLS handshake has 10 s; at most
  256 connections at once, 64 from one address. Two answers end their
  connection with themselves, saying `Connection: close`, and run as long
  as they are read: a session's stream (9.1) and the events (11.2) - each
  on a connection of its own that a client never shares with other
  requests. Neither has a `Content-Length`: the end of the connection is
  the end of the body.

### 8.2 The gate, in this order

1. The address: `home_gate.at_home`, or one of Nerd's other networks (a
   VPN's); else the connection is closed without a word.
2. `Forwarded`, `X-Forwarded-For` or `X-Real-IP` in the request: `403
   proxied`. A reverse proxy in front would make the internet look like the
   home network; the API takes none (open question 13).
3. The `Host`: none, an address or a home name (`home_gate.host_ok`); else
   `421 misdirected` - before anything is counted.
4. A web page's request (`home_gate.cross_site`): `403 cross_site` - before
   anything is counted. (The web player's own page, same-origin, passes.)
5. Shut out, or over budget (per address, and every address together):
   `429` with `Retry-After`. A logo (`/api/v1/logos/<id>`) draws on a
   budget of its own - 50 a second and 400 at once per address - so an
   app that opens a list of a few hundred channels gets every logo; it is
   kept a day with a strong ETag, so the next start asks with
   `If-None-Match`. A logo the server does not have yet is answered
   `503 busy` with `Retry-After` within a second or so and fetched
   meanwhile: ask again. From the internet (remote-access.md) every budget is
   the internet's own, lower.
6. The token: none or unknown, `401` with `WWW-Authenticate: Bearer`, the
   wrong try counted (never this computer's); a scope the device lacks,
   `403 scope`.
7. A device's own budget: 40 requests a second, 400 at once - logos not counted, nor
   what is watched (`sessions`, `library/play`), which has a budget of its own per
   address: 20 a second, 120 at once.

### 8.3 Errors

```json
{"error": {"code": "connection_limit",
           "message": "Every connection of this account is in use.",
           "retry_after": 10,
           "holders": [{"device": "Living room TV", "channel": "Channel One HD", "since": 1767225000}]}}
```

`message` is English for logs and scripts; an app shows its own words for
`code`.

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | a body or query that does not read |
| 401 | `unauthorized`, `pair_refused` | no token or an unknown one; a pairing proof that did not check out |
| 403 | `scope`, `cross_site`, `proxied`, `kids` | the device may not; a web page; through a proxy; not for a kids device |
| 404 | `not_found` | no such thing (or not this device's to see) |
| 405 | `method` | |
| 409 | `connection_limit`, `conflict`, `busy_tuner`, `devices_full` | the account is full; the thing changed meanwhile; a box's tuners are all taken; pairing while the server keeps as many devices as it may (the code is not used up) |
| 410 | `cursor_expired`, `pairing_expired` | |
| 413 | `too_large` | |
| 415 | `media_type` | |
| 421 | `misdirected` | a Host that is no name of the home |
| 422 | `invalid` | a value out of range, with `field` |
| 429 | `too_many` | with `Retry-After` |
| 503 | `no_data`, `starting`, `unavailable` | the provider sent nothing; the server is starting; the app is busy |
| 404 | `recording_gone` | the recording is not there, or not this device's to see (10.2) |
| 404, 503 | `no_thumbnail`, `thumbnail_later` | no picture of a recording, or not made yet: `Retry-After` (10.2) |
| 403 | `home_only` | pairing asked for from outside the home network |
| 403 | `outside` | a cast or a multicast asked for from away |
| 409 | `superseded` | a newer request of the same session took this one's place |
| 409 | `no_profile` | the device has not chosen who watches (9.6) |
| 507 | `disk_full` | less than the recordings' floor (1 GiB) free, or no room to convert a file |

### 8.4 Resources

Each with the least scope it needs.

**Server**

| Request | Scope | Answer |
|---|---|---|
| `GET /api/v1/info` | none | `{"server": {"id", "name"}, "api": ["v1"], "pairing": {"code": true, "request": false}}` |
| `GET /api/v1/info` with a token | `watch` | the same, and `version`, `kind` (`window`, `headless`), `capabilities` (`recordings`, `recordings_play` and `recordings_thumbnails` named to a device that may see the recordings, `rules` and `events` to one with `record`, `recordings_hide` to an `admin`), `device` (this device's record without its token hash), `remote` for a device that finds the server from away - `on`, its `find` secret, the hidden `name` it asks for in TLS from outside, `t`, `addresses` - `home`, `ipv6` while on, and `ipv4` - the router's outside address and the port it forwards, only where that address is on the internet, while the router was asked; and the address dopeiptv.org's `whoami` sees this network come from, at the same port, where the router names none or another and the network is not behind carrier NAT. The same list, sealed for the device alone, at its slot on the meeting point (`core/meet.py`: its slot and seal key from `find`, the plain text `{"v": 1, "t", "addresses"}`, a blob newer than `t` taken; `docs/design/remote-access.md`, sections 5 and 12) |

```json
{"server": {"id": "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", "name": "dopeIPTV on nas",
            "version": "1.8.0", "kind": "headless"},
 "api": ["v1"],
 "capabilities": ["watch", "recordings", "rules", "events", "metrics", "xtream"],
 "device": {"id": "d_7f3a9c2e1b4d5a60", "name": "MacBook", "kind": "desktop",
            "scopes": ["admin"], "kids": false}}
```

The server's `name` - here, in a pairing's answer (7.2), in the status
(11.1), discover.json's FriendlyName and device.xml's friendlyName, the UDP
answer and the DNS-SD instance (7.6) - is the one its admin gives it on the
server's page in a browser (`nerd_server_name`: at most 40 characters of
plain text, "dopeIPTV" when none is given; never the computer's name). It
is in force at once, with no restart; no paired device renames it (it is
read-only in 8.5's settings), and a paired device learns a new one at its
next `info` (the desktop: `core/server_link.learn`).

**Pairing and devices**

| Request | Scope | Answer |
|---|---|---|
| `POST /api/v1/pairings` `{"scopes": ["watch", "control"?, "recordings"?], "kids": false, "away"?: false}` | `admin` | `201 {"code": "K7PQM-2XDH9", "expires": 1767226200, "away": false, "qr": "dopeiptv-server:…"}`; one of watch, record, admin, and `control` beside it to change this computer's channel (9.4; never a kids device's) and `recordings` to see them (6.3); `"away": true` (only from `dopeiptvctl` on the server's computer, else `422`) turns reaching from away on once the device pairs |
| `DELETE /api/v1/pairings` | `admin` | `204`: the live code ended |
| `POST /api/v1/pair` | none (the proof) | 7.2 |
| `POST /api/v1/pair/requests`, `…/<id>/reveal`, `GET …/<id>` | none | 7.4 |
| `GET /api/v1/pair/requests` | `admin` | the waiting requests with their six digits |
| `POST /api/v1/pair/requests/<id>` `{"approve": true, "scopes": […], "kids": false}` | `admin` | `200` |
| `GET /api/v1/devices` | `admin` | a page of devices (6.1, without `token_sha256`) |
| `DELETE /api/v1/devices/<id>` | `admin` (or the device itself) | `204`: revoked |
| `PATCH /api/v1/devices/<id>` `{"record": true}` | `admin` | `200` the device: whether it may schedule recordings on the server (6.3) |
| `PATCH /api/v1/devices/<id>` `{"recordings": true}` | `admin` | `200` the device: whether it may see and play the recordings (6.3) |
| `PATCH /api/v1/devices/<id>` `{"download": true}` | `admin` | `200` the device: whether its app offers to keep files (6.3) |
| `PATCH /api/v1/devices/<id>` `{"control": true}` | `admin` | `200` the device: whether it may control what the server's window plays (9.4); `422` for a kids device or a login |
| `GET /api/v1/devices/self` | any | this device |
| `POST /api/v1/devices/self/token` | any | `{"token": "dpt1_…"}`: the old one stops |

**What is served**

| Request | Scope | Answer |
|---|---|---|
| `GET /api/v1/sources` | `watch` | the served sources: `id`, `name`, `kind`, `limit`, `in_use`, `account` when others share it (11.1), whether their `films` and `series` are listed (9.5) - never an address, a login or an option |
| `POST /api/v1/sources/match` | `watch` | Given an `account` tag, return `known` (served source IDs with identifiable accounts) and `matches` (the subset on this account). See 9.2. |
| `GET /api/v1/categories?source=` | `watch` | `{"items": [{"id", "name"}]}` |
| `GET /api/v1/channels?source=&category=` | `watch` | a page of channels (below) |
| `GET /api/v1/guide?source=&streams=&from=&to=&limit=&cursor=&desc=` | `watch` | programmes, at most 100 channels and 24 hours a request (`streams=` below); `desc=0` leaves the descriptions out |
| `GET /api/v1/guide/now?source=&limit=&cursor=` | `watch` | each channel's programme on now and the next - `title`, `start`, `stop`, null for none - up to 500 channels a page, in the lineup's order |
| `GET /api/v1/logos/<id>` (`HEAD` too) | `watch` | a channel's logo from the server's picture cache, `image/png` kept a day (8.1); `503` with `Retry-After` while the server's fetches are all busy |
| `GET /api/v1/films…`, `GET /api/v1/series…`, `GET /api/v1/posters/…` | `watch` | films and series, their details and pictures (9.5) |
| `GET /api/v1/viewers`, `PUT /api/v1/viewer`, `DELETE /api/v1/viewer` | `watch` | who the device watches as: the household's profiles, and the one it chose (9.6) |
| `GET /api/v1/continue?source=`, `DELETE /api/v1/continue/<source>/film/<id>`, `…/episode/<id>` | `watch` | the films and episodes under way for the profile the device watches as (9.6) |
| `GET /api/v1/library…` | `watch` | the films, series and other videos of the folders this computer shares, their pictures and files, and a file played as HLS where the device needs it (19) |
| `GET /api/v1/virtual` | adult `watch` | shared virtual channels and the next programmes on each (19.7) |
| `GET /api/v1/virtual/<id>/<start_ms>` (`HEAD` too) | adult `watch` | the video currently on that channel, with `Range` (19.7) |

```json
{"items": [{"source": "a1b2c3d4", "stream": "12345", "number": "101",
            "name": "Channel One HD", "category": "7", "guide_id": "one.example",
            "logo": "/api/v1/logos/9f2c41d0a7e35b8c164d", "archive": false}],
 "next": "eyJ2IjozLCJvIjoxMDB9", "total": 812}
```

```json
{"items": [{"source": "a1b2c3d4", "stream": "12345", "pending": false,
            "programmes": [{"start": 1767225600, "stop": 1767229200,
                            "title": "News at Nine", "desc": "…"}]}],
 "next": null, "total": 1, "pending": false}
```

**`streams=`** names the channels whose programmes are asked, each by the
`stream` it has in `GET /api/v1/channels` - the ids as they are, joined by
commas (`streams=12345,12346`); never another separator, never the field
again (`streams=1&streams=2` reads `1` alone). An id is 1-64 characters of
`0-9 A-Z a-z . _ : -` - nothing in it needs percent-encoding, and a comma
sent as `%2C` reads the same. At most 100 ids, the query as sent at most
2048 characters (`414` past it), so ids longer than about 19 characters fit
fewer - asked in turns; anything else is `422 invalid` with `field`.
Without `streams`, every channel of the source the device may watch, a page
at a time (`limit` 1-100, `cursor`). An id the device's lineup does not
have is passed over without an error; the answer is in the lineup's order,
each channel once, whatever the order asked. `from` and `to` are whole
seconds: `from` is now and `to` six hours after `from` when not given, `to`
after `from` and at most 24 hours on. A channel's programmes are those that
end after `from` and begin before `to`, at most 200 each. `"pending":
true` - on a channel, and on the answer when any is - the server is still
writing down its guide's texts from its copy on disk: asked again in a few
seconds - such an answer says when in `Retry-After` (5). (No copy of the guide at
all: no programmes, not pending.) The server keeps its guide's texts for
the real time - from the half day (UTC) before the one now to 84 hours
on, written again half a day later (`services/server_xtream.texts_window`)
-, so every half day from the one before now to the one that holds now +
48 hours is answered (never less than 60 hours on), whatever moment is
asked; one
past it answers what there is, often nothing, and is never `pending` for
ever. After a cold start the texts are written from the copy once: a
second for a guide of 20 MB, up to a minute for a large one on a NAS.

**`GET /api/v1/guide/now`** answers each channel's programme on now and the
next from the same texts, `{"items": [{"source", "stream", "pending",
"now": {"title", "start", "stop"} | null, "next": … | null}], "next",
"total", "pending"}` - a page of `limit` channels (1-500, 100 when not
given, `cursor` for the next); its tag changes as a programme ends.

The lineup is the one the tuner serves (2.2): the same rules for hidden,
locked and adult categories, the person's own channel numbers first. A
**logo** is fetched by the server, through its guarded request path over
the source's own route (`services/server_lineup.fetch`), and served from
its cache as PNG: a client never contacts a logo's host. The source's own
headers go with a logo only on the source's own scheme, host and port; a
logo with a login in its address is never fetched for a client and its
`logo` is `null`; a source's logos are judged by where it is, as the
window judges its pictures (a playlist file on this computer is no
internet source; one whose options let its list name the home network
may); at most four logos are fetched at once, and one that waited its 10
s for its turn answers `503` with `Retry-After`, never a 404 - many asking
for one logo at once fetch it once; and the cache drops a logo once no
channel of a lineup names it and it is a day old - a lineup built while a
served source was left out of it drops nothing -, at most 20 000 entries
looked at. (`logo` is `null` when there is none.)

**Watching** (section 9)

| Request | Scope | Answer |
|---|---|---|
| `POST /api/v1/sessions` `{"source", "stream", "private": false, "replaces"?, "cast"?}` | `watch` | `201` a session (with `"cast"` its `cast_url` too, 9.7; `"replaced"` the session it took the place of - the one `replaces` named, or the device's own that nobody read, 9.1); `200` the session `replaces` names when it plays that very channel already (no `stream_key`); or `403 outside` (a channel the source lists as a multicast group, asked from away or through WireGuard: such a channel is watched on the home network alone), `409 connection_limit`, `409 busy_tuner`, `409 private_unavailable`, `409 too_many_sessions`, `409 superseded` (the same device asked for another channel in the same place before this one was answered: nothing to retry or to show, the newer request has the connection), `503 no_data` (with `ended`, the session it was to replace, when that could not be opened again), `503 unavailable` (the server stopping, its VPN guard) |
| `POST /api/v1/sessions` `{"source", "direct": true, "private"?, "title"?, "external"?, "if_room"?}` | `watch` | `201` a direct hold (9.3), replacing the device's older one of its kind and source - its own player's, or with `"external": true` an external player's beside it (a device paired as the desktop app alone, else `422`); `409 too_many_sessions` past the device's sessions and holds, or the server's - a hold replacing the device's own of its kind and source is no new hold for either. With `"if_room": true` it is held only if the account and the server's tuners have room for it, counted under the same lock that counts every connection - the hold it replaces counted as its own, not one more: else `409 connection_limit` with the holders, as a session's (9.2), and nothing held; `503 unavailable` with `Retry-After` while the connections cannot be counted. Without it, never refused for want of room (the device asked its person first) |
| `POST /api/v1/sessions/join` `{"source", "stream", "follow", "private"?, "replaces"?, "attempt"?}` | adult `watch` | Only an existing live broadcast (9.2). Same session response, refuses a stale or private target. |
| `GET /api/v1/sessions` | `watch` (its own) / `admin` (all) | `200 {"items": [...]}`, each as `GET /api/v1/sessions/<id>` gives it without `stream_key`: a device without `admin` gets its own alone; one with `admin` every device's, another device's with its `device` (its name) - and a private one of another device only `session`, `direct`, `private`, `expires_idle`, `cast`/`external` where so, and `device`. A client that tidies up after itself ends only the items without `device`: the others play for someone else |
| `GET /api/v1/sessions/<id>` | the session's device / `admin` | the session, with `shared` - whether another device watches its channel too - and what it plays: `channel` (`name`, `number`, `logo` - none for a logo the server cannot serve), `now` and `next` (`title`, `start`, `stop`; from the guide's copy on disk, absent while it has none), and `host` - whether the hosting window plays that channel too; renews a direct hold |
| `GET /api/v1/host` | `watch` | what the server's own window plays, as the device's lineup names it (9.4) |
| `POST /api/v1/host/play` | `control` | Source and channel, film or series + episode IDs (9.4). `200` as `GET host`, `409 question`, `conflict`, `refused`, `other_source` or `no_window`. |
| `POST /api/v1/host/stop` | `control` | `200` as `GET host`; `409 no_window` |
| `POST /api/v1/host/seek` | `control` | `{"id": "m_…", "position": seconds}` (9.4). `200` as `GET host`; `409 conflict` or `no_window`. |
| `GET /api/v1/sessions/<id>/stream.ts?from=` | the session's device, or `?key=` while that device is paired | `video/mp2t` - plain, no `Content-Length`, `Connection: close`, read until the server closes; `Range` not taken (live) - `X-Stream-Offset` says where in the session's stream it begins, `?from=` goes on from a byte the client had (`X-Stream-Resumed: exact`, else `live`; 9.1); a wrong key for a session there 401 (a wrong try), a session gone 404 (never counted) |
| `DELETE /api/v1/sessions/<id>` `?at_once=1`? | the session's device / `admin` | `204`; with `at_once` from the session's own device its channel is let go now, not after the grace, when nobody else watches it - from away too (a device's own route) |
| `POST /api/v1/sessions` `{"source", "film"}` or `{"source", "series", "episode"}`, `GET /api/v1/sessions/<id>/file` | `watch` | a film or an episode through the server (9.5) |
| `PUT /api/v1/sessions/<id>/position` `{"position", "length"}` | the session's device | `200 {"kept": true}`: where its film or episode is, kept for the profile it watches as (9.6) |

**What a client takes in its stride** - none of it an error to give up on:

- `logo` is `null`: the channel has none, or its address holds a login,
  which the server never fetches for a client.
- `GET /api/v1/logos/<id>` answers `503` with `Retry-After` while the
  server's logo fetches are all busy, or the logo's own host did not answer
  just now: asked again after that many seconds. One that keeps failing
  becomes a `404`. A poster is answered the same way.
- A change of channel (`replaces`) refused - any `409` or `503` - leaves
  the old session playing. Only where its channel had to go first and could
  not be had back does the refusal carry `"ended": "<session>"` in its
  `error`: that session is gone and its stream ends - the client stops it
  as its own Stop does, rather than waiting for the stream to dry up.
- **Several changes of channel in a row.** Where `capabilities` names
  `channel_supersede`, a client need not wait for one change to be answered
  before it asks for the next: it sends each `POST` with the same `replaces`
  - the session it holds -, the newest wins, and one still opening is
  answered `409 superseded` (nothing to show, nothing to retry). Without the
  name, one change at a time: the next is sent once the last was answered.
  A live `POST` is answered once the channel's first bytes are here, 25 s at
  the most; a client waits longer than that before it gives up. `replaces`
  names a session of the same kind alone.
- A `DELETE` whose answer never came is sent again: ending a session that is
  gone already is a `404`, which is done. A session whose `DELETE` was not
  confirmed never keeps a client from starting something else.
- `409 connection_limit` whose `message` says the server's own tuners are
  full (not the account's connections) lists every source's holders: a
  holder's `source` need not be the source asked for.
- `in_use` - `GET sources`, `GET status`, the `tuners.changed` event -
  counts the server's own connections too (its recordings, the hosting
  window's player and casts, a `--server` recording over a connection of
  its own) beside the devices' sessions and direct holds: it is never the
  number of sessions, and it may be at the limit with no device watching.

**Recordings** (section 10)

| Request | Scope | Answer |
|---|---|---|
| `GET /api/v1/recordings?folder=` | `recordings` | a page of recordings, each with `hidden` for an `admin` alone |
| `GET /api/v1/recordings/<id>/file` | `recordings` | the file, with `Range`, `ETag` and `If-Range` (19.8) |
| `GET /api/v1/recordings/<id>/subtitles`, `…/subtitles/sN.vtt` | `recordings` | the subtitle files beside it, without a play (19.8) |
| `GET /api/v1/recordings/<id>/thumbnail` | `recordings` | a JPEG frame (10.2) |
| `PATCH /api/v1/recordings/<id>` `{"hidden": true}` | `admin` | `200` the recording: hidden from every device but an admin's, or shown again (10.2) |
| `DELETE /api/v1/recordings/<id>` | `admin` | `204` |
| `GET /api/v1/jobs` | `recordings` | what records, waits and is to come |
| `POST /api/v1/jobs` | `record` | `201` a job |
| `PATCH /api/v1/jobs/<id>` `{"start", "stop"}` | `record` | a scheduled job's times |
| `DELETE /api/v1/jobs/<id>` | `record` | cancelled, or a running one stopped |
| `GET /api/v1/rules?source=` | `recordings` | the series rules |
| `POST /api/v1/rules` | `record` | `201` a rule |
| `DELETE /api/v1/rules/<id>` | `record` | `204` |

**The server**

| Request | Scope | Answer |
|---|---|---|
| `GET /api/v1/status` | `watch` | 11.1 |
| `GET /api/v1/events` | `record` | 11.2 |
| `GET /api/v1/settings` | `admin` | 8.5 |
| `PATCH /api/v1/settings` | `admin` | the settings as stored |
| `POST /api/v1/sync/join` `{"code": "…"}` | `admin` | the server joins the household's sync (13.1) |
| `GET /metrics` (on both ports) | `metrics` | 11.3 |

### 8.5 Settings

```json
{"name": "dopeIPTV on nas", "port": 3675, "api_port": 3676,
 "tuners": 0, "auto_tuners": 2, "adult": false,
 "open": "off", "open_hosts": [],
 "sources": [{"id": "a1b2c3d4", "name": "Example", "kind": "xtream",
              "served": true, "categories": null}],
 "metrics": false, "xtream": false, "web": false,
 "vpn_networks": ["100.64.0.0/10"]}
```

`PATCH` takes the same fields, each checked as the page's `changes_from_page`
checks today (a port 1024-65535, tuners 0-64, sources this server has, at
most 32 open hosts, home addresses only). `open` other than `off` and
`adult` on are said back in plain words in the answer's `warnings`, as the
page says them (`home_server.exposure`).

## 9. Watching through the server

*Proposed.*

### 9.1 A session

```
POST /api/v1/sessions {"source": "a1b2c3d4", "stream": "12345", "private": false}

201 {"session": "s_c41e8a0b9d", "shared": true, "viewers": 2,
     "stream_url": "https://192.168.1.20:3676/api/v1/sessions/s_c41e8a0b9d/stream.ts",
     "stream_key": "Yk3…22 characters…", "expires_idle": 30}
```

- The session joins the restream's channel (2.3): **devices on the same
  channel share its one connection** - the desktop as well as the TVs.
- The stream is MPEG-TS over the same pinned TLS. A player that can send
  the device's `Authorization` header uses it; one that cannot gets the
  stream with `?key=<stream_key>` - 128 bits, good for this session alone
  while its device is paired, dead when it ends; kept only as its hash and
  never logged, so never handed to the log's mask either. An Apple player
  that cannot pin a certificate reads it through the app's own loopback
  relay - with the device's token, so the desktop keeps no stream key.
- The channel a session plays asked for again (`replaces` naming it)
  answers `200` with that very session and no `stream_key`: nothing is
  opened or ended.
- A change refused leaves the old session playing: back on its channel -
  on the same channel opened again meanwhile by another device, or on the
  hosting window's own read of it, without room counted; else where the
  account has room, a box's tuners asked again first. Only where none of
  those can be had (no room, its connections not counted) does it end, and
  the refusal names it (`"ended"`, 8.4).
- A session ends with `DELETE`, when its stream has had no reader for 30
  seconds, or with its device's revocation - one revoked while its `POST`
  was on its way keeps none (`401`). **No reader** means no `GET
  .../stream.ts` reading it: the 30 seconds (`SESSION_IDLE_S`, said as the
  session's `expires_idle`) count from the session's start until its first
  read, and from the end of each read until the next - however long a read
  lasts, the session lives while it is read. A newer read of the same
  session takes the older one's place (a client reconnecting after a drop
  needs no `DELETE` first) once it has sent for 5 s (`OVERLAP_S`) - the
  older one ends then, or when its client closes it; one older than the
  read before ends at once. Both are one viewer and one connection. The
  server looks at its sessions once a second.
- **Going on after a drop** (another network, say): every read answers
  `X-Stream-Offset: <n>`, the byte of the session's own stream it begins
  at - a client counts what it receives, its position `n` + those bytes.
  `stream.ts?from=<position>` goes on from that very byte: the server keeps,
  per session, which segment of the rewind buffer and which byte in it each
  part of the stream came from, for as long as the buffer holds it, so what
  the client had and what comes join with no gap and nothing twice, mid TS
  packet too - `X-Stream-Resumed: exact`, `X-Stream-Offset` the `from`
  asked. A position the buffer no longer has, one never reached, or one
  more than 20 s behind live (`LAG_MAX`) goes on from live -
  `X-Stream-Resumed: live`, `X-Stream-Offset` the new position (a TS
  packet starts there). `from` is a whole number of at most 2^53, else
  `422` (field `from`); `?key=` takes it too.
  A write the reader does not take for 30 s ends that read. A **direct
  hold** (9.3) has no stream: it lasts `DIRECT_IDLE_S` (120 s, its
  `expires_idle`) from its start or from the last `GET
  /api/v1/sessions/<id>` by its own device, which renews it - a client
  renews well within that (every 30-60 s). `DELETE ...?at_once=1` from its own
  device - handing the stream to a connection of its own (a cast, another
  player, a recording) - lets its channel go at once instead of after the
  grace, never while another device or the hosting window watches it.
- Several sessions per device (picture in picture, multiview): at most the
  server's tuners - a slot taken before the channel is asked for, so two
  requests at once never pass it - with its direct holds (9.3) at most the
  server's tuners and `HOLD_KINDS` (2) in all; `SESSIONS_MAX` (256) for the
  whole server.
- **A device's own session nobody reads gives way to its new one.** An app
  swiped away or crashed cannot end its session, which would count until
  `SESSION_IDLE_S` is out - on one tuner, its next `POST` a `409
  too_many_sessions`. So where the device holds as many sessions as it
  may, a new live session (no `replaces`, no `follow`) takes the place of
  its own channel session that no `stream.ts` reads now - the one read
  least lately - as `replaces` naming it would: `201`, a new session with
  a key of its own (the device that left it knows neither), `"replaced"`
  naming the old one, on the channel's one connection when it is the same
  channel; refused, the old one plays on as after any refused change.
  Never a cast (a TV paused), a direct hold, a film's or an episode's
  session (a player reads a file in parts), nor one the hosting window
  reads with it (9.4). The same holds where the *account* has one
  connection though the server has more tuners (other sources): there one
  device plays one channel. A new channel `POST` of a device wins over its
  own still opening - whatever either names in `replaces`, or nothing -
  which is answered `409 superseded`, and the device's other unread
  sessions on that account end, so an answer that was lost (a phone going
  from 5G to Wi-Fi) never keeps it out of its own connection. On an account
  with more, only one unread for 3 s (`UNREAD_LEAST_S`) gives way: a
  picture just opened is about to be read. Another device's session never
  does. A read whose client went is seen as ended once a
  write to it fails - on a live channel within a second or so.

### 9.2 When the account is full

While the desktop video area is visible and idle, an adult client reads
`GET /api/v1/host?activity=1` once a second. This adds the same filtered
`channels` array as status, without querying recordings or disk usage. Older
servers can return the host alone. The client then fetches status separately
and merges the two by source and stream. The host can supply `now.title`
before its buffer is shareable. Browsing opens no viewing session.

An empty successful reply shows the connected server in the idle desktop
player. Only a window with an explicit null `playing` allows a controller to
offer the current local session to the server. The server checks its actual
state again under the command lock before taking the stream.

The desktop compares a separately added live source over the pinned link.
`POST /api/v1/sources/match` accepts a JSON object with `account` equal to
the lowercase hex HMAC-SHA256 of `dopeiptv/live-account/v1`, one zero byte
and the UTF-8 output of `connections.account_of`, keyed by the device token.
An account without a provider and username or portal MAC has no tag.
The response contains only source IDs. A match grants no playback or control
rights. The desktop checks again when the active account changes and after
one minute. Older servers without this endpoint retain their previous
source matching behaviour.

An explicit Join uses `POST /api/v1/sessions/join` even with a free tuner.
An older server rejects this route. Never retry a join as an ordinary open.
The value of `follow` is the broadcast identifier from status, `host` for the
hosting window's shared live channel, or `live` for a channel without a leader.
The server checks the device's lineup and rechecks the broadcast under the
restream lock. This operation cannot open a new provider stream.

A desktop can send a random 32-character lowercase hexadecimal `attempt`.
If the reply is lost, it retries once with the same body. A matching active
session of that device returns 200 with no stream key, even if the previous
session has already ended. A different request with the same active ID or
one still being processed returns 409. A `no_data` reply on a host join
allows one more attempt if the host still shares that exact channel.
A lost reply to a channel change is resolved by reading the host, without
repeating the control command.

On a single tuner the server discards a device's retired viewers before
counting its sessions. A client using the ordinary sessions route to rejoin
the same public channel on the hosting computer can recover its own session
without another stream key. When the client's previous shared session is
still live on another channel, `connection_limit` lets the client close that
session and try again. A new request never evicts a different viewer.

The first device's identifier survives a channel replacement on the same
source. If all other viewers explicitly follow it, the old connection can
give way before the next opens. A refused change restores those viewers
when the old channel can be reopened. An independent viewer keeps its
channel. A following desktop checks status (or the hosting window) once
a second and joins the changed channel only after local profile and
source checks. Stopping on the client cancels following. A remote Stop
leaves a client that joined the host waiting for the host's next play.

The server knows every connection it holds and what each paired device told
it (9.3). A session that would need one more answers:

```json
409 {"error": {"code": "connection_limit",
               "message": "Every connection of this account is in use.",
               "holders": [{"device": "the server", "recording": "News at Nine"},
                            {"device": "Living room TV", "channel": "Channel One HD",
                             "source": "a1b2c3d4", "stream": "12345",
                             "sessions": ["s_c41e8a0b9d4f7a21e3b6"]}]}}
```

That is what `admin` hears. The holders go by scope: the server's own
connections (its recordings, the hosting window's player and casts) are
`{"device": "the server"}`, with what it records only to a device with
`record`; every other connection is `{"taken": true}` to a device without
`admin`, and to `admin` the device's name with the channel's source and
stream to join and the sessions to stop, a direct hold's title, or
`{"device": "…", "private": true}`. A live channel watched - the hosting
window's player, or another device's session - also carries its `channel`
with its `source` and `stream` to every device of the household, so it can
offer "Watch that channel instead": a kids device only for a channel of its
own lineup, never for one watched privately (that one stays bare). When the server's own tuners are full
rather than the account, the message says so and the holders are every
source's - a client shows them whatever their source. The `in_use` a
client weighs against `limit` takes the server's own connections in (8.4). A box whose tuner would cut off a recording or its TV answers
`409 busy_tuner` - its words name no recording to a device without
`record`. A server that is stopping answers `503 unavailable` with
`Retry-After`.

- **A channel nobody watches gives way at once**, as today; nobody is asked.
- **A channel a device watches is never stopped** by another device's
  request. The app shows who holds the connections in plain words; the
  person can ask that person, choose one of those channels instead (joining
  costs nothing), or - with `admin` - stop that session
  (`DELETE /api/v1/sessions/<id>`), asked first in the app.
- **A recording is never stopped** for watching; it waits for room as
  today, and a device watching is never stopped for it.
- **The window that hosts the server** keeps today's rule for its own
  player (2.3: it may take a watched channel's connection); a paired
  desktop that is not the host is a device like the others (open question
  5).
- A private playback is listed to `admin` as `{"device": "…", "private":
  true}` - who, never what - and as `{"taken": true}` to everyone else; a
  device without `admin` never counts another's private viewer among a
  channel's `viewers` either.
- Unknown limit (the provider says none, the person set none): one
  connection is assumed, as today.

### 9.3 The desktop's own connections

A paired desktop, for a source the server serves:

1. **Plays live channels through the server** by default (open question
   14): its player - and its rewind buffer, which reads the server's
   stream - takes no connection of its own, and shares one with every
   device on that channel.
2. **Counts the server's connections** in its own count
   (`core/connections.py`): `GET /api/v1/status` gives each source's
   `in_use` and `limit`, so a film, a catch-up programme or anything the
   desktop opens directly is asked about first when the account is full.
3. **Tells the server what it opens directly** (`POST /api/v1/sessions`
   with `"direct": true`: no stream, a hold on the count until `DELETE`),
   so other devices are told who holds the connection - one hold for its
   own player and, with `"external": true`, one for an external player
   beside it, each the connection it is, per source: a hold for one source
   never replaces the desktop's hold for another. With `"if_room": true`
   the hold is the question itself: held only with room, decided by the
   server under the lock that counts every connection, so a device that
   opens a channel between the desktop's counts and its hold is never
   unseen (`409 connection_limit` with the holders: ask the person, as a
   full account is asked about). A phone or a TV that plays something
   directly can ask it the same way. The desktop app does not ask it yet - it
   decides from the counts and the word on who else watches (below, and
   step 4's honest limit in 17); moving it to this ask is the next step. The external hold is the desktop
   app's alone: a TV or a phone plays everything in its own player, so a
   second hold of theirs could only count one connection twice - and would
   give a flood of holds a way round the per-device cap. **A device that is
   not the desktop app holds one hold in all, whatever its source (a new one
   replaces it); the desktop's are held on any source the server serves, as
   `/api/v1/sources` lists them - a kids desktop's too: its hold only tells
   what it plays from its own login, so one refused would leave that
   connection uncounted -, never more on one source
   than that source's limit - the next is refused, `409 too_many_sessions` -,
   and a renewal of a hold whose source is no longer served ends it.**
4. **When the server does not answer**, says so, and plays directly only
   after asking when the limit is full or unknown. A server that answers
   it is busy (`503 unavailable`: its connections could not be counted,
   starting, too many asks) is up and its account being taken: counts held
   are no room then - asked, never played on them.
5. **With Watch through the server off**, its live channels play here
   directly too - and 2 to 4 hold all the same for a paired desktop,
   whatever the switch: it still asks the server's counts, may ask before
   one connection too many, and tells the server what it plays directly.
   That is intended (the account's connections are the household's); the
   switch's hint says it in so many words.

### 9.4 The server's own window: seen, followed, taken over

Where dopeIPTV's window runs the server, every device of the household can
see what that window plays and join it, and a device with `control` can
select a channel, film or episode in its active source. `dopeiptv --server` has no
window: `window` is false and nothing can be changed.

#### Ordinary Play on a paired client

Use the same decision for TV, films and episodes on a matched provider
account, before or after Join, regardless of available slots. For a
non-private selection with watch-through-server enabled, read fresh
`GET /api/v1/host?activity=1` or the current window snapshot first.
The host is the window's `playing` or `media` field. Other entries in
`channels` can be relay viewers, including this client.

1. If the selection is already playing, join it. Keep an existing join
   and its position. Hide Join while watching it, including on refresh.
2. With `control` or `admin`, start a confirmed idle window with
   `POST /api/v1/host/play?if_idle=1`. Switch an active window on this
   account using `?if_version=N` and the target IDs below. A different
   login, personal files and music are independent.
3. Wait for the selected channel to be shared or the selected film or
   episode to have its buffer ID. Join live with `follow: "host"`
   or read the existing movie buffer. Other followers re-read on
   changes, including across media types. After a lost command reply
   re-read the window. Never replay the command or open an independent
   provider stream to recover a missing reply.
4. Reserve a separate session for an explicit **Watch only here**, or
   where there is no applicable window to control. A fresh local play
   when no route connects is distinct from losing an active session.
   Never interpret a permission error, busy response or stale version
   as an offline server.

   A window that refuses an idle start is no window to control for that
   selection: `409 conflict` on `?if_idle=1` - it plays what this device
   is told nothing of (its own file, music, a private title) - or `409
   other_source` - its lists show another source. Read the window again
   once and follow or change what it shows now; else play the selection
   as a separate session, and say nothing of the refusal. Do not ask it
   again for each selection while its `version` stays the same (the
   desktop: two minutes at the most).

**A client that keeps the picture to itself** (the Apple apps): an ordinary
Play is played on the device, through a session of its own, and leaves the
server's window alone. It opens the session at once, with no question first.
Where the window has the account's only connection the server says so
(`409 host_playing`), and the client asks its person once: watch along (join,
`follow: "host"`), and with `control` also **Play on the server** - the
window changed to what was picked (`POST
/api/v1/host/play?if_version=N`) and followed - or stop it on the computer
(`POST /api/v1/host/stop?if_version=N`), then the channel picked here.

Such a client has a setting at the home server, off from the start, for a
device with `control`: what is picked on this device plays on the server
too. With it on, an ordinary Play is the numbered rules above - an idle
window started with `?if_idle=1`, an active one changed, no question, the
window followed, a refusal as in rule 4. The desktop has no such setting: a
computer with `control` that watches through the server plays that way
always, and its question after **Watch only here** has the same third
answer. Both hold however a channel is picked: a list, the guide, a search,
its number.

What is started is what an open window plays: minimised or behind other
windows it takes the command. dopeIPTV has no tray: closing its window ends
it, or leaves `dopeiptv --server` or the standby server, which have no
player - `window: false`, and `409 no_window` for a play.

The stop is never remembered: somebody who starts the window again is asked
about again. A later change goes by the source and the content the window
plays, never by its `version` alone, which grows with `shared` and `paused`
too: a change of `version` is no reason to give up a change of channel.

A follower says a change it did not ask for: the server's name and what
it plays now, briefly over the picture (the desktop: where a typed
channel number shows, in full screen too). The same film or episode in
another provider buffer is no change, and a client's own command says
its own.

#### Admission while the window uses a provider account

The session rules apply equally to desktop and phone clients. A device
without `control` can join a shared live channel using the exact server
source and stream IDs. Use `follow: "host"` for a viewer following the
window. For a shared film or episode read the existing media buffer as
described below. Spare slots do not permit a different programme on the
window's account. A second source for the same provider login counts as
the same account. Another login and the library remain independent.

`POST /api/v1/sessions` may return `409 host_playing` for a competing
session or direct hold. Refresh `GET /api/v1/host` and offer Join only
when visible and shareable. The refusal does not identify a hidden
title. Existing per-device and capacity errors can take precedence.
Never retry by opening the provider directly. If the window starts using
the account later, a competing viewer session can end. Refresh host
state on stream end as well as on `host.changed`. Keep the last known
state distinct from a confirmed idle window. Stop here cancels local
follow and ends the client's session only.

A viewer whose session ended this way has nothing to reconnect to: its
renewal, or the reconnect after its stream's end, answers `409
host_playing`. Stop playback as the client's own Stop does, say that the
account is in use, and show what the window plays with Join. Do not join
by itself - the viewer did not choose that programme - and do not retry.

For independent playback send `{"source":"p1","film":"42"}` or
`{"source":"p1","series":"9","episode":"17"}` to `POST /api/v1/sessions`.
Use the returned session ID with authenticated `GET` or `HEAD` on
`/api/v1/sessions/<id>/file`, including single byte ranges. To transfer
the last connection to this player, a controller must first confirm the
visible server item on the same source, then send
`POST /api/v1/host/stop?if_version=N` and request the file session
after success. These are separate requests. Cancellation sends no Stop.
A conflict requires a refresh. A recording or another viewer can still
hold the connection after a successful Stop.

#### Films and episodes in the desktop player

`GET /api/v1/host` and `host.changed` keep `playing` for live TV. A paired
adult device with `watch` can also receive `media` when the film or episode
is visible in its catalogue or shared library. Private titles stay hidden.
Read the current position again on Join. Position is in seconds and moving
the playhead alone does not advance `version`.

```json
{"window":true,"version":8,"playing":null,
 "media":{"kind":"episode","name":"Show","episode":"Pilot","paused":false,
          "position":42.5,"id":"m_0123456789abcdef01234567","format":"mp4"}}
```

An absent `id` means display only. For an `l_` id use the library file
routes in section 19. For an `m_` id (24 lower-case hex digits), use
`GET` or `HEAD /api/v1/host/media/<id>` with the device's bearer token and
the pinned server connection. This endpoint reads the window's existing
buffer. Never create a provider session for this action. The MP4 or MKV
file is read whole or in single byte ranges. A missing starting byte
returns 416. The `id` is told once the window's own player shows its first
picture (8 seconds after its first bytes at the latest), with
`host.changed`: until then the player reads the head, the index and only
then the place it starts at. At the growing end - where the window reads
now, or up to 8 MiB ahead of it - the reader waits for the window, however
long it is paused. A gap, the end of a stretch the
window has left,
eviction, expired pairing or a new playback can end the response. A
stale id returns 404. Restrict seeking to contiguous cached data. For MKV,
`indexed: true` means the tail is available for a cue lookup. Otherwise
build the index while reading.

For a playable provider buffer the optional `media.source`, `media.stream`
and `media.series` are catalogue identifiers (the series is empty for a
film). Use these for the viewer's own resume point only in the matching
source and profile. Never persist the temporary buffer id or its URL.
After joining the host, follow the **window** across changes of type.
Desktop reads `GET /api/v1/host` once a second. A client using the event
stream should also refresh on `host.changed` and after reconnecting.
Use `playing` to join the exact shared live channel with `follow=host`
and `media` to join a film or episode. A new authorised `m_` id starts
the new film or episode at the host's position.
On the same id, `media.seek` is an optional non-negative integer. Remember
its initial value on join. The server publishes the new value when the
player has restarted at the destination of a deliberate seek. On an
increase, seek once to the new `position`
on this relay, even if polling missed intermediate seeks. A normal clock
update, a missing counter or an older answer never triggers a seek. Once
the viewer pauses or seeks independently, ignore host seeks for this title
until the viewer rejoins. Do not start a provider read on a cache miss.
A successful response with `window: true`, `playing: null` and no
visible `media` can be a gap while changing titles. Leave the old session,
close the local reader and wait for the next visible play. Do not retry
the last URL. A timeout or HTTP 503 leaves the last verified state intact.
A film, an episode or a file that played to its end is no play either:
the window holds its last frame, the server says `playing: null` from
that moment and counts none of the account's connections for it - a
viewer is admitted and an idle start (`if_idle`) is taken as for an
empty window. A follower reaches the same end a moment after the window
does: one in the last 30 seconds of its own title, or at its end, lets
it end by itself and keeps following what the server plays next.
Local Stop, changing profile or choosing another play ends the follow
and cancels pending joins. Use `DELETE /api/v1/sessions/<id>?at_once=1`
to release a live session on Stop. Other viewers and recordings retain
their own readers. Never send a host command for local Stop.

`PUT /api/v1/host/media/<id>/position` accepts the same position and
length in seconds as a file session. It requires a chosen viewer and
the current visible provider buffer. It updates that profile's Continue
watching without opening a session or seeking the host. A stale buffer
is a 404. The client never supplies the source, title or profile here.

#### Live channels

- `GET /api/v1/host` (`watch`):

  ```json
  {"version": 7, "window": true,
   "playing": {"source": "a1b2c3d4", "stream": "12345",
               "channel": {"name": "SVT1 HD", "number": "1", "logo": "/api/v1/logos/…"},
               "now": {"title": "Rapport", "start": 1767225000, "stop": 1767226800},
               "next": {"title": "Sportnytt", "start": 1767226800, "stop": 1767227400},
               "paused": false, "shared": true}}
  ```

  `playing` is null when nothing plays - a title that played to its end
  and stands on its last frame plays nothing -, when it is not a live channel,
  when it plays privately (named to nobody, as the holders in 9.2), and
  for a channel not in the asking device's own lineup - a kids device
  hears only of its own lineup's. `shared`: a device that opens a session
  on that channel joins the window's own connection (its rewind buffer
  streams it - or is about to: a moment after the window tunes to a
  channel its buffer is not there yet, and a session opened then waits for
  it, five seconds at the most, rather than being refused or given a
  connection of its own); false, it needs one of its own. `now` and `next` come from
  the guide's copy on disk, absent while there is none. `version` grows
  with every change the server saw.
- `host.changed` on the event stream (11.2), with the same body as
  `GET host` as that device may see it, whenever the window changes
  channel, stops, pauses or plays on. A device that may only `watch` may
  follow the stream for this event alone. A change that tells a device
  nothing new - a private zap, a channel it may not see - is not sent to
  it. A stream opened without a replay cursor receives the current visible
  channel as an initial event without an ID. The server checks again when
  a subscriber arrives, when playback starts, on first picture, stop and
  pause, and every two seconds while a stream is open. If the desktop is
  busy, the observer skips that reading. A direct request receives a
  temporary 503. Only a server running without a window reports
  `window: false` on a successful read.

  After an explicit Join, remember the last shared channel by server,
  source and stream. A change can arrive with `shared: false` followed
  by `shared: true` for the same new channel. Keep the switch pending
  until the channel can be shared. Re-read `GET /api/v1/host` on
  reconnect. A temporary 503 does not mean the host has stopped.
  Cancel following on local Stop, changing profile or a different play.
- `POST /api/v1/host/play` (`control`) accepts exactly one target.
  Examples are `{"source":"p1","film":"42"}`,
  `{"source":"p1","series":"9","episode":"17"}` and
  `{"source":"p1","stream":"33"}`. IDs are strings. An optional
  `answers` array works for all three. Send a specific episode even
  when starting from a series menu. The server resolves catalogue IDs,
  builds the episode queue and checks the active profile and source.
  A device cannot provide a URL, a local path or a playback position.
  Refresh the host after success. The normal player handles resume.
- For a live channel (`source` and `stream`),
  the window plays that channel through its own path, as the phone remote
  plays one - the lists' hidden and locked categories, a kids profile's
  door, the account's connections. Only a channel of the device's own
  lineup (`404` else) and of the source the window's lists show (`409
  other_source`). A question the window would ask (stop a recording, one
  connection too many) comes back as `409 question` with `question`
  (`q`, `title`, `text`, `choices` with `label` and `kind`, `dont`,
  `answers` - those given so far): send the same request again with
  `"answers"` the question's `answers` and `{"q": "…", "i": 1, "dont":
  false}` after them (`dont` true only where the question offers "Don't
  show this again" and it was ticked); a second question may follow the
  same way. Nothing starts without the answer, and nothing is left
  waiting on the computer's screen. `409 refused` with the window's words
  when it did not play it (the profile waits for its PIN, a channel its
  lists hide); `409 no_window`. `200`: `GET host`'s answer.
- `POST /api/v1/host/stop` (`control`): the window stops what it plays,
  as its Stop does - with `?if_version=N` too: a recording riding its
  player ends, its screen may sleep. `200`: `GET host`'s answer. For **Stop on server**,
  confirm the title, re-read the host and verify the source and stream or
  the media id before posting with `?if_version=N`. A conditional Stop
  also checks the channel, provider buffer or library id in the window
  when the command executes. An absent, private or different target
  returns `409 conflict`. Refresh the card before offering another action.
- `POST /api/v1/host/seek` (`control`): a film or an episode followed
  from the window's buffer (`media.id`, an `m_` id) has no place of its
  own to seek to - the buffer holds only what the window read. A
  controller moves the window's player instead:
  `{"id": "m_…", "position": 1234.5}` - the buffer the device is shown
  now, and seconds from the title's start (a JSON number from 0 to
  604800; nothing else in the body). The window seeks as its own seek bar
  does, never onto the last five seconds, and then publishes the seek
  (`media.seek` grows once its player has restarted there): every
  follower follows it, the device that asked too - it does not seek its
  own reader first. `200`: `GET host`'s answer, which may still show the
  old `seek`. `409 conflict`: the window no longer plays that buffer, or
  another controller's command is running - nothing moved; `409
  no_window`; `422 invalid` for a body that does not read; `403 scope`
  without `control`, and for a child's device. A server older than this
  answers `404`: seek within what the reader holds, as before. Send one
  seek at a time and the newest place alone after it. A viewer without
  `control` seeks only within what its own reader holds; say why a seek
  landed short rather than letting the bar spring back unexplained. A
  library file (`l_` id) is the device's own to seek, by ranges.
- Play and Stop accept `?if_version=N` using the version returned by
  `GET /api/v1/host`. To start the client's current channel on an idle
  server screen, use `play?if_idle=1`. The server checks its window's
  actual state, including playback hidden from the client. A failed
  condition or an overlapping command from another controller returns
  `409 conflict`. Each command ends before any follow-up question is
  answered. The client must check the condition again with its reply.
  Earlier servers may ignore these parameters.
- An explicit **Play on the server computer** replaces what the window
  shows the device with `?if_version=N`. With nothing shown, send
  `?if_idle=1`: a `409 conflict` then means the window plays what the
  device is told nothing of. Read `GET /api/v1/host` for its `version`,
  ask before replacing it - cancelling is the default answer -, and send
  with that `?if_version=N`, so a window that changed meanwhile is left
  alone. Ordinary Play never asks this: it plays as a separate session
  (rule 4 above).
- `PATCH /api/v1/devices/<id>` `{"control": true|false}` (`admin`):
  whether a device may, changed after pairing (`dopeiptvctl devices
  control <ID> on|off`); `422` for a kids device or a login. A paired
  client reads its own rights again from `GET /api/v1/info`'s `device`
  (`scopes`, `kids`) - the desktop with the server's sources, on its
  Home server page and when a command answers `403` -, so a change
  holds without pairing again.

Nothing is logged of which channel. The app shows it as "The computer is
playing SVT1 HD · Rapport", with Watch here too (a session on that
channel) and, with `control`, Change channel.

### 9.5 Films and series

A paired device browses a served source's films and series and plays them
through the server - the provider's address and login never reach it, and
each film played is one counted connection
(`services/server_vod.py`, `services/server_sessions.py`).

**What may be listed** is what the source's lists show: never a title of a
hidden or locked category (Uncategorized too, when it is hidden), one
hidden by hand, or one for adults unless the server lets them out. A kids
device: never one for adults whatever the server says, none of no category
or of a category the source does not list, and its kids profile's "Only
what a grown-up allows" on top - nothing once that profile is gone. A
Stalker / Ministra portal lists nothing (its catalogue is read a page at a
time), nor does a kind the source's page turns off; `GET /api/v1/sources`
says it for each source (`"films"`, `"series"`: true or false).

| Request | Scope | Answer |
|---|---|---|
| `GET /api/v1/films/categories?source=` | `watch` | `{"items": [{"id", "name"}]}`: the categories with a film in them, in the source's order |
| `GET /api/v1/films?source=&category=&q=&sort=&limit=&cursor=` | `watch` | a page of films (below): in the source's order, the newest added first (`sort=added`) or by name (`sort=name`); `q` the words of a search, any case or accent - the best matches first |
| `GET /api/v1/films/<source>/<id>` | `watch` | the film with its details - the list's fields and `plot`, `genre`, `director`, `cast`, `minutes`, `backdrop`; the list's fields alone when the source does not answer |
| `GET /api/v1/series/categories?source=`, `GET /api/v1/series?…` | `watch` | the same for series (`series` in place of `film`; `sort=added` by the series' last change) |
| `GET /api/v1/series/<source>/<id>` | `watch` | the series with its details and `seasons`: each with `number` (`0` for specials, `null` for none), `specials`, and its `episodes` (`episode`, `number`, `title`, `plot`, `minutes`, `format`, `still`); `502 source` when the source does not answer |
| `GET /api/v1/posters/<source>/film/<id>`, `…/film/<id>/backdrop`, `…/series/<id>`, `…/series/<id>/backdrop`, `…/series/<id>/<episode>` (`HEAD` too) | `watch` | the picture as `image/jpeg` from the server's own copy, kept a day by the client (8.1's ETag); `404` for a title the device may not see or a picture there is none of; `503` with `Retry-After` while the server's fetches are all busy |

```json
{"items": [{"source": "a1b2c3d4", "film": "4711", "name": "Dune (2021)",
            "year": "2021", "category": "7",
            "poster": "/api/v1/posters/a1b2c3d4/film/4711",
            "rating": 7.9, "added": 1767225600, "format": "mkv"}],
 "next": "eyJ2IjoiYjNmYTEiLCJvIjoxMDB9", "total": 1240}
```

`format`, of a film and of each episode (the version after 2.1.1), is the
file's as the provider names it, `null` where it names none: a device can
tell before it plays one that the window does not share (an `avi`; 9.4).
Every value may be `null` but `source`, the id and `name`; every word is
plain text - no tags, no control characters, a name at most 300
characters, a plot 4000. A picture is fetched by the server as a logo is
(8.4: the source's own route, never a login in its address, never this
computer or - for a source on the internet - the home network, each
redirect judged), at most 8 MB, made at most 1280 pixels a side, and kept
in its cache a week, at most 5000 pictures. The provider's lists are read
once for ten minutes, a title's details kept ten minutes.

**Playing** is a session of its own kind:

- `POST /api/v1/sessions` `{"source", "film", "private"?, "replaces"?}` or
  `{"source", "series", "episode", "private"?, "replaces"?}` (`watch`):
  `201` with `kind` (`film` or `episode`), the ids, `name` (the film's or
  the series'), for an episode `season`, `number` and `episode_title`,
  `file_url` and `stream_key`. Nothing is asked of the provider yet, but
  the connection is counted from here: `409 connection_limit` with the
  holders when the account is full, as for a channel (9.2) - a film
  another device plays is `{"device", "session", "title"}` to `admin`,
  `{"taken": true}` to the rest, a private one who and never what.
  `replaces` names one of the device's own file sessions - the next
  episode takes its connection, never one more; `200` and the very session
  for the title it plays already. A change between a channel and a film
  is two steps: `DELETE` the session (`?at_once=1`), then `POST` the other
  - a session of the other kind named in `replaces` is `404`.
- `GET /api/v1/sessions/<id>/file` (`HEAD` too) with the device's token or
  `?key=`: the file, read from the provider as asked - `Range` passed on
  as one range of plain numbers, the provider's `206`, `Content-Range`,
  `Content-Length` and type handed on (`416` too) -, never `?from=` (a
  file has ranges). One read from the provider at a time: a newer read of
  the session closes the provider's answer to the one before it - waiting
  first for one still opening - before it opens its own, so a player that
  seeks never holds two connections. `HEAD` asks the provider nothing.
  `502 no_video` for an answer that is no video (a page, a message), `502
  source` when it does not answer, `409 taken` once the server's own
  computer took the connection, `409 superseded` for a read a newer one
  took the place of while it opened.
- The session lasts while it is read and `expires_idle` (120 s) after its
  last read: a paused player renews it (`GET /api/v1/sessions/<id>`),
  `DELETE` ends it. Like a channel a device watches, the server's own
  window may take its connection (2.3); the session then ends.

What a session plays was checked as it opened; a title hidden since plays
on until the session ends (asked of the lists again, a seek would wait for
the provider's whole list). Its connection is counted while nothing is
read - a paused film keeps its place on the account.

### 9.6 Who is watching, and where a title got to

A film paused on the TV goes on from there on the computer, and the other
way round: the server keeps where each film and episode got to for the
profile a device watches as - the very resume points the app keeps for
that profile (its Continue watching), each profile's own as in the app
(decision 10) - `services/server_continue.py`.

**Who watches.** A device says which of the household's profiles it
watches as, as the app asks "Who's watching?":

| Request | Scope | Answer |
|---|---|---|
| `GET /api/v1/viewers` | `watch` | `{"items": [{"id", "name", "initials", "colour", "emoji", "kids", "pin"}], "chosen": "<id>" \| null}` - `colour` one of the app's ten (`blue`, `purple`, `teal`, `green`, `orange`, `pink`, `red`, `gold`, `indigo`, `mint`), `emoji` or `null`, `pin` whether it has one (never the PIN); a kids device its own profile alone, chosen |
| `PUT /api/v1/viewer` `{"profile", "pin"?}` | `watch` | `200 {"profile": {…}}`; `403 pin_needed` without the PIN of a profile that has one, `403 pin_wrong` with `wait` (seconds before the next try; `Retry-After` too when more than 0), `429 pin_wait` with `Retry-After` while wrong ones make it wait - not even the right PIN is tried then -, `404` for no such profile, `403 kids` for a kids device asking another |
| `DELETE /api/v1/viewer` | `watch` | `204`: it watches as nobody (`403 kids` for a kids device) |

The PIN is the profile's own or the parental PIN, as in the app, and a
wrong one is counted with the app's own wrong tries: two free, then waits
of 5 s growing to 60 s - a slow-down, never a lock; forgotten after 15
quiet minutes. The choice is kept on the server with the device until it
chooses another, `DELETE`s it, or is taken away; a PIN changed or set since
and the choice is gone (`chosen` `null` again - asked anew). A kids device
watches as its kids profile and no other. Who a device watches as decides
whose resume points it reads and keeps, never what it may see: that is
still the device's own (a kids device's rules, the lists' hidden and locked
categories).

**Where a title got to** is `resume`: `{"position", "length", "at"}` in
seconds and Unix time, or `null` - none, or no profile chosen. A film's
details have it, each episode of a series' details, and a new file
session's answer (where to start: the player seeks there itself). While
it plays, the device says where it is:

- `PUT /api/v1/sessions/<id>/position` `{"position": 1830.5, "length":
  6420}` (numbers; the length at most a week, the position within it) -
  every half minute or so while it plays, on a pause, and before it
  `DELETE`s the session; it renews the session too. `{"kept": true}`, or
  `false` where no point stands now: in the first minute and from 95 % on -
  begun, or done - as the app keeps one, and always for a `private`
  session, which neither keeps nor reads one. `409 no_profile` while the
  device watches as nobody.
- `GET /api/v1/continue?source=` - the profile's films and episodes under
  way of the source, newest first, at most 50, as the source's lists show
  them to the device: a film as the film list tells it with `"kind":
  "film"`, an episode as its series with `"kind": "episode"`, `episode`,
  `season`, `number`, `episode_title`; each with its `resume`. What the
  app played counts as much as what a device did.
- `DELETE /api/v1/continue/<source>/film/<id>` and `…/episode/<id>` - off
  Continue watching, here and in the app (`204`).

The app keeps a film's point by its stream id and an episode's by its id,
so the same title is the same point whoever played it. Honest limits:
while the computer that hosts the server views privately, nothing is kept
for a device either (the app's own check); with the window and `dopeiptv
--server` both on one computer, each reads the file again before it writes
it, so neither writes over the other - but the window's Continue watching
shows a device's point only once it reads its file again (a point it
writes itself, or its next start).

### 9.7 Casting through the server

A channel a device watches through the server goes to a TV on the
server's connection to it - a device that only watches casts too, and no
second connection is opened (`services/server_sessions.py`'s `cast`,
`core/server_watch.open_cast`, the app's `ui/mw_home_cast.py`):

- `POST /api/v1/sessions` with `"cast": "<address>"` - a TV's or a Kodi's
  address on the home network, written as one (no name, no zone; never
  loopback, a multicast group or a public address: else `422 invalid`
  with `field: "cast"`) - or `"cast": "here"` for the asking device's own
  converter (a Chromecast's, an Apple TV's). It is asked from the home
  network alone (`403 outside` from away), never with `"direct"`.
- The answer is a session as ever, with `cast_url`: `http://<this
  computer's address towards the receiver>:<tuner port>/cast/<token>.<ext>`.
  Plain http on the tuner's port, since no TV checks the API's pinned
  certificate. The token is 256 bits from `secrets`, kept only as its
  SHA-256 and compared in constant time; it opens that one session alone,
  read by the receiver's address and the asking device's own - `403` to
  any other address, `401` to a token that opens nothing (counted and
  slowed as a wrong token, never this computer's), `404` to a cast that
  ended (remembered, `ENDED_KEPT`: a TV that asks again is no guess).
- A cast of the channel one of the device's sessions watches is on that
  session's connection: no tuner more. The device opens the cast first,
  then lets its own session go, then hands the TV the address - the
  channel stays open throughout.
- A change of channel on the TV is a new cast with `replaces`: one
  connection, as a zap. Unread for `CAST_IDLE_S` (120 s: a TV paused) the
  cast ends; its device `DELETE`s it as the cast stops, and it ends with
  its device's pairing.

What this cannot hide: the address and its token cross the home network
unencrypted, as any TV's stream does - whoever reads the home network's
traffic can watch that channel until the cast ends.

Films and episodes are cast the same way: a file session (`"film"`, or
`"series"` and `"episode"`) with `"cast"`. Its `replaces` is the device's
own session of the same kind - the cast before it, or the file session
the device plays the title through - else `404`; the app lets a cast of
the other kind go before it asks, so one TV never holds two connections.

## 10. Recordings and series rules

*Implemented.*

### 10.1 Jobs

```
POST /api/v1/jobs {"source": "a1b2c3d4", "stream": "12345",
                   "start": 1767297600, "stop": 1767301200,
                   "title": "News at Nine",
                   "programme": {"start": 1767297600, "stop": 1767301200}}

201 {"id": "a1b2c3d4e5", "title": "News at Nine", "channel": "Channel One HD",
     "source": "a1b2c3d4", "stream": "12345",
     "start": 1767297420, "stop": 1767301500,
     "state": "scheduled", "by": "server", "rule": null, "private": false,
     "error": "", "recording": null}
```

- With `programme`, the server pads it as Settings > Recording says; `start`
  and `stop` as given otherwise.
- `channel_name` (optional): the channel's name as the client knows it; one
  the server knows by another name is `409 conflict` - one source id on two
  computers, a legacy "default", may be two providers. A rule's `channel`
  takes a `name` the same way.
- `state`: `scheduled`, `held` (waiting for room), `recording`, `done`,
  `failed`, `cancelled`; `by`: `server` or `window` (the server's own
  recorder or a window sharing the settings folder: `core/rec_claims.py`).
- `recording`: in `GET /jobs`, the id (10.2) of the recording a job that is
  over left, once it is listed there - some ten to thirty seconds after the
  end, later where it is saved as MP4 first; `null` until then, where there is
  none, where the device does not see it and for what plays privately.
- A job becomes the household's list (`recording_jobs`), recorded by the
  server's recorder (2.4) - one connection, claimed once, `NO_ROOM` when no
  room came.
- **"Record on the server"** in the desktop: the record menu's default once
  a server is paired; "Record on this computer" one entry below. A server
  that does not answer is said; recording here is then offered, asked first
  when the account is full.

### 10.2 Recordings

```json
{"items": [{"id": "r_5e1f09c2ab", "title": "News at Nine", "channel": "Channel One HD",
            "start": 1767297420, "length": 4080, "size": 1288490188, "format": "mp4",
            "folder": ""}],
 "next": null, "total": 1}
```

- `id` names a file without saying its path: the server lists the
  recordings folder and keeps a map of ids to files (a hash of the relative
  path with a key of the server's). A client never sends a path, and an id
  never reaches a file outside the folder (AGENTS.md rule 5).
- `length` is in whole seconds, as the player reads it from the file. The
  server looks into each file once, in the background: `null` where it has not
  yet, or cannot tell. A listing waits for its page's lengths a second at
  most, so asking again fills in the rest.
- The file (`GET`, `HEAD` `…/recordings/<id>/file`) is served with `Range`,
  finished ones only.
- `POST /api/v1/recordings/<id>/play` (scope `recordings`; `info` names
  `recordings_play`) is for a device that plays only some formats: the body,
  the answer, the limits and the `library/play/…` addresses are those of a
  library file's play (19.3), and it works with the library off. Most
  recordings are `.ts`, which an Apple TV or an iPhone cannot open as it is.
  The answer has `length` too (as in the list), so that a time bar is right
  while the HLS still grows; `resume` is always `null` and
  `PUT library/play/<play>/position` answers `{"kept": false}`: a
  recording's resume point is kept on the device alone.
- There is no `watched` yet (`rec_watched` is a profile's today: open
  question 10).
- **Its picture.** `GET` (`HEAD`) `…/recordings/<id>/thumbnail`
  (`capabilities` `recordings_thumbnails`): one frame as `image/jpeg`, at most
  480 pixels wide in the recording's own shape, from a tenth of the way in - a
  black one is not looked for. With an `ETag` (`If-None-Match` gives `304`)
  and `Cache-Control: private`. Made when first asked for, one at a time:
  `503` `thumbnail_later` with `Retry-After` where it is not ready within two
  seconds, `404` `no_thumbnail` where none can be made (looked into again
  after ten minutes), `404` `recording_gone` as for the file. A client asks
  only for what is on screen, two at a time at most, and drops what it keeps
  when the recording leaves the list.
- `DELETE /api/v1/recordings/<id>` needs `admin`.
- **Hidden.** An admin hides a recording (`PATCH …/recordings/<id>`
  `{"hidden": true}`, `capabilities` `recordings_hide`; on the server's
  computer, its menu in Recordings). Every other device, one with `record`
  too, is never told of it: not listed, the finished job that made it left
  out of `GET jobs`, no part of a virtual channel, a shared folder or the web
  player. The flag is in the recording's sidecar and follows the file.
- A `404` for a recording carries the code `recording_gone` on `…/file`,
  `…/play` and a play's own addresses, the same for one deleted, hidden or
  never seen by the device. Take it off the list; do not ask again. An
  ordinary `not_found` in a play may mean a piece not made yet. A read under
  way ends within about a second, with no code: the next request has it.
- The desktop shows them in Recordings as a library of their own beside
  its own (LIBRARY: This computer, Home server · its name), as Music shows
  the server's music, and plays them from it, with its resume points as for
  its own. The server's jobs show there too (`GET jobs`); a device that may
  record stops, moves (`PATCH jobs/<id>`) or cancels (`DELETE jobs/<id>`)
  them from their menu.

### 10.3 Series rules

**Implemented.** `POST /api/v1/rules` requires `record` or `admin`. A
client can request another showing for a new episode with this JSON body.

```json
{"source": "a1b2c3d4", "kind": "title", "text": "The Show",
 "channel": {"stream": "12345"}, "action": "record",
 "new_only": true, "try_another": true}
```

The server returns `201` with the stored rule. A rule can be saved before
any showing has been scheduled. Check `GET /api/v1/jobs` for jobs whose
`rule` matches the returned `id`.

```json
{"id": "a1b2c3d4e5", "source": "a1b2c3d4", "kind": "title",
 "text": "The Show", "channel": {"stream": "12345", "name": "Channel One HD"},
 "action": "record", "new_only": true, "try_another": true}
```

- `kind` accepts `title` for an exact title or `word` for text within it.
  Set `channel` to `null` or omit it to allow any channel in this source.
  The only supported `action` is `record`. Reminders stay on the desktop.
- `new_only` and `try_another` are optional JSON booleans. Both default
  to `false` on new rules. A non-boolean value or `try_another: true` without
  `new_only: true` returns `422 invalid` with the offending field.
- When enabled, a scheduling conflict can cause the server to choose one
  other eligible showing of the same numbered episode on a channel the
  rule allows. A title alone is insufficient. Marked repeats are excluded.
  The headless server scans the guide every 20 minutes. The usual guide,
  priority and capacity [limits](../DEVELOPER_NOTES.md#another-showing-for-a-series-recording)
  apply.
- Posting the same source, kind, normalised text and channel again updates
  the options under the same ID. Send both desired values on edits.
  If `new_only` stays true, omitting `try_another` preserves its stored
  value for clients without this control. Explicit `try_another: false`
  or switching to all episodes clears it. Existing jobs remain scheduled.
- The `201` response and the `items` in `GET /api/v1/rules?source=…`
  include `try_another` only when true. Older servers can ignore this
  field. A missing value in a response means off, even after a successful POST.
  The API version stays at v1.
- Listing requires `watch`. Only admins see all-channel rules in the
  list. Other devices see rules for individual channels in their lineup.
  Kids' devices cannot read or change rules.

## 11. Status, events and metrics

*Proposed.*

### 11.1 Status

As a device with `admin` hears it:

```json
{"server": {"id": "3f9c…", "name": "dopeIPTV on nas", "uptime": 86400},
 "tuners": {"total": 2, "in_use": 1,
            "sources": [{"source": "a1b2c3d4", "limit": 2, "in_use": 1, "idle": 0}]},
 "channels": [{"source": "a1b2c3d4", "stream": "12345", "name": "Channel One HD",
               "viewers": 2, "since": 420, "private": false,
               "devices": ["Living room TV", "MacBook"]}],
 "recordings": {"now": [{"id": "a1b2c3d4e5", "title": "News at Nine", "state": "recording"}],
                "next": [], "more": 0},
 "disk": {"recordings": {"free": 120394752000, "total": 2000398934016,
                         "used_by_recordings": 81604378624, "floor": 1073741824}}}
```

- `watch` sees the counts - each source's `in_use` with the server's own
  connections (its recordings, the hosting window's player and casts, a
  `--server` recording over a connection of its own) and `idle`, the
  channels nobody watches, which give way - and its own sessions.
  Adult pairings see active live channels and device display names. An
  optional `follow` field identifies the current broadcast with 24 random
  hex digits. It grants no access. Kids receive no `channels` array.
  Recording and disk details require `record`.
- Sources on the same provider account share its connections. Each then has
  `account`, the id of the source that stands for them; a source alone on
  its account has no such field. The server's own connections are counted
  once, on that source, a device's channel on its own source - so whether
  the account is full is the sum of `in_use` less `idle` over every source
  with that `account`, against `limit`, never one source's figure.
- `admin` can also see idle channels, files and direct holds.
- A private playback is `{"private": true}` with no stream, name or channel
  - for every scope, `admin` too.

### 11.2 Events (Server-Sent Events)

`GET /api/v1/events` (`Accept: text/event-stream`), scope `record` - or
`watch` for `host.changed` alone (9.4):

```
id: 1842
event: recording.started
data: {"job": "a1b2c3d4e5", "title": "News at Nine", "channel": "Channel One HD", "at": 1767297420}

: keep-alive
```

- Events: `channel.started`, `channel.stopped`, `viewer.joined`,
  `viewer.left`, `tuners.changed`, `recording.started`, `recording.ended`,
  `recording.failed`, `job.added`, `job.changed`, `job.removed`,
  `disk.low`, `device.paired`, `device.revoked` (`admin` only),
  `settings.changed`, `host.changed` (9.4).
- `id` grows through the server's run; a reconnect with `Last-Event-ID`
  gets what it missed of the last 256 events, else
  `event: reset`.
- The stream opens with a comment (`: dopeIPTV events`), and a comment
  line (`: keep-alive`) follows whenever nothing was sent for 15 seconds
  (`KEEPALIVE_S`; events are looked at every 5, so a quiet stream says
  something at least every 20 s). A client that heard nothing for 45 s
  takes the connection for lost and reconnects with `Last-Event-ID`. A
  write the client does not take for 30 s ends the stream. At most 4
  streams per device and 32 in all.
- An event of a private playback says what happened, never what (as
  `core/events.py` does today for webhooks and MQTT).
- Today's webhooks and MQTT (Nerd's) can take the same events from
  `--server` too - later, beside this.

### 11.3 Metrics

`GET /metrics`, Prometheus' text format, a `metrics` token (on 3675 too, so
Prometheus needs no TLS set-up; off unless turned on):

```
# HELP dopeiptv_tuners Channels the server may stream at once.
# TYPE dopeiptv_tuners gauge
dopeiptv_tuners 2
dopeiptv_tuners_in_use 1
dopeiptv_viewers 3
dopeiptv_source_connections{source="a1b2c3d4"} 1
dopeiptv_source_limit{source="a1b2c3d4"} 2
dopeiptv_recordings_active 1
dopeiptv_recordings_scheduled 4
dopeiptv_recordings_failed_total 2
dopeiptv_disk_free_bytes{volume="recordings"} 120394752000
dopeiptv_devices_paired 5
dopeiptv_build_info{version="1.8.0"} 1
```

Counts and opaque ids only: never a title, a channel's name, a device's name
or an address. On 3675 the metrics token crosses the network in the clear;
it opens nothing but these counts.

## 12. The Xtream-compatible output

*Proposed; off by default.* Third-party players speak the Xtream Codes API:
a server address, a user name and a password, in every request's query or
path. The output makes the server such a provider, on port 3675 (plain
http: these players do not take a self-made certificate).

### 12.1 Credentials, per device

The admin makes an **Xtream login** for each player (`kind: "xtream"`,
scope `xtream`). Changed 8 December 2026: the player's name as its user
name (`sovrum`) and a password of 8 random characters from the pairing
code's alphabet, shown as `K7MP-4RXT` - about 40 bits, typed with a TV's
remote. The pair is looked up as one (`SHA-256("user:password")` in the
device list). Wrong tries count towards the address's lock-out, and tries
at a user name from every address together lock it for an hour after ten,
but for the addresses its players already use (`server_xtream.Guesses`).
Each login is revoked alone. (Before: a random user name of 8 and a
password of 20, about 139 bits - twenty-eight characters on a TV remote
was too much; such a login is still taken.)

### 12.2 What it answers

| Request | Answer |
|---|---|
| `GET /player_api.php?username=&password=` | `user_info` and `server_info` (below) |
| `…&action=get_live_categories` | the lineup's categories |
| `…&action=get_live_streams[&category_id=]` | the lineup's channels: `stream_id` (a stable number per source and channel), `name`, `num`, `stream_icon` (the server's logo address), `epg_channel_id`, `category_id` |
| `…&action=get_short_epg&stream_id=` | a few programmes |
| `GET /get.php?username=&password=&type=m3u_plus` | the lineup as an M3U |
| `GET /xmltv.php?username=&password=` | the guide (`/xmltv.xml`'s) |
| `GET /live/<user>/<password>/<stream_id>.ts` | the stream, through the restream (2.3) |
| `…&action=get_vod_categories`, `get_series_categories` | the categories with a title the login may see (9.5's lists; a source's name before each when more than one source has them; Uncategorized a category of its own) |
| `…&action=get_vod_streams[&category_id=]`, `get_series[&category_id=]` | the films and series: a number of the server's own each, `name`, `year`, `rating`, `added`, `category_id`, `container_extension`, the poster as the server's own `/images/` address |
| `…&action=get_vod_info&vod_id=`, `get_series_info&series_id=` | a film's details (`info`, `movie_data`); a series' details, `seasons` and `episodes` by season, each episode's `id` its number |
| `GET /movie/<user>/<password>/<id>.<ext>`, `/series/<user>/<password>/<id>.<ext>` | the film or the episode through a file session of the login's device (9.5): one counted connection, ranges passed on; one title per login - the next takes its connection; `503` on a full account |
| `GET /images/<user>/<password>/<f\|fb\|s\|sb\|e>/<id>.jpg` | a film's poster or backdrop, a series' cover or backdrop, an episode's still - from the server's own copy, on a budget of its own |
| the same, of the folders 19 shares | each shared folder its categories after the words *My files*, listed before the sources' categories: "My files · Films", "My files · Films · Other videos" among the films, "My files · Shows" among the series; a file played from its folder (no session, no connection of the account), its picture from beside it |

```json
{"user_info": {"username": "tv7k2m9q", "password": "…", "auth": 1, "status": "Active",
               "exp_date": null, "is_trial": "0", "active_cons": "1",
               "max_connections": "2", "allowed_output_formats": ["ts"]},
 "server_info": {"url": "192.168.1.20", "port": "3675", "server_protocol": "http",
                 "timezone": "UTC", "timestamp_now": 1767225600}}
```

- **What it never gives:** a provider's address or login (every stream goes
  through the restream - one connection, counted), a hidden, locked or
  adult category, the server's settings, other devices, anything that
  changes something.
- **Films and series** are 9.5's, as the API's devices list and play them
  (`services/server_xtream_vod.py`): each one played a provider connection
  the server proxies and counts. Players read an id as a 32-bit number: a
  film's is a number of the server's own over every served source's list,
  a series' one of at most 2^17 - 1, and an episode's packs its series,
  its season (0 to 30, 31 for one without) and its place in that season,
  so an episode a player kept plays after a restart with nothing kept; one
  outside that shape is numbered in memory while it was listed. The
  server's recordings are a later step.
- **Your files** (19) are listed beside them while sharing is on
  (`services/server_xtream_lib.py`), to every Xtream login - a kids login
  only the folders for kids, nothing once its kids profile is gone - under
  numbers made from the same lists (a source id no source has, `~library`).
  A title is named as 19.1 says, never with a path; a file is handed on
  from its folder as 19.3 hands it to a device - whole or one range, only
  inside its folder, never through a link -, stopping once the login is
  revoked, the output turned off or the folder no longer shared for it. No
  provider is asked, so it takes no connection of the account.
- **What is left:** on plain http the login is readable on the home network,
  and a player keeps it in its own history and sometimes its cloud backup.
  It watches and nothing more, only from home, and is revoked alone.

## 13. Clients

*Proposed.*

### 13.1 The desktop app

- **Before pairing:** one way in (open question 6), nothing else.
- **Pairing:** *Find* (UDP and DNS-SD) or a typed address, then the code
  (7.1). The token goes into the settings file with the other secrets (rule
  6), the pin beside it.
- **Once paired:** a *Home server* page in Settings (status, the server's
  settings with `admin`, its devices, unpair); Record on the server
  (10.1); the server's recordings in Recordings; series rules there; live
  channels through the server (9.3).
- **The server's sources:** a server in Docker has no window to add one in.
  With `admin`, the desktop can **hand the server the household's sync code
  over the pinned connection** (`POST /api/v1/sync/join`), asked first in
  plain words; the server then joins sync as a computer does and takes the
  playlists from it - no pair code through dopeiptv.org, nothing typed on the
  server (open question 11).

### 13.2 dopeiptvctl

A command-line client, installed with the app and in the Docker image.

```
dopeiptvctl status                          tuners, sessions, recordings, disk
dopeiptvctl devices [list|revoke ID|rename ID NAME]
dopeiptvctl pair new [--scope watch|record|admin] [--kids]   prints the code and the QR in the terminal
dopeiptvctl pair SERVER                     pairs this command with a server (asks the code)
dopeiptvctl jobs [list|add|cancel ID] · rules [list|add|remove ID]
dopeiptvctl recordings [list|delete ID]
dopeiptvctl settings [get|set KEY VALUE]
dopeiptvctl events                          follows the event stream
dopeiptvctl xtream [new NAME|list|revoke ID]
```

- **On the server's own computer** (or `docker exec dopeiptv dopeiptvctl
  …`) it speaks to the running server over a local socket in the app's
  private folder (0700), accepted only from the same user (`SO_PEERCRED`, as
  `core/instance.py` does): whoever can read the settings file is the
  server's admin already. This is how the first device is paired without a
  browser.
- **From elsewhere** it is a paired device: its token and pin in
  `~/.config/dopeiptv/ctl.json` (0600).

### 13.3 Later clients

The phone remote as a native app, the Apple apps, an Android TV app: paired
devices with `watch` or `record`, on this API alone. To build and test one
end to end - or to show it - without an account: `dopeiptv --server --demo`
(in Docker `docker run --rm -it --name dopeiptv --network host
ghcr.io/slimture/dopeiptv:nightly --demo`) serves the app's demo channels
(free test streams, logos drawn by the app, a guide made for them) with
every part of this API, pairing as on any server, from a throwaway folder
of its own (`core/demo_folder.py`; `docs/DOCKER.md`). The **web player** in
the server is built (section 22): plain http with the phone remote's signed
requests, which protect the controls but not the picture - a self-made
certificate's warning in a browser proves nothing to the person.

### 13.4 Running the demo server on a Mac

The demo server runs on macOS as on Linux, from a checkout or from the app,
to build and try the Apple apps against a server with no account. Every
folder it keeps is its own (`core/app_folders.py`): its settings an INI
file in its folder, never the Mac's own preferences, nor its caches, logs,
recordings or keys - this Mac's own dopeIPTV is neither read nor changed.

From a checkout (Python 3.11 or later, `pip install -r requirements.txt`):

```sh
python3 dopeiptv.py --server --demo
python3 dopeiptv.py --ctl --demo-folder "<its folder>" pair new
python3 -m dopeiptv.ctl --demo-folder "<its folder>" status
```

From the app:

```sh
/Applications/dopeIPTV.app/Contents/MacOS/dopeiptv --server --demo
/Applications/dopeIPTV.app/Contents/MacOS/dopeiptv --ctl --demo-folder "<its folder>" pair new
```

- **Its folder** is in the first log line: `[dopeIPTV] demo: a throwaway
  demo server of the app's demo channels - its settings, key, paired
  devices and recordings in /var/folders/…/T/dopeiptv-demo-w4ru6enz, removed
  when it stops; …`. The line `server: settings in a browser at … - a
  browser there is allowed with: …` (and, on a terminal, `pair a device
  with: …`) gives the exact dopeiptvctl command with `--demo-folder` filled
  in. A fresh folder goes when the server stops (Ctrl+C), and with it every
  pairing; `--demo-folder DIR` (after `--demo`) keeps one in *DIR* - an
  empty folder, or one an earlier demo made - so the pairings outlast a
  restart.
- **The ports**: the tuner, its page and the playlist on 3675 (plain http;
  `--port` another), the API for paired devices on 3676 over https with
  the server's own certificate - pairing proves it to the device.
- **The app's player**: the demo's HLS channels are read by it (dopeplayer's
  library, which every package carries). Without it
  the API, pairing, the channel list and the guide still work, and the
  lines after the first say so. Without the `cryptography` package - an
  Intel Mac has no wheel of it - the API is off, said there too.
- **What the Mac asks**, said in plain words in the lines after the first:
  allow Terminal (or dopeIPTV, when started from its app) to find devices
  on the local network - System Settings > Privacy & Security > Local
  Network; without it the iPhone neither finds the server by Bonjour nor
  reaches it, whatever the log says. Allow Python (or dopeIPTV) to accept
  incoming network connections when the firewall asks. The iPhone or the
  Apple TV must be on the same Wi-Fi as the Mac (a guest network keeps
  devices apart).
- **Found by name**: `_dopeiptv._tcp` beside mDNSResponder, only on the
  Mac's home interfaces - never AWDL's (awdl, llw), a VPN's utun, a VM's
  or Internet Sharing's bridge (`services/server_mdns.py`).
  `--no-discovery` turns it off; a device then types the Mac's address.
- **Not on Windows**, where the demo has never been tried.

## 14. Privacy

*Proposed.*

- **What the server keeps:** the devices (name, kind, scopes, the token's
  hash, created, the day last seen - no address); pairing codes and requests
  in memory only; the limits in memory only; no request log; no history of
  what anyone watched.
- **What it logs:** a device paired, renamed or revoked (by name, never a
  token); a recording's title through `privacy.for_log`; refused requests
  once per address and reason, as today.
- **Private viewing across devices.** A session started with `"private":
  true` - the client's own private viewing on, or a playback that began in
  it - is private to its end, whatever is switched meanwhile:
  - named nowhere: in the status, the conflict answer and the events it is
    "private" - who, never what - for every scope;
  - logged without its title;
  - never counted into anything kept;
  - never written to a disk for private viewers alone: a channel others
    watch is shared while they do, its disk part dropped once let go, and
    moves into memory - or ends - once only private viewers are left;
  - a recording made of it is unnamed on every device (as the claim's
    `private` is today);
  - a device's private viewing never makes the hosting window's own
    reading of that channel private: its picture is not opened again, its
    history stays its player's - whichever came first.
- **The hosting window's own private viewing** is named to no device: its
  channel is `{"private": true}` in the status, nothing in `/host`, and a
  session on that very channel does not say `"host": true`. Honest limit: a
  device that may control the window is not turned away from the account,
  and a channel it asks for itself joins the window's one connection - so
  on an account of one connection that channel opens while every other is
  answered `409 connection_limit`, which tells such a device which one it
  is. A device that may only watch is answered `409 host_playing` for every
  channel of the account.
- **Between household members** adult pairings share current live TV
  activity through status (11.1). Private plays stay anonymous.
- **Nothing leaves:** no new host; the transparency page's list stays as it
  is. `docs/FEATURES.md` and `docs/SECURITY.md` gain the new port, pairing
  and the honest limits of section 16 in the same change.

## 15. What stays exactly as today

| | Stays |
|---|---|
| The HDHomeRun tuner (`/t/<token>/…`, the open modes, UDP 65001) | as it is: Plex, Jellyfin, Emby, Channels notice nothing |
| `/playlist.m3u`, `/xmltv.xml`, `/stream/…` with the playlist token | as it is: every TV, Kodi and VLC keeps its address |
| The page (`/?token=`) and its `/api/status`, `/api/settings`, `/api/categories` | as they are; the page gains *Pair a device* and *Devices* |
| The phone remote (3674), the remote API and shared lists (3673) | the window's, as they are; a native phone remote later is a paired device beside them |
| The window's own player and recordings | first, as today, when the window hosts the server |
| A person without a server | nothing changes |

The playlist token keeps its honest limit (`docs/SECURITY.md`): one token
for every device given the playlist. The Xtream output and per-device tokens
are the way out of it for a player that can use them.

## 16. Threat model

*Proposed* - what the design above would make true. `docs/SECURITY.md`
gains this in the change that builds it.

| Attacker | Could try | What stops it | What is left |
|---|---|---|---|
| A device on the home network, no token | Guess a device token or the pairing code | Tokens of 256 bits; one code at a time, 49.5 bits, 10 minutes, 3 wrong proofs, the address's lock-out and the whole server's budget | - |
| Someone reading the home network's traffic | Read what the apps ask and watch, and their tokens | The API is TLS only, with a key pinned at pairing | What stays on plain http: the tuner, the playlist and its token, the Xtream login, `/metrics` on 3675 |
| Someone who can change that traffic (ARP or DHCP spoofing) | Put their own key in at pairing, then read or change everything | Both proofs are bound to the key the device sees; the code is never sent; the QR carries the pin itself | Trying codes offline against a proof seen, within 10 minutes, at 600 000 PBKDF2 rounds a try; and pairing by request, if the admin approves without comparing the digits |
| A fake server announcing itself | Get a device to pair with it - then its recordings, what it watches, its sources | The code is read from the real server's page; the device trusts an answer only once the server's proof checks out; pairing never from a link | A person who reads a code off the fake server's own page |
| A web page in a browser at home | Drive the API from the page, rebind a name to the server, open a pairing | The token only in a header a page cannot set; a Host that is not the home's refused (`421`); a cross-site request refused before it is counted; no URL scheme for pairing | - |
| A household member's device (`watch`, kids) | Change settings, pair devices, stop another's stream, see private activity, delete recordings | Scopes on every endpoint; independent viewers keep their streams. Only paired adults see live activity in status. Private streams stay anonymous; kids devices never see adult or locked categories | What the admin grants |
| A lost or stolen paired device | Use its token | The token in the platform's keychain; home only; revoked alone on the page, from an app or the CLI; every session it holds ends | Until it is revoked |
| A player given an Xtream login, and its cloud backup | The login leaving the home | Watch only, home only, no provider address or login in anything it gets, revoked alone | Readable on the home network and in the player's own backups |
| Someone on the internet | Reach the server | Public addresses refused before anything is read unless Reach from away is on - then only under a paired device's hidden name, a device's own routes, budgets of their own (`docs/design/remote-access.md`); the router asked to open the port only after the person's yes, taken away when turned off; a request through a reverse proxy refused | A VPN or proxy the person sets up that hands on requests from a private address; with Reach from away, the open port's TLS handshake |
| A Prometheus or automation host | Learn what is watched | Metrics hold counts and ids only; events need `record`; a metrics token opens nothing else | The counts it keeps |
| A provider (names, logos, guide text) | Script in a client, a request from a client to its hosts | Plain text everywhere; the page's CSP of its own hashes; logos fetched by the server's guarded path and served from its cache - no client contacts a logo's host | - |
| Another program or account on the server's computer | Take the tokens or the key | Settings 0600 in a 0700 folder, the container's own user; only token hashes kept; the key in a file of its own, 0600 | A program running as that user reads the key and can stand in for the server at home: every device pairs again |
| dopeiptv.org | - | Not involved: pairing, discovery and the API are on the home network | - |
| A device flooding the server | Tie up threads, tuners or sessions | 256 connections at once and 64 per address, budgets per address, per device and in all, sessions within the tuners, 32 event streams | A device at home can still slow it |

## 17. Build order

*Proposed.* Each step releasable alone, each with its tests, fuzz targets for
what it reads from outside (`tests/test_fuzz_*.py`), `docs/SECURITY.md`,
`docs/FEATURES.md` and the transparency page in the same change.

1. **The foundation.** The server id, the key and certificate (after open
   question 1), the API's listener on 3676, `GET /api/v1/info`, devices and
   pairing by code from the page, `status`, `sources`, `channels`,
   revocation; `dopeiptvctl` on the server's computer (`status`, `devices`,
   `pair new`). Enthusiasts can read the server from here.
   *Built:* `core/server_identity.py` (the id, the key and certificate,
   the TLS), `core/server_devices.py`, `core/server_pair.py`,
   `services/server_api.py` (the listener and `info`, `pair`, `pairings`,
   `devices`, `devices/self`, `devices/self/token`, `devices/<id>`,
   `status`, `sources`, `categories`, `channels`) and `dopeiptv/ctl.py`.
   Where it went its own way, each the safer choice, for the maintainer
   to confirm: the server's page shows a pairing code only when it is
   opened on the server's own computer (loopback, or the address it was
   reached at) - the page is plain http, and 7.5 sends no code over it;
   a kids device may hold `watch` alone; `logo` is `null` until the
   server serves logos from its cache; `pairings` answered without `qr`
   until step 8 brought it; a status' `in_use` counts the restream's channels, not the
   window's own connections; `info` with a token that opens nothing
   answers `401`, so a revoked device learns it; dopeiptvctl on the
   server's computer uses a credential of each run over loopback (0600
   beside the key) rather than a local socket; its words are English.
   `cryptography` is pinned to 51.0.1 and left out on an Intel Mac (no
   macOS x86_64 wheel since 49.0.0), where the API stays off; the
   server's name in `info` is discover.json's - "dopeIPTV", or the name its
   admin gives it on the server's page - never the computer's (the
   maintainer's answer to step 1's report).
2. **The desktop as a remote, reading.** Connect to a server (typed address
   and UDP), pairing, the *Home server* page with the status; the server's
   recordings listed and played.
   *Built:* the server's side in `core/server_find.py` (7.6's UDP question
   on 3676, answered to home addresses alone, paced) and
   `services/server_rec.py` (`GET recordings`, `GET recordings/<id>/file`
   with `Range`, finished ones only, `DELETE recordings/<id>`); the app's in
   `core/server_link.py` (pairing as 7.2 says and every request over TLS to
   the pin alone), `core/server_relay.py` and `ui/mw_home_server.py`
   (Settings > Home server under SERVICES; the server's recordings as a
   library of their own in Recordings, beside this computer's). Where it went its own way, each the
   safer choice, for the maintainer to confirm: the search is section 7.6's
   own UDP question on 3676 - the HDHomeRun answer on 65001 goes only to
   the devices let in without the playlist's token, nobody by default, and
   names no API -, asked only as Find is pressed; a typed address is an
   address at home or a home name, as the API's gate admits (a VPN's own
   range, Nerd's other networks, is not added on either side yet); a
   recording plays through the app's relay on loopback, since the player
   cannot pin a key - the device's token never in the address it gets; a
   recording's id is an HMAC of its path under a key drawn from the TLS
   key, so ids hold from run to run and are left out of a backup with it;
   `length` is `null` (the server probes nothing) and `watched` is left out
   - the marks and resume points are each profile's in the app (decision
   10), kept under the server's id and the recording's; `GET recordings` answers a kids device `403 kids`, as a kids
   profile plays no recording (decision 3); the devices on the page are
   listed, not revoked - step 5; the status is asked every 15 seconds only
   while the page is on screen.
3. **Recording on the server.** Jobs and series rules from the app; Record
   on the server as the default once paired.
   *Built:* `services/server_rec.py` (`GET`/`POST jobs`, `PATCH`/`DELETE
   jobs/<id>`, `GET`/`POST rules`, `DELETE rules/<id>`) and, in the app,
   `ui/mw_home_server.py` (`home_server_record`, on by default once paired:
   a programme to come of a served source from the guide or a channel's
   card, the record menu's Schedule on the server, Record series…' box).
   Who records: a job made on the server goes on that server's own
   recorder - the headless recorder's main thread, or the window's when it
   hosts the server - and only it records it; the desktop that asked never
   holds it. Where a window and a server share the settings folder, the
   claim per job of `core/rec_claims.py` keeps it one recorder, as for
   every job of the household's list - so both ways are used, each where
   it applies. A served source is one whose id is among the server's
   sources (a server that joined the household's sync has the same ids);
   what plays now is recorded here from the player's own stream, as
   before - a second connection on the server would not help it. A
   server that does not take a job says why and offers recording here, No
   the default. Deleting a recording needs `admin`, not `record`
   (decision 3); a reminder stays the window's (10.3). The server records
   with a connection of its own, so on an account of one connection, or
   of a number not known, the app asks before it schedules there (Record
   on the server, here, or Cancel). No job is made over the API past 500
   recordings to come, nor a rule past 200 - the window's own counted with
   them - `409 conflict`.
4. **Watching through the server.** Sessions, the desktop's live channels
   through it, its connections counted together, the conflict answer.
   *Built:* the server's side in `services/server_sessions.py` (sessions,
   their streams and keys, direct holds, the conflict answer by scope),
   `services/server_lineup.py` (`logos/<id>`, `guide`) and core/restream.py
   (a session's viewer kept between its reads, a private channel private to
   its end and in memory, a change of channel that never stops the old one,
   direct holds counted and never let go). Where it went its own way, for
   the maintainer to confirm: `POST sessions` waits for the channel's first
   bytes, so a refused channel is said there (`503 no_data`) and a
   `replaces` session plays on - opened again where its connection had to
   go first: onto the same channel opened again meanwhile, or the hosting
   window's own read of it, with no room counted, else only where the
   account has room for it then (a device may have joined the new channel,
   or the hosting window taken the connection meanwhile) and a box's tuners
   say yes again - counted afresh whenever what it was to join is gone
   again by the time it would open one, never opened on a count not made;
   one whose connections cannot be counted (the window's answer late) is no
   room, unless the hosting window's own read takes it back, which needs no
   count; a channel of its key whose provider's connection failed is let go
   first, never joined, left behind a new one nor counted as a tuner when
   the room is counted - nor is the hosting window's own read joined once
   its connection gave up, and a channel whose connection gave up is no
   channel to join for a new viewer either: replaced as none, the box and
   the hosting window asked first; a session the pool still holds for
   another reader (a server's recording) whose connection failed is never
   handed on so, but opened again, its history kept; else it ends and the
   answer names it (`ended`, whatever the refusal - no room left, or its
   connections could not be counted in its three tries - a private one's
   want of memory too); a private viewer refused for anything but a want
   of memory - the provider's page, a disk - is `503 no_data` with its
   reason, never `409 private_unavailable`; a disk error opening a channel strands no viewer -
   they are told it ended, and a fault that is no disk's is logged with its
   traceback (a private channel's frames alone, never the exception's
   words); the counts a device hears (`in_use`, 409's
   holders, `tuners.changed`) take in the server's own connections - its recordings, the hosting window's player and casts, a
   `--server` recording over a connection of its own - as the session asked
   for would meet them: asked of the host at most every `OWN_FRESH_S` 2 s,
   one ask at a time (another asker takes its answer), a failed count the
   one before and asked again no sooner than `OWN_RETRY_S` 5 s, and
   `tuners.changed` told at once with counts up to those 2 s old - else
   held back until they are asked anew, on a thread of its own, one at a
   time, those that came meanwhile told together; a direct hold lasts `DIRECT_IDLE_S` 120 s unless
   renewed with `GET sessions/<id>`; one direct hold per device, kind and
   source - the device's own player's, and with `"external": true` an
   external player's beside it, each counted - a new one replacing only the
   older of its kind and source (a server from before ignores the key and
   keeps one per device);
   a hold is never refused: it reports a connection the device has decided
   on already - asked about there first when the account is full or its
   limit not known, on counts at most a minute old -, and a refusal would
   leave that connection open and uncounted, which is worse for every other
   device than counting it; `GET sessions/<id>` says whether another device
   watches the session's channel too (`shared` - a private viewer of another
   device left out of it for a device without `admin`, as of `viewers`),
   and `GET sessions` names another device's sessions with their `device`;
   direct holds only for a served
   source; a kids device may hold one, its title never kept; the title
   plain text of at most 120 characters, told to `admin` alone; a private
   session with no memory out of a disk's reach is `409
   private_unavailable`; a private viewer joins a channel others watch, as
   one connection, while they do - the hosting window's own read stays the
   window's (its history its player's, named nowhere; a device's private
   mark is kept apart from the window's own, `DvrSession.device_private`,
   so the window is never told to open its picture again for it, in either
   order) -, and what that
   channel wrote to the disk is dropped, never kept, once let go - the mark
   put back as the channel is let go should the window have read it
   meanwhile; once only
   private viewers are left it moves into memory or ends, so nothing is
   written to a disk for private viewers alone; another device without
   `admin` never counts a private viewer among a channel's `viewers`; the
   holders in three tiers - the server's own `{"device": "the server"}`
   with no recording's title or word to a device without `record`,
   `{"taken": true}` per connection without `admin`, and to `admin` the
   channel's source and stream to join and the sessions to stop; `info`
   names no events, recordings or rules, and `status` no recordings or
   disk, to a device without `record` (a change from step 3 for `watch`
   devices); `status` gives each source's `idle` (channels nobody watches,
   which give way); a logo is decoded only as a raster picture told by its
   first bytes and served as PNG, an SVG a 404; a logo of a home source may
   be on this computer (a Tvheadend beside the server); a playlist file's
   logos are judged as the window judges its pictures; the source's headers
   go with a logo only on its own scheme, host and port; a logo whose
   address holds a login is `null`; one that waited its turn answers `503`
   with `Retry-After`, one asked for by many at once fetched once; a lineup
   built with every served source prunes the cache of the logos no channel
   names once they are a day old (`PRUNE_AGE_S`), one that leaves a served
   source out once they are a week old (`PRUNE_PARTIAL_S`); a
   session's stream key is never logged, so never registered with the log's
   mask, and opens its stream only while its device is paired; a device
   revoked while its `POST sessions` was on its way keeps no session; a
   device's session slots are taken before its channel is asked for; a
   box's busy tuner, a stopping server and the server's own tuners full are
   said as such; `GET guide` answers `pending` per channel and in all until
   the guide's texts are on disk. The page's Pair a device and `dopeiptvctl
   pair new` give `watch` unless more is chosen (the page's choice never
   one a reload kept), and the page says beside its code what a device that
   pairs with it may, from the server's answer; `dopeiptv --server`'s
   rewind buffers keep a private session in memory where this user has a
   tmpfs out of swap's reach (core/dvr_store.memory_base), else it is
   refused.
   *Built, the desktop's side:* core/server_watch.py (sessions, direct
   holds, their renewal and end, a full account's holders and the
   server's counts read as from outside, a server that did not answer
   remembered), core/server_relay.py's watch aliases (the rewind buffer
   reads a session's stream on loopback over TLS to the pin; an alias
   pointed at the session asked for again) and ui/mw_home_watch.py (the
   playback path's first step, `_hs_gate`; Settings > Home server's Watch
   through the server, `home_server_watch`, on once paired, never synced
   or in a backup). Section 9.4 supersedes the older direct-play
   behaviour below for matched provider films and episodes and for
   viewer-only devices. The desktop matches the account before playback,
   opens provider files through the session relay and uses `if_room:true`
   for titles that need a direct hold. An admission refusal ends that
   attempt. The following notes describe the earlier fallback paths.

   Where it went its own way, for the maintainer to
   confirm: every question it asks has Cancel as its default (Play here,
   Play anyway; Join is the default of a full account's question, where a
   channel to join is offered); the stream switch's own questions (a
   recording, a box's tuner, a download) are asked before anything is asked
   of the server or ended there - only asked: what the answers ask (a
   recording stopped or carried on, a download giving way) is done once the
   play goes ahead, never for a play the server refuses, and the recordings
   changed in any way while the server was asked (one begun, one ended) ask
   again; the box's tuners are asked without the recordings the answer
   stops; without a served source the questions come exactly as before, in
   their order, each answer carried out before the next is asked; a film, catch-up
   or a channel the server will not take waits for the server's counts
   before it plays (asked every minute while a served source plays, used
   for five minutes) and plays at once with room known; a gate's ask waits
   for the minute's ask on its way, which asks for a channel the server
   let go of again only while no play is asked for - one it asked for just
   before is ended there before the play's ask, and every ask of the server
   (the counts, a play, a hold) waits for this computer's ends on their way
   (`ENDS_WAIT_S` 2 s at most), so its answer never counts what is let go;
   no arithmetic is done on the counts it holds: what this computer ended
   itself (a session, a hold, a device's channel stopped for it) marks that
   source's counts not known until counts asked after the end come - the
   next gate ask or recorder look asks them, waiting for that end on its
   way -, since another device may watch the same channel and the server
   then keeps its one connection to it; meanwhile they count the ended one
   still, more and never fewer; every ask of the counts is stamped as it is
   made, never as it answers, so it never stands for an end made while it
   was on its way; a film that
   plays here is stopped before a channel opens on the server where the
   account has no room for both - one connection: the server says yes only
   once its own connection to the provider is open, so the film stopped
   after the yes would be two connections at once on an account that may
   allow one; a refusal then leaves nothing playing, said on the video,
   unlike a channel change through the server; a film in
   place of a channel read through the server ends that channel there first
   and asks the counts again - room then, the film plays; none (another
   device watches it too), the channel is taken back, a join and no
   connection more, before the question, so its Cancel leaves it playing; a
   channel change whose old session the server no longer knows is asked
   again without it, and a 404 then (the channel's own) plays here as a
   direct hold, the channel read through the server ended there first and
   counted out of the room - no question for what takes its place; Play
   here over a private channel the server has no memory for ends it there
   first too; the reconnect of a channel played here after a 404 plays here
   again at once, its hold kept through the server's answer (one whose hold
   takes the room the channel now needs ends it and asks once more), and
   neither it nor the same channel picked again is stopped first or asked
   "Play anyway?" about; a film that plays on after a refused zap stays
   told - its hold ended only once another opened; a
   direct play opens only once the server has its hold, or did not answer
   (then it plays as it would without the server, and the minute's ask
   tells the server of it once it answers); a direct hold ends with what it
   was for - Stop, a play of nothing of the server's, the player found on
   something else, a film or an episode played to its end (the player's end-file:
   a live channel's end is its reconnect's), an external player's process
   ending (four hours at most; with no in-app player, every play's); a
   held reconnect gives way to any other play, and its answer replaces
   nothing picked meanwhile; an ask gone stale takes its loading indicator
   with it - never one a newer ask put up -, and no question is asked
   under it; a film another device plays is named in a full account's
   holders only while no parental PIN keeps the lock shut here; the
   auto-preview of a channel picked in the list goes through the same step
   as a play but asks nothing - a full account, a server that does not
   answer or a private channel without memory there is said, as on the
   app's reconnect; what only takes the place of this computer's own told
   play (the next episode, the archive sought, a programme's timeshift) is
   not asked about - the player's own connection, not one more; with no
   in-app player at all, what the window plays is told as a direct hold,
   and an in-app player whose core cannot start the server's channel hands
   it to the external player as any other, its session ended there; an
   external player is judged by the counts the window holds beside the
   player here, which goes on - not fresh, or a limit not known, asked
   about ("not known", never "0 of N") -, its hold told to the server a
   moment after; the channel read through the server has a rewind buffer of
   its own, `srv:<key>`, never mixed with the same channel read from the
   provider, and where none can be had (the buffer off, a private channel
   without memory here) the player reads the relay itself; the player's own replay
   of that channel (the picture's fallback) takes its session again, never
   the provider's address; a server that does not answer and a full account
   on the app's reconnect hold - the status line says why, nothing is
   opened past it - and are looked at again every 15 s: tried again once
   the server answers with room, said on the video after two minutes, at
   once when one tried again is held once more; Play here, said while the
   server does not answer, holds until it answers again (a Stop between
   too), and room known only from counts older than a minute is said in the
   status line; the server's own entry in a full account's holders is said
   as "the server" unless it names what it records - never that it records
   to a device the server does not tell so -, and a kids profile, or a
   channel the lists do not show, hears only that a device at home holds
   it, with no Stop; the loading indicator shows while the server opens a
   channel; before a multiview cell, a cast, a recording over its own
   connection or a download is asked about, counts older than a minute are
   asked again, waited for 0.4 s at most on the window's thread and never
   from the recorder's minute tick - an answer that comes later is kept as
   it comes, for the next question; a scheduled recording that comes due
   while the counts are on their way for its source waits for them and is
   looked at again as they come (what is at hand is used only while the
   server is known not to answer); a server that answers with an error is
   one that does not answer, one rule for both: what is at hand decides -
   its last counts within their five minutes saying full hold a due
   recording, with its ordinary note and Record anyway, nothing known as
   before; a scheduled recording or a Record now held after waiting quietly
   for the counts is said as any held one is (the note, and Record now's
   card); a hold on its way is never told twice by
   the minute's ask; telling the
   server of
   those connections is out of this step's scope (only the player's and the
   external players' plays are told) - so the server's channels nobody
   watches (in their grace, at most 10 s after the last viewer left) count
   as in use for them: they give way only to what is told to the server,
   and counts that name them are asked again 10 s on; while the server does
   not answer - known down, or the open timing out - the reconnect of a
   channel played here (its own told hold for that very channel: after a
   404, Play here) plays again at once, still told, never held - unless
   counts held say the account has no room for it, or the server answered
   that it no longer takes this computer's token; an external
   player's hold is never ended by a channel zapped to here - only by its
   process.
   *The sixth review's round, for the maintainer to confirm:* once an end
   of this computer's own lands, the counts are asked again, once, off the
   window's thread, and the minute's tick asks them while nothing plays as
   long as a mark stands; what reads them without asking a question - a
   download's beat, the recorder's door - waits for them quietly meanwhile
   (a running download runs on, a waiting one waits), never taking the
   ended one as still in use for longer than that ask; counts asked while
   an end was still on its way (one slower than `ENDS_WAIT_S`) keep its
   mark, and a mark is set for every end there, whatever play came
   meanwhile; with the player counted as gone (a cast, the 30 s question of
   a recording due) what the player itself holds goes with it - the channel
   it reads through the server, unless a recording reads it too or another
   device watches it as well (the server's `shared`, so the connection
   stays), and its own direct hold; a channel the server let go of and
   opened again is a session of its own from then on, counted from that
   answer, its counts asked again; the direct gate takes the counts held
   only within a minute and asks older ones again first; an external
   player's hold is a record of its own beside the player's (`"external":
   true`): a film played here next never replaces it, here or there, and
   that player counts as this computer's own connection while its process
   lives - a second external player while one runs replaces the first's
   hold (one per kind), and with no in-app player at all every play is the
   external one, as before; a scheduled recording held only by the
   server's channels nobody watches (in their grace after a Stop) waits for
   them quietly, `IDLE_WAIT_S` 30 s at most, then is held and said as any;
   an open whose answer never came may have opened its channel there all
   the same: once the server answers again, this device's sessions on
   channels there that this computer does not know of are ended - never
   while an open or a tick is on its way, never a hold or another device's.
   *The seventh review's round, for the maintainer to confirm:* the player
   that hands the channel it reads through the server to a connection of
   this computer's own - a cast, a multiview cell with the docked player
   stopping for it, a recording due that stops what plays (which now stops
   the player too when the channel it reads through the server is on the
   recording's account) - ends that session with `?at_once=1`: the server
   lets the channel's connection go now, not after its grace, never while
   another device or the hosting window watches it (a server from before
   ignores it and keeps the grace: for those seconds both connections are
   open - the honest limit; counts are not waited for instead, which would
   hold the cast or the recording up for the grace on every account); a hold
   replaced there by a newer one of its kind marks the counts held, as every
   end of this computer's own does; every external player that plays is
   counted as this computer's own, while the server is told one external
   hold for them all, kept for an older one still playing when the newer
   ends; an external player that ended has its hold ended before the gates
   ask the server and before the account's connections are counted, not
   only at the minute's tick; any answer of the server - a hold's too -
   looks for an open that did not answer; a cast's and a multiview cell's
   question asks with the counts whether another device joined the
   player's channel since the tick - the counts alone cannot say: a join
   adds no connection; what reads the counts without asking asks nothing
   while an end is on its way - that end asks as it lands. On the server,
   holds count with a device's sessions (its tuners and one per kind more)
   and towards `SESSIONS_MAX`, and a device's hold of one kind is read,
   replaced and put in under one lock - the last asked is the one kept; a
   device asking for the channel the hosting window shows after its
   connection gave up gets a session of its own beside it - the window's
   dead one set apart from its key, kept for the player and whatever reads
   it and closed once nothing does - one connection opened for the device
   rather than `503 no_data` (refusing it would leave the device without a
   picture for as long as the window stays on a dead channel); a refusal
   the provider made of late for a channel is said before anything is let
   go for it; the log names a channel a device watches through the privacy
   rule - `<private>`, and no address, while it is private.
   *The eighth review's round, for the maintainer to confirm:* a device's
   holds are one per kind and per source, so an external player of one
   source never replaces the hold of another source's still playing, and
   the desktop hands a hold on only within its source (the hold of a play
   of another source that is over is ended, not left beside the next); the
   cap a device may hold rises with the sources served (`HOLD_KINDS` per
   source), and a hold that replaces the device's own of the same kind and
   source - or asks for it at the same moment - is no new hold at the
   device's cap or the server's. The player's channel is counted as kept
   whenever the server's word on another device watching it was wanted
   fresh and not had: counts on their way that do not ask it (it is asked
   beside them, never stood in for by them), a server that did not answer
   or failed within the minute, a word not given, one slower than
   `COUNTS_NOW_S` - the person asked rather than a second connection
   opened. The word is asked again both ways - a device that left as well
   as one that joined - and a word under `SHARED_FRESH_S` (2 s) old is
   taken as it is: a device joining in those two seconds is the same race
   as one joining just after any answer, the honest limit; counts asked
   before the player's channel opened are asked again with it, for they
   may count what gave it room. A recording about to stop what plays asks
   that word first, waiting `REC_SHARED_WAIT_S` (4 s) at most; a channel
   another device watches, or one whose word did not come, is not stopped
   for it - the recording is held and said as before. External players
   that ended have their holds ended before the counts are asked, and with
   no in-app player every play is an external player's, each counted. On
   the server, the player's dead session is set apart only once the
   device's own replaced it (none to be had, the channel stays the
   window's), a channel gone between `watch`'s two looks is asked of the
   box and the VPN rule before it is opened anew, the pool counts only
   sessions that hold a live connection, and the tuner's log names a
   channel as each line is written. A server from before this round keeps
   one hold per device and kind across sources: a desktop with external
   players of two sources at once then sees one hold replace the other at
   each tell - counted on the desktop, not there - until the server is
   updated (the API is not released yet).
   *The ninth review's round, for the maintainer to confirm:* the eighth's
   holds per source are the desktop app's alone: any other device holds one
   hold in all, whatever its source - a new one replaces it -, so a TV can
   no longer pin every served account by asking for each in turn; the
   desktop's are held on any source the server serves (a kids desktop's
   too; a kids device's that is no desktop only on one its lineup has a
   channel of) and never more on one source than that
   source's limit - the next is `409 too_many_sessions`, which the desktop
   takes as any refused hold: it plays on, the hold untold and counted as
   its own -, and a device's cap is its tuners and `HOLD_KINDS` again, not
   per source; a renewal of a hold whose source is no longer served ends
   it (the honest limit: such a hold counts until that renewal, one minute
   at most). One ask of a device's hold of a kind and source is on its way
   at a time: those asked meanwhile wait for it - the same ask takes its
   answer, another replaces it once it is in -, so a burst counts one new
   hold beside the one it replaces, never one per ask. `watch` decides
   under one lock whether it would open a connection of its own that the
   box and the VPN rule were not asked about (`_join`'s `WOULD_OPEN`) and
   asks them then - no look between two locks -, and three tries that each
   met the app taking or letting go a connection counted nothing, so they
   say so - `503 unavailable`, never a full account. A device's session that
   gets no stream and goes gives the channel back to the window's dead one
   set apart, its history kept when the window leaves it; the window counts
   no buffer whose connection gave up or stopped, as the server's recorder
   counts (the pool's own count, used nowhere, is gone).
   On the desktop, where it cannot know for sure it asks the question that
   is there already, never a new wait: counts older than `COUNTS_AGAIN_S`
   (a minute) that do not come within `COUNTS_NOW_S` are not known - a
   cast, a multiview cell or set, an external player, a test, the buffer
   beside a cast, a download and Record anyway are asked about, as a film
   waits for its own ask; a server known not to answer leaves what is held
   to decide, as for a film, and the recorder's tick waits for the counts
   quietly as before. A recording whose word on the player's channel does
   not come within `REC_SHARED_WAIT_S` is held and said with Record anyway,
   and still decided once the word comes within `REC_WAY_S` more (the
   clock monotonic); after that, held as before. The word is stamped as it
   was asked, never as it came, one ask of it at a time, one that did not
   come not asked again within `SHARED_FRESH_S`; the window that stays is
   a device joining within those two seconds of a word asked (or of an
   open's answer, stamped as it lands) - the race of any answer, the honest
   limit. An address opened by hand is no source's: never told as a hold,
   and a hold's title never carries a login. A hold that replaced the one
   of an external player of its source goes on for that player while it
   plays; a play whose core failed keeps one hold, the external player's.
5. **Running the server from the app.** Its settings and devices with
   `admin`; handing it the household's sync code (13.1).
   *Built (part):* the server started with the computer, from the computer
   that runs it - Settings > Nerd > Remote and automation > Start with the
   computer (`core/server_autostart.py`, `ui/nerd_autostart.py`; in the
   Flatpak `services/background_portal.py`): `dopeiptv --server` from this
   very copy (`core/standby.server_argv`, *standby* False), an argument
   list with no environment and nothing secret; a systemd user unit on
   Linux (`dopeiptv-server.service`, at boot where the user lingers, else
   at login), a LaunchAgent on macOS, the user's Run key on Windows, the
   desktop's Background portal in the Flatpak (at login, never at boot);
   only an entry of dopeIPTV's own, marked so, is ever written or removed,
   and only for a program no other account can change; an AppImage update
   moves the unit onto the new file (`selfupdate.move_autostart`). Not over
   the API: nothing of it is a setting, synced or in a backup (what the
   portal said, `nerd_server_autostart`, is this computer's alone). Its
   choices, for the maintainer to confirm:
   - *Not started at once.* Turning it on enables the entry for the next
     login or boot; it does not start a server now (the window's own server
     mode may hold the port, and a second process could not count its
     connections - section 4's rule).
   - *Restarted only after a crash*, 30 s later - never after a clean end,
     and never for exit 2, the server's own refusal (a settings file not
     private, its port in use: `Restart=on-failure`,
     `RestartPreventExitStatus=2`; KeepAlive's Crashed on macOS); the Run
     key restarts nothing.
   - *Off leaves a running server going* (`systemctl --user disable`,
     never `--now`; the line under the switch says so) until it stops or
     the computer restarts.
   - *No XDG autostart without systemd*: a desktop autostart file would
     start only with a desktop session - none on a NAS - and restart
     nothing, so on Linux without systemd the switch is not offered.
   - *The Run key, not Task Scheduler*: per user, no rights asked, visible
     and switchable in Task Manager's Startup apps; it starts at sign-in
     alone - a Windows server that must run before anyone signs in, or come
     back after a crash, is not covered.
   - *Reset all turns it off* (decided after review, the safer side): the
     entry removed off the window's thread, in the Flatpak the portal asked
     with `autostart` false before the key goes - ten seconds for its
     answer, one not heard said so, and two at most once the app is told to
     quit; what did not go is said in Reset all's last words, never
     stopping it.
   - *Only exactly what the app writes counts as on*: a unit with a line
     added - a second start line, ExecStartPre / Post - or a folder beside
     it that adds to it (drop-ins, `.wants`, `.requires`, `.upholds`) is
     said as more than the server - while systemd still starts it so the
     switch shows on, so off removes the unit; turning it on writes the
     unit again, the folder is the person's. The administrator's and the runtime's
     drop-in folders are not looked at.

   *Built:* the server's side in `services/server_settings.py` - `GET` and
   `PATCH /api/v1/settings` and `POST /api/v1/sync/join`, an `admin`
   device's alone (`info` names `settings` and `sync_join` in its caps for
   one) - and the desktop's in `core/server_admin.py` (no Qt) with
   `ui/mw_home_admin.py` on Settings > Home server, for a computer paired as
   `admin`: the server's devices with Revoke… (asked first, No the default,
   never this computer's own - Forget leaves), "The server's settings" with
   Save, and Send the sync code…, every request off the window's thread
   over the pinned link. A `PATCH` is checked as `changes_from_page` checks
   the page (a port 1024-65535 - never the API's own, as it runs or as
   it is set, nor another of the app's servers', `avoided_ports` - refused
   only when it changes: neither the port stored nor where it listens -, tuners
   0-64, the recordings' padding as recordings bound it, sources the server
   has - each once, one served at least -, `open` off/devices/home, at most
   32 open hosts - home addresses and this computer's alone, one address an
   element -, at most 32 keys; a 422 naming the key, nothing half taken), a
   port in use on the server's computer a `409 port_taken` before anything
   is stored (the new listener bound before the answer,
   `HomeServer.prepare_move`; let go if the save fails), and stored through
   the host's own save only where it changed (the window's on its thread
   over the bridge, `--server`'s under its lock); the server moves a moment
   after the answer (its own reply goes out first), the API's own never,
   and `settings.changed` is told again once it moved or could not. The
   `port` row says where the server really listens - the port it moves to
   once that is bound (`moving_to`), a move that failed shows -, and the
   port stored is tried again while it still listens on the old one. The
   browser page and Nerd's card refuse the same ports, each in its own
   words; the page binds a new port before it stores it too, so a port in
   use is a `409 port_taken` there as well, and a refused port leaves what
   the server says of its own as it was. A connection the old listener
   took is answered on after the move, and a second change within the
   moment ends on the last port with nothing else listening. A
   `--server` run whose port `--port` chose keeps that port through a
   change of anything else (the whole object sent back stores no port);
   a port the admin chooses moves it. A Settings window open on the
   window's own server never writes back what a paired admin changed: it
   writes only what was changed on its page, and follows a change behind
   it where the person left that control alone. `open` other
   than `off`, `adult`, the Xtream output and `/metrics` on are said back in
   `warnings` (codes `open_home` with the networks, `open_devices` with the
   hosts, `adult`, `xtream`, `metrics`) and each asked about on the desktop
   before Save sends it (a danger, No the default) - the same doors
   core/backup.py keeps apart. A
   revoked device's sessions and event stream end at once and its streams
   within 5 s (`ApiServer.revoke`, already so - tested mid-stream here).
   Find reaches Nerd's other networks (7.6). Its choices, for the
   maintainer to confirm:
   - *Rows, not 8.5's flat object.* `GET` answers
     `{"settings": [{"key", "group", "type", "value", "min", "max", "auto",
     "choices", "max_items", "unit", "read_only"}…], "warnings": […],
     "sync": {"can_join", "on", "why"}}` - each setting with its group
     (watching, recording, outputs, system), its bounds and whether it is
     read-only, so a client draws it without knowing the server's rules;
     `PATCH` takes 8.5's flat fields (`{"tuners": 2, "open": "devices"}`)
     and answers the rows again. 8.5's `auto_tuners` is the tuners row's
     `auto`.
   - *Read-only:* `name` (discover.json's, never the computer's - set on
     the server's page by its admin alone, 8.4), `api_port`
     (moving the API under its own request would cut the device off) and
     `vpn_networks` - Nerd's other networks while Nerd is on, what the
     server takes as home besides its own networks; changed where it runs.
   - *The recordings' padding* (`padding_before` 0-30, `padding_after`
     0-120 minutes: `rec_pad_before_min`, `rec_pad_after_min`, the group
     "recording") - what the server pads its own recordings with; 8.5 did
     not list it.
   - *A source's categories stay the server's*: a source named without
     `categories` keeps its own, `null` serves every category, a list
     replaces them; the desktop sends a source's `served` alone, so it never
     touches what the server's page chose.
   - *A device that opens the tuner is named on the server's window*: a
     widening (a mode up, or a host added) clears `nerd_server_open_told`,
     so the window's card says it again - "Anna's iPad, a device paired with
     this server as its admin, let every device…" - and a host added to
     the list is said as a message; who did it is `nerd_server_open_by`,
     neither synced nor in a backup, let go once the card is answered, the
     door closed or changed on the window - its mode or its devices, on
     Nerd's card -; a narrowing closes a card already up without marking it
     told, and the same devices in another order name nobody. A device
     never marks it told; `nerd_server_open_told` stays out of a backup with
     the name, so a backup put back never says the door answered while the
     device that opened it is forgotten; a backup put back that brings the
     door lets told and the name go here, and a door it opens to every
     device is said on the card as the backup's
     (`nerd_server_open_restored`). The
     server's log names the device and what it opened (`--server` also says
     the open tuner as at its start).
   - *The join's refusals*, each a 409 with its own code: the window as
     host (`window_host`: it syncs as the window's own Settings say), a
     standby run (`standby`: it records alone), the demo (`demo`), offline
     mode (`offline`), sync already on (`sync_on`: a new code means leaving
     the old sync, which stays the server's own to decide), and a window
     running on the server's computer (`window_runs`: two processes would
     sync one settings file). Only the long sync code (a pair code is a 422
     `pair_code` - 13.1: no pair code through dopeiptv.org); the code kept
     secret at once and never logged.
   - *One round at a time*: the join and the server's own round share one
     lock (`server_sync.ROUND`); a second join is `409 busy` with
     Retry-After, the server's own round waits a little. Under the lock
     sync is looked at again (`sync_on` if the server's own round joined
     meanwhile), and a join that fails before its round starts lets the
     lock go. The join is waited for 120 s (`504 sync_timeout` past it - the
     round goes on and may still join, the desktop saying to look again in
     a minute); the desktop waits 135 s for the answer and 2 s to connect.
     A copy saved long ago is `409 sync_stale` with
     its age in days, asked about on the desktop as its own join asks, then
     sent again with `stale_ok`; another miss `502 sync_failed` with sync's
     kind.
   - *Asked once, not polled*: the desktop reads the settings as the page
     shows and after a save, never while the person edits them - an answer
     that comes once the card was changed is dropped, and a save's answer
     keeps what was changed after it was sent. Two admins editing at once:
     the last Save wins for the keys it sends, nothing else is touched.
   - *Not built:* `PATCH /api/v1/devices/<id>` (renaming a device, changing
     its scopes otherwise than `record` and `control`) and `dopeiptvctl settings` (13.2) - the devices are listed
     and revoked, the settings changed from the desktop and the server's
     page.
6. **Automation.** The event stream, `/metrics`.
   *Built:* `services/server_events.py` (`EventHub`: the ring of 256, the
   streams, `view`, `serve`; `JobWatch`, `DiskWatch`), core/restream.py's
   `on_event`, `GET /api/v1/events` in `services/server_api.py` and
   `dopeiptvctl events`; `services/server_metrics.py` and `/metrics` on
   both ports, a metrics token made with `POST /api/v1/devices`
   (`{"kind": "metrics"}`), `dopeiptvctl metrics new`, or the server's
   page. Where it went its own way, each the safer choice, for the
   maintainer to confirm: `viewer.joined` and `viewer.left` go to `admin`
   alone, and another device is told of a channel only its source and the
   tuners in use (decision 4: a connection taken, never what); the
   recorder's jobs and the disk are looked at every 5 s while a stream is
   open and two minutes after, not hooked into the recorder (step 3's), so
   a change shorter than that is not told, and the window as host tells no
   recording event (its recorder is the window's); `recording.failed`
   carries no error text, which may name an address; an event's id is
   `<run>-<n>` rather than a bare number - the run eight hex digits from
   `secrets` made as the server starts, *n* growing from 1 - so an id from
   an earlier run is always a `reset`, whatever the clock did, and so is a
   replay of more than 128 missed events (a stream's queue); a channel's
   events carry the connections in use and `tuners.changed` alone how many
   tuners there are;
   a stream also ends within 5 s however its token stopped opening it;
   `/metrics` needs the `metrics` scope itself - `admin` does not open it -
   and takes the token from `Authorization` alone on 3675 too; its names
   add `dopeiptv_channels_streaming`, `dopeiptv_disk_total_bytes`,
   `dopeiptv_xtream_logins`, `dopeiptv_metrics_tokens`,
   `dopeiptv_subsonic_keys` (21) and `dopeiptv_event_streams`, and `dopeiptv_build_info` has a `kind`;
   `dopeiptv_recordings_scheduled` counts the held ones too; the scrapes
   have a budget of their own, one a second per address and five in all,
   shared by both ports; the metrics
   and the Xtream output answer 503 while the API is off (`--no-api`, an
   Intel Mac): their credentials are its devices.
7. **The Xtream output**, live channels.
   *Built:* `services/server_xtream.py` on 3675 (`player_api.php` with no
   action, `get_live_categories`, `get_live_streams`, `get_short_epg`,
   `get_simple_data_table`; `get.php`; `xmltv.php`; `/live/<user>/<pass>/
   <id>.ts`), its logins in core/server_devices.py (`add_login`,
   `by_login`, `login_form`) made with `POST /api/v1/devices`
   (`{"kind": "xtream"}`), `dopeiptvctl xtream`, or the server's page
   (`api/logins`), `nerd_server_xtream` on the page and Nerd's server card;
   `services/server_api.device_lineup` is the API's and the output's one
   lineup rule. Where it went its own way, for the maintainer to confirm:
   a login is read without regard to case (the alphabet has no small
   letters); `stream_icon` is empty until logos are served from the
   server's cache - the guide names a channel's icon as `/xmltv.xml` does;
   `stream_id` and `category_id` are numbers of the server's own (the
   first 31 bits of SHA-256 of source and id, the next free one on a
   clash), the same while the lineup is; `epg_channel_id` is the lineup
   number, as `xmltv.php`'s channel ids are; `get_short_epg` answers from
   the guide's texts on disk (providers/epg_texts.py), written once per
   copy on a thread of its own - empty until they are; the films' and
   series' actions answer empty lists; `active_cons` and `max_connections`
   are the server's tuners in use and in all; a wrong login answers
   `player_api.php` with `{"user_info": {"auth": 0}}` (as Xtream does,
   200) and anything else 401; a kids login is possible (its kids profile
   named), the kids rules on it; a login can be made from the server's
   page opened from anywhere at home (it travels as plain http in every
   request anyway); a stream ends within 5 s once its login is revoked,
   the output turned off or its channel left what the login may see (a
   kids login's when its lineup cannot be read, too); each request reads
   the lineup once and numbers that very list.
8. **More ways to pair.** QR, pairing by request, DNS-SD.
   *Built:* the QR (`core/server_pair.qr_text`, `read_qr`; on the page and
   in `dopeiptvctl pair new`, `qr` in `pairings`' answer - 7.3) and DNS-SD
   (`services/server_mdns.py`, 7.6); pairing by request is still to come.
   Where the QR went its own way, for the maintainer to confirm: the code
   in it without its dash, F without base64's padding, at most three
   addresses and only IP addresses at home (never a name, a link-local
   IPv6 or a public address, nor a container's bridge or a tunnel's; the
   default route's first); none at all - `qr: null` - without such an
   address; in the terminal black on white by ANSI colours, or its light
   modules in the terminal's own text with `NO_COLOR`, a dumb terminal or
   Windows' console. Where DNS-SD went its own
   way, each the safer choice, for the maintainer to confirm: no probing
   for its names before it announces them, and no answer to a conflict;
   no known-answer suppression (the questions' answers are never read) -
   a record kind is multicast on an interface at most once a second
   instead; no service enumeration (`_services._dns-sd._udp`); a link-local
   IPv6 address told only to an asker on that interface, and no address
   but a home one (RFC 1918, link-local, unique local) - never a public
   IPv6 address, which the API's gate would refuse an asker from anyway;
   in Docker it needs `--network host`, as the HDHomeRun discovery does.
9. **Later clients and more:** the native phone remote, the Apple apps, an
   Android TV app, the web player, films and recordings in the Xtream
   output; resume points on the server (built: each profile's, 9.6).
10. **WireGuard built in** - its own design.

## 18. Decisions (6 December 2026)

The maintainer's answers to the questions this proposal left open:

1. **The TLS key** is made with PyCA's `cryptography` package - a pinned,
   widely reviewed dependency (rule 10: its reason in the commit) - used for
   making the server's P-256 key and certificate alone; never cryptography
   of the app's own. The transparency page gets its line.
2. **A port of its own** for the API (3676, TLS only); 3675 stays as it is.
3. **Recordings:** a `watch` device sees and plays the household's
   recordings, a kids device by the kids profile's rules; deleting needs
   `admin`.
4. **Household privacy** was updated on 13 December 2026. All paired
   adults see active live channels and device names in status. Private
   viewing stays anonymous, and kids receive no activity list.
5. **The window as a host** offers the API and pairing too - the same code,
   off until server mode is on.
6. **Its place in Settings:** a page of its own, *Home server*, under
   SERVICES.
7. **The Xtream password:** 20 characters with the user name's 8, looked up
   together (about 139 bits), as proposed. Changed 8 December 2026: the
   player's name and 8 characters, guesses counted per user name (12.1).
8. **The web player** comes first over plain http on the home network with
   the phone remote's signed requests and short sessions, written down as a
   limit (a browser cannot pin a key); HLS for the browsers.
   *Built:* section 22 - at home and through WireGuard, a browser paired
   with the code as a device is.
9. **A backup** leaves the server's key and its devices out; every device
   pairs again after a move.
10. **Watched marks and resume points** are each profile's, as in the app.
    *Built (resume points):* a device chooses the profile it watches as -
    its PIN asked on the device, checked by the server -, and its films'
    and episodes' points are that profile's in the app (9.6). Watched marks
    are a round of their own.
11. **The server's sources:** the pair code in the server's terminal now
    (docs/DOCKER.md); later also "Send my sources to the server" from a
    paired app, over the pinned connection.
12. **mDNS:** a small responder of the app's own, in a later step, so the
    Apple apps can find the server. *Built:* `services/server_mdns.py`
    (7.6), no new dependency.
13. **Reverse proxies:** every request that says it was forwarded is
    refused, for now.
14. **The desktop's default:** once a server is paired, a served source's
    live channels go through it - that is how a second connection is
    avoided - with the setting to turn it off.
15. **This document's license:** CC0, as `docs/SYNC_PROTOCOL.md`.

The questions as they were asked:


1. **Making the TLS key** (rule 9): P-256 in plain Python, made once and
   then served by OpenSSL (a written design, NIST and RFC 6979 vectors, a
   line on the transparency page); or the `cryptography` package as a new,
   pinned dependency; or Ed25519 from `core/ed25519.py`, which every
   client's TLS may not accept (Apple's and browsers' are in doubt)?
2. **A port of its own** (3676) for the API, or TLS told apart from plain
   http on 3675?
3. **Recordings for `watch` and kids devices:** may a `watch` device see and
   play every recording? Should deleting need `admin` rather than `record`?
4. **Household members' privacy:** should a `watch` device see what other
   devices watch (status, the conflict answer), or only that a connection is
   taken and by which device?
5. **The window as a host:** should the desktop app with server mode on
   offer the API and pairing too, or only `dopeiptv --server`?
6. **The way in before pairing**, and the *Home server* page's place:
   a kind in the add-a-source window beside boxes and media servers (where
   "Find on my network" already looks), a row on Settings > Recording, or a
   page under SERVICES? (AGENTS.md: if no page fits, ask.)
7. **The Xtream password's length:** 20 characters with the user name's 8
   (looked up together, about 139 bits), or 26 on its own (128 bits) at the
   cost of typing on a TV?
8. **The web player:** TLS with the browser's warning, plain http with the
   phone remote's signed requests (the picture readable at home), or not
   until a certificate story exists? Does it need HLS rather than MPEG-TS?
9. **A backup and the server's key and devices:** left out (every device
   pairs again after a move), or kept with the backup's password?
10. **Watched marks and resume points on the server:** the household's, or
    each profile's - and a profile on a device?
11. **The server's sources:** hand it the sync code over the pinned
    connection (13.1), send it the playlists once, or the sync pair code
    through dopeiptv.org as `docs/DOCKER.md` describes?
12. **mDNS:** a small responder of the app's own (Apple's apps need
    Bonjour), or only the UDP answer and a typed address on other systems?
13. **Reverse proxies:** refuse every request that says it was forwarded
    (as proposed), or let the person name one trusted proxy?
14. **The desktop's default:** live channels of a served source through the
    server once paired (shares the connection, depends on the server), or
    only when the person turns it on?
15. **This document's license:** CC0, as `docs/SYNC_PROTOCOL.md`, so that
    anyone may implement the API?


## 19. Your files: the library

*Built (step 1 before 2.0): `services/server_library.py`,
`services/server_transcode.py`, `core/library.py`; the desktop's side
`ui/mw_home_library.py`, its settings `ui/set_library.py`.*

The server shares the person's own films, series and other videos with the
devices paired with it - the folders they choose on Settings > Home server >
*Your files*, outside Nerd. It is off until they turn it on (asked first,
No the default), and the switch and the folders are this computer's alone:
never synced, never in a backup. `dopeiptv --server --library DIR` (once per
folder) shares DIR for that run alone - a container has no window to choose
them in.

### 19.1 What is shared

- At most 32 folders, each an absolute path of a folder on this computer -
  never a disk's or the system's root -, each with *Also for kids*, off. A
  kids device sees only the folders marked so; anything else is a `404`, as
  if it were not there.
- Of them only video files, sorted as Local files sorts them
  (`core/library.py`: a file with an episode tag in its show's series, one
  with a year or a release tag a film, the rest a video in a collection
  under its top folder), the pictures and NFO files beside them, nothing
  else of the folder. Music requires separate opt-in (section 20).
- Each folder is walked on a thread of its own, a slice at a time, hidden
  folders and a NAS's housekeeping left out, links never followed, at most
  50,000 directories per shared root. Home server settings allow 1–100,000
  videos (default 20,000) and 1–200,000 songs (default 100,000) per root.
  Reaching one limit leaves the other budget intact. The server rescans
  every half hour, on changes to folders or limits, or on an admin's rescan.
  While it walks, what it has found
  is listed and the answers say `"walking": true`.
- What the server's app has downloaded is one more folder once its owner
  turns that on: named Downloaded in the server's language, `"kind":
  "downloads"` in the folder list, its titles, years, plots, seasons and
  posters those the app kept beside each file. Its items are listed, opened
  and played as any other's and name it in `folder`. A title in a category
  for adults or a locked one is never in it, a kids device sees it only if
  the owner says so, and a client cannot start a download.
- A file, a series and a folder are named by ids that say nothing of a path:
  `l_`, `s_`, `f_` and 20 hex of an HMAC-SHA256 under a key of the server's
  (from its TLS key, so ids stay from run to run; a backup has neither). A
  client never sends a path; a file is opened only inside its shared folder,
  by every spelling, never through a link.
- An Xtream login (12) sees the same folders as a device of its kind: every
  one, a kids login those for kids alone.
- A device is told a title as its file name or the NFO beside it gives it,
  its year, a series' seasons and episodes, a file's size, format and
  whether it has a picture, and the shared folder's own last name - never a
  path, nor anything else of this computer. Every word is plain text, a
  title at most 300 characters, a plot 4000.

`GET /api/v1/info` names `library` among `capabilities` while it is on,
and `library_subtitles` with it (19.6); `library_resume` while the server
also keeps where each file got to (19.5).

### 19.2 Routes

| Request | Scope | Answer |
|---|---|---|
| `GET /api/v1/library` | `watch` | `{"on", "walking", "folders": [{"id", "name", "films", "series", "videos", "kind"?}]}` - `on: false` and no folders while nothing is shared; `"kind": "downloads"` on the folder of what the server's app has downloaded (19.1), no `kind` on the others |
| `GET /api/v1/library/films?folder=&q=&sort=&limit=&cursor=`, `…/series?…`, `…/videos?…` | `watch` | a page (below): in the walk's order, by name (`sort=name`) or the newest file first (`sort=added`); `q` the words of a search, any case or accent, the best matches first |
| `GET /api/v1/library/series/<id>` | `watch` | the series with `year`, `plot` and `seasons_list`: `[{"season", "episodes": [item…]}]`, each episode with its `resume` (19.5), and its `plot` and `minutes` where its NFO or TVmaze says them; the series' details (below) |
| `GET /api/v1/library/items/<id>` | `watch` | a film, an episode or a video with its details (below) and `resume` (19.5) |
| `GET /api/v1/library/items/<id>/backdrop`, `…/series/<id>/backdrop` (`HEAD` too) | `watch` | the wide picture behind its page as `image/jpeg`, at most 1280 pixels a side: `<file>-fanart` beside a film, `fanart` in its own or its show's folder, else the one TMDB has; `503` and `404` as for a poster |
| `GET /api/v1/library/items/<id>/file` (`HEAD` too) | `watch` | the file itself, whole or the one `Range` asked, with its type and `Content-Length` - also how the desktop downloads it (19.4); a read ends once the device is revoked, its token replaced, or the file no longer shared with it; with `ETag` and `If-Range` (19.8) |
| `GET /api/v1/library/items/<id>/subtitles`, `…/subtitles/sN.vtt` | `watch` | the subtitle files beside it, without a play (19.8) |
| `GET /api/v1/library/items/<id>/poster`, `…/series/<id>/poster` (`HEAD` too) | `watch` | the picture beside it as `image/jpeg`, at most 600 pixels a side, else the one TMDB has of the title; `503` with `Retry-After` for one that cannot be had now (its folder or its host does not answer); `404` for none |
| `POST /api/v1/library/items/<id>/play` `{"can"?, "start"?}` | `watch` | `201`: a play (19.3) |
| `GET /api/v1/library/play/<play>`, `DELETE …` | `watch` | the device's own play: renewed while paused, or ended |
| `PUT /api/v1/library/play/<play>/position` `{"position", "length"}` | `watch` | `{"kept"}`: where the device's own play is, kept for the profile it watches as (19.5) |
| `PUT /api/v1/library/items/<id>/position` `{"position", "length", "at"}` | `watch` | `{"kept", "resume"}`: where a kept file was left without the server (19.8) |
| `GET /api/v1/library/continue` | `watch` | `{"items": [item…]}`: the files under way, newest first (19.5) |
| `DELETE /api/v1/library/continue/<id>` | `watch` | `204`: a file off Continue watching, here and in the app (19.5) |
| `GET /api/v1/library/play/<play>/<key>/<name>` (`HEAD` too) | the key in its path | the play's `file`, or its `index.m3u8`, `init.mp4` and `segNNNNN.m4s`; its subtitles: `sN.vtt`, or `master.m3u8`, `sN.m3u8` and `sN-NNNNN.vtt` (19.6) |
| `POST /api/v1/library/rescan` | `admin` | the folders walked again now |

```json
{"items": [{"id": "l_3f9c0a1b2d4e5f607182", "kind": "film", "name": "Heat",
            "year": "1995", "folder": "f_0a1b2c3d4e5f60718293", "size": 4112345678,
            "added": 1765190400, "format": "mkv",
            "poster": "/api/v1/library/items/l_3f9c0a1b2d4e5f607182/poster"}],
 "next": null, "total": 1, "walking": false}
```

`kind` is `film`, `episode` or `video`; an episode also has `series`,
`season` and `episode`, a video `collection` where it is in one. A series
in a page is `{"id", "kind": "series", "name", "folder", "seasons",
"episodes", "added", "poster"}`. Any value but `id`, `kind` and `name` may
be `null`.

The details of a title, in these two answers alone, never in a page of the
list; each may be `null` or missing, and a client shows what there is:

| Field | What |
|---|---|
| `plot` | text |
| `genre`, `director`, `cast` | one text each, names with ", " between them: at most 8 genres, 5 directors, 12 of the cast |
| `rating` | a number out of ten, one decimal |
| `minutes` | the length, a whole number; a file's own where nothing else says it |
| `credit` | `{"name", "url"}`, or `null`: who some of this comes from when its licence asks to be named - TVmaze. A client names TVmaze with a link to it somewhere in the app, such as its About page; a link on the title's own page, to `url`, is its choice |
| `backdrop` | the path of its wide picture, as `poster` is; an episode's is its show's |

They are the NFO's beside the file. A series the NFO and TMDB leave without a
poster, a plot, both genre and cast, or the plots of its episodes is asked
for at TVmaze, while that is on in Settings > Posters & info (on from the
start, and never with the artwork source off). Where TMDB is enabled, it is asked for a
film or a show whose NFO lacks the plot, or both the genre and the cast; an
episode has its own NFO's, and TVmaze's plot and length once its series was asked for, and a video of one's own is never asked
about. A first answer can take some seconds, the next are kept.

The server prefers local artwork and NFO descriptions. Where TMDB is
enabled, a film or show can also use its cached poster or a lookup on the
server. Use the returned `poster` path directly. Episodes may share the
show's poster. A missing match gives 404. The client needs no TMDB key.

### 19.3 Playing a file

A device that plays anything (the desktop app) reads `…/file` with its
token, ranges as it needs. A device that plays only some formats - an Apple
TV - asks for a play:

- `POST /api/v1/library/items/<id>/play` `{"can": ["mp4", "h264", "hevc",
  "aac", "ac3", "eac3"], "start": 0}`. `can` names the containers, picture
  and sound formats the device plays, in these words: `mp4 mov mkv webm ts
  avi`, `h264 hevc vp9 av1 mpeg2 mpeg4 vc1`, `aac ac3 eac3 mp3 opus flac
  alac dts truehd vorbis pcm`, and `progressive` - it shows whole pictures
  alone, so H.264 in half pictures (1080i) is made over for it - any other
  word ignored, at most 40.
  Without `can` the file goes as it is. Three more say what is wanted of the
  picture, each a whole number (else `422 invalid` with its `field`):
  `max_height` (144 to 2160 lines), `max_bitrate` (200000 to 100000000 bits
  a second for picture and sound together; its size follows when no
  `max_height` is said) and `burn` (a subtitle of `drawable`, below, drawn
  into the picture). What is already within them is not made over. `start` (seconds, at most 48 hours)
  is where HLS begins: a resume point, or a seek past what is made.
- The server's own player says once what the file holds, then: the file as it is
  when the device plays its container, picture and sound (`"how": "file"`);
  else HLS (`"how": "hls"`) of fMP4 segments of 6 seconds in an EVENT
  playlist - picture and sound copied in where HLS carries them and the
  device plays them (`"work": "remux"`: H.264 or HEVC, tagged `hvc1`; AAC,
  AC-3, E-AC-3), a sound the device does not play or HLS does not hold made
  E-AC-3 or AC-3 with its channels kept where it has more than two and the
  device plays that, else AAC in stereo. Every sound of a film comes along, each a rendition of its
  own in the master playlist. A picture that has to be made H.264 is
  `"work": "convert"`: at most 1080 lines and 60 frames a second, half
  pictures made whole. A server whose player is from before its encoder
  answers `501 no_converter`. `415 cannot_play` when
  nothing the device plays will do.
- `201` `{"play": "p_…", "how", "duration", "expires_idle": 120, "url",
  "resume", "subtitles"}` - `resume` where the profile the device watches as
  got to in the file (19.5), so it can choose where to start; `subtitles`
  its text subtitles (19.6) -, and for HLS `work`, `start` (where it really
  begins, 19.6), `making`, `done`, `failed`, `why` (what the server's app
  says of it, as a key of its words: `own_why_disk_full`...; `null` when it
  has none), `max_height`, and where the file has subtitles that are
  pictures `drawable` (`[{"burn", "lang", "name", "forced"}]`) and `burn`, the
  one drawn in now. `url` is the
  file's or the playlist's address, with the play's key in its path: an
  HLS player resolves the segments against the playlist's address and drops
  a query, so the key cannot be one. The key is 128 bits from `secrets`, kept
  only as its SHA-256 and compared in constant time, never logged; a wrong
  one counts towards the address's lock-out (8.2).
- One play per device - a new one ends the one before. It ends 120 s after
  its last read (`GET …/play/<play>` renews it while paused), when the
  device ends it, when the device is revoked or the file no longer shared
  with it, or with the server. Its folder (0700, in the app's cache) goes
  with it; what a crash left is swept at the next start - never the folder of
  another copy of the app that runs, which holds a lock in it
  (`core/run_folder.py`).
- The playlist is waited for up to 5 s while the conversion starts; past that,
  while it is still at work, the playlist and `init.mp4` answer `503 starting`
  with `Retry-After: 2`, so the device shows that it is preparing and asks
  again - a slow computer is never taken for a missing file. A segment not
  made yet is not waited for (`404`; the EVENT playlist lists only what is
  made). `404` otherwise means the play is gone; a play whose conversion
  failed answers `502 convert_failed` (`disk_full` when the disk filled
  meanwhile). The server defaults to a conversion for every six
  processors, one at least and four at most, and two remuxes at
  once (a sound made over counts as one). Each limit is adjustable from 1 to 16 on the server computer.
  Excess jobs receive `503 busy` with `Retry-After: 30` and the `limit`. Existing jobs finish
  when a limit is lowered. Direct reads use no slots. No conversion starts,
  and a running one stops, when the cache's disk has less than 2 GB free
  (`507`).
- A picture made over is made no further than 15 segments past the last one
  asked for, one more each time the playlist is: a film is not converted to
  its end for somebody who left after a minute. A seek further than that is a
  new play with `start`.
- The conversion is the app's own player's (`core/own_convert.py`), in the
  server's process: it reads the file alone - one that turns out to be a
  playlist is refused, nothing it names is fetched. The file's text
  subtitles go beside it (19.6).

### 19.4 The desktop

A desktop paired with the server, not as a child's device and not in a kids
profile, has a row *Home server · <name>* in Local files. Picked, it asks the server
for what it shares and shows its films, series and other videos as three
folders; a file plays from the server through the app's own relay on
loopback (pinned TLS, `Range`), as the server's recordings do, its resume
point this profile's, nothing in History. Nothing is asked before the row is
picked.

*Built after 2.0.0.* Such a desktop can also download a file to watch
without the network: Download on its card's menu or the detail column's
button puts it in the app's downloads (`core/downloads.py`), one at a time
with the rest. It is the original file, never converted, read from
`GET /api/v1/library/items/<id>/file` with the device's token in its
`Authorization` header over the pinned key (`core/server_download.py`),
`Range` carrying on a cut; its name, year and plot come from
`GET /api/v1/library/items/<id>`, its posters from `…/poster`. The job is
kept by the server's id and the file's library id, never an address; the
file lands under Movies or Series/<the series> with a sidecar holding no
address and no login, and plays from it with the same resume point as when
it streams. A read counts in the server's media traffic, not as a tuner or
a session (no provider is read). The server's `401`, `403`, `404` or
`410` - revoked, no right to watch, a kids device's, no longer shared -
ends the download at once; the server ends a read itself as the device's
pairing goes (`still_yours` asks every second). Nothing is downloaded while
viewing privately, nor from a server this computer is not paired with.

### 19.5 Where a file got to

*Built after 2.0.0 (`services/server_library.py`).* A film paused on the TV
goes on from there in the app on the server's computer, and the other way
round, for one's own files too. The profile a device watches as (9.6) has
a resume point for each shared file - the very one the app's Local files
keeps for it: the profile's resume points of the source the app uses now
(`resume_positions_<source>`, the group `local`), under the file's path, so
the server and the app read and write one point. A device is told a file by
its id alone, never that path.

- **`resume`** - `{"position", "length", "at"}` in seconds and Unix time,
  or `null` (none, or no profile chosen) - in a file's details, each episode
  of a series' details, and a new play's answer.
- **`PUT /api/v1/library/play/<play>/position`** `{"position": 1830.5,
  "length": 6420}` (numbers; the length at most a week, the position within
  it) - every half minute or so while it plays, on a pause, and before it
  ends the play; it renews the play too. The device's own play alone (`404`
  for another's). `{"kept": true}`, or `false` where no point stands now:
  in the first minute and from 95 % on - begun, or done - as the app keeps
  one, and while the computer that hosts the server views privately.
  `409 no_profile` while the device watches as nobody; `501 unavailable`
  where the server keeps no resume points.
- **`GET /api/v1/library/continue`** - the files under way that the device
  sees, newest first, at most 50: each as a page lists it (`kind` `film`,
  `episode` or `video`) with its `resume` and `"library": true`, an episode
  with `series_name` too. A kids device only the folders for kids. What the
  app played on the server's computer counts as much as what a device did.
  `409 no_profile` while the device watches as nobody.
- **`DELETE /api/v1/library/continue/<id>`** - a file off Continue
  watching, here and in the app (`204`).

A library file has no source, so it is not in `GET /api/v1/continue`
(9.6), which lists one source's films and episodes; a client that shows
one Continue watching asks both. Honest limits, beside 9.6's: a file shared
under another spelling of its path than the one Local files lists it by
has two points; and the point is kept with the source the app uses now, as
Local files keeps its own - after the app switches to another source it
shows the point again once it is back on that one.

### 19.6 Subtitles

*Built after 2.0.0 (`services/server_subtitles.py`).* A file's text
subtitles go to a device with it: the subtitle files beside it, and - in
HLS, where the picture and sound are made anew - the text tracks inside it.

- **Beside it.** In the video's own folder, a file named as the video is,
  then words, then `.srt`, `.vtt`, `.ass` or `.ssa`: `Film (2020).srt`,
  `Film (2020).sv.srt`, `Film (2020).swe.forced.srt`, `Film (2020).en.sdh.srt`,
  `Film (2020).English.srt` - the words read as its language (ISO 639-1 or
  639-2, or an English name) and its kind (`forced`; `sdh`, `hi` and `cc`
  for the deaf and hard of hearing); and in a folder holding that one video,
  the subtitle files of a `Subs` or `Subtitles` folder in it (`2_English.srt`,
  as releases pack them), for an episode those of `Subs/<the episode's own
  name>/`. A plain file each, never through a link, at most 4 MB; read as
  UTF-8 (UTF-16 with its byte order mark), else as Windows-1252.
- **Inside it** (HLS alone): the text tracks the player finds (SRT, ASS,
  SSA, WebVTT, MP4's own), with their language, title and whether the file
  says forced, default or for the hearing impaired. Picture
  subtitles (PGS, VobSub, DVB) are not carried: they would have to be burnt
  into the picture.
- At most 30 tracks a play: those beside it first, by name, then those
  inside it. Each is `{"id": "s0", "lang": "sv", "name": "Swedish",
  "forced": false, "sdh": false, "from": "beside"}` (`from` `inside` for a
  track inside); `lang` the two-letter code where there is one, else the
  three-letter one, else `null`; `name` the track's title, else the
  language's name in English, else "Subtitles", each name once.
- **`"how": "file"`**: the answer's `subtitles` are the files beside it,
  each with `url` - `…/library/play/<play>/<key>/s0.vtt`, the whole file as
  WebVTT. Tracks inside the file are the player's to read.
- **`"how": "hls"`** with subtitles: `url` is `…/<key>/master.m3u8`, a
  master playlist with one `EXT-X-MEDIA` per track (`TYPE=SUBTITLES`,
  `GROUP-ID="subs"`, `NAME`, `LANGUAGE` where known, `DEFAULT=NO`,
  `AUTOSELECT=YES`, `FORCED`, and for the hearing impaired Apple's
  `CHARACTERISTICS`) and the play's own `index.m3u8` as its one variant
  (`CODECS` as the player says them, `BANDWIDTH` from the file's size at
  least); while the conversion starts it answers `503 starting` as `index.m3u8` does (19.3). A file
  with several sounds is given the master playlist too; with one sound and
  no subtitles `url` is `index.m3u8`. A track's playlist
  (`sN.m3u8`) has one WebVTT segment for each segment of the picture, of the
  same length, as many as the picture has (EVENT, and ENDLIST with the
  picture's). A segment (`sN-NNNNN.vtt`) holds every cue that shows during
  it, with its whole time (RFC 8216, 3.5), and `X-TIMESTAMP-MAP=MPEGTS:90000,
  LOCAL:00:00:00.000`: the pictures' times begin at 1 s, so a cue's time 0
  is where the play begins. The answer's `subtitles` list the same tracks, without `url`.
- **Where a play begins.** With the picture copied, HLS begins at the key
  frame at or before the moment asked, up to several seconds before it. That
  frame is found first (`own_convert.keyframe_at`) and the answer's
  `start` is it, so the subtitles, and the position a device reports
  (19.5), are the file's own times. A converted picture begins where asked.
- **A track inside** comes out of the same read as the picture, a part of
  it with each segment. A segment waits up to 10 s for its words, then goes
  with what there is.
- **The words** are plain: the tags `<i>`, `<b>` and `<u>` kept, every
  other dropped (ASS's `{\…}` too; its `\N` a line break); `&`, `<` and `>`
  written as WebVTT's entities; no empty line inside a cue; at most 20 000
  cues a track and 500 characters a cue. Read as from outside, fuzzed.

Honest limits: picture subtitles are not shown; a file neither in UTF-8 nor
in a Western European encoding reads wrongly; and from a moment in the middle, a
track inside does not show a cue that began before the play did.

### 19.7 Shared virtual channels

The owner chooses **Share through the home server** for individual
channels. All channels start unshared. Sharing a channel leaves its
folders and all other channels private. The choice stays with the
schedule on this computer, outside sync and backups. It applies while
the owner's adult profile is active, virtual channels are enabled and
neither the profile nor parental controls have a PIN. Private viewing
and demo mode in the hosting window suspend sharing.

The `virtual` capability in authenticated `info` indicates support. Both
routes require the paired device's bearer token and `watch`. Kids
devices, devices watching as a child, browsers and the local command
credential have no access. There is no tuner, playlist or DLNA route.

`GET /api/v1/virtual` returns the server's Unix time in seconds and up
to 24 channels. Each has a 32-character lowercase hexadecimal ID, a name
and up to 12 consecutive slots, starting with the current one. An
unavailable programme ends that guide. A channel whose current slot is
unavailable is omitted. For example, a guide with one available slot
could look like this.

```json
{"now": 1800000042.5, "items": [
  {"id": "abd13b582a124ae2ab1872d8e4243b89", "name": "Sunday",
   "guide": [{"title": "The lake", "start": 1800000000, "end": 1800001200, "fmt": "mp4"}]}
]}
```

For `GET` or `HEAD /api/v1/virtual/<id>/<start_ms>`, use the current
slot's `round(start * 1000)` in decimal. The server independently checks
the schedule. A stale or future slot returns 404. The desktop asks for
the guide again when joining or changing programmes, plays through its
authenticated loopback relay and seeks to `now - start`. This creates no
resume point. The whole video can be read or saved while on air, using
the same byte ranges as a recording. Revocation cannot recall bytes a
device already received.

Each request checks the selected file against the registered folder,
busy jobs and saved file identity. The server verifies the open file
descriptor and container header before sending data. During a transfer
it checks the pairing, profile, sharing choice, slot and file again
every second. Recordings must be finished and pass the same channel
restrictions as in 10.2, even if the recordings folder also appears in
Local files. For a recording that names a channel, a non-admin device
needs the server to have already loaded that source's channel list.
The server reapplies its current filters to that list. These routes
never contact a provider.

### 19.8 Keeping a file: downloads

A device's app may keep a film, an episode, a video or a recording to play
without the server, where `capabilities` names `downloads` and the device's
`download` is `true` (6.3). Every request carries the device's token in its
header, as all others; no address has a key in it.

- **The file** is `GET library/items/<id>/file` or `recordings/<id>/file`:
  the file as it is, never converted. `HEAD` says its size and type first.
- **Going on after a stop.** Both answer with a strong `ETag`: 20 hex digits
  that change with the file's size or time of change and say neither. Ask for the
  rest with `Range: bytes=<have>-` and `If-Range: <the ETag, quotes and all>`:
  `206` with the rest where the file is the same, `200` with the **whole**
  file where it has changed - throw away what you have. `416` where nothing
  is left to fetch. A date in `If-Range` always gives the whole file.
- **Its subtitles.** `GET …/<id>/subtitles` answers `{"items": [{"id": "s0",
  "lang": "sv", "name": "Swedish", "forced": false, "sdh": false, "from":
  "beside", "url": "/api/v1/library/items/<id>/subtitles/s0.vtt"}]}` - the
  files beside it, as a play lists them (19.6); `url` is the whole file as
  WebVTT in UTF-8 (`HEAD` too). The numbers are the list's own: fetch the
  files right after it. An empty list where there are none. The text tracks
  inside the file come with the file.
- **What was watched without the server** (`capabilities`
  `library_position`): `PUT /api/v1/library/items/<id>/position`
  `{"position": 1830.5, "length": 6420, "at": 1767312000}` once the server
  answers again - a play's position (19.5) and `at`, the Unix time it was
  left there; one ahead of the server's clock counts as now. The later of it
  and what the profile already has stands, and the answer says which:
  `{"kept": true, "resume": {"position", "length", "at"}}`. `kept` is
  `false` and `resume` `null` where no point stands now: in the first minute
  and from 95 % on, as a play's. Sending the same again changes nothing.
  `404` the file is gone or no longer shared (drop it), `409 no_profile`,
  `422`, `501` and `503` as for a play. It is kept for the profile the
  device watches as **when it is sent**: an app that changed profile since
  sends it once it is back on that one, or drops it.
  A file finished, or taken off Continue watching, since `at` stays so: an
  older place is not taken. A recording
  has no place on the server (10.2): its place stays on the device.
- **One at a time.** An app keeps one file at a time (the server lets a second
  request through, for the end of the same file). At home it may do so while
  the same device plays from the server: a file's read takes no session and no
  provider's connection, and the server neither refuses nor slows it for what
  the device plays. The network is shared, so the app gives way by itself
  while its player runs short. From outside the home it waits until nothing
  plays. Each read ends as above, and counts towards the device's ordinary
  requests (`429` with `Retry-After`), so ask for large parts.
- **Errors**: `404` the file is gone or no longer shared; `403` `scope` or
  `kids`; a read ends when the device is revoked. What is kept is the app's.
- A provider's films and series are not kept through the server.

## 20. Music on the home server

Client contract for the optional v1 extension. A client must discover it
at runtime. A nightly number, the presence of video files and a server
with a window do not imply music support.

[Example responses](music-examples.json) from a four-track test album
include artist, album, track and playlist pages, the ordered songs of
one playlist, and both forms of the play response. The play ids and keys
are placeholders.

### 20.1 Discovery and access

Look for the exact string `music` in the authenticated
`GET /api/v1/info` → `capabilities` array. Without it, hide server music.
It requires an adult device with `watch`, shared folders (19.1) and the
server's explicit music sharing switch, initially off. No other folder,
IPTV subscription, public share, Xtream login, tuner, provider session or
resume store participates. Enabling music also shares the chosen viewer's
music playlists as described below. An unavailable library, hidden id or
child device gets 404. Recheck on reconnect, revocation or a change of viewer.

All paths below start with `/api/v1/music`. Use the usual pinned TLS
connection at home and away, with the paired device's bearer token.
All strings are plain text. Ids are opaque, scoped to this server.
Never construct file paths, send a device token elsewhere or follow
redirects to fetch a cover or sound. Never log playback URLs.

### 20.2 Catalogue and covers

- `GET /status` returns the music scan, also available as the optional
  `scan` object on catalogue pages. It has the same access checks as
  albums and needs no viewer. Example while reading the second folder:

  ```json
  {"walking":true,"ready":false,"failed":false,"limited":false,"refreshing":false,
   "left_out":0,"folder":2,"folders":3,
   "read":25,"total":100,"artists":3,"albums":5,"tracks":51}
  ```

  `folder` is one-based within the folders being scanned this time.
  `read` and `total` count files examined in the current folder and
  files to examine there. Show a search message when the total is zero.
  The three catalogue counts describe what can be browsed already.
  A rescan can keep the previous catalogue available. No paths are sent.
  When `walking` is true, keep visible results and refresh status every
  2–3 seconds while the music screen is visible. Once it stops, reload
  from the first page. `failed` means the scan was incomplete, for
  example because a share was inaccessible. If `limited` is true the
  song or directory cap cut the scan short. Keep the available tracks and
  suggest checking the per-folder limits in Home server settings. Video
  limits do not mark the music scan incomplete. `walking` is the first
  reading alone. Once every folder has a whole list, `ready` is true and
  stays so: the server keeps the lists over a restart and gives them at
  once, and a later reading behind them says `refreshing: true`, whose
  results come with the next load. `left_out` counts folders inside the
  shared ones that could not be opened; the rest is whole and `ready` is
  true - unless no song was found at all, which is `failed`. A folder that
  did not answer keeps the songs known in it on the list, and the server
  reads the share again by itself within minutes. A server before these two
  fields sends neither. A complete empty catalogue
  has `ready: true` and `tracks: 0`. On older servers without `scan` use
  the page's `walking` flag. For a 503 with code `starting`, respect
  `Retry-After` and retry the request while the screen remains visible.
- `GET /artists`, `GET /albums`, `GET /tracks`, `GET /playlists`.
- All four return `{"items":[], "total":0, "next":null, "walking":false}`.
  Use `limit` (1–500, default 100), the opaque `cursor` from `next` or
  start again on 410. While `walking` is true the index may be incomplete.
  `q` matches words without case or accent distinctions. Search tracks
  by title, artist or album. Search albums by title or artist.
- `sort=name` or `sort=name_desc` everywhere. Artists and playlists default
  to name. Albums also accept `artist` (default), `newest` and `oldest`
  by year. Tracks also accept `artist` (default), `album`, `newest`,
  `oldest`, `longest` and `track` (disc, then track number).
- Filter albums or tracks by `artist=<artist id>`. Filter tracks by
  `album=<album id>` (default disc and track order) or
  `playlist=<playlist id>` (default saved order). One filter per request.
  Unsupported sorts and filters return 422. Use the same query on every page.

Each row has one of the following shapes. Empty strings or zero denote
missing tag values. Duration is seconds as a number, possibly fractional.
Cover is a relative path or null. Artist ids group albums by album artist,
including compilations. A track's displayed artist can differ.
`size` is the file's bytes as the scan read it, and an album's the sum of
its songs; 0 where it is not known, for an album too where one song's is
not. Servers without `music_downloads` (20.7) send none.

```json
{"id":"ar_…","name":"Example","albums":1,"tracks":9,"cover":"/api/v1/music/tracks/t_…/cover"}
{"id":"al_…","title":"Example album","artist":"Example","artist_id":"ar_…","year":2026,"tracks":9,"duration":2112.5,"size":254803968,"cover":null}
{"id":"t_…","title":"Example song","artist":"Example","artist_id":"ar_…","album":"Example album","album_id":"al_…","disc":1,"track":1,"year":2026,"duration":210.5,"size":28311552,"format":"flac","cover":"/api/v1/music/tracks/t_…/cover"}
{"id":"ml_…","name":"Evening","tracks":9,"revision":"…","cover":null}
```

`GET` or `HEAD /tracks/<id>/cover` returns JPEG or 404. Use a placeholder
on a miss. The server checks the shared folder and then the track's
embedded image. With **Look up missing album art online** enabled, the
server can search Apple using the artist and album tags and return a
matching image through this same authenticated route. Private playback
and offline mode suppress the lookup. A miss can be temporary. Avoid
persisting 404s across visits. No Apple or TMDB key, image search or
third-party URL is needed on the client.

### 20.3 Sound and seeking

- `GET` or `HEAD /tracks/<id>/file` serves the original, including FLAC,
  with single byte ranges (206, 416 for an invalid range). No conversion
  slot or play is needed. A client able to supply a bearer token on every
  read can use this route directly. Its `ETag` and `If-Range` are in 20.7.
- For native players prefer `POST /tracks/<id>/play` with JSON
  `{"can":["flac","mp3","m4a","aac","wav","aiff"],"start":0}`.
  The list names file extensions the client can play directly, lowercase
  without dots. The client must also accept AAC stereo in fragmented MP4
  HLS. Send `"can":[]` to force AAC, including after a decoder refusal.
  `start` is seconds, 0 to 172800. New selections start at zero.
- 201 returns the library play of 19.3, for example
  `{"play":"p_…","how":"file","url":"/api/v1/library/play/p_…/…/file","duration":210.5,"expires_idle":120}`.
  Duration may be unknown. For `file` seek on the player with byte ranges.
  For `how:"hls"`, use the returned playlist URL and `start` offset,
  seek inside the available timeline or request another play with the
  desired absolute `start`. The latter replaces the previous play.
  Conversion uses the server's conversion quota. A missing converter returns
  501, an unreadable format may return 415. Respect 503 and Retry-After.
- Use only the returned keyed path under `/api/v1/library/play/` on
  the same pinned server. Its key authorizes media requests **without**
  the bearer token. Keep that key in memory. Use the bearer token for
  `GET /api/v1/library/play/<play>` to renew (every 60 seconds when paused)
  and `DELETE` on stop. One library play per device. Do not start the next
  keyed play ahead of the current song or write a video resume position.

### 20.4 Personal playlists

Use the paired device's selected server viewer (9.6). Without one, playlist
requests return `409 no_profile`. Catalogue and audio remain usable. A
playlist belongs to that profile on the server desktop. Refresh on opening,
foregrounding and after edits. Keep the transient play queue, position and
sorting local. A playlist may contain only shared tracks. Do not publish a
desktop list with unshared or missing songs, even its name.

- `GET /playlists` returns the page above. Read a playlist's ordered songs
  with `GET /tracks?playlist=<id>`.
- `POST /playlists` with `{"name":"Evening","tracks":["t_…"]}` creates
  one (201). Use an empty array for an empty list.
- `PUT /playlists/<id>` with
  `{"name":"Evening","tracks":["t_…"],"revision":"…"}` replaces its name
  and ordered contents (200). Send the full list, never a filtered page.
  Both writes return the playlist row. Use its returned id after a rename.
- `DELETE /playlists/<id>?revision=<revision>` returns 200 with
  `{"deleted":"ml_…"}`. Removing a list never deletes its files.
- Names have 1–100 characters, at most 2,000 distinct track ids per write,
  subject to the 64 KiB body limit. Invalid input returns 422, unavailable
  ids 404. On 409 for a duplicate name or stale revision, refresh before
  asking the person how to continue. Never silently overwrite another edit.

### 20.5 Starred songs

Check for `music_favorites` in the authenticated info capabilities. The
routes below are relative to `/api/v1/music` and use the same permissions,
selected server profile and pinned connection as playlists, at home and
away. A missing profile gives 409 `no_profile`. Child devices and disabled
sharing have no access. Older servers without this capability still play
music.

- `GET /favorites` returns 200 with `{"tracks":["t_…","t_…"]}`, newest
  first. Resolve the opaque ids against the shared catalogue. Hidden and
  temporarily unavailable files are omitted, never cleared by this read.
- `PUT /favorites/<track-id>` stars one shared song. No body is required.
  The response is 200 with `{"id":"t_…","favorite":true}`.
- `DELETE /favorites/<track-id>` removes one star and returns the same
  shape with `favorite:false`. Both writes are idempotent. An unknown
  track gives 404. Adding beyond 20,000 stars gives 413 `too_large`.

Show one **★ Favorite songs** entry (**★ Favoritlåtar** in Swedish).
Earlier phone builds used a playlist named exactly `Star`. The server
merges its songs with the selected profile's stars, removing duplicates
and keeping references to unavailable songs. When using `music_favorites`,
omit this exact alias from playlist listings and use only the favorites
routes for stars. Never create or delete a playlist to migrate favorites.
For compatibility a pre-existing `Star` playlist mirrors shared favorites
and its revision changes when they change. Ordinary playlists are separate.

Refresh on viewer change, foreground and when opening Favorite songs. Apply
individual writes, never replace the whole list from a stale client.
The server desktop reads these changes while music or playlists are open.
Favorites do not sync playheads or consume IPTV connections.

### 20.6 The desktop app as a client

A desktop paired with a server (13.1) shows the server's music in its own
Music place, beside the computer's own and never mixed with it
(core/server_songs.py, ui/mw_music_server.py): **Library** in the left
column - This computer, Home server · <name>, each with its albums' count
- only while `music` is among the authenticated info's capabilities, never
for a child's device or in a kids profile. It reads `GET /status` as the
place shows and `/albums` and `/tracks` in pages of 500 only once the
server's library is the one shown; an album is the server's own (its
`album_id`), a cover the JPEG of `GET /tracks/<id>/cover` kept in the app's
cache, and a song plays from `GET /tracks/<id>/file` through the app's
relay on loopback (pinned TLS, byte ranges, the token never in the address
the player is given). A server that cannot be reached is said nowhere
outside that library.

Each profile of the computer says which of the household's profiles it is
on the server (9.6; core/server_viewer.py, ui/mw_music_viewer.py), and the
server's library then has that viewer's playlists (20.4) and starred songs
(20.5; the star only where `music_favorites` is among the capabilities).
It is found without asking where it can be - the profile it chose before
on this server, else its namesake, else the household's only grown-up
profile; with one profile on the computer, what the device watches as
already - and chosen with `PUT /viewer` on a profile switch. A profile
with a PIN is never chosen that way: the server's Playlists say "Choose who
you are…", nothing pops up, and the PIN is asked for when the person
chooses; no PIN is kept on the computer, only which profile
(`home_server_viewer`, the profile's own, never synced or in a backup).
Playlists are changed one at a time, each from the playlist as last read
with its revision, so a change made on a phone meanwhile is refused
(`changed`), read again and said; a star is one `PUT` or `DELETE`. The
alias `Star` is never created or renamed to. The computer's own playlists
and stars stay its own: a playlist holds the songs of its own library
alone.

### 20.7 Keeping a song: downloads

An app may keep a song or an album to play without the server, where
`capabilities` names `music_downloads` and the device's `download` is `true`:
the same right, and the same switch, as for films (6.3, 19.8).

- **The file** is `GET /tracks/<id>/file`, one at a time, with the device's
  token and no play. It answers with the strong `ETag` of 19.8 and keeps its
  rules: `Range: bytes=<have>-` with `If-Range` gives `206` and the same
  `ETag` where the song is the same, `200` with the **whole** file where it
  has changed. `HEAD` says the `ETag` and the length, which is the one to
  trust: `size` in the lists is from the last scan.
- **The cover** is `GET /tracks/<id>/cover`, without a play too.
- **Without `music_downloads`** the file comes without an `ETag`, and a part
  is given even where the song has changed: offer no downloads there.
- The server keeps no place in a song, and gives no lyrics here.

## 21. Subsonic for music apps

*Built; answers only while music is shared (20.1).* Music apps speak the
Subsonic API, and the newer ones its OpenSubsonic extensions. The server
answers it for the music of section 20 alone (services/server_subsonic.py),
on server mode's port 3675 under `/rest/`, plain http as the Xtream output
(12): the home network and WireGuard's tunnel, never the internet. Nothing
else is reachable through it - no video, channel, recording or setting.
While the songs are not shared every `/rest/` path is a 404; while the
API is off (`--no-api`) a 503.

### 21.1 One API key per music app

The admin makes a key for each app (`kind: "subsonic"`, scope `subsonic`):
on the server's page (Logins, *A music app (Subsonic)*) or with
`POST /api/v1/devices` (`{"kind": "subsonic", "name": "Phone"}`, answered
with `key`). It is 28 characters of the pairing code's alphabet from
`secrets` - about 138 bits -, shown once in groups of four
(`K7MP-4RXT-…`), kept only as its SHA-256 and looked up in constant time
against every key's; any case, with or without the "-". It is never a kids
device. Each key is revoked alone, and a song being read stops within
`ALIVE_S` once it is.

The app sends it as OpenSubsonic's `apiKeyAuthentication` has it:
`apiKey=<key>` in the query, or in a form body (`formPost`), without `u`.
The old Subsonic login is never taken - there is no password:

| Sent | Answer |
|---|---|
| `apiKey` alone | the method's answer |
| `p`, or `t` and `s` | error 42, *mechanism not supported* |
| `apiKey` and `p`, `t`, `s` or `u` | error 43, *conflicting mechanisms* |
| none | error 10, *required parameter missing* |
| a key that is not one | error 44, *invalid API key*, after 0.25 s, counted towards the address's lock-out (ten a minute: 429 for every request of that address) |

`getOpenSubsonicExtensions` needs no key, as the extension says, and
lists `apiKeyAuthentication` and `formPost`, version 1 each.

### 21.2 What it answers

Every answer is `subsonic-response` (`status`, `version` 1.16.1, `type`
`dopeIPTV`, `serverVersion`, `openSubsonic: true`), XML unless `f=json`;
an error is HTTP 200 with `status: failed` and its `error` (`code`,
`message`). Ids are the catalogue's own (20.2: `ar_`, `al_`, `t_`), one
music folder, id 1.

| Method | Answer |
|---|---|
| `ping`, `scrobble` | ok - nothing is kept |
| `getLicense` | valid |
| `getMusicFolders` | the one folder |
| `getIndexes`, `getArtists` | artists by their first letter, "#" for the rest |
| `getArtist`, `getAlbum`, `getSong`, `getMusicDirectory` | as Subsonic has them |
| `getAlbumList2` | `newest` (the newest file), `alphabeticalByName`, `alphabeticalByArtist`, `random`, `byYear`; `frequent`, `recent`, `starred`, `highest`, `byGenre` empty |
| `getRandomSongs`, `search3` | the songs asked for; search folded, every word |
| `getScanStatus`, `getUser` | the scan; the key's name, stream and download only |
| `getPlaylists`, `getStarred2`, `getGenres` | empty: a key has none |
| `stream`, `download` | the song's original file, whole or one byte range - never converted |
| `getCoverArt` | a JPEG of the song's, album's or artist's cover (20.2), at the next of 64, 128, 256, 400 or 600 px to `size` |
| anything else | error 0 |

A song carries `id`, `parent`, `title`, `album`, `artist`, `track`,
`discNumber`, `year`, `coverArt`, `size`, `contentType`, `suffix`,
`duration`, `albumId`, `artistId`, `type`, `mediaType` and `isVideo` -
never a path. A value it has none of is left out. Lists are at most 500
rows a request (`size`, `*Count`; `offset`, `*Offset`).

### 21.3 What holds it

- A request is read as from outside: at most 4096 characters of query
  and body, 32 fields, 256 characters a value (414, 400); a form body
  only `application/x-www-form-urlencoded` (415, 413).
- Home addresses only, a shut-out address refused, then no web page
  (`Sec-Fetch-Site`, `Origin`) and no Host but the home's (403); a budget
  per address and one for every address together, the covers one of
  their own (429).
- A file is found by its id among the songs shared now, opened inside its
  folder and never through a link; no path is sent or taken.
- Words from tags are plain text: escaped in XML, a character XML cannot
  hold left out; never markup.
- The key is never logged (`apiKey` is among the masked parameters, the
  key registered with the mask); a song's start is logged without its
  title. Plain http as the rest of 3675: whoever reads the home network's
  traffic reads the key and the songs (docs/SECURITY.md).

## 22. The web player (built)

The home server watched in a web browser, at `/web/` on server mode's own
port (3675) - issue #28, decision 8. *Built:* `services/web_player.py` (the
door, pairing, the signed requests, the pictures), `services/web_asks.py`
(a browser asking to watch), `services/web_play.py`
(what a browser plays), `services/web_lists.py` (what it lists),
`core/web_page.py` with `core/web_page_js.py` and `core/web_page_hls.py`
(the page), `services/web_live.py` (what the server plays and what may be
opened now, 22.8).

### 22.1 Who reaches it

- Off until the person turns it on: one switch, *Web player*, among the
  server's outputs (`nerd_server_web`; the server's page, Nerd's server
  card, the app's server window, `PATCH /api/v1/settings` `"web"`), and only
  while server mode runs. Off, `/web/` is a 404. The paired API (section 8)
  must be on: its devices and pairing are the web player's (503 without it).
- This computer's own networks and Nerd's other networks
  (`home_net.LocalNetworks`, as the tuner's), and a device through
  WireGuard's door (`wg_keeper`, `home_gate.from_away`) - never the
  internet, whatever the settings say for the tuner (403).
- The Host it came under a home name or an address, never a rebinding
  page's public name; a web page of another site refused (Fetch Metadata,
  an Origin not the server's own) - both 403, before anything is counted.
- `home_gate.front`'s budgets: the page's requests, the media and pictures,
  and pairing and asking to watch each a bucket per address and one for
  every address together (`RATE`, `MEDIA_RATE`, `PAIR_RATE`; 429); the
  lock-out after wrong tries is
  the one the server's other doors share - a wrong pairing proof, a wrong
  signature, a wrong play key or a signed picture address that is wrong in
  time each count as a wrong token, never this computer's.

### 22.2 A browser asks to watch

The first thing the page offers a browser that is not paired is **Ask to
watch** - nothing to type on a TV. It is let in the way the server's page
lets a browser in (`home_server.PageKeys`), and the person decides where
the server is run:

1. `POST /web/api/ask` (no body; the pairing budget) answers `{"request",
   "code", "seconds"}`: a request of 24 bytes from `secrets` (32 characters
   of base64url) the browser holds, and a short code it shows large -
   `CODE_LEN` (4) characters of `CODE_ALPHABET`, no look-alikes. The code
   lives `ASK_S` (120 s); at most `ASKS_MAX` (4) wait at once (503 with
   `Retry-After` past them; this computer's own browser never kept out),
   one per address - a new ask from an address puts its last one away. The
   server keeps the request's SHA-256 alone, in memory alone; neither it nor
   the code is logged.
2. The person is asked, never the browser's own word: the server's window
   (a decision card naming the browser's address; its *Review…* asks
   "Let the browser showing 7K3F watch?" with what its User-Agent says it
   is - a name from the server's own short list, said as unproven -, Deny
   the default and Escape's, Allow, and *Allow for a child…* while the
   household has kids profiles; never in a kids profile), a paired admin
   computer (`GET /api/v1/web_requests` lists `{"items": [{"code", "from",
   "seconds", "browser"}], "profiles": [{"id", "name"}], "web": [the web
   player's addresses]}`; `POST` `{"code", "allow", "profile"?}` answers
   `{"allowed", "kids"}`, 404 for no ask with that code, 422 for a profile
   that is no kids profile; `admin` scope alone), or `dopeiptvctl web`
   (`--profile NAME` for a child): each waiting browser by its address and
   code, allowed on `y` alone. A server without a window says in its log
   that a browser asks, and the command that answers it.
3. The page looks again every 2 s: `GET /web/api/wait` with the request in
   `X-Dopeiptv-Request`, from the address it asked from alone (another
   address's look is a 410 and leaves the ask be). Waiting: `{"state":
   "waiting", "seconds"}`; denied: `{"state": "denied"}`, once; run out,
   cancelled, never made: 410 `{"state": "gone"}`. Allowed - once, the ask
   then gone -: the device is made at that moment (`ApiServer.admit_web`;
   a browser that never comes back for it leaves no device) and the answer,
   `no-store`, hands its key over: `{"state": "allowed", "device_id",
   "key", "kids", "server"}`. The key is 32 bytes from `secrets`, 64 hex
   digits, kept and used as a paired browser's `K_web` (22.4).
   `POST /web/api/cancel` with the same header takes the ask back.

The device is the same as a paired browser's: kind `browser`, `watch`
alone, a kids device of the kids profile chosen; named by what its
User-Agent says ("Firefox · Linux"), else *Web browser*. Allowed over plain
http, its key crosses the home network once, in that answer (22.7); the
pairing code's way (22.3) never sends it.

### 22.3 Pairing a browser with a code

The page's second way, under *Have a pairing code?*: a browser is a paired
device, made with the same live code a device would use (7.1) - typed on
the page, which the person opens from the link shown beside the code where
devices are added. The page asks `GET
/web/api/hello` (the server's name, `sid`, the rounds; nothing secret) and
works out the keys as a device does (7.2: PBKDF2-HMAC-SHA256 and HKDF, in
plain script - a browser's own crypto is there only over https). A browser
has no certificate to bind to, so `F` is a label of its own:

```text
F_WEB  = SHA-256("dopeIPTV web player v1")
p_d    = HMAC-SHA256(k_device, "pair-request" || F_WEB || sid || n_d || SHA-256(canonical(device)))
p_s    = HMAC-SHA256(k_server, "pair-answer" || F_WEB || sid || n_d || n_s || device_id)
K_web  = HMAC-SHA256(k_server, "web-key" || sid || n_d || n_s)
```

`POST /web/api/pair` takes `{"nonce", "device", "proof"}` as 7.2's body and
answers `{"device_id", "kids", "nonce", "proof", "server"}`; the page checks
`p_s` before it keeps anything. `K_web` never crosses the network: both
sides derive it once the proofs checked out, the browser keeps it (64 hex
digits) in its localStorage, the server in the device's `token_sha256`.
A proof made over `F_WEB` is no proof over a certificate's `F` and the
reverse, so neither way's pairing opens the other.

The device is kind `browser` with scope `watch` - and `recordings`, where
the code let it see them - whatever more the code offered; a kids device of the code's kids profile as any other. Web pairing
never turns reach from away on, and the API cannot make a browser (a device
naming the kind is kept as `other`); a browser cannot be given `control`.
Browsers are listed and removed where the server's devices are: removed,
its next request - a list, a picture, a segment - is refused and its plays
end. The page's *Forget this browser* removes its own device.

### 22.4 Signed requests

Every request under `/web/api/` but `hello`, `pair`, `ask`, `wait` and
`cancel` is signed as the
phone remote's are (`core/phone_remote.check_signed`): HMAC-SHA256 under
`K_web` of the method, the address as sent, the time, a nonce and the body,
in `X-Remote-Time`, `X-Remote-Nonce` and `X-Remote-Sign`, the device in
`X-Remote-Device`; within the signing window (60 s), each nonce once. A
401 says the server's clock in `X-Remote-Now`, and the page sets its own
by it. A picture (an `<img>` sends no header) is reached at
`/web/pic/<device>/<the API's picture route>?x=<until>&s=<signature>`,
signed until a quarter of an hour on.

| Route | What it answers |
|---|---|
| `GET /web/` | the page (22.6) |
| `POST /web/api/ask`, `GET /web/api/wait`, `POST /web/api/cancel` | 22.2, unsigned |
| `GET /web/api/hello`, `POST /web/api/pair` | 22.3, unsigned |
| `GET /web/api/info` | the server's name, the device, the sections it may see |
| `GET /web/api/channels`, `now` | the device's lineup a page at a time, what is on (a kids device its kids profile's) |
| `GET /web/api/sources`, `films`, `series`, `films/<source>/<id>`, `series/<source>/<id>` | the served sources' films and series (9.5) |
| `GET /web/api/files`, `files/item/<id>`, `files/series/<id>` | the shared folders (19; a kids device the folders for kids) |
| `GET /web/api/recordings` | the recordings (a browser that may see them, 6.3; never a kids device's) |
| `GET /web/api/viewers`, `POST /web/api/viewer` | who is watching (9.6) |
| `POST /web/api/play`, `keep`, `stop` | a play begun, kept, ended (22.5) |
| `POST /web/api/forget` | the browser's own device removed |
| `GET /web/pic/<device>/…` | a logo, a poster, a file's picture, signed |
| `GET /web/media/<play>/<key>/<name>` | a play's file, playlist or segment |

Every answer is made by the paths the paired devices' are, so a browser
sees what any device of its kind and profile sees; every picture's API
address in it is turned into the web player's own. Music is left out on
purpose: the page is for watching.

### 22.5 Playing

Nothing here opens a connection to a provider of its own:

- **A live channel**: a session of `server_sessions` (9.1), the restream's
  one connection shared with whoever watches it; read by the server and
  handed in pieces to the app's own player (no address with it), which makes
  a live HLS of it - fMP4 segments of 4 s, a sliding list of 6, and a
  `master.m3u8` naming the codecs. The channel's PMT says what it holds:
  H.264 copied - unless its own head says half pictures, or more lines than
  were picked (`core/h264_head.py`) -, any other picture made H.264, the
  sound made AAC. One made over leaves frames out rather than fall behind,
  and ends 75 s after its last read.
- **A provider's film or episode**: a file session as any device's (9.5).
  An MP4 or M4V is handed as it is (the browser asks for ranges); anything
  else is read the same way into the player - what it holds told from its
  first 4 MB - and made HLS from its start.
- **A shared file or a recording**: `server_transcode`'s plays (19.3) for
  what every browser plays (`mp4`, `h264`, `aac`, whole pictures).

`POST /web/api/play` takes `max_height`, `max_bitrate` and `burn` too (19.3).
The page's button for the quality - Original, 1080p (8 Mb/s), 720p (3.5),
480p (1.2), kept in the browser - begins the play again where it is; a
provider's MP4 has none (`fixed`). A file's picture subtitles stand in the CC
menu with the others and begin it again with one drawn in. A seek more than
45 s past what is made begins a file's play again there. `keep` answers
`failed` and `why` once a play could not be made, and the page says it in
the browser's language.

A play is reached at `/web/media/<play>/<key>/<name>`: an 80-bit id and a
128-bit key of its own, compared in constant time, never logged, gone
`IDLE_S` (120 s) after its last read and with the device's next play; never
the browser's key in an address (a `<video>` sends no header). Each read
asks again whether the device is still paired and may still see what it
plays. `keep`, every quarter of a minute while the player is open, renews
it and tells where a title got to (`server_continue`, for the profile the
device watches as - none chosen, nothing kept); a title that profile got
into offers Continue from there or From the start. Media reads are counted as the device's traffic (`web`).

The page plays HLS natively in Safari (and where there is no Media Source), else
through its own Media Source Extensions player for the server's fMP4 HLS
(`isTypeSupported` with the CODECS the app's player writes; a library file's from its
init segment), else says plainly that this browser cannot play it. A native
player that fails before its first picture falls back to the MSE one.

Measured before the app's own player made the HLS (ffmpeg 6.1.1, a generated 1280x720 stream at 4 Mb/s, 1 s
keyframes, fed in real time): the first live playlist after about 5.0 s
copying H.264, 5.6 s making MPEG-2 into H.264; the master says
`CODECS="avc1.64001f,mp4a.40.2"`. In Chromium a live MPEG-2 channel showed
its first picture after about 6 s through the MSE player.

### 22.6 The page

One answer: HTML, CSS and script, nothing from anywhere else, with a
Content-Security-Policy of its own script's and style's hashes, pictures and
requests to itself and media from itself and `blob:`. The app's dark and
light palettes (#rrggbb only), the words in the browser's language where
the app speaks it, mirrored right to left, fluid from a phone to a TV,
usable from the keyboard (Tab, Enter, Escape back). A calm top row - Live
TV, Movies, Series, My files, Recordings, each only when the device may see
it and the server has it -, a list or a grid of posters, a filter, and the
browser's own `<video controls>`.

### 22.7 What it does not protect

- Plain http: someone who reads the home network's traffic sees what plays
  and the lists, and could play a play's segments while it lasts; they
  cannot sign a request or make a pairing of their own (the code never
  crosses the network, nor `K_web`). A self-made certificate would bring a
  browser's warning that proves nothing to the person (13.3).
- A browser allowed to watch (22.2) is handed its key over that plain
  http, once: someone reading the home network's traffic at that very
  moment can take it and watch as that browser - what the server's page's
  session has as well. The person sees the browser in the server's
  devices and removes it there. The pairing code's way (22.3) never sends
  the key; a household that cares picks it.
- Who asks is told by its address and the code it shows, nothing more:
  what its User-Agent says it is any browser can say. Allow only a browser
  that is yours and shows that code; an ask is never answered by itself.
- The browser's key is in its localStorage, readable by anything that runs
  in the page's origin - only the page's own script runs there (its CSP) -
  and by whoever has the browser's profile.
- The server keeps the key itself (`token_sha256` holds it, not a hash):
  whoever reads the server's device store can sign as that browser - which
  opens the web player alone: `watch`, and `recordings` where it was let.

### 22.8 What the server plays, and following it (#118)

Most accounts allow one connection to the provider, so the page never tries
a channel to find out: it asks the server what it may open
(`GET /web/api/live`, `services/web_live.py`) every 10 s while Live TV shows
- every 5 s in the player or while it follows -, never while the page is
hidden.

- `playing`: the live channel the server's own window plays, as this
  browser's device may see it (`server_host.view`: its lineup's name,
  number and logo, now and next; nothing of a private playback, nothing of a
  channel the device may not see). The page shows it in a strip over the
  list, *The server is playing*, with **Watch along**. A film or an episode
  the window plays is named there alone (`title`): a browser cannot follow
  the window's own buffer.
- `sources`: per source the server serves, how many connections a channel
  nobody streams yet may still take (`free`: the account's limit and the
  server's tuners, less what is in use; a channel nobody watches gives way,
  as it does to a session, and so does this browser's own channel - its next
  play ends it first, so zapping on one connection is no full account), and
  whether the window holds the account (`window`: a device that may not
  change the window's channel may only join the window's shared channel
  then, `server_sessions._check_host`).
- `streaming`: the channels the server streams now, of this device's own
  lineup - joined with no connection of their own. Never a kids device's
  (it hears nobody's viewing), never a private one.

The list marks the channel the server plays *On the server*, and dims each
channel it cannot open now, marked *Busy*; picked, a dimmed one says why
(the account in use - only what the server plays can be joined - or every
connection taken) and plays nothing. What the page is told is a guide, not
the door: a session it asks for is judged again as any device's.

**Watch along** and **Follow the server** in the player ask with
`follow: true`; the session then joins the window's own read of the channel
(`server_sessions.open`'s *join*, `follow: "host"`) and never opens a
connection - the window on another channel meanwhile is a 409, not a second
connection. While it follows, the page plays what the window plays next
(up to three tries a change) and says so when the window stops; a channel
picked by hand ends following. A kids device does not follow: it is watched
as asked.

### 22.9 Subtitles (#121)

A shared file's and a recording's text subtitles (19.6: beside the file, or
inside it in HLS) are offered in the player's **CC** menu, off by default;
the language last chosen is chosen again (the page's `localStorage`,
`web.subs`). The play's answer lists each track (`server_subtitles.view`)
with its address, `/web/media/<play>/<key>/sN.json` - the play's own key,
as its media - and `by_lang` when its name is only its language's, so the
page names it in its own language (`Intl.DisplayNames`).

`sN.json?from=<n>` answers `{"cues": [[start, end, text]], "next", "done"}`:
at most `CUES_PAGE` (2000) cues from the n-th, in the play's own time as the
page's `<video>` counts it (`server_subtitles.cue_list`: from where the play
begins, a cue already over left out), the text escaped as WebVTT's
(`<i>`, `<b>`, `<u>` alone). A file beside the video is read whole at once;
a track inside it as the player reads it, its last cue held back while it
reads. `from` is ASCII digits only, six at most (400 otherwise); a HEAD a
405. A recording's file beside it is read only from the recording's own
folder, never through a link. The page puts the cues in one text track of
its own (`addTextTrack`, `VTTCue`) and asks again every 15 s until `done`.
