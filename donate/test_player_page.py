"""/player/ (to try) and /player/tech/ (to read): render.jq page_player and
page_player_tech, site/player.json, site/player/, public/player.js.

- both are there in English and Swedish, with the same words, charts and
  headings, and every link from the first to the second lands on a heading;
- the numbers are the same on both, a bar is as long as its number says and
  every chart says where its numbers come from;
- no inline style (the site's CSP), and player.js fetches and keeps nothing;
- they promise nothing the Apple app does not do, and name another player only
  where it was measured.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")
CHART = re.compile(r"<!--pl:chart ([a-z_]+)-->")
needs_jq = pytest.mark.skipif(not shutil.which("jq"), reason="jq renders the pages")


def _read(*parts):
    with open(os.path.join(SITE, *parts), encoding="utf-8") as fh:
        return fh.read()


LANGS = set(json.loads(_read("i18n.json"))["names"])


def _data():
    return json.loads(_read("player.json"))


def _render(tmp_path, page, lang):
    words = "sv" if lang == "sv" else "en"
    codes = sorted(json.loads(_read("i18n.json"))["names"])
    files = {n: os.path.join(SITE, f) for n, f in {
        "site": "i18n.json", "helpfile": "help.json", "featfile": "features.json", "fmt": "formats.json",
        "legal": "legal.json", "en": "lang/en.json", "tr": f"lang/{lang}.json", "spots": "spots.json",
        "plfile": "player.json", "apple": "apple.json", "android": "android.json"}.items()}
    rel = tmp_path / "rel.json"
    rel.write_text('{"version": "2.1.0", "published_at": "2026-12-24T22:34:54Z", "notes": "", "assets": []}')
    files["rel"] = str(rel)
    files.update(dict.fromkeys(("dl", "tpfile", "reviews"), os.devnull))
    args = ["jq", "-n", "-j", "-f", os.path.join(SITE, "render.jq")]
    for k, v in {"page": page, "lang": lang, "year": "2026", "sums": "", "pics_v": "x", "tips": "",
                 "tip_url": "", "tip_hint": "", "blang": words}.items():
        args += ["--arg", k, v]
    for k, v in {"avail": json.dumps(codes), "asset_urls": "{}", "screenshots": "[]", "help_mtime": "0",
                 "tplangs": "[]"}.items():
        args += ["--argjson", k, v]
    for k, v in files.items():
        args += ["--slurpfile", k, v]
    for k, v in {"tpl": f"templates/{page}.html", "navtpl": "templates/nav.html",
                 "body": f"player/{words}.html"}.items():
        args += ["--rawfile", k, os.path.join(SITE, v)]
    done = subprocess.run(args, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_every_language_says_the_same_things():
    d = _data()
    assert set(d["text"]) == set(d["about"]) == LANGS
    for lang, words in d["text"].items():
        assert set(words) == set(d["text"]["en"]) and all(words.values()), lang
        assert len(d["about"][lang]) == len(d["about"]["en"]) and all(d["about"][lang]), lang
        assert "%N%" in words["d_up"], lang
    en, sv = _read("player", "en.html"), _read("player", "sv.html")
    assert CHART.findall(en) == CHART.findall(sv)
    assert set(CHART.findall(en)) == set(d["tech"]["charts"])
    heads = re.findall(r'<h2 id="([a-z]+)">', en)
    for words in (en, sv):
        assert re.findall(r'<h2 id="([a-z]+)">', words) == heads
        assert re.findall(r'<li><a href="#([a-z]+)">', words) == heads
    links = re.findall(r'href="/player/tech/(?:#([a-z]+))?"', _read("templates", "player.html"))
    assert "" in links and {x for x in links if x} <= set(heads)


def test_the_numbers_agree_and_say_where_they_come_from():
    d = _data()
    c = d["tech"]["charts"]
    assert d["dots"][:2] == [r["value"] // 100 for r in c["tests_pc"]["rows"]]
    assert d["dots"][2] == round(sum(r["value"] for r in c["tests_apple"]["rows"]) / 100)
    assert "{:,}".format(sum(d["dots"]) * 100) in d["text"]["en"]["t_h"]
    for name, x in c.items():
        for lang in ("en", "sv"):
            assert all(x[lang][k].strip() for k in ("title", "sub", "how")), name
        for r in x["rows"]:
            assert all(0 <= v <= x["max"] for v in ([r["value"]] if "value" in r else r["at"])), (name, r)


@needs_jq
@pytest.mark.parametrize("page", ["player", "player-tech"])
@pytest.mark.parametrize("lang", ["en", "sv", "ar", "de", "fa"])
def test_the_pages_as_they_are_served(tmp_path, page, lang):
    html = _render(tmp_path, page, lang)
    assert "<!--pl:" not in html and "{{" not in html
    own = page == "player" or lang in ("en", "sv")
    assert ("legal-note" in html) == (not own)
    if page == "player":
        main = html[html.index('<main id="top"'):].split(">", 1)[0]
        assert f'lang="{lang}" dir="{"rtl" if lang in ("ar", "fa") else "ltr"}"' in main
    assert html.count('rel="alternate"') == (len(LANGS) if page == "player" else 2) + 1
    doc = html[html.index("<main"):html.index("</main>")]
    assert " style=" not in doc and "<script" not in doc
    ids = re.findall(r' id="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    if page == "player":
        assert doc.count('<i class="g') == sum(_data()["dots"])
        return
    want = [r["value"] / c["max"] * 100 for n in CHART.findall(_read("player", "en.html"))
            for c in [_data()["tech"]["charts"][n]] if c["kind"] == "bars" for r in c["rows"] if r["value"]]
    got = [float(x) for x in re.findall(r'<rect x="0" y="4" width="([0-9.]+)%" height="16" rx="4"/>', doc)]
    assert got == pytest.approx([max(w, 0.8) for w in want])


def test_the_script_fetches_and_keeps_nothing():
    with open(os.path.join(ROOT, "public", "player.js"), encoding="utf-8") as fh:
        js = fh.read()
    assert not re.search(r"fetch\(|XMLHttp|sendBeacon|localStorage|sessionStorage|cookie|innerHTML|eval\(", js)


def test_they_promise_nothing_the_apple_app_does_not_do():
    said = _read("player.json") + _read("player", "en.html") + _read("player", "sv.html")
    assert not re.search(r"chromecast", said, re.I)


def test_other_players_are_named_only_where_they_were_measured():
    d = _data()
    beside = {k: d["tech"]["charts"].pop(k) for k in list(d["tech"]["charts"]) if k.startswith("beside_")}
    for lang, words in d["text"].items():
        own = {k: words.pop(k) for k in list(words) if k.startswith("m_")}
        assert "0.42.0" in own["m_fine"] and "3.0.24" in own["m_fine"], lang
    assert not re.search(r"\bmpv\b|\bvlc\b", json.dumps(d), re.I)
    for lang in ("en", "sv"):
        before, own = _read("player", f"{lang}.html").split('<h2 id="beside">')
        own, limits = own.split('<h2 id="limits">')
        assert not re.search(r"\bmpv\b|\bvlc\b", re.sub(r'<li><a href="#beside">.*', "", before), re.I)
        assert set(CHART.findall(own)) == set(beside) and "Sveriges Television AB" in own and "mpv" in limits
        for c in beside.values():
            assert "0.42.0" in c[lang]["how"] and "3.0.24" in c[lang]["how"] and "standard" in c[lang]["how"]
            assert [r[lang][0] for r in c["rows"]] == ["dopeplayer", "mpv", "VLC"]


@needs_jq
@pytest.mark.parametrize("lang", ["en", "sv", "de", "ar", "fa"])
def test_the_cards_beside_mpv_and_vlc_say_the_charts_numbers(tmp_path, lang):
    html = _render(tmp_path, "player", lang)
    part = html[html.index('id="pv-beside"'):html.index('id="pv-fast"')]
    rows = [r for n in ("uhd", "cores", "mem_hd", "mem_uhd", "start", "away") for r in _data()["tech"]["charts"]["beside_" + n]["rows"]]
    said = re.findall(r'<span class="pv-cv"><b>([^<]+)</b>', part)
    digits = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫,", "01234567890123456789..")
    assert [s.translate(digits) for s in said] == [r["en"][1] for r in rows]
    assert re.findall(r'<span class="pv-cn">([^<]+)<', part) == [r["en"][0] for r in rows]
    if lang == "sv":
        assert said == [r["sv"][1] for r in rows]
    assert 'href="/player/tech/#beside"' in part
    assert all("HLS" in _data()["text"][lang][k] for k in ("m_st_s", "m_aw_s"))


def test_the_memory_is_told_where_dopeplayer_does_not_use_least_as_well():
    for lang in ("en", "sv"):
        table = _read("player", f"{lang}.html").split("<!--pl:chart beside_mem_uhd-->")[1].split("</details>")[0]
        rows = re.findall(r"<tr><th scope=.row.>.*", table)
        assert len(rows) == 14 and sum("<td><b>" in r.split("</td>")[1] for r in rows) == 11
        assert sum("<b>" in r.split("</td>")[3] for r in rows) == 4
        assert "AV1" in table.split("</table>")[1]


def test_the_outage_over_mpeg_ts_says_how_the_others_do_with_iptv_settings():
    for lang, said in (("en", ("5.0", "7.7")), ("sv", ("5,0", "7,7"))):
        after = _read("player", f"{lang}.html").split("<!--pl:chart beside_away_ts-->")[1].split("</p>")[0]
        assert "IPTV" in after and all(n in after for n in said)


def test_the_formats_are_ticks_and_dashes():
    d = _data()
    for lang in ("en", "sv"):
        assert "<!--pl:formats-->" in _read("player", f"{lang}.html")
    for rows in d["formats"].values():
        assert len({x[0] for x in rows}) == len(rows)
        assert all(x[1] in ("p", "a", "pa", "pq") and x[2:] in ([], ["more"]) for x in rows)
    # What is not in a released player is not said to play.
    assert not re.search(r"AC-4|H\.266|VVC|Atmos|Dolby Vision", json.dumps(d["formats"]))


def test_the_front_page_leads_to_the_player():
    root = Path(__file__).resolve().parent.parent
    page = (root / "site/templates/index.html").read_text(encoding="utf-8")
    own = page.split('<section id="own"', 1)[1].split("</section>", 1)[0]
    assert 'href="/player/"' in own
    assert "style=" not in own
    english = json.loads((root / "site/lang/en.json").read_text(encoding="utf-8"))
    said = json.dumps(english)
    for key in re.findall(r"\{\{h:(own_\w+)\}\}", own):
        assert f'"{key}"' in said, key


def test_the_front_pages_numbers_are_the_measured_ones():
    """Less work and less memory than the better of the other two, and the bars as long as the measured work."""
    root = Path(__file__).resolve().parent.parent
    charts = json.loads((root / "site/player.json").read_text(encoding="utf-8"))["tech"]["charts"]
    work, memory = ({r["en"][0]: r["value"] for r in charts[c]["rows"]} for c in ("beside_cores", "beside_mem_uhd"))
    page = (root / "site/templates/index.html").read_text(encoding="utf-8")
    own = page.split('<section id="own"', 1)[1].split("</section>", 1)[0]
    widths = [float(x) for x in re.findall(r'<rect width="([\d.]+)%"', own)]
    for shown, who in zip(widths, ("dopeplayer", "VLC", "mpv"), strict=True):
        assert abs(shown - work[who] / max(work.values()) * 100) < 0.05

    def less(x):
        return round((1 - x["dopeplayer"] / min(x["mpv"], x["VLC"])) * 100)

    digits = str.maketrans("۰۱۲۳۴۵۶۷۸۹٫,", "0123456789..")
    for lang in sorted(LANGS):
        t = json.loads((root / f"site/lang/{lang}.json").read_text(encoding="utf-8"))
        said = [float(re.sub(r"[^\d.]", "", t[k].translate(digits)))
                for k in ("own_xn", "own_f2n", "own_c1", "own_c2", "own_c3")]
        assert said == [less(work), less(memory), round(work["dopeplayer"], 1), round(work["VLC"], 1),
                        round(work["mpv"], 1)], lang


def test_the_player_pages_measurements_stand_together_and_pictures_a_second_late():
    page = _read("templates", "player.html")
    at = [page.index(f'id="pv-{s}"') for s in ("plays", "how", "numbers", "beside", "fast", "cmp", "tests")]
    assert at == sorted(at)


def test_the_comparison_shows_every_case_with_its_runs():
    root = Path(__file__).resolve().parent.parent
    cases = json.loads((root / "site/player.json").read_text(encoding="utf-8"))["compare"]["cases"]
    assert len(cases) == 47
    for c in cases:
        for who in ("ours", "ffmpeg"):
            assert len(c[who]["runs"]) == (3 if c["on"] == "pc" else 5)
            assert min(c[who]["runs"]) - 1 <= c[who]["fps"] <= max(c[who]["runs"]) + 1
    # The ones FFmpeg wins are there, and the films' source, as their licence asks.
    assert any(c["ffmpeg"]["fps"] > c["ours"]["fps"] for c in cases)
    for lang in ("en", "sv"):
        words = (root / f"site/player/{lang}.html").read_text(encoding="utf-8")
        assert "Sveriges Television AB" in words and "licenses/by/4.0/" in words and "TTML" not in words


@needs_jq
@pytest.mark.parametrize("lang", ["en", "sv"])
def test_the_difference_from_ffmpeg_is_said_both_ways(tmp_path, lang):
    html = _render(tmp_path, "player", lang)
    got = re.findall(r'pv-diff is-(up|down|same)">[^<\d]*(\d*)', html)
    want = []
    for on in ("pc", "mac"):
        for view in ("all", "1", "2", "4k"):
            for c in _data()["compare"]["cases"]:
                if c["on"] == on and c["view"] == view:
                    by = round((c["ours"]["fps"] / c["ffmpeg"]["fps"] - 1) * 100)
                    want.append(("up", str(by)) if by >= 10 else ("down" if by <= -10 else "same", ""))
    assert got == want and {"up", "down"} <= {w for w, _ in got}


@needs_jq
@pytest.mark.parametrize("lang", ["en", "sv"])
def test_the_cards_count_what_each_device_plays(tmp_path, lang):
    html = _render(tmp_path, "player", lang)
    counts = [(int(a), int(b)) for a, b in re.findall(r'data-pc="(\d+)" data-ap="(\d+)"', html)]
    short = [[x for x in rows if len(x) == 2] for rows in _data()["formats"].values()]
    assert counts == [(len(f), sum(x[1] == "pa" for x in f)) for f in short]
    assert all("p" in x[1] for f in short for x in f)      # the computer plays every one shown
    assert html.count('class="not-ap"') + html.count('class="part-ap"') == sum(a - b for a, b in counts)


def test_no_gap_is_kept_for_tabs_the_page_does_not_have():
    with open(os.path.join(SITE, "templates", "player-tech.html"), encoding="utf-8") as f:
        assert "legal-tabbar" not in f.read()
    with open(os.path.join(SITE, "..", "public", "style.css"), encoding="utf-8") as f:
        css = f.read()
    rule = "main:not(:has(> .legal-tabbar)) > :is(.legal-main, .legal-top) { --tabbar-h: 0px; }"
    assert css.index(rule) > css.index("--tabbar-h: 50px")
