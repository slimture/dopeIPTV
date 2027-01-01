# Screenshots

The README's top picture, and the app catalogs' pictures through the
AppStream metadata
(`packaging/io.github.slimture.dopeIPTV.metainfo.xml`). Keep the file names:
the metainfo of every release already out points at them on `main`.

| File | What it shows | Where it comes from |
|---|---|---|
| `hero.png`, `hero-phone.png` | The README's top picture, and the one a phone gets in its place | 2000×1280 and 1200×1410 |
| `live.png` | The TV place: the channel list with what is on, a channel playing, its programmes later today | `hero-1` |
| `movies.png` | The Movies place: posters, Continue, a film picked with its story and cast | `movies` |
| `tv-mode.png` | TV mode, with the phone remote beside it | `feat-tv` |
| `music.png` | Music: an album, and the song playing | `feat-music` |
| `multiview.png` | Multiview: four live channels at once | `feat-mv` |
| `epg-grid.png` | The guide following a category | `feat-c3` |
| `player.png` | A live channel rewound, the timeshift timeline over it | `feat-c1` |
| `themes.png` | Settings → Appearance: the themes, the accent colours and the app icons | see below |
| `download.png` | A "Download at dopeiptv.org" button, not in the README now | drawn, see below |

The pictures named after a scene are the website's English pictures, made by
`tools/site_screenshots.py` (see `docs/MAINTAINING.md`) from this release's
own window, driven the way a person would use it - everything it shows is
made up, nothing of a provider's or a user's:

```bash
xvfb-run -a -s "-screen 0 2560x1600x24" python tools/site_screenshots.py OUT en \
    --only hero-1,movies,feat-tv,feat-music,feat-mv,feat-c3,feat-c1
```

then each saved from WebP as a 1600×1000 PNG under the name above (`hero-1`
and `movies` scaled down from 2560×1600).

`themes.png` is taken offscreen the way `tools/help_screenshots.py` takes the
help's pictures of the settings (a throwaway settings store, the demo source,
the default theme and accent, English): the Settings window at 1040×720 with
`QT_SCALE_FACTOR=2`, so 2080×1440, on Appearance with the accent colours'
row in sight, saved as PNG.

`download.png` is a drawing, 600×104 (300×52 at twice the pixels): a
rounded rectangle (radius 14) in the default accent `#4C8DFF`, a download
arrow and "Download at **dopeiptv.org**" in white Inter (Medium, then
SemiBold for the address, 19 px).

Keep each PNG under about 600 KB; GitHub shows them at about half their
width, sharp on any screen.
