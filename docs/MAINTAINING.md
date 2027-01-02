# Maintaining dopeIPTV

Everything someone needs to take the project over - a person or an AI
assistant of any kind. Nothing here depends on a particular tool: the
whole process is git, GitHub Actions, a POSIX shell, Python and `jq`.

Read this first, then [`AGENTS.md`](../AGENTS.md) (the rules and the
conventions) and [`ARCHITECTURE.md`](ARCHITECTURE.md); what each module owns
is looked up in [`MODULES.md`](MODULES.md).

## What the project is

- A desktop IPTV **player** (not a provider) in Python: PyQt6 for the
  interface, and a player of its own, dopeplayer (`player/`, Rust with no
  crates), for playback, recording, downloads and casts.
  GPL-3.0-or-later, both.
- **Linux is the primary target**; macOS and Windows are supported from
  the same code. A change for one platform must never make Linux worse.
- **Stability comes first, and video playback must never break.** The
  player (`player/`) and the path to the window (`media/embedded.py`,
  `media/dope_core.py`, `media/video_surface.py`) are the heart of the app -
  changed only with the maintainer's yes, a clear reason and a test.
- No telemetry and no accounts. The app talks to the sources the user adds
  plus TMDB, dopeiptv.org (the update check; and, only when used, feedback,
  settings sync and Watch together - small services of the website's own),
  GitHub as the update fallback, and - when turned on - Trakt, Simkl,
  OpenSubtitles and the rest `SECURITY.md` lists, with the servers the app
  runs itself on the home network.

## Where things live

| Branch | What | Who pushes |
|---|---|---|
| `testing` | All app work. Every push runs CI and builds test builds. | everyone, via PR or directly |
| `main` | Released code only: `testing` merged at each release. | `tools/release.sh`; a serious fix directly while `testing` holds the next version |
| `website` | The site at <https://dopeiptv.org> (static, rendered by `jq`); its old address, iptv.dope.rs, sends every request on there. | website changes |

**No other branches on GitHub**, not even for an experiment: a pushed
branch runs workflows and leaves artifacts behind. To try the release
build without tagging, run `release.yml` by hand (`workflow_dispatch`) on
`testing` - the publish job attaches only on a tag; run by hand it lists
what it would attach, with each file's SHA-256, and attaches nothing.

| Path | What |
|---|---|
| `dopeiptv/` | The app (layers: `core/` → `providers/`, `media/` → `services/` → `ui/`) |
| `player/` | dopeplayer, the app's own player: its source (`src/`, code comments in English), its C interface (`include/dopeplayer.h`), its Python binding (`python/dopeplayer.py`) and its own tests |
| `dopeiptv/i18n.py`, `dopeiptv/locale/*.json` | English source strings; the other 26 languages |
| `tests/` | pytest suite (headless, `QT_QPA_PLATFORM=offscreen`) |
| `tools/` | `release.sh`, translation status, diagnostics probes |
| `packaging/` | AppStream metainfo, desktop file, icons, Flatpak manifest, the player's build (`own_player.py`) |
| `*.spec` | PyInstaller specs (Linux, macOS, Windows) |
| `.github/workflows/` | `ci.yml`, `codeql.yml`, `nightly.yml`, `release.yml` |
| `docs/` | Architecture, what each module owns (`MODULES.md`), developer notes, features, translating, the threat model (`SECURITY.md`) and the security reviews, the performance budgets (`PERFORMANCE.md`), this file |

## Every day

```bash
git clone https://github.com/slimture/dopeIPTV && cd dopeIPTV
git checkout testing
python3 -m pip install -r requirements.txt ruff mypy pytest
(cd player && cargo build --release --lib --no-default-features)   # the player; Rust 1.98
python3 dopeiptv.py                       # demo channels need no account
```

Or all of it with one command, each time: `./run.sh` fetches what is new, puts
the Python packages in `.venv`, builds the player when its source changed and
starts the app with its log in `.venv/dopeiptv.log`. To try a fix on a Mac that
way without a nightly for each, push it with `[skip ci]` in the commit's
message.

`git config dopeiptv.logto user@host:path/to/file` in a checkout sends the log
there over SSH as well while `run.sh`'s app runs, so a Mac's log can be followed
from another computer at home. It needs a key (never asks for a password), is
kept in that clone alone, and is not part of the app.

The quality gate - CI runs exactly this, so run it before every push:

```bash
python3 tools/check.py                    # lint, types, the suite twice at once, in a home of its own
python3 tools/check.py --quick            # while working: lint, types, the tests of what changed
python3 dopeiptv.py --self-check          # the player loads and reads what it must
```

`tools/test_parts.py` runs the suite as four pytest processes at once, each
with a short temporary folder of its own (a socket's path has room for about
a hundred bytes), and prints each part's output once all have ended - the
same tests as `python3 -m pytest -q` in one process, in about a third of the
time.

A test may only import what CI installs (`requirements.txt` + ruff, mypy,
pytest). Logs: `DOPEIPTV_LOG=debug DOPEIPTV_LOG_FILE=/tmp/dope.log`.

## The workflows

- **`ci.yml`** - every push and pull request: ruff and mypy (job "Lint +
  types"), pytest on Linux in six jobs at once ("Tests 1/6" to "6/6",
  each on a runner of its own and each running four parts at once - a
  runner has four processors: `tools/test_parts.py --job k/6 --each 4`,
  parts `DOPEIPTV_SHARD=1/24` to `24/24`, `tests/shard.py`), "Lint +
  tests" green only when all of those are - the one check to look at -,
  the same suite on Python 3.13, 3.14 and 3.15, one runner each with four
  parts at once ("Tests on Python 3.15 (a look ahead)": the Pythons a
  distribution runs a pipx or source install on; it blocks nothing, a red
  one is a warning to look at before a distribution ships that Python),
  and - a job of its own - the audit of the Python packages the builds
  ship ("What the build downloads" below). (The packaging checks -
  versions, icons, paths workflows name - are tests in the suite.) A test
  file stays whole in one part; the parts are made even by
  `tests/shard_times.json`. When one part takes much longer than the
  others, refresh it: `tools/test_parts.py --junit DIR` writes each
  part's junit file, and `python3 tools/shard_times.py DIR/*.xml` the times.
  A CI job runs locally the same way:
  `QT_QPA_PLATFORM=offscreen python3 tools/test_parts.py --job 2/6 --each 4`,
  one part `DOPEIPTV_SHARD=5/24 QT_QPA_PLATFORM=offscreen pytest -q`.
  Fewer runners for the tests also leave room for the test builds: an
  account runs 20 jobs at once, and with 17 for the tests the Windows and
  Mac builds waited about four minutes for a runner. The system
  libraries the tests need (about 77 MB from Ubuntu's mirror, one to eight
  minutes) are kept between runs by `actions/cache`, one copy per runner
  image and version of `ci.yml`: apt still reads its signed lists, a kept
  package is used only with the SHA-256 they name, and the rest comes from
  the mirror (`tests/test_ci_apt_cache.py`). Only the test jobs keep any;
  the release builds always download theirs. What is downloaded - in CI
  and in the Linux release build - is fetched several files at once by
  `tools/apt_fetch.py` from the mirrors apt is set up with, each kept only
  with the size and SHA-256 apt's signed lists name; apt installs from
  there and downloads anything missing itself (`tests/test_apt_fetch.py`).
  Ubuntu's mirror for the runners has served packages one by one at
  100 kB/s - nine minutes of a release build.
- **`nightly.yml`** - every push to `testing`: builds every package the way
  a release does (it calls `release.yml` with `nightly_version`) and
  publishes them as a **pre-release** `nightly-<version>.<run>`, where the
  version is the newest *release's*, not the code's: raised to 2.1.0 before
  that release, a test build is still 2.0.4.x, so 2.1.0 is newer. Users on
  Settings → General → Update channel → Test builds get these. Only the
  newest three are kept; pre-releases never count as "latest", so the
  website and the Releases channel never see them.
  **To rebuild, choose Actions → Nightly → Run workflow → testing.** This
  gives the build a new number that installed copies can see. Re-running
  jobs reuses the number and can mix files from different attempts. Only
  the first attempt publishes, including Docker and Snap. The publish job
  takes the tested Windows zip and installer together, and only the
  Flatpak handed on after the smoke test. Never overwrite a nightly tag.
  If publication stops after creating the tag, start a fresh run too.
  Push no change under `.github/workflows/` while one builds, `[skip ci]` or
  not: GitHub then refuses its tag (403), since no branch holds the workflow
  files of the commit it was built from.
  When the Apple Silicon .dmg was not handed on - usually GitHub had no
  free Mac within 15 minutes - `macos-dmg-again` builds it once more, with
  the same steps, before the test build is published; the test build waits
  for it then (one long queue and a build more), and goes out without the
  .dmg if that fails too. After it is out, `late-mac` goes on trying: up to
  six more goes one after another (`macos-late-1` to `-6`, about an hour
  and a half when no Mac is free at all), and `add-mac` puts the .dmg into
  the same test build, signs its list with it on and takes it out of "Not
  in this build". The run shows as in progress meanwhile; a newer push ends
  the tries. Still missing after that: start a new run at another hour.
  Older runs still use their original workflow on retry.
- **`codeql.yml`** - GitHub's code scanning on `main`, pull requests to it
  and once a week, never on `testing`: Python and the workflows, with the
  tests left out (`.github/codeql/codeql-config.yml` - their fake servers
  and test regexes were findings to answer again on every scan). GitHub's
  default setup must be off for its results to be taken (Settings → Code
  security → CodeQL). Five kinds of finding are not looked for - logging
  and storing "sensitive data", fast hashes, sockets on every interface and
  wide regex ranges: three rounds found only what the app does by design
  (the config file says why, `tests/test_codeql_workflow.py` holds the
  list). A finding in the app's own code is looked at against the code; one
  that is by design or a false positive is dismissed with its reason
  (`docs/SECURITY_REVIEWS.md` has the ones answered so far).
- **`release.yml`** - on a `v*` tag: builds and attaches every package -
  sdist + wheel, AppImage + .deb (x86_64 and aarch64), macOS .dmg (arm64
  and x86_64), the Windows installer and .zip (x64 and arm64), Flatpak -
  plus `SHA256SUMS`; and server mode's Docker image, made of that run's
  .deb for x86_64 and arm64 (the **docker** jobs: built, started, asked
  for its page and stopped, with read rights alone), pushed to
  `ghcr.io/slimture/dopeiptv` as `X.Y.Z` and `latest` (a test build as
  its version and `nightly`) by **docker-publish**, the one job with
  `packages: write`, which signs its provenance (docs/DOCKER.md) - a
  release's only once its checksum list is signed. The
  package is made public once, by hand, in its settings on GitHub.
  And the Snap, made of that run's .deb for x86_64 and arm64 too (the
  **snap** jobs: packed with snapcraft from `packaging/snap/snapcraft.yaml`,
  installed, `--self-check`ed and started on a virtual screen, with read
  rights alone), never attached to a release: **snap-store** uploads it to
  the Snap Store - a test build's to `edge`, a release's to `stable` once
  its checksum list is signed - with the store's login, which lives in the
  environment `snap-store` alone (below). Without that login it uploads
  nothing and says so.
  Each build job builds, tests and hands its own files on with read
  rights alone; the **publish** job - which builds, installs and starts
  nothing - attaches what came (`contents: write`), so a tampered build
  tool never holds a token that could change a release's files (an outside
  review of 1.7.1). The **checksums** job writes too - the notes and the
  signed checksum list - and runs nothing of the builds' either; what it
  signs is what they made, so a build tool that changed its own output
  still gets that output signed (docs/SECURITY.md says so). One failing format never blocks the others: what did
  not build is not attached, the run is red - and the release is not
  signed, so no copy installs it and the site does not move to it, until
  every build has succeeded, WireGuard's (`dopeiptv-wg`) too: re-run the
  failed jobs. A test build goes on without what failed. A .dmg rebuilt for a release
  (`replace_macos_dmg`) is checked in its own job - the tag's version,
  signed - and replaced by the publish job once that job passed. The **experimental leg** may fail without failing the run: the
  Intel Mac. The Flatpak is not one any more: it is built, installed and
  started in its own runtime (`--self-check`, then 15 s on a virtual
  screen), and a release whose Flatpak fails is red (#36 shipped a Flatpak
  that crashed at every start while the leg was allowed to fail). A flaky
  download (GitHub, PyPI, Rust's archives) is the usual reason a leg goes
  red. For a release, re-run the failed jobs before looking for a bug.
  For a nightly, start a new run as above. What a run takes
  is set by its slowest job (about 6-8 minutes) and, at times, by GitHub's
  queue for a Mac: the Linux job checks its clean distros at once, each in
  a container of its own. No
  build keeps a cache - not even the Flatpak builder's - so nothing
  another job wrote can reach a release (`tests/test_ci_apt_cache.py`).

Every workflow is read-only unless a job says otherwise (`permissions:`),
names each action by its commit (the version in a comment beside it), and
leaves no token in its clone (`persist-credentials: false`). The update key
is handed to one step in each of `release.yml` (the `checksums` job) and
`nightly.yml` (`publish`, and `add-mac`, which signs a list again only when
it carries that key's signature already - `tools/nightly_add.py`): jobs that
build and install nothing, where the
step runs `python3 -I -S tools/sign_sums.py` and nothing else. Before a
release is signed, `tools/release_files.py` stops it when a file it must have
is not attached (the Intel Mac's alone may be missing). After a
release or test build is published, an `attest` job records where its files
were made (GitHub's artifact attestations: `gh attestation verify <file>
--repo slimture/dopeIPTV`); it may fail without failing the run.

Platform notes that are easy to forget:

- macOS: the player for both processors is built on Intel (the
  `player` job: GitHub has that Mac free when Apple Silicon ones are out), the .dmg on `macos-15` (Apple Silicon) and
  `macos-15-intel` (Intel); both run on macOS 14+ (PyQt6's wheels, and the
  player is built for it). `--self-check` fails any build, on every system,
  whose player does not load or cannot read DASH, HLS, MP4 or MPEG-TS
  (`core/media_check.py`).
  GitHub keeps the Intel runner until about August 2027, and Apple has
  said macOS 26 is the last for Intel - plan to drop the Intel build then.
- macOS builds are signed with Solecraft AB's Developer ID and notarised
  ("macOS signing" below). Windows builds are signed in the same company's
  name ("Windows signing" below); SmartScreen may still ask about a file few
  have downloaded, and the help page and docs/INSTALL.md explain it.
- Windows comes two ways: an installer (NSIS, zlib licence -
  `packaging/windows/dopeiptv.nsi`), per user in
  `%LOCALAPPDATA%\Programs\dopeIPTV` without administrator rights, with a
  Start menu entry and an entry under Settings -> Apps - and the portable
  zip. The release job installs it, installs it again over itself the way
  the app's update does (`/S /relaunch`), installs it once more over the
  copy that then runs (and a guide parser it started) - each must be ended
  -, asks that copy to close as the folder's page does by hand, self-checks
  and removes it. Which copies run is `packaging/windows/running.ps1`'s
  answer, from WMI: the installer is 32-bit, and its PowerShell reads no
  path of the 64-bit app from Get-Process. A file in use is never skipped
  (`AllowSkipFiles off`); the question's words are `close_first.nsh`, in
  every language the installer speaks. Nothing is removed before Windows
  itself says `dopeiptv.exe` can be written (`DopeFree`, no PowerShell
  needed): up to 20 s, then Retry or Cancel, Cancel leaving the version
  there whole; an app whose close is stuck is ended by its own handle after
  two minutes. The job holds that too: a file held for a moment (waited
  for), held all along (stopped, the old version still starts) and an
  update over a process that never ends - that last one's two minutes on
  both builds of a release, and of a test build on x64 alone (the
  installer's lines are the same for arm64, and they were the longest wait
  of every test build).
- The system's media controls off Linux come through PyObjC (macOS, Now
  Playing) and PyWinRT (Windows, the SMTC): `requirements.txt` installs
  them with platform markers, the specs name their modules, and
  `--self-check` fails a bundle without them. CI cannot press a media key:
  a change in `services/media_macos.py` or `media_windows.py` is tried on
  a real Mac or PC (Control Center, the lock screen, the volume flyout, the
  keys) before it ships.
- AirPlay (macOS) comes through PyObjC's AVFoundation and AVKit in the same
  way, and `--self-check` fails a Mac bundle without them. A change in
  `services/airplay_macos.py` is tried with a real Apple TV: Apple's
  list opening by itself at the player, a channel and a film, pause, seek, a zap
  while it casts (the Apple TV stays picked), the
  firewall's question (what only a real Mac shows: DEVELOPER_NOTES.md,
  AirPlay).

## Cutting a release

1. On `testing`, set the new version in **all six places** -
   `tests/test_version.py` fails the build if they drift:
   - `dopeiptv/__init__.py` (`__version__`)
   - `pyproject.toml` (`version`)
   - `packaging/io.github.slimture.dopeIPTV.metainfo.xml` - a new
     `<release version="x.y.z" date="YYYY-MM-DD">` at the top (software
     catalogs read the version there)
   - `packaging/arch/PKGBUILD` (`pkgver`)
   - `CHANGELOG.md` - a `## [x.y.z]` section (developer detail). Something the
     app needs, or no longer needs, to run or build also under **For
     packagers**, and in `docs/PACKAGING.md`
   - `RELEASE_NOTES.md` - the new version's notes under `## dopeIPTV x.y.z`,
     replacing the last version's (for users; it becomes the GitHub release
     text and the website's "What's new"). One version only: every version
     before it is in `CHANGELOG.md`, and on its own release page. Each
     paragraph and list item on one line: GitHub shows a release's every
     line break (`tests/test_tidy_release_notes.py` checks it)
   Then see whether what the app needs has changed since the last release:
   `git diff v<last> -- pyproject.toml requirements.txt setup.py player/Cargo.toml packaging/own_player.py docs/PACKAGING.md packaging/arch`.
   Where it has, `docs/PACKAGING.md`, `packaging/arch/PKGBUILD` and the
   changelog's **For packagers** say it, and the maintainer is given a short
   text to send to the AUR package's maintainer once the release is out.
   Where it has not, nothing but `pkgver` changes.
2. Push `testing`; wait for CI to be green (and ideally try the test build).
   Run `python3 tools/check_demo.py` (standard library only): it asks every
   stream of the demo - its playlist, first variant and first segment, over
   https with the certificate checked - and exits 1 if one does not answer.
   A stream gone for good is replaced in
   `dopeiptv/providers/demo_streams.py` by another free, legal test stream,
   and a new host is added to `docs/FEATURES.md` and the transparency page
   (`tools/transparency.py` `HOSTS` on the `website` branch) in the same
   change. CI does not run it: the suite never waits on someone else's
   server being up (`tests/test_check_demo.py` tries the tool on a server
   of its own).
   If you want an outside look as well (optional, AGENTS.md rule 13): on
   the `website` branch, `python3 tools/review_kit.py --app <checkout of
   testing> --ref testing --out review-kit` makes every question of the
   transparency page with its code, and the questions about the rest of
   the app, in one file (`review-kit/ALL.txt`) to give an independent AI
   assistant; a round taken is added to `docs/SECURITY_REVIEWS.md`.
3. Run **`tools/release.sh x.y.z`**. It never trusts a local branch: it
   fetches, merges `origin/testing` into `main`, checks that all five
   places agree, pushes `main`, and tags `vx.y.z`. Safe to re-run.
4. Watch `release.yml`. Re-run a failed leg if it was a download hiccup.
   Its last job signs the checksum list and tidies the release notes
   (`tools/tidy_release_notes.py`): the new release keeps only its own
   section of `RELEASE_NOTES.md`, with a link to `CHANGELOG.md` under it,
   and the one before it is folded. Every
   nightly run does the same, so the releases page stays short and the
   downloads near the top; nothing is lost - each tag's
   `RELEASE_NOTES.md` and `CHANGELOG.md` have it all.
   Which releases stay on GitHub (tidied by hand now and then - the tags
   always stay, so every version's code is there): the first two
   (`0.0.1-alpha`, the start, and `v0.4.3`, the first with files), the
   first of every feature version (`vX.Y.0`), and every release of the two
   newest feature versions. When a new `X.Y.0` comes out, the fixes of the
   series that falls out of the two newest go (`gh release delete <tag>
   --repo slimture/dopeIPTV --yes`, without `--cleanup-tag`); its `.0`
   stays. Test builds keep the newest three by themselves (`nightly.yml`).
5. The website picks up the new release by itself within 15 minutes.
6. Add the new tag to `RELEASES` in `tools/upgrade_fixtures.py` and run
   `python3 tools/upgrade_fixtures.py vx.y.z` on `testing`: it starts that
   release's own code (from its tag) offscreen, uses it as a person would
   and keeps what it left on disk in `tests/upgrade/vx.y.z/`. Commit the
   folder; `tests/test_upgrade.py` then starts every later app on it - the
   sources with their logins, the profile, favourites, History, a resume
   point, a followed series, the PIN, and a second start that moves nothing
   more.

### A fix while testing holds the next version

While `testing` holds a big change that is not ready, a serious fault in the
released version is fixed on `main`, and `testing` is left out:

1. Commit the fix on `main`, with the version, `CHANGELOG.md`,
   `RELEASE_NOTES.md` and the metainfo as for any release, run
   `tools/check.py`, push `main` and wait for CI there (a push to `main`
   runs the tests; it builds nothing).
2. **`tools/release.sh x.y.z --main-only`**: it releases what `origin/main`
   holds, and stops if `main` here has anything GitHub lacks.
3. Bring the fix to `testing`: `git checkout testing && git merge main`
   (`testing` keeps its own, higher version).

Only for that: everything else goes through `testing`.

Write release notes for people who use the app: what they can now do and
where to find it, in plain words. The changelog can be technical. End them
with **Thanks**: everyone whose pull request, report or testing went into
the release, by their GitHub login (`@login`, which notifies them - as it
should) and what it gave, with the issue and pull request numbers - the
issues and pull requests closed since the last tag show who. A thank-you
in the middle of an item is not needed then.

## Keys, accounts and secrets

Only names here - the values are with the owner.

| What | Where it is used | Without it |
|---|---|---|
| GitHub Actions secret `DOPEIPTV_TMDB_KEY` | written into `dopeiptv/_tmdb_key.py` (git-ignored) by every release/nightly build | builds have no bundled TMDB key: posters and Popular right now on Movies and Series need the user's own key |
| GitHub Actions secret `DOPEIPTV_OPENSUBTITLES_KEY` | bundled the same way for subtitle search | users must enter their own free OpenSubtitles key |
| GitHub Actions secret `SIMKL_CLIENT_ID` | the client id of dopeIPTV's app at simkl.com/settings/developer (no secret is used: the PIN sign-in needs none), written into `dopeiptv/_simkl_key.py` (git-ignored) by every release build ("Bake built-in Simkl client id"); a client id public in the code, `PUBLIC_CLIENT_ID` (`providers/simkl.py`), wins over the file | nothing while `PUBLIC_CLIENT_ID` is set; with it empty too, Simkl is not offered in Settings |
| Discord application | its application id is `DISCORD_APP_ID` in `dopeiptv/core/discord_rpc.py` (public, not a secret: discord.com/developers → Applications, named "dopeIPTV", since Discord shows "Watching <its name>"); a Rich Presence art asset named `dopeiptv` gives the status its picture | the Discord switch is not offered |
| Trakt app registration | its client id is `DEFAULT_CLIENT_ID` in `providers/trakt.py`; the redirect goes through the website (see its README) | Trakt sign-in fails: there is no Settings row for a client id of one's own - a build with `DEFAULT_CLIENT_ID` empty says so on Connect |
| The web server | runs the site and its cron sync (website branch: `README.md`; how the server is set up: a private repository of its own) | the site stops updating; the app is unaffected |
| GitHub repository settings | releases, Actions, the Security tab for private reports | - |
| Stripe (dopeIPTV's own account, under Solecraft AB) - the tip dialog | a tip and nothing else: once, any amount, nothing given for it (no key, no perk, no monthly support - from 22 November 2026; Stripe's rule for a tip is that it thanks for something already provided, and a reward would make it fundraising), in the site's tip dialog, paid through `donate/donate.py` (or a Payment Link of its own, `SUPPORT_TIP_URL`, while `SUPPORT_TIPS` is not on); the settings are the web server's, in `/usr/local/etc/iptv-site.conf` (`SUPPORT_TIPS`, `SUPPORT_TIP_URL`, `SUPPORT_TIP_HINT`), read by `sync-releases.sh` (the server's runbook, "A tip alone"). `.github/FUNDING.yml` (the Sponsor button, shown with Settings → Features → Sponsorships ticked) and the app's heart point at `dopeiptv.org/support/` | the site invites to no payment (the support page says "coming soon"); the app's heart still opens the support page |
| Stripe key for the tip dialog | a restricted key (Checkout Sessions: Read, PaymentIntents: Write), on the web server in `/usr/local/etc/iptv-donate.key`, read by `donate/donate.py` | no tip can be paid in the dialog |
| The admin page's sign-in | each admin's passkey, or a name and password (and an authenticator code if turned on); the admins in a file of the service's on the web server, a new one by an invite from another (the server's runbook, "Statistics and the admin page") | `/admin/` cannot be opened; the site is unaffected |
| Apple Developer Program (Solecraft AB, team `6QR76TBT4J`) | the macOS builds' signature and notarisation - see "macOS signing" below | the .dmg is signed ad hoc and users allow the first start under Privacy & Security |
| GitHub Actions secrets `MACOS_CERT_P12`, `MACOS_CERT_PASSWORD` | the Developer ID Application certificate with its private key (base64 of the exported .p12) and the export password | as above |
| GitHub Actions secrets `APPLE_API_KEY_P8`, `APPLE_API_KEY_ID`, `APPLE_API_ISSUER_ID` | an App Store Connect API team key (Developer access) for `notarytool` | a release fails at notarising - the certificate alone signs but is not enough |
| Microsoft Artifact Signing (Azure, Solecraft AB: account `solecraft`, certificate profile `solecraft-public`) and the GitHub environment `windows-signing` | the Windows builds' signature - see "Windows signing" below; a monthly fee, no secret kept anywhere | a Windows build stops at signing; files already signed stay valid |
| GitHub Actions secret `DOPEIPTV_UPDATE_KEY` | dopeIPTV's release signing key (Ed25519, base64): release.yml's `checksums` job and nightly.yml sign each release's `SHA256SUMS` with it (`tools/sign_sums.py`) - only there, never in a build job; its public half is in `dopeiptv/core/update_keys.py` (`UPDATE_KEYS`). Made once with `tools/make_update_key.py`; the only backup is the owner's password manager - see "The release key" below | a release fails at signing; a test build goes out unsigned and the app will not install it |
| Snap Store account (Ubuntu One, the publisher's) and the name `dopeiptv` | the Snap: registered once at snapcraft.io/register-snap; the store's own dashboard shows its installs (a Snap makes no update check, so dopeiptv.org does not count it) | no Snap in the store; every other package is unaffected |
| Environment secret `SNAPCRAFT_STORE_CREDENTIALS` (environment `snap-store`) | release.yml's **snap-store** job alone: a login made with `snapcraft export-login --snaps=dopeiptv --channels=edge,stable --acls=package_access,package_push,package_update,package_release` (a year at most, `--expires`), its file's whole text as the secret, the file deleted after. Environment `snap-store`: deployment branches `main` and `testing` and the tag pattern `v*`, no required reviewer (every test build uploads to edge) | nothing uploaded; the run says so |
| GitHub Actions secret `DOPEIPTV_BUILD_KEY` | the build manifest's own key (Ed25519, base64): every build job signs its list of the app's files with it (`tools/build_manifest.py`, "Official builds" below); its public half is in `BUILD_KEYS` in `dopeiptv/core/update_keys.py`. It signs nothing else - an update needs the update key | every build calls itself modified (its online services off), and a tag's build stops (`--require-key`) |

A source checkout works without any of these. For local testing, set
`DOPEIPTV_TMDB_KEY` / `DOPEIPTV_OPENSUBTITLES_KEY` / `DOPEIPTV_SIMKL_CLIENT_ID` in
the environment.

### The release key

From 1.4.5 the app installs an update - on Linux, Windows and macOS alike -
only when the file is on the release's `SHA256SUMS`, signed with
dopeIPTV's own key (`dopeiptv/core/selfupdate.py`, `signed_asset`). The
site sends the list and its signature with the release (`releases.json`,
`nightly.json`; `sync-releases.sh` moves the site to a release only once it
is signed); otherwise they come from GitHub. A site or mirror taken over,
or a checksum changed beside the file, gets nothing installed.

- The private key is made once on the owner's own computer
  (`python3 tools/make_update_key.py`) and kept in two places only: the
  Actions secret `DOPEIPTV_UPDATE_KEY` and the owner's password manager. It
  is never sent to anyone, never committed, never on the web server.
- Lose it, and the copies out there accept no update from inside the app
  until a new version is installed by hand. To change keys: add the new
  public half to `UPDATE_KEYS` beside the old one, release, and only once
  that release is widespread sign with the new key and drop the old one.
- `tools/sign_sums.py` refuses a secret whose public half the app does not
  carry, so a wrong secret stops the build instead of shipping a release
  no app will install.
- **Who lets a signature happen (since 1.6.9).** release.yml's `checksums`
  job runs in the environment `release-signing`, nightly.yml's `publish` and
  `add-mac` in `nightly-signing`. Set them up once, in the repository's Settings >
  Environments: `release-signing` with yourself as a required reviewer and
  deployment branches and tags limited to `main` and `v*`; `nightly-signing`
  limited to `testing`. Put `DOPEIPTV_UPDATE_KEY` in each environment's own
  secrets and delete the repository-wide one. Then no workflow on another
  branch can read the key, and no release is signed until you approve the
  job in the Actions tab - a changed workflow or a stolen token alone signs
  nothing. Until then the jobs run as before (an environment that does not
  exist is made without rules, and the repository-wide secret still
  reaches it).
- **The build jobs' own key (required since 1.6.9).** Every build job
  signs its build manifest ("Official builds" below) after it has run
  PyInstaller, pip's packages and other people's tools, so those jobs never
  get the update key: they get `DOPEIPTV_BUILD_KEY`, which signs file lists
  and nothing else. Set it up once, in this order:
  1. `python3 tools/make_update_key.py` on your own computer, as for the
     update key; keep the private half in the password manager.
  2. Put its PUBLIC half in `BUILD_KEYS` in `dopeiptv/core/update_keys.py`,
     commit and push `testing` first.
  3. Then add the private half as the Actions secret `DOPEIPTV_BUILD_KEY`.
  Until both are done every nightly calls itself modified and a tag's build
  stops at the manifest step. In the other order (secret first) every build
  stops with "the secret's public half is not one the app carries". If the
  build key leaks, a modified build could call itself official - it could
  not sign an update; replace it the same way and drop the old public half.
- **If the update key leaks:** delete the secret, make a new key, add its
  public half beside the old one and release at once - signed with the OLD
  key, so the copies out there take it - then sign with the new key only and
  drop the old public half one release later. There is no way to make a copy
  already installed distrust the old key before it updates: until then it is
  protected by where updates come from (dopeiptv.org and GitHub over https),
  not by the signature. A second, offline key in `UPDATE_KEYS` from now on
  (never in GitHub, only in the password manager) would let you sign that
  release even after deleting the leaked one's secret.

### What the build downloads

Nothing a build runs or ships is "whatever is newest that day":

- **Binaries fetched by address** - Rust's archives for the player, Go's
  toolchain, the AppImage runtime and appimagetool - are listed in
  `packaging/build-inputs.json` with their SHA-256, and fetched only through
  `tools/build_inputs.py fetch <name> <file>`, which stops on any other
  bytes. An input may list several sources, tried in order: upstream's own
  file first, then a release of ours that shipped the same bytes (the
  AppImage runtime's "continuous" file is replaced now and then; our
  releases stay). The same file names the commit a source tree cloned by tag
  must be (whisper.cpp), and `clone` fetches it so - tried again for a few
  minutes when GitHub turns a clone away.
- **The app's own player (dopeplayer, `player/`)** is built from source
  every time, never from a cache, by release.yml's `player` job
  (`packaging/own_player.py build OUT TARGET...`): Rust 1.98.0, only the
  archives `build-inputs.json` names by SHA-256, `--locked --offline`, and
  no crates at all - there is nothing else to fetch. Linux's is built on
  Ubuntu 22.04 for x86_64 and 24.04 for ARM64, and refused if it needs a
  newer glibc than theirs (2.35, 2.39); both Windows ones on Linux, with
  Rust's own linker and the C runtime inside, their imports checked by
  `tools/win_dll_audit.py`; both Macs' on Intel, for macOS 14. The
  package jobs name the built folder in `DOPEPLAYER_DIR`, which every
  `.spec`, `install.sh` and `setup.py` read; a spec without it stops. A
  wheel holds the built library for its system; the sdist holds `player/`
  and builds it with the person's own cargo; the Flatpak builds it with the
  `rust-stable` SDK extension, so with that extension's Rust.
  *On your own computer:* `cargo build --release --lib
  --no-default-features` in `player/` (a checkout plays with
  `player/target/release`), or `python3 packaging/own_player.py build OUT
  --cargo` for a folder a package can take. `player/prova.sh` runs the
  player's own tests (they make their clips with the system's ffmpeg; the
  app starts none), `player/plattformar.sh` builds and tries it for other
  systems.
  *To take a newer Rust:* two weeks old at least. In
  `https://static.rust-lang.org/dist/channel-rust-<version>.toml` find each
  `rustc-`, `cargo-`, `rust-std-` and `rust-mingw-` archive
  `build-inputs.json` lists and put its new `.tar.xz` address and SHA-256
  there; then the version in `RUST` (`packaging/own_player.py`) and in
  `version` (`player/plattformar.sh`), and the date in the first entry.
  Run the player's tests and a test build. It reaches the picture, so it
  is a playback change: the maintainer's yes first (`AGENTS.md`).
- **dopeiptv-wg** (WireGuard in the server, `packaging/wireguard/`) is
  built by release.yml's `wireguard` job from source every time: Go 1.27.5,
  Go's own toolchain module from Google's module proxy, only the bytes
  `packaging/build-inputs.json` names by SHA-256 (`go-toolchain-linux-amd64`,
  its h1 hash the one Go's checksum database holds - to move it, `go mod
  download -json golang.org/toolchain@v0.0.1-go<version>.linux-amd64` shows
  both, then the zip's sha256sum; two weeks old at least), `GOTOOLCHAIN=local` so go.mod's line
  never fetches another toolchain, the modules `go.sum` names
  (`-mod=readonly`, `go mod verify`), `go vet` and `go test` first, then
  six cross-compiled programs the package jobs put beside the app.
  *To take newer modules:* `go get` them on a Go of the series the job
  installs and commit `go.mod` and `go.sum` (gVisor after 2026-10-08 needs
  Go 1.27, which the job has; it waits for the Flatpak's Go extension) - and run
  `python3 tools/flatpak_go_sources.py --write`, which writes the Flatpak's
  sources for them (`tests/test_flatpak_manifest.py` fails until it has).
  The Flatpak builds it too, with Flathub's Go extension for its runtime.
- **whisper-cli** (subtitles from the sound, `core/whisper.py`) is built
  in each package job by `packaging/whisper/build.sh` from whisper.cpp's
  tag and commit `whisper-cpp` in `build-inputs.json` names (`verify-git`):
  for any processor (`GGML_NATIVE=OFF`; on x86-64 Linux and Windows every
  CPU variant, loaded at run time from beside the program), CPU alone on
  Linux and Windows, Metal on a Mac, no CUDA, Vulkan, curl or SDL; the
  script checks the options the app gives it and that it links nothing it
  should not. The bundle takes it from `DOPEIPTV_WHISPER_DIR` (the specs'
  `_find_whisper`); a build that fails is a warning and the package ships
  without it - the menu entry is then not offered. The Flatpak builds the
  same commit as its `whisper-cpp` module.
  *To take a newer whisper.cpp:* put the tag and its commit in
  `whisper-cpp`, run the script once (`WHISPER_JOBS` keeps the parallelism
  down on a small machine) and keep the Flatpak's module on the same commit
  (`tests/test_whisper.py`). The speech models' sizes and SHA-256s are in
  `core/whisper.py`'s `MODELS`, from Hugging Face's own record of each file
  (`huggingface.co/ggerganov/whisper.cpp/raw/main/<file>`: its "oid sha256"
  and "size"); a new model is a new line there, read from that page.
- **The Flatpak's own modules**: its Kerberos (krb5, the GSSAPI library
  QtNetwork links) is the release tarball, its signature checked against
  Greg Hudson's key - the fingerprint beside it in the manifest - before a
  new one is pinned; its Python wheels carry the versions
  `packaging/requirements-release.txt` has, for the runtime's Python
  (`packaging/flatpak/FLATHUB.md` says how to make the list).
- **A newer AppImage runtime**: its address and SHA-256 as the entry's
  first source; once a release of ours has shipped it, that release's
  AppImage as the second.
- **Python packages** - `packaging/requirements-release.txt` names the exact
  version of everything pip installs for the AppImage, .deb, Windows and
  macOS builds and the SHA-256 of every file pip may take
  (`requirements-pip.txt` the same for pip itself, installed first;
  `requirements-audit.txt` for the audit job). They are made from the `.in`
  files beside them with the `uv pip compile` command in each one's first
  lines - never edited by hand. `release.yml` installs with
  `-c packaging/requirements-release.txt`: pip then refuses a file whose hash
  is not listed, and a package that is not in the lock at all. The Flatpak
  has its own pinned wheels in its manifest.
- **The audit** (`ci.yml`, job `audit`; `tools/audit_deps.py`) asks PyPI's
  advisory database about exactly those versions - every platform's, and the
  Flatpak's wheels. A known vulnerability fails the job: move the lock (or
  the manifest) to the fixed version, or accept it for a while in
  `packaging/audit-allowlist.txt` with a reason and a date after which it
  fails again. An audit that did not finish fails too (exit 2): the
  advisory service not reached after three tries a minute apart, or a
  package pip-audit left unchecked - run the job again once it answers.
  `release.yml` runs the same audit; its `checksums` job (the signing) runs
  only once it passed.
- **The yt-dlp the app may download** for web streams is named in the
  build, not at the user's: `release.yml`'s first job, `ytdlp-pin`, runs
  `tools/ytdlp_pin.py --or-none`, which takes the newest yt-dlp release,
  checks its `SHA2-256SUMS.sig` with `gpgv` against yt-dlp's own key
  (`packaging/yt-dlp-signing-key.asc`, fingerprint in
  `core/ytdlp_pin.py`'s `KEY`) and writes that release's tag and the
  SHA-256 of each file into `dopeiptv/core/ytdlp_pin.py`, which every build
  job downloads in. The app installs only that release, only those bytes,
  and runs only a copy it marked itself. A new yt-dlp reaches the users
  with the next release or nightly. If the check fails the build pins
  nothing (a warning in the job; the app then downloads no yt-dlp and uses
  the system's). The newest release's tag is asked of GitHub's API with
  the job's own read-only token (a runner's shared address soon spends the
  API's limit for callers without one), and of the web's
  `releases/latest` redirect if the API still says no; the token goes to
  `api.github.com` alone, never on a redirect. Should yt-dlp change its
  key: check the new one by its own announcement, replace the `.asc` and
  `KEY` in one commit.
- **Still as the package manager gives them** (their own signatures or
  checksums, not pinned here): apt's packages on Linux (the libraries Qt
  needs, in the AppImage and .deb), `create-dmg` from Homebrew (a build
  tool, not shipped), NSIS from Chocolatey (its version named in the
  Windows job, `NSIS_VERSION`; the feed asked again after a pause when it
  answers 504 - the runner images carry no NSIS any more), the Flatpak
  runtime, SDK and its Rust and Go extensions from Flathub, and the
  container image of the Flatpak job.

### Official builds (the build manifest)

Every package a release or test build makes carries a list of the app's own
files - each one's SHA-256, and the version - signed with the same release
key (`dopeiptv/core/build_check.py`). The app reads it at start, on a
thread of its own, and is then one of three:

- **official** - a frozen build (AppImage, .deb, Windows, macOS) or the
  Flatpak whose list is signed by a key in `update_keys.py`, made for this
  version, with every file as listed and no code beside it. A nightly is
  signed too, so it is official.
- **modified** - a frozen build with no list, or one that does not check
  out. The report header names the files: `Build: modified
  (custom_skin.py, … 4 files)`. dopeiptv.org's services are off there and
  each place says so in one line: Watch together, settings sync, the update
  check and self-update, and feedback and error reports (their window offers
  to copy the text instead - reports go to whoever made the build). About
  says "Not an official build". Everything local works as ever.
- **source** - a checkout or a pip install with no list (a git checkout
  ignores a list left in it). Every service works; About says "Running from
  source" and the report header `Build: from source (git <sha>)`.

Every request to dopeiptv.org from those services carries the header
`X-dopeIPTV-Build: official|modified|source` (the site refuses
`modified`).

**How the list is made.** `release.yml` runs `tools/build_manifest.py`
in each build job right after PyInstaller (before the AppImage, .deb,
installer and zip are made, and on macOS before the app is signed, the list
in `Contents/Resources` linked from `Contents/Frameworks`). The tool asks the
bundle itself what it holds (`dopeiptv --build-files OUT`: its data files on
disk, and its modules as its PyInstaller archive stores them - a bundle has
no .py files), signs that with `DOPEIPTV_BUILD_KEY`, writes
`_build_manifest.json` and `.sig` beside the package inside the bundle, and
asks the bundle again: it must now say official, or the job fails. The
macOS job asks the signed app on the mounted .dmg once more. The Flatpak
installs the package with pip, so its job lists the tree's .py files and the
data pyproject.toml ships (`tools/build_manifest.py tree dopeiptv`) before
flatpak-builder; without a python3 in that container it carries no list and
says "from source". Without the key (a fork) nothing is signed and the
build is modified; a tag without the key fails at this step
(`--require-key`). Both files are git-ignored: never commit them.

To try it locally: build with PyInstaller, then
`DOPEIPTV_BUILD_KEY=<a test seed> python3 tools/build_manifest.py frozen
dist/dopeiptv/dopeiptv` - with a key of your own the tool refuses unless its
public half is in `BUILD_KEYS`, so put a test key there in a scratch
copy only (`tests/test_build_check.py` does the round trip with a test key).

**The honest limit.** This stops the builds that do not bother: a changed
or added file, a list copied from an official build, a bundle rebuilt from
a fork. A fork that takes the check out of the code, or sends "official"
itself, cannot be stopped by anything in the app - the code is open. And a
pip install of a fork is "source", like any checkout.

### Windows signing

The `windows-zip` job signs, through Microsoft Artifact Signing, what this
project builds - `dopeiptv.exe`, `dopeplayer.dll`, `dopeiptv-wg.exe`,
whisper.cpp's files - before the build manifest lists them, then the
uninstaller (as NSIS makes it) and the installer: about 20 files a package,
of the 5,000 a month the fee covers. Test builds are signed like releases.

- **No secret.** The job proves who it is with GitHub's identity token, and
  Microsoft trusts one subject only:
  `repo:slimture@155379323/dopeIPTV@1289812729:environment:windows-signing`
  (the app registration `dopeiptv-github-signing`, role *Artifact Signing
  Certificate Profile Signer* on the account). The repository's OIDC subject
  must stay in that form, with the ids
  (`gh api repos/slimture/dopeIPTV/actions/oidc/customization/sub`:
  `use_immutable_subject`). The environment lets in `testing` and the tags
  `v*`. Any other ref, and every fork, builds unsigned packages and says so.
- **`tools/win_sign.py`** exchanges that token and runs jsign, a build input
  pinned by its SHA-256 (Microsoft's own action runs on x64 alone and cannot
  sign the uninstaller inside NSIS). Its settings are at the top of the file.
- **A timestamp on every file:** the certificates live a few days, the
  timestamp keeps the signature valid after that, also if the service is
  given up. `packaging/windows/check_signed.ps1` has Windows itself confirm
  state, name and timestamp; anything missing ends the build.
- **SmartScreen** judges each file by how known it is: a signature helps, it
  does not promise silence. A false alarm is reported at
  microsoft.com/wdsi/filesubmission.
- **If a build signed something it should not:** revoke the certificate in
  the profile's list in Azure, and remove the role assignment to stop all
  signing at once.

### macOS signing

The `macos-dmg` job in `release.yml` signs every piece of code in the
.app with the Developer ID (hardened runtime, the entitlements in
`packaging/macos-entitlements.plist`), signs the .dmg, sends it to Apple
with `notarytool` and staples the ticket to it; the smoke test then asks
Gatekeeper whether it takes the app as notarised. Nightlies are signed the
same way but not sent to Apple - one per push filled Apple's queue while a
new account's first review took days - so a nightly opens after Open
Anyway, and only releases (a tag, or *Release* run by hand) are notarised.
Without the secrets (a fork) the job builds the ad hoc signed
.dmg it always did; with the certificate but no API key a release fails
rather than ship something half done.

- **Where the secrets live (since 1.6.12).** The `macos-dmg` job runs in
  the environment `macos-signing`, so the certificate and the API key reach
  that job alone - never the other build jobs, which run PyInstaller,
  pip's packages and other people's tools, nor a workflow on another
  branch. Set it up once, in the repository's Settings > Environments:
  1. New environment `macos-signing`. Deployment branches and tags:
     *Selected* - the branches `main` and `testing` and the tag pattern
     `v*`. No required reviewer: nightlies build the .dmg too, and one
     would wait for you on every push to `testing`.
  2. Its own secrets, the same five values as now: `MACOS_CERT_P12`,
     `MACOS_CERT_PASSWORD`, `APPLE_API_KEY_P8`, `APPLE_API_KEY_ID`,
     `APPLE_API_ISSUER_ID` (GitHub never shows a secret again: take them
     from the password manager; a .p12 can be exported again from Keychain
     Access, a lost .p8 means a new API key).
  3. Delete the five repository-wide secrets of those names.
  Until then the job runs as before: an environment that does not exist is
  made without rules, and the repository-wide secrets still reach it.
- **The certificate** is valid five years (from November 2026). Before it
  runs out, make a new *Developer ID Application* certificate at
  developer.apple.com from a certificate request made in Keychain Access,
  export it with its key as .p12 (File → Export Items), and replace
  `MACOS_CERT_P12` (`base64 -i file.p12 | pbcopy`) and
  `MACOS_CERT_PASSWORD`. Apps already signed keep opening: the signature
  carries a timestamp.
- **The API key** does not expire; revoke it in App Store Connect → Users
  and Access → Integrations if it leaks and make a new one (Developer
  access), then replace the three `APPLE_API_*` secrets. The .p8 file can
  be downloaded only once.
- **If Apple refuses a build**, the job prints `notarytool log`: it names
  each file and what is missing (usually a binary that was not signed, or
  signed without the hardened runtime).
- **A published release's .dmg files can be rebuilt** after a change to
  the build alone (1.4.4 got its signed ones this way): run *Release* by
  hand on `testing` (Actions → Release → Run workflow) with
  `replace_macos_dmg` set to the tag. Only the macOS job runs; it refuses
  when `dopeiptv/` or `requirements.txt` differ from the tag, and replaces
  the two .dmg files on that release and nothing else.

## The website

The `website` branch has its own `README.md` (architecture, local
preview, SEO). How the servers are set up - the runbook, the nginx files,
the tests that check them - is kept out of the public repository, in a
private one of its own. In short:

- Static pages rendered by `sync-releases.sh` + `site/render.jq` from the
  latest GitHub release, every 15 minutes by cron on the server. It also
  mirrors the release files and counts downloads from nginx's log of
  `/dl.php`.
- Texts: `site/lang/<code>.json` (27 languages; English is the fallback),
  the help page's topics in `site/help.json`, templates in
  `site/templates/`. A new string needs its key in every language file.
- **One look everywhere** (its README, "One look everywhere"): the header,
  the menu, the footer, the pages and the dialogs share one set of colours,
  icons, controls and words, and the page you are on is marked one way; a
  change to one is carried to the others in the same commit.
- The help shows the settings page an answer is about as the app draws
  it, scrolled to the row it names, in each of the 27 languages:
  `public/help-shots/<lang>/<id>.webp`, listed in `site/i18n.json`
  (`help_shots`); which page and row for each answer is `SHOTS` in
  `tools/help_screenshots.py`. When the settings change, take them
  again with `QT_QPA_PLATFORM=offscreen python tools/help_screenshots.py
  OUT` (this repository) and copy `OUT/` over `public/help-shots/`.
- **The names in the help answers** follow the app's: after a release, on the
  `website` branch, `tools/help_names.py --was <checkout at the last tag> --app
  <checkout at the new one> --fix` writes each name a language words anew.
- The front page's pictures of the app are
  `public/screenshots/<lang>/<name>.webp` - five hero pictures in five
  themes, Movies, and a picture per feature with `spots.json` saying where
  in it the feature is - taken by `tools/site_screenshots.py` (this
  repository) from the real window over a made-up catalogue, its art drawn
  by `tools/site_art.py` and public-domain stills from `tools/showcase/`;
  it needs OpenGL, ffmpeg and Noto's fonts:
  `xvfb-run -a -s "-screen 0 2560x1600x24" python tools/site_screenshots.py
  OUT --jobs 3` (about 50 minutes for every language), then copy `OUT/<lang>/`
  over `public/screenshots/<lang>/`. Take them again when the main window
  changes.
- **The server's jq is 1.8.** In `render.jq`, every `EXPR as $x | ...`
  must start right after `|`, `(`, `[`, `;`, `then` or `else` - jq 1.8
  binds `a and b as $x` differently than 1.7.
- Strict Content-Security-Policy: no inline scripts or styles, nothing
  from other origins but Stripe's script and frames for the tip dialog
  (the server's configuration). The download section and the FAQ work
  without JavaScript.
- The one non-static piece is `donate/donate.py`, a standard-library
  service behind `/pay/` that makes the Stripe payments for the tip
  dialog (card form, Apple Pay, Google Pay on the page itself), in the
  payer's own currency. For the app it
  serves feedback and its answers (`/feedback/`), settings sync (`/sync/`)
  and Watch together (`/together/`). And `/admin/`, for its admins only
  (a passkey, or a password): visitors, downloads, and tips (monthly
  support too, until November 2026) by day, week, month and year, the visits counted in memory by
  `donate/stats_collect.py` from the lines nginx hands it - no cookie, no
  address kept (the transparency page, part 10, says how).
- The look is deliberately quiet: black or white, greys and the app
  icon's blue (`#4C8DFF`); San Francisco on Apple devices, self-hosted
  Inter elsewhere. On a phone the downloads fold away behind "Send the
  link", since the app is for computers.
- **A link to the site from anywhere we control carries `?ref=`**: the
  app (`app-about`, `app-update`), the README (`github`), the Sponsor
  button (`github-sponsor`), the issue form (`github-issues`), release
  notes (`release`), the Windows readme (`windows-readme`). A link opened
  from a desktop app or GitHub's sidebar carries no referrer, so without it
  those visits count as "direct". The statistics file them under the app
  or GitHub; the page drops the parameter from the address once counted.
  A new link gets its own short `ref`.
- Render every language locally before pushing (the README's "Local
  preview"), then look at the pages in a browser. Deploying is a manual
  step on the server, written down in the server's own repository (its
  README, "Updating the site").

## A copy outside GitHub

GitHub is where the project lives. A read-only copy is kept on the
owner's own Forgejo/Gitea as a **pull mirror**: that
server fetches every branch and tag from GitHub on a schedule, so nothing
on the GitHub side has to know about it and no key is stored anywhere.
(Set up there with *New migration → GitHub → "This repository will be a
mirror"*, interval e.g. 1 hour. Release files are not part of git, so
they stay on GitHub and the website.)

If GitHub ever became unusable: turn the mirror into an ordinary
repository in its settings, point clones at it
(`git remote set-url origin <new url>`), and rebuild the release
pipeline there - `release.yml` is GitHub Actions, and Forgejo Actions
reads much the same syntax. The website's sync would then need the new
release source in `sync-releases.sh`.

## Translations

The app and the site are both in 27 languages. English is the source; the
other languages started as machine translation and native-speaker fixes
are welcome (`docs/TRANSLATING.md`, `python3 tools/i18n_status.py`). The
tests check that placeholders line up and that every `tr("…")` key exists.

## Open work and known limits

- **Stalker / Ministra portals are experimental**: the portal's archive
  plays by programme (`archive_link`, `archive_table`,
  `ui/mw_portal_archive.py`), checked against a fake portal only - it needs
  a real portal with archive to confirm.
- **dopeIPTV's own rewind buffer is everyone's** since the release after
  1.7.1 - no longer experimental. Nerd > Player > Rewind in the player's
  memory is the way back for a provider whose streams it does not suit;
  a report that needs it is a bug in the buffer to look at.
- **Flatpak** is built but not on Flathub (`packaging/flatpak/FLATHUB.md`
  has what a submission needs). Its CI container comes with the SDK
  installed; `/var/lib/flatpak` is a volume of its own so a newer SDK can
  be installed over it (in the image's own layer that fails with "Invalid
  cross-device link"). The build's own import line runs in the SDK, which
  carries more than the runtime - only the installed Flatpak's
  `--self-check` proves a library is there.
- **AirPlay** is macOS only (AVFoundation and AVKit; tvOS broke the API
  other senders use). It plays on a real Apple TV through the bridge
  (checked from a checkout, November 2026); the packaged app's direct way
  (the provider's http HLS, allowed by NSAllowsArbitraryLoadsForMedia) is
  still to be seen on a real Mac - `docs/DEVELOPER_NOTES.md` says how it
  works. Since 1.6.5 a live channel plays live on an Apple TV, with no
  going back (`_cast_can_go_back` in `ui/mw_cast.py`): each step back was
  a new stream the Apple TV started over, slow and out of step with its
  sound.
- **A home network split in VLANs** (approved, November 2026): searches
  sent to everyone at once - mDNS, SSDP, the HDHomeRun, Jellyfin and Plex
  broadcasts - stay on their own part unless the router passes them on, so
  Home server › Other networks (VLANs) (`core/home_net.py`) lists the other
  parts and "Find on my network" and the cast window ask each address
  there by unicast (`providers/lan_scan.py`); the cast window adds a
  Chromecast, a DLNA TV or a Kodi by its address
  (`providers/cast_devices.py`, kept in `cast_added_devices`, listed on
  Settings › Casting); the remote API and the phone remote let in every
  private range, never a public address. Tried against fake devices on the
  loopback only: a real network with two VLANs and a router between them
  is still to be seen - a Chromecast (8008/8009) and a TV answering
  unicast M-SEARCH there, a cast's converter or file share reached from
  the other part (it is served at this computer's address on its default
  route), and the phone remote from a phone on the guest network.
- On the website, the month names in Serbian dates are Cyrillic
  (`site/formats.json`, as ICU writes `sr`) while the Serbian pages are
  Latin.
- **Profiles**: built - one per person in the household, as Netflix and
  Plex have them (`core/profiles.py`, `ui/mw_profiles.py`,
  `ui/profiles_ui.py`; Settings > System > Profiles). What is a profile's
  own is declared in `core/profiles.py` (favorites of every kind, history
  and resume points, Watch later, watched marks, followed series,
  reminders, statistics, Trakt and Simkl, what the places show, theme and
  accent, audio and subtitle languages, the kids level); everything else is
  the household's. The first start copies everything into the first
  profile (`me`) and leaves the old keys: **drop the old keys in the
  release after the next one** (a downgrade then no longer finds them -
  say so in the notes). A profile's PIN stays on the computer it was set
  on: settings sync carries profiles without it, and never takes one out.
  Not yet: a "recently searched" list of its own (no search keeps one
  today), Home Assistant's
  profile as a list in its discovery (a `profile` command and state field
  for now), and a cast going on through a switch (the TV keeps playing).
- **XML that declares two encodings** (December 2026, the review of NFO
  files): a guide or an NFO whose bytes are UTF-16 and whose declaration
  names one of Python's escape codecs is not checked for that codec
  (`core/safe_xml.declared_encoding_ok` finds a declaration written in
  ASCII's bytes alone). No DTD gets through either way; for the next
  security round.

### Enigma2 from the app: built, to be seen on a real box

Built on the account-connection count (the Nerd network tools), not a
second one:

- **Transponder check.** Built, on the connection count
  (`core/tuners.py`, `ui/mw_connections.py`): channels on one transponder
  share the TSID/ONID/namespace of their service reference. With the
  box's tuner count (`/web/about`), what it records (`/web/timerlist`,
  running recordings only) and what it shows on the TV (`/web/getcurrent`),
  a zap, a multiview cell, a cast or a recording over its own connection
  that would cut off a recording or the TV is asked about first, as the
  connection limit is (phone remote and Home Assistant included); a ring
  in the channel list marks such channels, and Nerd > Diagnostics shows
  what is in use. The box is asked off the window's thread and kept a few
  seconds (every 20 s while it is the source); one that does not answer
  says nothing. Still to see on a real box: FBC tuners (each demodulator
  counts as a tuner), mixed tuner types (a DVB-T channel cannot use a
  DVB-S tuner - all are counted as one pool), and whether a box with no
  free tuner cuts the TV or refuses the stream.
- **Signal values.** Built: SNR, AGC and BER (`/web/signal`) in the stream
  stats (`I`, asked every 2 s only while they show) and the box's info
  window. OpenWebif reports the tuner behind what the box itself shows,
  not necessarily the one a stream comes from: said under the values.
- **Transcoding via port 8002.** Built, in the source's own (Nerd) options:
  off / Low / Medium / High / Full HD, brought to the bitrate limits and
  sizes `/transcoding` reports (read, never set); the player uses it, cast
  and multiview only with "Transcoded when cast or in multiview too";
  recordings over their own connection keep the box's own stream. The
  query follows OpenWebif's own (`&` on OpenPLi, SatDreamGR, Open Vision;
  `?` between options elsewhere).
- **Encrypted channels said plainly.** Built: `core/ts_scramble.py` reads
  the first packets (box streams only) - in the failure diagnosis, a
  frozen channel's last reconnect, a multiview cell, a box recording (its
  file, else its stream), and stream health; failover then tries another
  source.

And the rest of what an Enigma2 box can do from a computer, built too:

- **Bouquet editor**: built, through OpenWebif's own bouquet editor
  (`providers/bouquets.py`, `ui/bouquet_editor.py`; "Edit the box's
  channel lists…" in the box's menu, beside its info, screenshot and
  remote; not for a kids profile). TV and radio bouquets made, renamed,
  moved and deleted; a bouquet's channels dragged into order, renamed,
  removed, markers and spacers, channels added from every channel the box
  knows, a satellite's or a provider's (searched). Each change goes to the
  box at once (the box writes and reloads the lists itself), one after
  another in the order made; a refused one stops the rest and the lists
  are read back. The editor's backup (a tar in the box's /tmp) is taken
  before the first change of a window, copied here to save, and "Undo"
  puts it back; the source reads its channels again once the window is
  gone. Checked against OpenWebif's `controllers/BQE.py`,
  `BouquetEditor.py`, `models/services.py` and the editor's page
  (`public/js/bqe.min.js`), against a fake box. Needs a real box: a backup
  and a restore on a large lamedb (time, and the upload's file opened
  without truncating), a move in a bouquet with hidden (flag 512) entries
  (the editor's positions leave them out), a renamed IPTV entry, names with
  non-ASCII letters, and whether the box's own channel list on the TV
  follows at once. An older OpenWebif and the Dreambox WebInterface have
  no `/bouqueteditor` and are told so; the WebInterface's own
  WebBouquetEditor plugin is not used.
- **AutoTimer**: built - the box's own rules read, made, changed, turned
  on and off and deleted beside dopeIPTV's series rules (Settings >
  Recording > Series recordings, each row "Recorded by the box" or
  "Recorded by dopeIPTV"), Run now and a rule's preview; "Record series…"
  on a box's programme offers the rule on the box. What the box records
  (its timers and a simulate) the app's rules leave to it and say so.
  Checked against the plugin's source (OpenPLi's and oe-alliance's) and
  OpenWebif's `controllers/AT.py`: there is no `change_status` - on/off is
  `/autotimer/change` (oe-alliance) or `/autotimer/edit`. Needs a real box:
  the edit's quoting of an IPTV entry and of non-ASCII words, a simulate's
  time on a full guide, and OpenPLi's simulate (no id: every rule).
- **The box's recordings managed**: built - rename, move to another folder,
  delete (with a confirm) from the recording's menu (`/web/movierename`,
  `/web/moviemove`, `/web/moviedelete`, folders from `/web/getlocations`).
- **A screenshot from the box**: built - OpenWebif serves it at `/grab`
  (not `/web/grab`): picture, OSD or both, with Save.
- **The box's remote control in the app** (`/web/remotecontrol`): built -
  numbers, arrows, OK, exit, menu, info, EPG, colour keys, volume, mute,
  channel up/down, TV, radio, text, audio, power (OpenWebif's key codes).

Checked against OpenWebif's source; the Dreambox WebInterface's answers
for movierename/moviemove, `/grab` and `/web/signal` are not verified, and
transcoding (the 8002 query and its units) needs a real box with an
encoder.

### Server mode: built (November 2026), to be seen with real devices

dopeIPTV as the home's server as well as its player - what Threadfin,
xTeVe and Dispatcharr are for, in the same program
(`services/home_server.py`; Settings > Home server > This computer as the
server, off by default - under Nerd up to 1.7.3, where it ran only while
Nerd was on too, and read once as it ran by the first start since
(`home_server.settle_switch`), so an upgrade starts nothing; its details -
port, tuners, sources, the door - stay under Nerd > Remote and automation >
Server for the home; never for a kids profile; `dopeiptv --server` without a
window, `dopeiptv/headless.py`).

- **Without a window**: `dopeiptv --server` (`--port N`,
  `--no-discovery`) imports no widget and nothing that draws - only
  QtCore for the settings and its event loop, plain threads for the rest; the household's
  sources, settings and guides (never a profile's own) - each served
  source's guide downloaded again once it is six hours old, one try an
  hour (`services/guide_keeper.py`; in the window, the sources other than
  the active one, whose guide the window keeps) -, the usual log; Ctrl+C / SIGTERM - and its terminal closing, SIGHUP - stop it cleanly. The page in a browser shows
  the command to start it with the computer. Run it or the window's
  server, not both: two processes cannot count each other's connections.
- **Its API for paired devices** (`services/server_api.py`, December
  2026; `docs/design/server-api.md`, built step by step from its section
  17): https on port 3676 beside the tuner, TLS alone with the server's own
  P-256 key and certificate (`core/server_identity.py`, in `server-tls/`
  beside the settings, made with `cryptography` - its one use), devices
  with a token each kept as its hash (`core/server_devices.py`), pairing by
  a code (`core/server_pair.py`; its test vectors in
  `tests/test_server_pair.py`), and `dopeiptvctl` on the server's own
  computer (`dopeiptv/ctl.py`; `dopeiptv --ctl` in the AppImage, the
  Flatpak and the frozen builds, `/usr/bin/dopeiptvctl` in the .deb). The
  window offers it too while server mode is on; `--no-api` leaves it off
  without a window. The release lock and the Flatpak's wheels carry
  `cryptography` (pinned to the newest release older than two weeks) with
  `cffi` and `pycparser` - the release build refuses a package the lock does
  not name -: regenerate them (the `uv pip compile` line in
  `packaging/requirements-release.in`, `packaging/flatpak/FLATHUB.md`'s
  recipe) whenever its pin moves. The Intel Mac takes none (no macOS x86_64
  wheel since 49.0.0: the marker in `requirements.txt`), its spec names the
  hidden imports only where the package is installed, and the API is off
  there.
- **Recordings without a window** (`services/server_recorder.py`,
  November 2026): `--server` records the household's scheduled jobs and
  series rules while no window runs - the window's presence, its jobs and
  the one recorder of each job are `core/rec_claims.py`'s (a locked file per
  job beside the settings; the list of jobs merged by both,
  `RecordingManager._merge`). Its own connection is an http(s) channel read
  into the restream's pool, so a device that tunes to it shares it; a
  channel a device watches is recorded from that buffer; it is held, never
  over the limit. The window's recordings are counted by the server through
  their claims, not its player. To be seen for real: a night of recordings
  on a NAS or a Raspberry Pi, a crash taken over, a settings folder two
  computers share over NFS or SMB (the lock may not carry: the claim's
  beat stands in), Windows' byte lock.
- **Restream** (`core/restream.py`): `/stream/<source id>/<stream id>`
  and the tuner's `/auto/v<number>` fetch a channel here, once, into a
  rewind buffer session (`core/dvr_*`), and every viewer reads its store
  from a few seconds behind live; one more than 20 s behind is dropped,
  never slowing the others. The last viewer gone, the connection stays
  10 s, at once given to another channel that needs the tuner. In the
  window the pool is the player's own: the player and a device watching
  one channel share its one connection, whoever was first (the player's
  `live_hook`, `DvrPool.adopt` / `acquire`). An HLS channel is copied
  into TS by the app's own player (`core/own_stream.py`; one connection, its).
- **Films and episodes** (`services/vod_serve.py`): `/vod/<source>/m/<id>.<ext>`
  and `/vod/<source>/e/<series>/<episode>.<ext>`, what the .strm files
  `core/strm_export.py` writes point at - under the files' own key
  (`core/strm_served.py`: one per export folder, kept as its hash; the
  playlist's token does not open them nor the key anything else; "Forget
  the .strm files' key" makes every file stop working until the next
  export), a home name in Host, no web page; only a title that key's
  export wrote (`strm-titles.json` beside the settings, `Served`: a
  guessed id is 404 before the provider is asked; the app's own record,
  told by the export itself - the folder's manifest only narrows it, and
  "Forget" leaves it) and the served
  source's lists show (the host's `catalogue_filters`); the provider's answer handed on as
  it comes, a range passed on, no video refused. Each read holds a
  connection counted with the channels (`Restreamer.hold`): in the tuners,
  refused past the limit, let go by `make_room` for the app's own viewing
  (never for a scheduled recording, `idle_only`). The export writes the
  films at once and asks the provider for one series' episodes every two
  seconds, never two requests at a time, its round noted in the folder's
  manifest so a later export - or the next start, `nerd_strm_pending` -
  carries on where it stopped.
- **One connection**: the tuners are the account's limit when it says
  (else one, or what the person sets - its hint says what it costs); a
  request beyond them gets 503 (`X-HDHomeRun-Error: 805 All Tuners In
  Use`), never a connection more. The app's own player, recordings,
  multiview cells, casts and tests come first: before one opens, the
  server lets go of its channels that leave no room
  (`ui/mw_server.py` `_server_make_room`, `RecordingManager.before_spawn`,
  mw_connections' checks). An Enigma2 box is asked before a channel that
  would cut off its recording or its TV (`core/tuners.py`).
- **HDHomeRun tuner** (`core/hdhr.py`): `discover.json`, `lineup.json`,
  `lineup_status.json`, `device.xml`, `lineup.post`, and the answer to
  libhdhomerun's discover broadcast on UDP 65001 (device id with its
  checksum, made once per install, kept out of backups and sync). The
  guide at `/xmltv.xml` carries the lineup's numbers as its channel ids
  (`services/share.lineup_guide`).
- **Who and what**: home addresses only; a token on everything - the
  tuner's in its own address (`/t/<token>/`) - but for the devices the
  person lets in without it (Plex cannot send one - the settings say so);
  the tuner and the UDP discovery answer only this computer's own networks
  and Nerd's other networks - not every private range (`home_net.LocalNetworks`:
  a VPN's other customers, carrier NAT and Tailscale's 100.64/10 get 403, and
  the log names each refused address once with the way in); the sources and
  categories chosen, never a hidden or locked one nor a channel hidden by
  hand, and none for adults unless `nerd_server_adult` is on; nothing a
  device watches enters history,
  statistics, Trakt or Simkl.

To be seen with real devices (tested against a fake provider, fake HLS
and the loopback only):

- **Plex**: that it finds the tuner by the UDP discovery and adds it
  (model HDTC-2US, no DeviceAuth), maps the XMLTV guide by the numbers,
  and how it behaves on a 503 and when it changes channel - whether it
  closes the old stream before asking for the new one at one tuner.
- **Jellyfin and Emby**: adding it as an HDHomeRun tuner (they read
  `discover.json` and `lineup.json`; `TunerCount` keeps them off the old
  TCP control protocol) and mapping the guide.
- **Channels DVR**, VLC and Kodi on the playlist, a TV's IPTV app.
- A Raspberry Pi or NAS without a desktop: the headless start with no
  libGL or X libraries installed, and systemd's stop.
- Not yet: SSDP announcing of the tuner (only the HDHomeRun UDP
  discovery; the shared folders are announced, services/server_dlna.py). Series
  rules and scheduled recordings run without the window
  (services/server_recorder.py); the Docker image is docs/DOCKER.md's.
- **Later, for watching through the server**: the desktop decides from
  the server's counts and a word on who else watches, so a device that
  joins within two seconds of that word can go unseen. The server's side
  is built (December 2026): a direct hold with `"if_room": true` is held
  only if there is room, decided under the lock that counts every
  connection (docs/design/server-api.md 9.3); a phone or a TV can ask
  it so. Left: the desktop asking it before it plays directly, in
  place of its counts and freshness rules (150-250 lines changed there,
  every question that decides at once made to wait for an answer).
  Two smaller gaps that ask closes as well, found by the check after the
  ninth round: after the person agreed to go over the limit and then
  stopped the player, the hold of a window of its own can be refused for
  the source's limit and stay untold until the next tick (up to a minute);
  and counts over a minute old with a server slower than `COUNTS_NOW_S`
  (0.4 s) to answer ask the "not known" question on a cast, a multiview
  cell or a download after a quiet spell.

### Ideas, and what came of them

What is marked built or in is in the app; the rest is not decided - each
needs a word with the maintainer first.

**Reception and the stream itself**

- **SAT>IP client**: built - see "SAT>IP servers" below. Not built: a
  channel scan for a server that offers no list (today the person gives an
  M3U).
- **Teletext and DVB subtitles**: built. Both in the subtitle menu by
  language and page ("Swedish - teletext 199"; the player has a track for
  each page), the page kept per channel
  (`teletext_pages`), the preferred subtitle language picking a teletext
  page (`core/teletext_subs.py`, `media/teletext_subs.py`). The player
  reads both itself, in every package. The viewer (Teletext…, T) decodes
  the rewind buffer in plain Python (`core/teletext.py`,
  `ui/teletext_view.py`); without the buffer it says so - never a second
  connection. Recordings keep them only as .ts: "Keep teletext and
  subtitles" leaves such a recording a .ts when MP4 is on. Checked with
  generated streams only; a real broadcast should confirm DVB subtitles,
  X/26 accents and Greek/Arabic/Hebrew pages (not drawn by the viewer).
- **TS analysis in Nerd**: in - `core/ts_analysis.py` with its window
  (`ui/ts_analysis_dialog.py`, `ui/mw_ts_analysis.py`): "Stream analysis…"
  in the player's options menu and the playing channel's menu while Nerd
  is on, linked from Nerd > Diagnostics. PIDs and the PMT (types named),
  the SDT's service, bitrate per PID, continuity errors, PCR interval and
  jitter, priorities 1 and 2 of TR 101 290 by their names - read from the
  app's own rewind buffer only (no second connection; HLS and the buffer
  turned off are said plainly). Checked against streams made in the tests;
  still to be seen on real streams: the PCR jitter against arrival (an
  estimate - its 250 ms limit is a guess at what shows as stutter), an
  MPTS from a box, and the CPU cap on a slow machine at high bitrates.
- **Recordings compared between sources**: the same programme on two
  sources side by side (picture size, bitrate, drops), and the better one
  chosen - built on failover's matching.

**More home backends**: built - VDR, DVBViewer Media Server, NextPVR and
MythTV are source kinds beside Enigma2, Tvheadend, HDHomeRun, Jellyfin,
Emby and Plex, each on `BoxClient` (`providers/vdr.py`, `dvbviewer.py`,
`nextpvr.py`, `mythtv.py`): the Add source form with their ports, their own
options on the source's page, Find on my network on their ports, the
guide as XMLTV, recordings under Movies › Recordings on the box, and
"Record on the box" from the guide (restfulapi's timers, DVBViewer's
`timeradd`, NextPVR's `recording.save`, MythTV's `AddRecordSchedule`).
Each module's docstring says what was checked against the project's
documentation and what was not; every test runs against a fake server.
Still to be seen on real servers:

- **VDR**: restfulapi's `inode` (with or without `.rec`) and streamdev
  playing a recording by it; how streamdev's `channels.m3u` writes a group;
  a timer's answer; a big channel list's guide (one question per channel).
- **DVBViewer**: the stream port and paths (`upnp/channelstream/<nr>.ts`,
  `upnp/recordings/<id>.ts` on 7522 - they differ between DMS versions,
  hence the option), the favourites answer's shape, the times as the
  server's local time, a timer's `dor`/minutes on a real DMS.
- **NextPVR**: that a stream takes any `client=`, `recording.save` with
  only these fields, `setting.list`'s padding names, NextPVR 4's fields.
- **MythTV**: `ChannelGroupID` on versions before v31 (a group then lists
  every channel), v34's API authorisation, AddRecordSchedule matching the
  guide's programme on a real backend. Live TV is not offered: MythTV gives
  it only over the Myth protocol; its channels are listed for the guide and
  recording, and say why they do not play.

**SAT>IP servers**: built - a source kind (`providers/satip.py`) for
Digital Devices' Octopus NET, Telestar's Digibit, Kathrein's EXIP,
minisatip, a Fritz!Box Cable and Tvheadend's SAT>IP server. Found by SSDP
(multicast, and sent to Nerd's other networks and to a typed address), its
description's `X_SATIPCAP` as tuners per system, channels from the
server's `X_SATIPM3U`, a Fritz!Box's three lists or an M3U the person gives
(the source's page, Connection; a Nerd preset fills a Fritz!Box Cable in),
ids from the tuning, RTSP over TCP by default with UDP or HTTP per source
(`core/rtsp.py`: the player's `rtsp-transport`, for that stream or
recording alone), no guide but the source's own XMLTV
(said plainly). Each stream counts as one of the server's tuners of its
system (`tuner_verdict`, `core/tuners.py`'s `counted`), the person may give
fewer; before a multiview cell, a cast or a recording would find none free
- or be the second when the server says no number - the window asks
(`ui/mw_connections.py`). Every test runs against fakes on the loopback
(SSDP answer, device.xml, M3U, RTSP OPTIONS). Still to be seen on a real
server:

- **Descriptions**: the paths tried when no search answers (minisatip
  `:8080/desc.xml`, Fritz!Box `:49000/satipdesc.xml`, Tvheadend
  `:9981/satip_server/desc.xml`, Octopus NET `/octoserve/octonet.xml`),
  and what each writes in `X_SATIPCAP` (a combined tuner listed under two
  systems: the source's Tuners then caps them together).
- **Lists**: the Fritz!Box's `/dvb/m3u/` lists and their `avm=1` query on a
  current FRITZ!OS; Octopus NET's and Tvheadend's `X_SATIPM3U` answers.
- **Playback**: RTSP over TCP (interleaved) on each server - the Fritz!Box
  in particular; which servers stream the same query over
  HTTP, and on which port (8875 here unless the source says; minisatip's is
  8080); a cast of a SAT>IP channel (a TV cannot play RTSP - HTTP is what a
  TV can fetch); a recording over RTSP.
- **Tuners**: whether a server shares a tuner between two streams of one
  transponder (counted as two here), and what other devices take from it
  (not known to the app - RTSP DESCRIBE on `rtsp://server/` lists the
  server's sessions on some servers and could tell it).

**Other kinds of streams** (yt-dlp's sites and radio-browser.info are in:
`core/ytdlp.py`, `ui/mw_webstreams.py`, `providers/radio_browser.py`,
`ui/mw_radio.py`)

- **yt-dlp's subtitles and chapters** (the app resolves the address itself,
  `core/ytdlp.resolve`): today the picture and its sound, no subtitles.

**On the TV, from the sofa**

- **A 10-foot mode**: in - TV mode (`ui/mw_tv.py`, `ui/tv_mode.py`), run
  with keys (a remote that acts as a keyboard), a game controller (SDL2
  through pysdl2 when it is installed - an optional `pip install pysdl2
  pysdl2-dll`, never in requirements.txt - else evdev) and LIRC (lircd's
  socket). Still open: native HDMI-CEC (libcec's cec-client, or a kernel
  CEC adapter's keymap, turns the TV remote into keys today), a channel
  list over the picture, the on-screen keyboard beyond Latin letters.
- **dopeIPTV as an HDHomeRun tuner**: built with server mode (above).
- **Android TV and Fire TV**: PyQt6 does not get there in practice; dopeIPTV
  for Android is an app of its own, in beta. The shared playlist and guide,
  the remote API and the HDHomeRun emulation let other apps on the TV use
  dopeIPTV as their source.

### For the help

Both are in the website's help in every language (`fix-vlan`,
`more-appletv`); what they rest on:

- **Devices on another part of the network (VLANs).** A search does not
  cross from one VLAN to another unless the router passes it on: an mDNS
  reflector (Avahi's reflector; "Multicast DNS" on UniFi) for Chromecasts
  and Kodi, an SSDP relay or UPnP proxy for DLNA TVs, an IGMP proxy for
  multicast TV - and the router must let traffic through between them.
  Without that: add the device by its address in the cast window, or a
  box by its address in Add source, or list the other networks under Home
  server › Other networks (VLANs). docs/USING.md's Troubleshooting has the short
  version.

- **An Apple TV from Linux or Windows.** AirPlay is macOS only (Apple's
  frameworks; tvOS 18 shut out other senders' video). Elsewhere: cast to a
  Chromecast, a DLNA TV or Kodi - or use dopeIPTV's own app on the Apple TV,
  paired with the home server, or let an IPTV app there (VLC, iPlayTV and
  the like) read dopeIPTV's shared playlist and guide, and
  Plex or Jellyfin find it as an HDHomeRun tuner (server mode).

### Every feature works with the others

A rule for everything new, and the reason for a review once a batch is in:

- **One way in.** Whatever starts a stream - a zap in the app, the phone
  remote, Home Assistant commands, Watch together, multiview, the rewind
  buffer, recordings, casting (Chromecast, DLNA, Kodi, AirPlay), failover -
  goes through the same path, so its checks (VPN guard, connection limit,
  transponder check) apply everywhere without being rebuilt per feature.
- **One count of connections and tuners**: an Xtream account's
  connections and a box's tuners and transponders in the same place,
  counting the player, each multiview cell, the rewind buffer, recordings
  and casts.
- **One way to say a problem**: an encrypted channel, a dead address or a
  limit reached reads the same in the player, recordings, multiview,
  stream health and casting.
- **A combined review after each batch**, with tests for the pairs that
  matter (box + recording + multiview, phone remote + transponder check,
  Watch together + failover, casting + the rewind buffer) - kept together
  in `tests/test_feature_pairs.py`.

## How changes are written

- Commits and comments in English; the message says what changed for the
  user and why, not only what the diff does.
- Small, focused commits on `testing`; a test with every fix that can be
  tested headless.
- A commit that fixes a reported issue ends its message with
  `Fixes #<number>` on a line of its own: GitHub links the commit on the
  issue, and closes it once the commit reaches `main` - with the release
  that ships the fix.
- A pure move of code between modules or mixins must not change
  behaviour - and tests that patch module globals must follow the code to
  its new module.
- Before deleting or renaming a committed file, search for it including
  hidden directories (`rg --hidden`, or `grep -r … . .github`): workflows
  reference files a plain search skips. `tests/test_packaging_icons.py`
  catches missing workflow paths.

## If you are an AI assistant

Read `AGENTS.md` - it is written for any assistant, not one in particular.
Run the quality gate yourself before saying something works, do not push
anything but `testing` (and `website` for the site) without the owner's
go-ahead, and never tag, publish a release, change repository settings or
post on GitHub on your own.
