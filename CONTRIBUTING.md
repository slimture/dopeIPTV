# Contributing to dopeIPTV

Thanks for wanting to help! dopeIPTV is a desktop IPTV player written in
Python (PyQt6), with a player of its own in Rust (`player/`). **Linux is the primary target** — macOS and Windows
are supported best-effort, and platform-specific changes must never affect
the Linux experience.

## Getting started

```bash
git clone https://github.com/slimture/dopeIPTV
cd dopeIPTV
python3 -m pip install -r requirements.txt
(cd player && cargo build --release --lib --no-default-features)   # Rust 1.98, https://rustup.rs
python3 dopeiptv.py
```

No provider account handy? The first-run welcome offers free demo
channels, enough to exercise most of the UI.

Read `docs/ARCHITECTURE.md` for the module map and the one-way import rule
(`ui/` may use everything below it, `services/` builds on `providers/` and
`core/`, `media/` and `providers/` use `core/`, and `core/` depends on
nothing above it),
`docs/DEVELOPER_NOTES.md` for subsystem specifics, and `AGENTS.md` for the
conventions in one page (it is written for AI assistants, but it is the
quickest map for people too). Taking the project over, or cutting a
release? `docs/MAINTAINING.md` has the whole runbook.

Two keys make a source checkout behave like a release build, and both are
optional: `DOPEIPTV_TMDB_KEY` (a free TMDB API key - without it, posters
and Popular right now on Movies and Series need a key of the user's own in
Settings → Posters & info) and `DOPEIPTV_OPENSUBTITLES_KEY`.

## Before you open a pull request

Run the same quality gate as CI - the first three are what CI runs, the
last is the check every release build makes - all four must pass:

```bash
ruff check dopeiptv tests              # lint (pyflakes, bugbear, comprehensions)
mypy                                   # types (scoped via pyproject.toml)
QT_QPA_PLATFORM=offscreen pytest -q    # full suite, headless
python3 dopeiptv.py --self-check       # the player loads and reads what it must
```

## Ground rules

- **Never regress video playback.** The player (`player/`) and the path from
  it to the window (`dopeiptv/media/`) are the heart of the app; a change
  that touches them is agreed with the maintainer first and needs a clear
  explanation of why it is safe. When in doubt, don't touch the render path.
  A change in `player/` passes the player's own tests too
  (`player/prova.sh`, which needs ffmpeg to make its clips).
- **Every user-visible string goes through `tr()`.** Add the English source
  to `_STRINGS` in `dopeiptv/i18n.py` (English is the only language inline);
  each of the other 26 languages lives in its own `dopeiptv/locale/<code>.json`
  file. Add a new key to every `locale/*.json` in the same pull request -
  CI fails when a language is missing a key, and tests enforce placeholder
  consistency across languages; machine translation for the non-English
  entries is acceptable.
  Right-to-left languages (`ar`, `fa`, `he`, `ur`) are listed in
  `RTL_LANGUAGES` so the UI mirrors its layout. `python tools/i18n_status.py`
  reports every language's health; see
  [`docs/TRANSLATING.md`](docs/TRANSLATING.md) for the full translator
  workflow (native-speaker corrections are especially welcome).
- **Icons are drawn in code** (QPainter vector art), never emoji glyphs —
  emoji render differently (or invisibly) per platform.
- **Platform-specific code** lives behind `sys.platform` checks or in
  `core/platform_macos.py` / `core/platform_windows.py`, and must be a
  no-op everywhere else.
- **What it will not do** - no channels, no breaking of encryption, no
  plugins inside the app, no server on the internet, no tracking - is
  README's "What dopeIPTV will not do"; a pull request towards any of them
  is closed with a link there.
- **Persisted data is untrusted.** Anything read back from QSettings/JSON
  must survive corrupt or hand-edited input (see `tests/test_robustness.py`
  for the pattern).

## Pull requests

- Target the `testing` branch: changes are tried there first, and a release
  takes `testing` to `main`. Keep PRs small and focused — one fix or feature
  per PR beats a grab-bag.
- Describe **how you tested it** (real provider, demo mode, OS).
- UI changes: include a screenshot, and check both a dark and the
  OLED pure-black theme.
- New behavior should come with a test where the logic is testable headless.

## Reporting bugs

Use the issue templates. Logs help enormously:

```bash
DOPEIPTV_LOG=debug DOPEIPTV_LOG_FILE=/tmp/dope.log python3 dopeiptv.py
```

Include the app version, operating system and steps to reproduce the bug.
Share only relevant log lines. Review them first and remove personal titles,
paths, addresses, logins and codes, even with automatic masking. Never post
a backup or pairing code.

A security problem is never an issue: report it privately as
[`SECURITY.md`](SECURITY.md) says. What the app protects, and from whom,
is [`docs/SECURITY.md`](docs/SECURITY.md).
