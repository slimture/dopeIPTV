# Remote access: the home server from away - a design

Status: **decided 8 December 2026 (section 11); way A being built** -
its first step is in: the switch, the hidden name, the outside budgets,
`/info`'s `remote` (section 12).
License: CC0, as `docs/design/server-api.md`.

The home server (`docs/design/server-api.md`) answers the home network
alone today: security rule 7, and `core/home_gate.py` refuses every public
address. This design opens one door to the internet - the API's port, for
devices paired at home - and keeps every other door shut. It builds on the
maintainer's decisions of 7 December 2026 and on what the Apple apps
session asked for (both quoted where they decide something).

## 1. What a person sees

- **Nobody types an address.** A device paired at home learns the server's
  key and how to find it. Away, it finds the server itself: its last home
  address and mDNS first (about a second), then the tunnel's address if
  there is one, then the meeting point (section 5). It says in plain words
  how it is connected - *At home*, *Through your VPN*, *Away from home* -
  or why it is not: "Your provider shares one internet address among many
  homes (CGNAT), so your server cannot be reached from outside. IPv6, a
  public address from your provider or a VPN would fix it." A Nerd may
  still see and set the addresses.
- **Off until turned on.** Settings > Home server gets a section *Reach
  from away*: one switch, its words saying what it means ("Your paired
  devices can watch through your server from anywhere. The server answers
  on the internet, only to them"), and a check that tells how it stands
  (section 6). Never for a kids profile, never from a backup or sync unasked
  (`backup.RISKY_*`, held back as server mode is).
- **The one connection** is the same as at home: a device away shares the
  server's connection to the provider as a device at home does (step 4),
  the desktop's own viewing and recordings first, asked first when the
  account's limit is full or unknown.

## 2. Three ways in - built in this order

| | Way | What it needs | Built |
|---|-----|---------------|-------|
| A | **Directly**: the API (HTTPS, 3676) reachable over IPv6, or over a public IPv4 with the port forwarded | IPv6 at home, or a public IPv4 and a forward (by hand, or PCP / NAT-PMP / UPnP with the person's yes) | First |
| B | **A VPN of one's own**: WireGuard on the router, Tailscale, Headscale, NetBird | Nothing in the server: its network counted as home (Nerd's other networks, `--other-networks`) - works today | A guide now; WireGuard in the server later (section 8) |
| C | **Hole punching**: both ends introduced by the meeting point, then straight to each other | UDP on both ends: QUIC in the server and the apps | Later, its own decision (section 9) |

A first: it is what the Apple session named its primary path, it needs no
new transport, and it reaches most homes with IPv6 or a public IPv4. Video
never goes through dopeiptv.org in any of them - no relay, ever (the
maintainer and the Apple session alike); a relay is only the person's own
VPN or VPS.

## 3. What is reachable from outside

Only the API's TLS port, and on it only what a paired device needs:

- **Reachable:** a paired device's requests with its token (256 bits),
  every route a `watch` device has at home - channels, the guide, logos,
  sessions and their streams, recordings by its scope - and `admin`'s by
  its scope.
- **Never from outside:** pairing (code or request: home only - a device is
  paired where the person can see both screens), the server's page, the
  tuner, the playlist, the guide's XMLTV and the Xtream output on 3675 -
  plain http, which no device may use across the internet - and `/metrics`.
  3675 stays bound as it is and keeps refusing public addresses.
- **Silent to a scanner.** The API asks for a server name in TLS (SNI) that
  only paired devices know: `<16 hex>.dopeiptv.invalid`, from the device's
  find secret (5.2). A handshake without it is closed before the server's
  certificate is sent - the ClientHello is read before the TLS handshake
  answers (`core/tls_hello.py`, peeked) and the connection closed - so
  a scan of the internet sees a port that closes and nothing that says
  dopeIPTV. At home the name is not needed (devices paired before this keep
  working), so nothing changes there.
- **Budgets:** public addresses get a budget of their own, lower than the
  home's, per address and for all of them together, a lock-out after wrong
  tokens (`home_gate.RateLimiter`), and a cap on sessions per device as
  today. A revoked device or a replaced token ends its sessions at once
  (step 5).
- **Same key at home and away.** The device pins the server's SPKI, so a
  connection to an IP literal is checked the same way everywhere. A new key
  is announced over a connection the old one pinned (the Apple session's
  ask; how, decided when a key is first replaced), so devices follow it
  without pairing again.
- **Reverse proxies** stay refused (decision 13).

Rule 7 changes with it: *servers bind only where they must; one server - the
home server's API - may answer the internet, only with TLS, a paired
device's token and the hidden name, and only while the person turned it
on*. `tests/test_security_rules.py` gets the test that holds it: nothing
else answers a public address.

## 4. How the server knows its outside addresses

- **IPv6:** its own global addresses (`home_net`'s interfaces), never a
  temporary privacy address for a server - the stable one.
- **IPv4:** what the meeting point sees it come from (5.3, `whoami`), and
  the port forwarded: the person's own number, or one the router gave by
  PCP / NAT-PMP / UPnP. Asking the router to open a port is done only after
  the person said yes in the check (section 6), renewed while the switch is
  on, removed when it is turned off; never on a router the person did not
  choose.
- **CGNAT:** the outside IPv4 the meeting point sees is not one the router
  holds (PCP / UPnP answer with the router's own, or no router answers and
  the address is in 100.64.0.0/10 on the router's side), and no global
  IPv6: said plainly, with what fixes it.
- The list - home addresses, tunnel address, outside IPv6, outside IPv4 and
  port, each marked - is handed to a device at pairing and by `/info`, over
  the TLS whose key the device pins: that pin is the proof it is the
  server's. To the meeting point it goes **sealed under that device's own
  key** (5.2), which only the server and the device know, so the seal is the
  proof there - no new signature scheme (rule 9). This replaces "signed by
  the server's key" of the first draft; the Apple session is told.

## 5. The meeting point on dopeiptv.org

It introduces; it never carries a stream and never learns who anyone is.

### 5.1 What it is

A small service beside sync on dopeiptv.org (dopeiptv-server work; the
maintainer deploys): `PUT`, `GET` and `DELETE` of a sealed blob of at most
2 KiB in a slot, a slot kept 14 days after its last write and refreshed by
the server every 6 hours or on a change; `whoami` (the address a request
came from, over IPv4 and over IPv6 - two host names, which the maintainer
sets up); and the reachability check (section 6). It keeps nothing else and
logs nothing (the privacy policy's line, and Audit us').

### 5.2 One slot per device

Every device has a **find secret** of 256 bits: HKDF-SHA256 of the
server's find master (256 bits from `secrets`, this computer's alone, never
in a backup or synced) with the device's id and its token's hash
(`core/remote_find.find_secret`) - a new token gives a new secret, a revoked
device's opens nothing. The device reads it over the pinned TLS from
`/info`, at home or away. From it, by HKDF-SHA256 (as `core/sync.py`):

- the **slot**: what the meeting point files the blob under;
- the **seal key**: the blob is ChaCha20-Poly1305 (`core/chacha20poly1305.py`)
  under it, the slot as associated data;
- the **hidden name** for SNI (section 3).

The server alone writes a slot: the first write binds it to a write
credential the server keeps (its hash at the meeting point, as sync's
`auth_of`); a device can only read. One slot per device, so revoking a
device deletes its slot and its secret opens nothing more; at most 64
slots per server. The blob inside the seal is the address list (section
4) with the time it was written: a meeting point cannot make one, nor move
one to another slot (the seal, with the slot as associated data, fails),
and an old one is caught by its time - a device keeps the newest it saw.

### 5.3 What dopeiptv.org learns, honestly

The server's IP address when it writes, and a device's when it reads: a
connection has to have one. It does not log them and cannot tie a slot to a
household, a name or another slot (slots look random; a server writes
several, one per device, which the meeting point could see come from one
address - written down). Rule 2 holds: `build_check.secure`, no redirect,
never from a modified build, nothing that says who asks. Home never depends
on it: with it down, a device away tries the addresses it last had.

## 6. The check, and setting it up

Settings > Home server > *Reach from away* shows one line at a time:

1. **IPv6:** "Your server has an IPv6 address - devices with IPv6 reach it
   directly." (A firewall on the router may still block it: the check says
   so if the meeting point cannot reach it.)
2. **IPv4:** public, or CGNAT (section 4), or unknown.
3. **The port:** forwarded by hand (a number), or *Open it on my router
   (UPnP / PCP)* - a button, asked once, the router's answer said.
4. **Reachable:** *Check now* asks the meeting point to connect back to the
   address the request came from, at the port named, with a hidden name the
   server registered for 60 seconds - only to that address, never another,
   so it can be no one's scanner; it answers *reached* or *not reached* and
   nothing about the network.

What is not reachable says why and what to do (IPv6, ask the provider for a
public IPv4, a VPN - section 2's B, with a guide written for it,
`docs/REMOTE.md`, beside `docs/DOCKER.md`). `dopeiptv --server --remote` and `dopeiptvctl remote
check` do the same without a window (Docker: the forward on the host).

## 7. The devices' side

What the Apple session asked, which the server keeps to:

- a session continues from a new client address within its idle time
  (Wi-Fi to mobile) - sessions are the token's today, not the address's;
- relative paths in every answer, never an absolute stream address;
- the address list in `/info` (over the pinned TLS), the tunnel's address
  marked in it;
- later, a lower picture quality for mobile data (with transcoding).

The desktop app paired with a server uses the same order (home, tunnel,
meeting point) and the same words.

## 8. WireGuard in the server (way B, built in) - decided 8 December

The maintainer decided on 7 December that the server offers WireGuard of
its own, and on 8 December how (the five points below). Without root there
is no tunnel device, and plain Python is too slow for video through
ChaCha20, so the tunnel is a small program of the app's own.

### 8.1 `dopeiptv-wg`

- **What it is:** a Go program in `packaging/wireguard/` on
  **wireguard-go** and its user-space network stack (`tun/netstack`, gVisor's)
  - no tunnel device, no root, no system setting changed. Its modules pinned
  by `go.sum` (Go's checksum database), the Go toolchain Ubuntu's 1.26
  from its signed archive (a pin by SHA-256 in `packaging/build-inputs.json`
  to come); built from source in release.yml for each platform, bundled
  beside ffmpeg, covered as ffmpeg is by the release's signed checksums and
  the macOS app's signature (rule 10).
- **How the app drives it:** started as an argument list, never a shell;
  everything secret - its private key, the peers - goes in on its standard
  input as JSON lines, never in its arguments (rule 8); its status comes
  back on its standard output (a handshake's time, bytes in and out per
  peer - no address logged). It ends when its input closes, so it never
  outlives the server.
- **What it does:** one UDP port. Inside the tunnel the server has one
  address and listens there on the API's port and on 3675 (changed 8
  December 2026: always - the point of WireGuard is any player away
  without dopeIPTV), nothing else: no routing, no other address, no
  way from the tunnel to the home network or the internet. Each connection
  made there is handed to the app over loopback, to a door of its own
  (8.3).

### 8.2 The five decisions

1. **The program:** `dopeiptv-wg`, as 8.1.
2. **One UDP port**, random at first start (49152-65535), this computer's
   alone. WireGuard answers nothing to a packet that is not a peer's - a
   scan sees a closed port. The router is asked to let it in while
   WireGuard runs (providers/port_map.py over UDP: a forward over IPv4, a
   hole over IPv6) - turning WireGuard on is the yes, and its question says
   so (changed 8 December 2026, the maintainer's decision: it opens by
   itself).
3. **One QR per device** for the official WireGuard app: the device's key
   pair is made on this computer, the QR shown once and never kept - the
   server keeps the device's public key, its name and its address in the
   tunnel, and each device is removed alone (its key stops working at
   once).
4. **The endpoint in the QR:** the server's global IPv6 address when it
   has one, else its outside IPv4 (the router's, or dopeiptv.org's
   `whoami`), or the person's own name for it (DuckDNS, a domain of their
   own) when they typed one. Where the router opened the UDP port, what it
   opened decides: its outside IPv4 on the internet first - a phone on a
   mobile network without IPv6 reaches that too -, then the IPv6 address
   it let in. Without a name, an IPv4 address that changes
   means scanning a new QR - said plainly where the QR is shown.
5. **Inside the tunnel** a device counts as at home - never as this
   computer: the API and 3675 (the playlist, the tuner, the Xtream output)
   - 3675 first decided "a choice, off by default", changed 8 December
   2026 to always: only the devices the person added are in the tunnel,
   WireGuard encrypts what crosses it, and 3675 still asks each its token
   or its login.

6. **On its own, without Reach from away** (changed 8 December 2026, the
   maintainer's decision for a guide anyone can follow): WireGuard runs
   while server mode and its own switch are on. A phone with WireGuard
   needs neither the API answering the internet nor the meeting point, so
   neither is turned on for it - less open, nothing at dopeiptv.org. The
   guide "Watch on your phone away from home" (services/away_guide.py,
   ui/away_guide.py) turns on server mode, WireGuard and the Xtream output
   with one question that names each and what it costs, says in plain words
   whether a phone outside reaches the computer (the router's answer for
   the UDP port, the address a phone is told), and adds a phone in one go:
   its WireGuard code and an Xtream login of the same name, the server's
   address inside the tunnel, each shown once (server_api ``away_phone``:
   the tunnel taken out again if the login cannot be made).

### 8.3 The doors, and who a connection is

A connection `dopeiptv-wg` hands on comes from loopback, which the app
counts as this computer - more than a device in the tunnel may be. So it
goes to a door of its own: a listener on loopback at a port chosen for the
run, where every connection must begin with one line - a secret of 128 bits
made for the run (given to `dopeiptv-wg` on its input, compared with
`hmac.compare_digest`) and the peer's address in the tunnel. The app then
counts the connection as that address: at home, never this computer, and
its token decides as anywhere. A line that is wrong closes the connection
with nothing sent. A program of this computer that learnt the secret could
only claim to be a device at home - less than it is.

### 8.4 Addresses and keys

- The tunnel: a /24 in 10.0.0.0/8 picked at random at first start (a home
  address, so `home_gate.at_home` counts it; random, so it is unlikely to
  be a network the device is on), the server `.1`, each device the next
  free one. A device's WireGuard is told to send only the server's `/32`
  through the tunnel - it never routes anything else there.
- The server's private key: made at first start by `dopeiptv-wg`, kept in
  the settings files (0600, rule 6), this computer's alone - never synced,
  never in a backup. The devices' public keys, names and addresses the
  same. A device's private key exists only in the QR's text, in memory,
  until the window that shows it closes.
- `/info` names the tunnel's address to a device (`{"kind": "tunnel"}`),
  so an app paired at home finds the server inside the tunnel too.

### 8.5 What is left, honestly

The UDP port is one more open port while it is on (silent, but WireGuard's
code reads every packet sent to it). Whoever holds a device's QR - a
screenshot, a phone left unlocked - can reach the server as that device
until it is removed; its token still decides what it gets. A new native
component means trusting wireguard-go and gVisor's netstack, pinned and
built from source.

## 9. Hole punching (way C) - later, its own decision

Hole punching works for UDP; the API is TCP, and TCP's simultaneous open
fails behind most routers. So C needs **QUIC** (HTTP/3) on both ends:
Network.framework has it on Apple's devices; the server would need a
QUIC stack - in Python `aioquic`, a new dependency on top of `cryptography`.
The meeting point then also passes each end's outside UDP address to the
other (a small UDP reflector beside it, so the server learns its own), and
both send at once. It does not get through every NAT (two strict ones, or
CGNAT that changes the port per destination), and there is no relay to fall
back on: such a case is said plainly. Decided again after A.

## 10. What is checked before anything ships

- A test per rule: nothing but the API answers a public address; pairing,
  the page, 3675 and `/metrics` refuse one; no handshake without the
  hidden name from outside; the budgets; a revoked device's slot gone.
- The meeting point's answers read as from outside (size, JSON depth,
  the seal, the time), fuzzed (`tests/test_fuzz_*.py`).
- The threat model in `docs/SECURITY.md` grows a row per new door
  (an internet scanner, a stolen phone, a hostile meeting point, a
  router that lies), the transparency page names the meeting point and
  what it sees, the privacy policy says it keeps nothing.
- A security round of its own before release (rule 13's kit, its record in
  `docs/SECURITY_REVIEWS.md`).

## 11. Decisions (8 December 2026)

1. **Way A first**, then **WireGuard in the server (wireguard-go) right
   after it** - not decided again: it is what lets any player (VLC, Kodi,
   Plex through the playlist and the tuner) reach the server from away,
   since 3675 never opens to the internet. Hole punching (C) decided again
   after both.
2. **The router's port** may be opened from the check (UPnP / PCP), after
   the person's yes; removed when the switch is turned off.
3. **The hidden name**: yes.
4. **The meeting point's host names**: two of their own, one for IPv4 and
   one for IPv6; the maintainer sets up DNS, dopeiptv-server builds the
   service.
5. **Inside a tunnel**, 3675's plain-http parts reachable as at home: a
   choice, off by default (with WireGuard) - changed 8 December 2026 to
   always (8.2).

The questions as they were asked: way A first; the router's port from the
check; the hidden name; the meeting point's host names; WireGuard now or
later; 3675 inside a tunnel.

## 12. Built so far

**Step 1 of way A** (testing, December 2026):

- Settings > Home server > *Reach from away* (`ui/set_home_run.py`): the
  switch, asked first; where a device finds the server (this computer's
  stable IPv6, or why there is none); the router's port forwarded to the
  API, if not the same. `dopeiptv --server --remote` for one run.
- The API (`services/server_api.py`): an address on the internet admitted
  only while the switch is on and only under a paired device's hidden name
  (`where`, `_hello_name`; `core/tls_hello.py`), else closed without a
  certificate; an IPv6 door of its own while on, never for an API on
  loopback alone; from outside a device's own routes alone - pairing 403
  `home_only`, `/metrics` 404 - on budgets of their own (`OUTSIDE_*`).
- `/info`'s `remote`: `on`, the device's `find` secret (hex) and hidden
  `name`, `t` (the server's clock as it answered, seconds) and `addresses` -
  each `{kind, host, port}`, `home` ones always, `ipv6` (the API's own
  port) while on; the outside IPv4 and its forwarded port come with
  `whoami`.
- The keys (`core/remote_find.py`): the switch, the find master, a device's
  find secret and hidden name - never synced, never in a backup.
- `dopeiptv --server --test-away` (the Apple session's ask): devices away
  let in, and every device at home but this computer taken for one away -
  its hidden name needed, pairing refused, the internet's budgets -, so a
  device away is tested over the home's Wi-Fi. Stricter only, for the run
  alone, said in the log as it starts.
- Logos on a budget of their own (`LOGO_*`, `OUTSIDE_LOGO_*`): an app that
  opens a list asks for every logo at once.
- A session gone answers 404 by its key, never 401: a device away stops at
  a 401 until it pairs again, so a 401 means only a token or key that opens
  nothing now - never a passing reason.
- Later, perhaps: the hidden name rotated by an epoch in its derivation (the
  server taking this one and the last), so a name seen in clear text goes
  stale; not now - it only gates the handshake, the token holds behind it.

**The router's port** (testing, December 2026):

- Settings > Home server > *Reach from away* > *Open the port on my
  router* (`ui/set_home_run.py`), under the switch and shown only while it
  is on: off until turned on, asked first - No the default. How the router
  answered said under it in words, read once a second while it shows:
  forwarded and by which protocol, the address on the internet, carrier NAT
  (100.64.0.0/10: nothing from the internet reaches this home over IPv4), a
  second router in front of it, IPv6 let in, or why not - no router that
  answers, it said no, the port taken. `dopeiptv --server --router` for one
  run, else the yes the window stored.
- `providers/port_map.py`: the gateway from the system's own routing table
  (a home address alone), then PCP (RFC 6887), NAT-PMP (RFC 6886) only
  where the router speaks the older protocol, else UPnP IGD - its
  description from the gateway first, control addresses on that host alone.
  IPv6: a PCP mapping from this computer's stable global address, else a
  UPnP pinhole (WANIPv6FirewallControl). The suggested outside port is the
  person's own forward number, else the API's; the router may give another,
  which is the one advertised. Leases of two hours, renewed before they run
  out by a thread of its own (`RouterPort`); what was opened kept
  (`nerd_server_remote_router_kept`) so the next run renews it - or takes it
  away when the port changed - and everything taken away when the switch
  goes off, away goes off or the server stops. Every answer read as from
  outside (sizes, the PCP nonce, ports, the XML through the DLNA reader's
  safe parse; fuzzed). Nothing goes past the home network.
- `/info`'s `remote.addresses`: `{"kind": "ipv4", "host", "port"}` - the
  router's outside address and the port it forwards - only where that
  address is on the internet; never behind carrier NAT or a second router.
- Honest limits: a router that says yes may still not let anything in (a
  firewall of its own, an operator's NAT it does not know of) - the check
  from outside (section 6) tells that; a server in a container reaches its
  router only with the host's network; the router is believed about its
  outside address until `whoami` can say otherwise.

**The desktop app as a device away** (testing, December 2026):

- `core/server_link.py`: a desktop paired with a server keeps what that
  server's `/info` says of reaching it from away - its hidden name and its
  addresses - with the pairing, asked again as it pairs, as Settings > Home
  server asks and every ten minutes with the sources; forgotten when the
  server's Reach from away is off. Read as from outside: the name of its
  form, literal addresses alone (nothing looked up), a home one only at
  home, one on the internet only on the internet and of its own family.
- Every request and every stream goes on the way that answered last, then
  the pairing's own address, then the others: the home's, then the server's
  IPv6 and IPv4 on the internet with the hidden name in the ClientHello.
  Each way is held to the pinned key right after the handshake, before a
  byte is sent; a way that does not connect, or shows another key (a
  dynamic IPv4 that is someone else's now), is passed over and the token
  never goes there. A home address gets 2 seconds to answer, the internet 5,
  once there is more than one way; while away the pairing's own address is
  tried first again every five minutes, so back home the home's way is used.
  Offline mode keeps it home.
- Settings > Home server's status says how: "Connected at home",
  "Connected at home - reachable from away too", "Connected from away, over
  the internet".
- Not yet: a tunnel's address (Nerd's other networks) in the order.

**The meeting point** (testing, December 2026):

- On dopeiptv.org (dopeiptv-server's `donate/meet.py`, deployed): `whoami`,
  a slot's `GET`, `PUT` and `DELETE`, and the check, as 5.1 and section 6
  say. `whoami` answers over IPv4 alone today - the site has no IPv6 of its
  own yet, so the second host name waits for it. The check is on only where
  the site's host lets its jail connect out to a port on the internet
  (dopeiptv-server's `deploy/meet-check.sh`, turned on and off from the
  host's console), never to an address of a home or this host's own.
- `core/meet.py`: the slot, the seal key and the write credential by
  HKDF-SHA256 from the find secret and the find master; the blob
  ChaCha20-Poly1305 with the slot as associated data, its plain text
  `{"v":1,"t":...,"addresses":[...]}`; the site asked sync's way
  (`sync.SiteCall`: https to dopeiptv.org, no redirect, never from a
  modified build), every answer read as from outside
  (`tests/test_fuzz_meet.py`). Test vectors in `tests/test_meet.py`.
- `services/meet_keeper.py`: while devices away are let in, a slot per
  paired device that finds the server - written when `/info`'s addresses
  for it change and every six hours, a gone device's taken away, every slot
  taken away when Reach from away is turned off (after a restart too, from
  the slots kept: this computer's alone, never synced nor in a backup);
  `whoami` every 15 minutes, its answer the outside IPv4 `/info` names
  beside the router's - none behind carrier NAT, none when the site sees
  the network from inside (the network that hosts it).
- The desktop as a device away: its find secret kept with the pairing
  (never sent to the site readable - `site_out.never`); when none of the
  addresses it had answers, it reads its slot - at most every ten minutes
  - and tries the newer addresses in it.
- Settings > Home server > Reach from away: the IPv4 address the internet
  sees beside the IPv6 one, the meeting point said where it is used, and
  *Check now* - only on the person's press, on a worker - with what it
  found in plain words: reached, not reached (the router or a firewall),
  seen from inside, or not now.

**WireGuard in the server** (testing, December 2026):

- `packaging/wireguard/` - `dopeiptv-wg`, as 8.1: wireguard-go and its
  user-space network stack; the app speaks to it in JSON lines (`genkey`,
  `public`, `up`, `peers`, `stats`), nothing secret in its arguments; it
  listens inside the tunnel on the ports the app names and hands each
  connection to the door after its line (`DPTWG1 <secret> <address>`); a
  port another program holds is said so (`port in use`). Its Go modules
  pinned in `go.sum` at the newest the build's Go (1.26) builds -
  wireguard-go 2026-10-24, x/crypto 0.60, x/net 0.63, x/sys 0.50, gVisor
  2026-10-08 (gVisor after that needs Go 1.27). Its own tests
  (`main_test.go`: `go test`). Built here for Linux, macOS and Windows on
  x86-64 and arm64; tried for real on Linux alone so far.
- `core/wireguard.py`: the program found (beside a packaged build, else
  `DOPEIPTV_WG`), spoken to, the keys, port, network and devices kept -
  this computer's alone, never synced, never in a backup (core/sync.py,
  core/backup.py) -, a device's configuration for the official app, the
  endpoint (the person's own name, else a global IPv6, else the outside
  IPv4), the door's line.
- `services/wg_keeper.py`: runs while the switch is on, Reach from away is
  on and the API listens beyond loopback (never `--test-away`'s); the
  first start's random port replaced when another program holds it (five
  tries), a stored one kept and said; the program started again 30 seconds
  after it ended; the door on loopback. `/info` names the tunnel's address
  (`{"kind": "tunnel"}`) and the desktop's link takes it as a way
  (`core/server_link.py`).
- Settings > Home server > Reach from away (`ui/set_wireguard.py`,
  `ui/wg_devices.py`): WireGuard's switch - asked first, No the default -,
  what it runs as (its port and what a device is told, no address on the
  internet known, the port taken, could not start), the person's own name
  for this network (one on the internet alone), and Devices…: when each
  last reached the server, Add a device… (its name asked; none without an
  address on the internet) and Remove (asked first). A new device's
  configuration is shown once as a QR for the WireGuard app, or saved as a
  file for a computer (this user's alone), and forgotten as the window
  closes.
- Built in release.yml (`wireguard` job) and bundled: tested (`go vet`,
  `go test`, `go mod verify`) and cross-compiled for the six platforms on
  one runner, pure Go, with Ubuntu's `golang-1.26-go` from its signed
  archive - nothing downloaded by address, and `GOTOOLCHAIN=local` so
  go.mod's line never fetches another toolchain -, the modules go.sum names
  (`-mod=readonly`); each package job puts its platform's beside ffmpeg
  (the specs' `_find_wireguard`, `DOPEIPTV_WG_BIN`), the .deb and so the
  Docker image too. Like ffmpeg it is outside the build manifest, which
  lists the package's own files: the release's signed checksums and, on
  macOS, the app's signature cover it. The Flatpak builds it from the
  same source in its own build, without the network: Flathub's Go
  extension, and the modules go.sum names as sources laid out as a module
  proxy of their own (the manifest's `dopeiptv-wg` module,
  tools/flatpak_go_sources.py); the app finds it in /app/bin.
- The router asked to let the UDP port in while WireGuard runs
  (port_map's *protocol*, services/wg_keeper.py's `_router_apply`, kept in
  `nerd_server_wg_router_kept`); 3675 inside the tunnel through a door of
  the home server's (`_open_home_door`), the program started again when
  the home server's port moves; the endpoint from what the router opened;
  a device connected now by its last handshake.
- Not yet: the Go toolchain pinned by its SHA-256 in
  `packaging/build-inputs.json` (Ubuntu's 1.26 series meanwhile); the
  transparency page; the guide "Watch on your phone away from home".
