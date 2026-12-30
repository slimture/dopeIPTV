#!/usr/bin/env python3
"""Every page the site renders is a page the statistics count.

A page tells its view itself (nav.js's /hit, with its path), and
stats_collect.py keeps it only when the path is in its PAGES. A page added
to the site and not to PAGES is shown and never counted: the home server's
page, the Apple app's help and its FFmpeg source page were so for weeks,
and the waiting list's answers and the page for an address that is none
were never counted.

Plain Python: ``python3 donate/test_stats_pages.py`` runs them all (pytest
finds them too).
"""

from __future__ import annotations

import json
import os
import re
import sys
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import test_stats_robust as base  # noqa: E402


def _rendered_paths() -> set[str]:
    """The address of every page sync-releases.sh renders, in one language."""
    with open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8") as fh:
        script = fh.read()
    paths = {"/" + m for m in re.findall(r'"\$OUT/i18n/\$c/([a-z0-9/-]*)index\.html"', script)}
    with open(os.path.join(ROOT, "site", "legal.json"), encoding="utf-8") as fh:
        legal = json.load(fh)
    paths |= {f"/{p}/" for p in legal["pages"]}
    paths |= {legal["paths"][p] for p in legal.get("apps", [])}
    if "transparency/index.html" in script:
        paths.add("/transparency/")
    return paths


def test_every_page_the_site_renders_is_counted():
    sc, _root = base._module()
    paths = _rendered_paths()
    # The ones this test came with, so a change to how pages are rendered
    # cannot make it look at nothing.
    assert {"/", "/server/", "/android/", "/apple/", "/apple/support/", "/apple/source/", "/apple/privacy/",
            "/privacy/", "/transparency/"} <= paths
    missing = sorted(p for p in paths if p not in sc.PAGES)
    assert not missing, f"rendered but never counted: {missing}"
    # The service's own pages: the waiting list's answers, which are the
    # Apple page with the answer where the form was.
    import donate
    for path in (*donate.WAITLIST_JOIN, *donate.WAITLIST_LEAVE):
        assert path in sc.PAGES


def test_a_page_made_by_hand_is_counted_too_and_the_admin_has_a_name_for_every_page():
    """/android/privacy/ is a file of its own that no template renders: it
    went without nav.js, and so without a single view, until December 2026."""
    sc, _root = base._module()
    public = os.path.join(ROOT, "public")
    found = 0
    for here, _dirs, files in os.walk(public):
        path = "/" + os.path.relpath(here, public).replace(os.sep, "/") + "/"
        if "index.html" not in files or "/test/" in path:              # the previews are never counted
            continue
        found += 1
        with open(os.path.join(here, "index.html"), encoding="utf-8") as fh:
            assert '<script src="/nav.js' in fh.read(), f"{path} never says it was shown"
        assert path in sc.PAGES, f"{path} is not counted"
    assert found
    with open(os.path.join(HERE, "admin", "admin.js"), encoding="utf-8") as fh:
        names = fh.read().split("const PAGE_NAMES = {")[1].split("};")[0]
    missing = [p for p in sc.PAGES if f'"{p}":' not in names]
    assert not missing, f"no name on the admin page: {missing}"


def test_the_page_for_an_address_that_is_none_counts_as_one_page():
    sc, _root = base._module()
    with open(os.path.join(ROOT, "site", "templates", "404.html"), encoding="utf-8") as fh:
        tpl = fh.read()
    assert 'data-stats-page="/404/"' in tpl and "{{v:eventsjs}}" in tpl
    with open(os.path.join(ROOT, "public", "nav.js"), encoding="utf-8") as fh:
        nav = fh.read()
    assert 'getAttribute("data-stats-page") || location.pathname' in nav
    assert "/404/" in sc.PAGES
    # Whatever was typed is never a page of its own.
    assert "/nothing-here/" not in sc.PAGES


def test_a_view_of_the_new_pages_is_kept_on_the_visit():
    sc, root = base._module()
    lines = [base._view()]
    for page in ("/server/", "/apple/", "/apple/support/", "/apple/source/", "/apple/privacy/",
                 "/apple/waitlist", "/404/", "/made-up/"):
        lines.append(base._line(f"/hit?p={quote(page, safe='')}&ev=view&l=en"))
    base._write(root, "stats.log", lines)
    base._run(sc)
    visits = base._json(root, "visits", base.TODAY + ".json")
    assert len(visits) == 1
    seen = [p[1] for p in visits[0]["pages"]]
    assert seen == ["/", "/server/", "/apple/", "/apple/support/", "/apple/source/", "/apple/privacy/",
                    "/apple/waitlist", "/404/"]
    day = base._json(root, "stats.json")["days"][base.TODAY]
    assert day["views"] == 8


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
