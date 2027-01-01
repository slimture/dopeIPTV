# dopeIPTV's server in Docker

dopeIPTV's server mode - the home's tuner for Plex, Jellyfin, Emby and
Channels, its shared playlist and guide, and what is scheduled recorded -
runs without a window, so it runs in a container too: on a NAS (Unraid,
Synology, TrueNAS), a Raspberry Pi or any Linux machine that is always on.
The image is the official Linux build itself, for x86_64 and ARM (arm64),
and does nothing the app does not do on a desktop.

```sh
docker run -d --name dopeiptv --network host --restart unless-stopped \
  -v /srv/dopeiptv/config:/config \
  -v /srv/dopeiptv/cache:/cache \
  -v /srv/dopeiptv/recordings:/recordings \
  ghcr.io/slimture/dopeiptv:latest
```

or, with Compose:

```yaml
services:
  dopeiptv:
    image: ghcr.io/slimture/dopeiptv:latest
    network_mode: host
    restart: unless-stopped
    volumes:
      - /srv/dopeiptv/config:/config
      - /srv/dopeiptv/cache:/cache
      - /srv/dopeiptv/recordings:/recordings
```

## The first start

`docker logs dopeiptv` says where the server's page is (`server: settings in
a browser at ...`) - its address alone, no secret in it. Open it in a browser
on the home network: it shows a short code and waits to be allowed. Then, on
the computer the container runs on:

```sh
docker exec -it dopeiptv dopeiptvctl page
```

It shows each browser that waits by its address and its code and asks y/N -
allow only the one that shows the code you see. The code is good for two
minutes; an allowed browser tab keeps a session of its own for twelve hours
(no cookie: it closes with the tab).
From there the sources and categories the server shares, its port and its
tuners are chosen, as on Nerd > Remote and automation in the app. The page's
own token (`nerd_server_admin_token` in the settings) still opens it typed
or bookmarked; neither it nor a code is ever in the log.

The web player, once turned on among the server's outputs, is at
`http://<the server's address>:3675/web/`. A browser there chooses **Ask to
watch** and shows a short code; allow it on the computer the container runs
on with:

```sh
docker exec -it dopeiptv dopeiptvctl web
```

It asks y/N for each browser that waits, by its address and its code
(`--profile NAME` lets it watch as that kids profile). The browser's key is
handed to it once, over the home network's plain http; a pairing code typed
under *Have a pairing code?* never sends it.

A container has no window to add a source in. A source comes from a terminal
in the container, in one of two ways, and neither sends a login over the
network in the clear:

- **The pair code** – on the computer with your sources, open **Settings →
  Sync** and enable sync. Select **Playlists** to include sources and logins.
  By default only favorites and settings sync. Wait for sync to finish,
  select **Add another computer** and run the following command.

  ```sh
  docker exec -it dopeiptv /opt/dopeiptv/dopeiptv --pair
  ```

  Type the code when it asks (the long sync code works too). The server
  joins your sync - end-to-end encrypted, as between your computers - and
  takes your sources and the household's settings from it, then says how
  many sources arrived. If the count is zero, check **Playlists** on the
  original computer and let it sync again. A copy last saved more than a month ago, and a source's
  connection settings (its proxy, headers, address rewrite...), are taken
  only once you type yes. From then on the server keeps them in step by
  itself, at its start and every half hour - no restart needed. A source's
  connection settings that change later on another computer wait too - the
  server never uses them unasked, and its page says how many wait. Look at
  them with

  ```sh
  docker exec -it dopeiptv /opt/dopeiptv/dopeiptv --sync-review
  ```

  which shows each as it is here and as the synced copy has it, and asks
  Apply or Keep mine (the default) per source. Keep mine keeps the server's
  own and sends it to your other computers, as the app's Keep mine does; a
  setting the server has none of its own of keeps waiting instead - sending
  its lack would take it away from every computer.
