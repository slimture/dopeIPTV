"""TV mode and the phone as its remote right under the front page's top
(templates/index.html #tvmode, render.jq tvm_pic, the tvm_* words): what
most people want of an IPTV player comes first - TV mode, then the
player's features, then the home server; music last before the download.
Its picture the app's own, TV mode with the phone remote beside it, in
the reader's language; its link to the help's own item; every language
says it, and the TV- words never break at their hyphen."""
import json
import os
import re

import pytest

import test_front_server as front_server

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")

pytestmark = front_server.pytestmark

KEYS = ["tvm_h", "tvm_p", "tvm_remote", "tvm_phone", "tvm_sofa", "tvm_link"]

release = front_server.release


def _words(code):
    with open(os.path.join(SITE, "lang", f"{code}.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _section(page, sid):
    return re.search(rf'<section id="{sid}"[^>]*>(.*?)</section>', page, re.S).group(1)


def test_every_language_has_the_words():
    codes = front_server._codes()
    assert len(codes) == 27
    for code in codes:
        w = _words(code)
        for k in KEYS:
            assert str(w.get(k) or "").strip(), (code, k)
            assert "<" not in w[k] and "&" not in w[k], (code, k)
            assert not re.search(r"(?<!\w)(TV|Tv|tv|ТВ|QR)-\w", w[k]), (code, k)
        # never the same opening as the features' heading right after it
        assert w["tvm_h"].split()[0] != w["feat_h2"].split()[0], code


def test_the_order_of_the_front_page(release):
    page = front_server._front(release, "en")
    sections = re.findall(r'<section(?: id="([^"]+)")?(?: class="([^"]+)")?', page)
    order = [i or c for i, c in sections]
    assert order[:5] == ["hero", "tvmode", "features", "own", "server"], order
    assert order.index("server") < order.index("music") < order.index("download"), order
    assert page.index('id="apple"') < page.index('id="music"')


@pytest.mark.parametrize("lang", ["en", "sv", "ar", "ja"])
def test_its_words_picture_and_link(release, lang):
    page = front_server._front(release, lang)
    sec = _section(page, "tvmode")
    w = _words(lang)
    for k in KEYS:
        assert front_server._plain(w[k]) in sec, (lang, k)
    assert f"<h2>{front_server._plain(w['tvm_h'])}</h2>" in sec
    # the app's own picture of TV mode, with words for a screen reader
    img = re.search(r"<img\b[^>]*>", sec).group(0)
    assert "/screenshots/en/feat-tv.webp" in img and 'alt="' in img
    assert 'loading="lazy"' in img
    # its icons are decoration: the words beside them say it all
    for svg in re.findall(r"<svg[^>]*>", sec):
        assert 'aria-hidden="true"' in svg
    links = re.findall(r'<a [^>]*href="([^"]+)"', sec)
    assert links == ["/help/#watch-tvmode"]


def test_the_help_has_the_item_it_links_to():
    with open(os.path.join(SITE, "help.json"), encoding="utf-8") as fh:
        assert '"watch-tvmode"' in fh.read()


def test_the_features_show_recording_in_its_place(release):
    page = front_server._front(release, "en")
    feats = _section(page, "features")
    hrefs = re.findall(r'<a class="tile" href="([^"]+)"', feats)
    assert hrefs == ["/features/#f-rewind", "/features/#f-mv", "/features/#f-rec"]
    with open(os.path.join(SITE, "features.json"), encoding="utf-8") as fh:
        keys = json.load(fh)
    flat = json.dumps(keys)
    assert '"rec"' in flat and '"mv"' in flat and '"rewind"' in flat


def test_every_language_has_its_picture_and_where_it_shows_tv_mode():
    with open(os.path.join(SITE, "spots.json"), encoding="utf-8") as fh:
        spots = json.load(fh)
    for code in front_server._codes():
        for name in ("feat-tv.webp", "feat-tv-960.webp"):
            assert os.path.isfile(os.path.join(ROOT, "public", "screenshots", code, name)), (code, name)
        spot = spots[code]["tv"]
        assert all(0 <= spot[k] <= 1 for k in ("x", "y", "w", "h")), code


def test_the_big_headings_end_as_sentences():
    """The front page's section headings are sentences, each ended with its
    language's own full stop (none in Thai) - TV mode's and the Apple
    section's as the home server's and the downloads' are."""
    for code in front_server._codes():
        w = front_server._words(code)
        srv = w["srv_h2"].rstrip()
        stop = srv[-1] if srv[-1] in ".。।۔" else ""
        for k in ("tvm_h", "apple_sec_h", "android_sec_h", "feat_h2", "dl_h2"):
            assert w[k].endswith(stop) if stop else w[k][-1] not in ".。।۔", (code, k, w[k])


def test_the_sections_beside_a_picture_change_sides_down_the_page():
    # The top has its picture last, TV mode under it first; the Apple app's words are first, the Android app's second, the music's
    # first again: two in a row on one side looked like a mistake.
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "site", "templates", "index.html")
    with open(here, encoding="utf-8") as fh:
        tpl = fh.read()
    music = tpl.split('id="music"', 1)[1].split("</section>", 1)[0]
    assert "split-flip" in music and music.index("split-text") < music.index("{{b:music_pic}}")
    tvmode = tpl.split('id="tvmode"', 1)[1].split("</section>", 1)[0]
    assert "split-flip" not in tvmode and tvmode.index("{{b:tvm_pic}}") < tvmode.index("split-text")
