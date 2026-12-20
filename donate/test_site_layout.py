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