- **A backup** - make one in the app (Settings > Privacy and data), put the
  file in the config folder (`/srv/dopeiptv/config` above), then:

  ```sh
  docker exec -it dopeiptv /opt/dopeiptv/dopeiptv --restore /config/<its name>
  ```

  It asks for the backup's password, if it has one, without showing it;
  shows what the backup holds, and asks about each thing in it that runs a
  program, lets other devices in or sends your connections elsewhere (a
  command after a recording, server mode's channels for adults, other
  networks, a sync code, a source's proxy...) - each comes only if you type
  yes. Then it puts the backup back over everything, as the app's Replace
  everything does. The running server holds its recordings in memory, so
  the backup goes in place when it starts again: `docker restart dopeiptv`.
  Nothing of it goes to the internet.

Why a terminal and not the server's page: the page is plain http on your
home network, so a code or a password typed there would cross it readable
by anyone who listens; and one in the command line would be readable by
every account on the machine (`ps`). Typed into `docker exec -it`, it goes
from your keyboard to the app and nowhere else - never into a log. Until a
source has come, the server's page shows these two commands, as this copy
runs them.

## The folders

| In the container | What it holds |
|---|---|
| `/config` | The settings - every login, the sync code, the tokens. The container's user's alone (0700); keep its folder on the host private too. |
| `/cache` | Guides, logos, the rewind buffers. Can be emptied at any time. |
| `/recordings` | What the server records - the image names it with `DOPEIPTV_RECORDINGS`, which any install can set; a folder chosen in the settings (a backup's, if that folder exists in the container) wins. |

The container runs as a user of its own (uid 1000), never as root. Give that
uid the host folders (`chown -R 1000:1000 /srv/dopeiptv`), or run the
container as your own user with `--user` and folders of yours.

## The network

`--network host` (`network_mode: host`) is what makes it work as on a
computer:

- Plex, Jellyfin and Emby find the tuner by its HDHomeRun discovery on UDP
  65001, and the dopeIPTV apps find its API by Bonjour (mDNS on UDP 5353,
  `_dopeiptv._tcp`) and a broadcast on UDP 3676 - none of which crosses
  Docker's own network;
- the server lets in the devices of your home network by the networks the
  machine itself is on - inside Docker's own network it sees only that one.

On Docker's bridge network, publish the ports (`-p 3675:3675 -p 3676:3676`)
and type the tuner's address into Plex or Jellyfin by hand; devices are then
let in by their token alone.

Three settings that have no window here are given to the server's command
instead, after the image's name (Compose: `command:`), for that run alone -
never stored, and a backup put back does not change them:

- `--other-networks LIST` - networks, ranges or addresses at home counted as
  home besides the machine's own (a VLAN's, a VPN's or Tailscale's -
  `192.168.20.0/24, 100.64.1.0/24`), written as Settings → Home server's
  other networks are:
  a /22 at most each, never a public address. It stands in place of the
  other networks the settings hold, Nerd on or off; one it cannot take
  stops the server with a line saying which and why.
- `--api-port N` - the API on N (1024-65535, not the tuner's) in place of
  3676; publish that one on the bridge network.
- `--remote` - *Reach from away* for the run (docs/design/remote-access.md,
  way A): the API also answers your paired devices from the internet, only
  under each one's hidden name, never pairing; nothing else of the server
  opens. Forward the API's port on your router yourself (with
  `--network host` the server's IPv6 is reached directly where your router
  lets it in). Leave it out unless a device away needs it.
- `--router` - with `--remote`, asks your router (PCP, NAT-PMP or UPnP) to
  forward the API's port and let it in over IPv6 for the run, renewed while
  it runs and taken away as it stops. A router answers only a container on
  the host's network (`--network host`); on the bridge network forward the
  port yourself.

```yaml
    command: ["--other-networks", "192.168.20.0/24, 100.64.1.0/24", "--api-port", "3686"]
```

## Paired devices: the API on port 3676

Beside the tuner the server runs its API for the apps that pair with it
(the image carries what makes its key; an Intel Mac's app build does not) -
https on port 3676, its own key, a token per device
(`docs/design/server-api.md`). A device pairs with a code made inside the
container:

```sh
docker exec dopeiptv dopeiptvctl pair new            # --scope record|admin, --kids
docker exec dopeiptv dopeiptvctl devices             # devices revoke <ID>
docker exec dopeiptv dopeiptvctl status
```

The code works once, for ten minutes; the server's page shows one only to
a request from loopback (127.0.0.1, ::1) that no proxy forwarded - never in
a container, where every browser asks through Docker's own network or a
port forwarder, so the page shows the `docker exec dopeiptv dopeiptvctl pair
new` command there instead. Its key
and certificate are in `/config/dopeiptv/server-tls/` and never in a backup:
after a move without `/config` every device pairs again. Start with
`--no-api` (after the image's name) to leave the port closed.

`dopeiptvctl pair new` also draws the code's QR in the terminal, which the
dopeIPTV app's camera reads instead of typing: the code, the server's key
and the addresses it answers on. In a container those are the container's
own - on Docker's bridge network a device cannot reach them, so type the
host's address and the code there. `--no-discovery` turns off the Bonjour
answer and the broadcast's (and the HDHomeRun discovery).

## Running it from the app

A computer paired with the server as `admin` (`docker exec dopeiptv
dopeiptvctl pair new --scope admin`, the code typed in the app under
Settings > Home server) runs the server from there: the same page shows the
server's settings, its devices and - while that computer syncs and the
server does not yet - Send the sync code…. All of it goes over the pinned
connection to port 3676 (docs/design/server-api.md, 8.5), and what opens
the server to more is asked about first, No the default.

**What is changed from the app is the server's own.** It is written at once
to the server's settings in `/config` - its volume - and kept through a
restart and a new image, as a change on the server's page is. It stays
there: none of these settings go through sync, so the household's sync
never brings them to the server nor takes them to your other computers, and
the computer that changed them keeps no copy - it reads them from the
server each time the page is shown. A backup put back with `--restore`
replaces them with the backup's own, as it replaces everything (asking
first where it opens the server to more).

What the app can change:

| | |
|---|---|
| Tuners | 0-64; 0 is the account's own limit |
| The sources served | each on or off; the categories each is served with stay as the server's page set them |
| Channels for adults | off unless turned on |
| A programme recorded from the guide | its padding: 0-30 minutes before, 0-120 after |
| Devices let in without the tuner's token | nobody (the default), the devices listed - at most 32, home addresses -, or every device of the server's networks |
| The Xtream output and `/metrics` | on or off (their logins and tokens are still made with `dopeiptvctl` here) |
| The tuner's port | 1024-65535, never the API's own or one in use; on the bridge network, publish the new one too |
| The server's devices | revoked - never the app's own computer, which leaves with Forget |
| Sync | the household's sync code sent once, read from that computer's settings - never typed, never shown - and the server joins as with `--pair`; a copy saved over a month ago is asked about first |

What it cannot, and why:

- **Server mode itself** - in a container the server is the container: it
  runs while the container runs. (On a desktop, the switch is that
  computer's own: Settings > Home server > This computer as the server.)
- **The server's name** - `dopeIPTV` until the server's own page gives it
  another; a paired device never renames it, and it is never the machine's
  own.
- **The API's port** (3676) - a device changing it would cut its own way
  in; in a container `--api-port` sets it ("The network" above).
- **The other networks counted as home** (a VPN's, Tailscale's) - a device
  could widen who the server lets in. In a container `--other-networks`
  sets them ("The network" above); a backup put back with `--restore`
  brings the settings' own, which names them and asks first.
- **Tokens and logins** - the page's own token, the playlist's, each
  device's, the Xtream logins, the metrics tokens: never set from a device;
  `dopeiptvctl` here makes and revokes them.
- **A source itself** - its address and login come by sync or a backup,
  never over the API.

## A demo, without an account

`--demo` starts a throwaway server of the app's demo channels - free, legal
test streams and the Blender Foundation's open films, logos drawn by the
app, a guide made for them - with no account and no source of yours: to try
the server and the apps end to end, or to show them.

```sh
docker run --rm -it --name dopeiptv --network host \
  ghcr.io/slimture/dopeiptv:nightly --demo
```

It keeps everything - its settings, its key, its paired devices, what it
records - in a folder of its own under the container's `/tmp`, removed when
it stops; `/config`, `/cache` and `/recordings` are not touched, so it may
run beside no volume at all. Its first log line says where. Pairing works as
on any server, with the folder named - the log line `pair a device with:`
gives the exact command:

```sh
docker exec dopeiptv dopeiptvctl --demo-folder "/tmp/dopeiptv-demo-…" pair new
```

`--demo-folder DIR` (after `--demo`) keeps it in *DIR* instead, kept when it
stops - an empty folder, or one an earlier demo made (with no link in it);
the pairings then outlast a restart. It plays from the test streams' own hosts (listed in
docs/FEATURES.md), and syncs nothing. Outside Docker it is
`dopeiptv --server --demo`, on Linux and macOS (on a Mac: "Running the demo
server on a Mac" in docs/design/server-api.md).

## Players, Prometheus and automation

Two doors on the tuner's port (3675), each off until turned on on the
server's page (its settings) and each with a login of its own, made inside
the container and shown once:

```sh
docker exec dopeiptv dopeiptvctl xtream new "Living room TV"        # --kids --profile NAME
docker exec dopeiptv dopeiptvctl xtream                              # xtream revoke <ID>
docker exec dopeiptv dopeiptvctl metrics new Prometheus              # metrics revoke <ID>
docker exec dopeiptv dopeiptvctl events                              # follow the event stream
```

- **The Xtream output**: another IPTV player logs in
  at `http://<the machine's address>:3675` with the user name and password
  printed - the channels through the server's restream, and the sources'
  films and series; `player_api.php`, `get.php`, `xmltv.php`, `/live/...`,
  `/movie/...`, `/series/...` and `/images/...`.
- **`/metrics`** for Prometheus, with the token printed as
  `Authorization: Bearer` (in its scrape config `authorization:
  credentials: <token>`) - counts alone. It answers on 3676 too, under the
  API's TLS.
- **The event stream** is the API's (`GET /api/v1/events` on 3676) for a
  paired device that may record; `dopeiptvctl events` follows it here.

Both are plain http on 3675, as the tuner: a login or token is readable by
whoever reads your home network's traffic, and opens only what it is for.
No new port; on the bridge network the two ports above are all.

Never forward the server's port from the internet (3675). To watch away
from home with a paired device, use `--remote` ("The network" above), which
opens the API's port alone. For anything else, reach the home network over
a VPN - WireGuard on the router or Tailscale - and list its addresses under
the server's other networks (in a container with `--other-networks`: "The
network" above).

## Updates and versions

`ghcr.io/slimture/dopeiptv:latest` is the newest release, a release's own
number (`:<version>`) that release, `:nightly` the newest test build. An
update is a new image, and a container keeps the image it was made from -
`docker restart` alone starts the old one again. So the container is made
anew from the new image, with the same folders, which keep the settings,
sources and recordings:

```sh
docker pull ghcr.io/slimture/dopeiptv:latest
docker rm -f dopeiptv
docker run -d --name dopeiptv ...   # the same command as the first time
```

(with Compose: `docker compose pull && docker compose up -d`, which makes it
anew by itself). The server
has no update check of its own - in a container or anywhere else; a new
image is the update.

Every image's provenance is signed by the release workflow that built it:

```sh
gh attestation verify oci://ghcr.io/slimture/dopeiptv:latest --repo slimture/dopeIPTV
```
