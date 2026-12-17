# dopeIPTV · Mellan

This is the selected Swedish design prototype on top of the website branch.
It lives outside the public directory. Building it writes one ignored HTML file.
It does not deploy anything, update releases or run a server.

## Open it

From the repository root with Node.js 20 or newer, run

```sh
node prototype/mellan/build.cjs
open prototype/mellan/index.html
```

On Linux use `xdg-open` in place of `open`. On Windows open the file in a browser.
The preview has no npm dependencies. Rebuild and reload after each change.
Screenshots, Inter, icons, search data, styles and scripts are embedded in
the generated file. Links to the real site and GitHub open separately.

## Edit it

| File | What to change |
| --- | --- |
| [template.html](template.html) | Visible Swedish text, section order, product gallery, menus and calls to action |
| [styles.css](styles.css) | Theme, responsive rules and per-section styling. Home page overrides start at the “Home page” comment |
| [app.js](app.js) | Navigation, image viewer, platform detection, feature filter and help search |
| [pictures.json](pictures.json) | Map of screenshot keys to repository files, relative to this directory |
| [icons.json](icons.json) | Inline SVG paths used by the template and feature list |
| [build.cjs](build.cjs) | Assemble the standalone preview from the template, assets and website data |
| [test.cjs](test.cjs) | Offline browser checks |

In the template, `{{icon:music:19}}` expands to an icon. Use matching
`data-view` and `data-photo` keys for the image switchers. The four PNGs
in [screenshots](screenshots) come from the desktop README mockup.
The build reuses the site's existing WebP images, font and favicon.
Keep the whole branch checked out. This directory alone omits shared assets.

## Design decisions

- Keep the existing product and OS wording, make the visitor's own TV service
  and desktop demo clear, and keep **Ge dricks** visible on mobile and desktop.
- Keep a complete first view with real screenshots. Change pictures on request.
  Show the home server and music player while scrolling, without extra eyebrow labels.
- Group live TV, movies and TV mode below music. Open details, the full feature
  list and help on demand. Keep a second tip action by the footer.
- Search help for “server”. Show the most relevant six questions first,
  retain access to all results, and open only the requested answer.
- The prototype reads [feature groups](../../site/features.json),
  [help groups](../../site/help.json), [language names](../../site/i18n.json)
  and [Swedish copy](../../site/lang/sv.json). Edit prototype-only wording
  in this directory to avoid changing published translations.

## Before integrating with the website

The hash routes and self-contained HTML serve the review workflow.
The file is marked noindex. Do not copy it into public or enable inline
scripts in the site's content security policy.

1. Port the chosen markup into [the existing templates](../../site/templates/)
   and [renderer](../../site/render.jq). Move new copy to translation keys.
   Keep the real localized URLs, HTML headings, metadata, canonical links,
   hreflang, JSON-LD and existing anchors. Language links in the prototype
   open the published site.
2. Scope the styles and adapt the interactive behavior to the existing external
   scripts in [public](../../public/). Preserve the light theme, RTL layouts,
   keyboard access, responsive image variants and reduced motion.
3. Keep the existing download paths, release checks, counters and optional
   donation controls. Preview platform cards delegate to the live download
   section and Docker guide. Review the current Apple beta status and platform
   requirements before publishing any copy.
4. Keep help anchors, feature links and the full text in the rendered pages
   even when the interactive search limits the visible results.
   The separate legal, donation and server pages remain on the existing site.
5. Check the [website instructions](../../README.md) and run the website suite
   after integration. The app README and release branches have separate workflows.

## Test

With Playwright and its Chromium browser available, run
`node prototype/mellan/test.cjs`. Set `CHROMIUM` to an installed executable
to use a system browser. For example, on Linux with npm available

```sh
deps=$(mktemp -d)
npm install --prefix "$deps" --no-save playwright@1.62.1
NODE_PATH="$deps/node_modules" CHROMIUM=/usr/bin/chromium node prototype/mellan/test.cjs
```

The test builds the page, serves it from memory, blocks external requests
and exercises six widths. Counts of 86 features and 151 questions are
regression checks for the reviewed snapshot. Update them when the source
catalogs intentionally change. Mobile widths use a simulated iPhone user
agent in Chromium. Real Safari and device testing remain separate.
