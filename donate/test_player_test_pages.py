"""The player's pages to try before they go live (public/test/): a copy of the
front page with its new section, the player's page and the page behind it, in
English and Swedish. Found by their address alone; taken away when they are live."""
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLIC = os.path.join(ROOT, "public")
PAGES = [lang + page for lang in ("/test/", "/test/sv/") for page in ("", "player/", "player/tech/")]


def _page(path):
    with open(PUBLIC + path + "index.html", encoding="utf-8") as f:
        return f.read()


def test_they_ask_not_to_be_found_and_hold_nothing_a_csp_stops():
    for path in PAGES:
        page = _page(path)
        assert '<meta name="robots" content="noindex,nofollow">' in page
        assert 'rel="canonical"' not in page and 'rel="alternate"' not in page
        assert "<style" not in page and " style=" not in page
        assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", page))
        assert "events" not in " ".join(re.findall(r"<script[^>]*>", page))


def test_every_link_among_them_leads_to_one_that_is_there():
    for path in PAGES:
        page = _page(path)
        for where in re.findall(r'(?:href|src)="(/test/[^"#?]*)', page):
            there = PUBLIC + where + ("index.html" if where.endswith("/") else "")
            assert os.path.isfile(there), (path, where)
        for where, part in re.findall(r'href="(/test/[^"#]*)#([^"]+)"', page):
            assert f'id="{part}"' in _page(where), (path, where, part)
        assert 'href="/player/' not in page
        # nginx lets a browser keep css and js for a year: each has its content in its address
        for where in re.findall(r'(?:href|src)="(/[^"]*\.(?:css|js)[^"]*)"', page):
            assert re.search(r"\?v=[0-9a-f]{10}$", where), where


def test_nothing_else_on_the_site_points_there():
    out = subprocess.run(["git", "grep", "-l", '"/test/', "--", "site", "public", "sync-releases.sh"],
                         cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert all(f.startswith("public/test/") for f in out), out
