"""The site's stylesheet against the pages it styles, without a browser.

Two faults this has caught: the support band's section was renamed from
#donate to #support and three rules went on styling an id no page had (the
band lost its colours on a phone), and "Built on" (#built) was pulled up
over the edge of whatever came before it whenever the band was not there -
a negative margin meant for sitting under the band. So:

- every #id a selector names is an id some page, template or script makes;
- #built has no negative margin of its own, only right after the band.
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _read(*parts: str) -> str:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


def _css() -> str:
    return re.sub(r"/\*.*?\*/", "", _read("public", "style.css"), flags=re.S)


def _rules(css: str):
    """(selector, declarations) of every rule, inside @media too."""
    out, heads, start = [], [], 0
    for i, ch in enumerate(css):
        if ch == "{":
            heads.append(css[start:i].strip())
            start = i + 1
        elif ch == "}":
            head = heads.pop() if heads else ""
            if not head.startswith("@"):
                out.append((head, css[start:i]))
            start = i + 1
    return out


def _made_ids() -> set:
    texts = []
    for d in (("site", "templates"), ("site", "legal", "en"), ("site", "legal", "sv"), ("public",)):
        folder = os.path.join(ROOT, *d)
        for name in os.listdir(folder):
            if name.endswith((".html", ".js")):
                texts.append(_read(*d, name))
    texts.append(_read("site", "render.jq"))
    ids = set()
    for t in texts:
        ids |= set(re.findall(r'\bid=\\?"([A-Za-z][\w-]*)', t))          # id="x", id=\"x\" in jq
        ids |= set(re.findall(r'\.id\s*=\s*"([A-Za-z][\w-]*)"', t))       # el.id = "x"
        ids |= set(re.findall(r'\bid:\s*"([A-Za-z][\w-]*)"', t))
    return ids


def test_every_id_a_rule_names_is_made_somewhere():
    made = _made_ids()
    named = set()
    for sel, _ in _rules(_css()):
        named |= set(re.findall(r"#([A-Za-z][\w-]*)", sel))
    missing = sorted(named - made)
    assert not missing, f"style.css styles ids no page makes: {missing}"


def test_built_is_pulled_up_only_right_after_the_band():
    for sel, body in _rules(_css()):
        parts = [s.strip() for s in sel.split(",")]
        for s in parts:
            if not re.search(r"#built\b", s) or "#built " in s or s.endswith(("#built::after", "#built::before")):
                continue
            neg = re.search(r"margin(-top)?\s*:\s*-", body)
            if neg:
                assert "#support + #built" in s, (
                    f"'{s}' pulls #built up with a negative margin: only right after "
                    "the band (#support + #built) - without it the row lands on the edge "
                    "of the section before")


def test_nothing_on_the_page_is_blurred_as_chrome_scrolls_it():
    # A blur filter on a large box - the glows behind the pictures - was
    # drawn again by Chrome and Brave for every strip that scrolled into
    # view, and their scrolling stuttered (Safari and Firefox were smooth).
    # The glows fade at their edges instead; a blur stays only on what is
    # small (a heart's drop shadow), and the header's backdrop blur is off
    # in Chromium (nav.js marks it .cr).
    for sel, body in _rules(_css()):
        for m in re.finditer(r"(?<![-\w])filter:\s*([^;]+)", body):
            assert "blur(" not in m.group(1), (sel, m.group(1))
        if re.search(r"(?<![-\w])backdrop-filter:\s*[^;]*blur\(", body):
            off = [s for s, b in _rules(_css()) if s.startswith(".cr ") and "backdrop-filter: none" in b]
            assert any(sel.split(",")[0].strip() in s for s in off), sel
    glow = [b for s, b in _rules(_css()) if ".views::before" in s and "mask:" in b]
    assert glow and "margin: -140px" in glow[0] and "mask-composite: intersect" in glow[0]


def test_the_glows_cannot_push_the_review_sheet_outside_a_phone_screen():
    # A 390px mobile viewport grew to 509px, with Send below the screen.
    rules = _rules(_css())
    assert any(s == ".front > main" and "overflow-x: clip" in b for s, b in rules)
    for glow in (".views::before", ".srv-stage::before", ".split-pic::before"):
        assert any(glow in s and "margin-inline: -18px" in b for s, b in rules)


def test_mobile_pages_start_at_device_width_and_allow_pinch_zoom():
    for name in os.listdir(os.path.join(ROOT, "site", "templates")):
        if not name.endswith(".html"):
            continue
        page = _read("site", "templates", name)
        if "<head>" not in page:
            continue
        tags = re.findall(r'<meta name="viewport" content="([^"]+)"', page)
        assert len(tags) == 1, name
        settings = {s.strip() for s in tags[0].split(",")}
        assert {"width=device-width", "initial-scale=1", "minimum-scale=1"} <= settings, name
        assert not any(s.startswith(("maximum-scale", "user-scalable")) for s in settings), name


def test_translated_links_can_wrap_in_narrow_columns_and_open_menus():
    # Long German footer links on landscape phones and Greek menu items
    # on a 320px phone used to need horizontal scrolling.
    rules = _rules(_css())
    assert any(s == "footer .foot-col" and "overflow-wrap: anywhere" in b for s, b in rules)
    assert any(s == ".navmenu-item" and "white-space: normal" in b and "overflow-wrap: anywhere" in b
               for s, b in rules)


def _rgb(colour: str) -> tuple:
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def _over(top: tuple, share: float, under: tuple) -> tuple:
    return tuple(a * share + b * (1 - share) for a, b in zip(top, under))


def _contrast(a: tuple, b: tuple) -> float:
    def lum(c: tuple) -> float:
        r, g, b_ = (v / 255 / 12.92 if v / 255 <= .04045 else ((v / 255 + .055) / 1.055) ** 2.4 for v in c)
        return .2126 * r + .7152 * g + .0722 * b_
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def test_small_text_reads_in_both_themes():
    # 4.5:1 (WCAG AA). The light theme's faint text was 4.2 on a card, the
    # accent on its own wash - the page you are on, in the header - 4.35,
    # and the size on the Download button 3.3.
    css = _css()
    themes = [dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-f]{6})\b", m)) for m in re.findall(
        r':root(?:\[data-theme="\w+"\])?\s*\{([^}]*--faint[^}]*)\}', css)]
    assert len(themes) == 4
    for t in themes:
        c = {k: _rgb(v) for k, v in t.items()}
        for text in ("--text", "--muted", "--faint", "--accent"):
            for under in ("--bg", "--surface"):
                assert _contrast(c[text], c[under]) >= 4.5, (text, t[text], t[under])
        assert _contrast(c["--accent"], _over(c["--accent"], .14, c["--bg"])) >= 4.5, t["--accent"]
    rules = dict(_rules(css))
    assert "opacity" not in rules[".dlx-big small"]
    assert "var(--muted)" in rules[".wl-row input::placeholder"]
    # Audit us: the verdict in green, and its violet button's white words.
    ok, proof = (_rgb(re.search(rf"{v}: (#[0-9a-f]{{6}})", css).group(1)) for v in ("--ok", "--proof"))
    light = next(t for t in themes if t["--bg"] == "#fbfbfd")
    share = int(re.search(r"var\(--ok\) (\d+)%, var\(--text\)", rules[".legal .tp-verdict.is-good"]).group(1)) / 100
    assert _contrast(_over(ok, share, _rgb(light["--text"])), _rgb(light["--bg"])) >= 4.5
    # The chosen chip in the feedback window, and LIVE on what the app is built from.
    share = int(re.search(r"color: color-mix\(in srgb, var\(--accent\) (\d+)%, var\(--text\)", rules[".dn-chip.is-on"]).group(1)) / 100
    accent = _rgb(light["--accent"])
    assert _contrast(_over(accent, share, _rgb(light["--text"])), (211, 224, 240)) >= 4.5
    share = int(re.search(r"color: color-mix\(in srgb, var\(--live\) (\d+)%, var\(--text\)", next(b for s, b in _rules(css) if s == ".built-live")).group(1)) / 100
    assert _contrast(_over(_rgb("#ff3b30"), share, _rgb(light["--text"])), (242, 242, 245)) >= 4.5
    assert "var(--muted)" in rules[".built-body .credit h3"]
    share = int(re.search(r"var\(--proof\) (\d+)%, #000", rules[".legal .tp-ai .tp-copy-row .tp-copy"]).group(1)) / 100
    assert _contrast((255, 255, 255), _over(proof, share, (0, 0, 0))) >= 4.5


def test_the_keyboard_never_ends_up_behind_a_menu_or_a_closed_picture():
    # Escape in the header's menu or language picker left the keyboard at
    # the top of the page, and Tab went on under the veil; the enlarged
    # picture's Close button was a stop on the way with nothing to see, and
    # the picture opened for a mouse alone.
    nav = _read("public", "nav.js")
    part = nav[nav.index("/* Header disclosures:"):nav.index("/* Around the tip dialog")]
    assert 'if (d.contains(document.activeElement)) { d.querySelector("summary").focus(); }' in part
    assert 'd.addEventListener("focusout"' in part
    rules = dict(_rules(_css()))
    assert "visibility: hidden" in rules[".lb-overlay"] and "visibility: visible" in rules[".lb-overlay.open"]
    app = _read("public", "app.js")
    part = app[app.index("/* The front page's pictures"):app.index("/* The header's disclosures")]
    assert 'frame.setAttribute("role", "button")' in part and "frame.tabIndex = 0" in part
    assert 'e.key === "Enter"' in part and "from.focus(" in part
    # Every picture enlarged is named by what it shows.
    assert 'overlay.setAttribute("aria-label", big.alt)' in part
    assert 'dlg.setAttribute("aria-label", img.alt)' in nav


def test_the_links_to_a_dialog_lead_somewhere_without_script():
    # "#feedback" and "#review" are no place on any page: without nav.js
    # the links did nothing at all.
    for made in (_read("site", "render.jq"), _read("site", "templates", "help.html")):
        for href in re.findall(r'<a [^>]*?href=\\?"([^"\\]*)\\?" data-(?:feedback|review)', made):
            assert href == "/about/#contact"
    assert '["/about/#contact", t("foot_feedback"), " data-feedback"]' in _read("site", "render.jq")
    assert '<h2 id="contact">' in _read("site", "legal", "en", "about.html")
    assert '["a[data-feedback]", "#feedback"], ["a[data-review]", "#review"]' in _read("public", "nav.js")


def test_audit_us_numbers_of_two_digits_stand_on_one_line():
    # 10, 11 and 12 were broken in two, one digit over the other.
    num = next(b for s, b in _rules(_css()) if s == ".legal .tp-part > h2::before" and "counter(tp-part)" in b)
    assert "white-space: nowrap" in num


def test_a_tablets_footer_gives_its_links_the_width_a_long_word_needs():
    # German's Nutzungsbedingungen was cut in two at 768px.
    css = _css()
    part = css[css.index("@media (min-width: 721px) and (max-width: 960px)"):]
    assert re.match(r"[^{]*\{\s*footer \.foot-top \{ grid-template-columns: minmax\(0, 1fr\) minmax\(0, 3fr\)", part)
