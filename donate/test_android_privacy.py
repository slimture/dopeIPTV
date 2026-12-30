"""The Android app's privacy page (public/android/privacy/), the address
Google Play and the app's Settings open: what it promises about the site is
what the site's own code does."""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*names):
    with open(os.path.join(ROOT, *names), encoding="utf-8") as f:
        return f.read()


def _number(name, text):
    return int(re.search(rf"^{name} = (\d+)", text, re.M).group(1))


def test_its_days_are_the_services_own():
    page = _read("public", "android", "privacy", "index.html")
    assert "for 12 months, then deleted automatically" in page
    assert _number("KEEP_DAYS", _read("donate", "feedback.py")) == 365
    sync = _read("donate", "sync.py")
    assert f"in {_number('KEEP_DAYS', sync)} days is deleted by itself" in page
    assert f"never read back after {_number('UNREAD_DAYS', sync)} days" in page
    assert _number("TTL", _read("donate", "sync_pair.py")) == 600 and "at most ten minutes" in page


def test_the_sitemap_lists_it():
    assert "<loc>\\($SITE)/android/privacy/</loc>" in _read("site", "render.jq")


def test_it_is_open_to_anyone_and_holds_nothing_a_csp_stops():
    page = _read("public", "android", "privacy", "index.html")
    assert 'content="index,follow"' in page
    # Whose part of the site its visitor keeps to, and the view and the parts read counted as on every page.
    assert re.findall(r"<script[^>]*>", page) == ['<script src="/apple-way.js?v=2">', '<script src="/nav.js?v=1" defer>',
                                                   '<script src="/events.js?v=1" defer>']
    assert "<style" not in page and " style=" not in page
    for part in re.findall(r'href="#([^"]+)"', page):
        assert f'id="{part}"' in page
    assert "Solecraft AB" in page and "559601-3176" in page and "info@solecraft.se" in page
    assert "github" not in page.lower()
