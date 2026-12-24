"""The pages the app serves - the phone remote, the home server's page and the
browser player - for a keyboard and a screen reader: every field has a name,
what ticks is not read out, a list drawn again keeps the keyboard, and a
sheet, a menu or a list left hands it back.

The script's own functions run in node over a small page of plain objects;
no browser is needed."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from html.parser import HTMLParser

import pytest

from dopeiptv.core import phone_page, server_page, web_page

_VOID = {"meta", "link", "input", "img", "br", "path", "rect", "circle"}


class _Tree(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.open: list[tuple[str, dict]] = []
        #: Every element: its tag, its attributes and what it stands in.
        self.all: list[tuple[str, dict, list]] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.all.append((tag, a, list(self.open)))
        if tag not in _VOID:
            self.open.append((tag, a))

    def handle_startendtag(self, tag, attrs):
        self.all.append((tag, dict(attrs), list(self.open)))

    def handle_endtag(self, tag):
        while self.open and self.open.pop()[0] != tag:
            pass

    def ids(self) -> set[str]:
        return {a["id"] for _t, a, _in in self.all if "id" in a}


PAGES = {"phone": phone_page, "server": server_page, "web": web_page}


def _page(name: str) -> tuple[_Tree, str]:
    module = PAGES[name]
    raw = module.render({}, {}, {k: k for k in module.WORDS})[0].decode("utf-8")
    script = re.search(r"<script>(.*?)</script>", raw, re.S)
    assert script is not None
    return _Tree(raw.replace(script.group(1), "")), script.group(1)


@pytest.mark.parametrize("name", PAGES)
def test_every_field_has_a_name(name):
    tree, script = _page(name)
    labels = {a.get("for") for t, a, _in in tree.all if t == "label"}
    said = set(re.findall(r'\$\("(\w+)"\)\.setAttribute\("aria-label"', script))
    said |= set(re.findall(r'\b(\w+)\.setAttribute\("aria-label"', script))
    for tag, a, _in in tree.all:
        if tag not in ("input", "select") or (tag == "select" and "hidden" in a and "iptvWhere pairScope".count(a["id"])):
            continue                        # the two a row of buttons stands for
        by = a.get("aria-labelledby")
        assert (by in tree.ids()) if by else a["id"] in labels | said, a["id"]
        for of in (a.get("aria-describedby") or "").split():
            assert of in tree.ids()


def test_nothing_that_ticks_is_read_out():
    tree, _script = _page("phone")
    for _tag, a, inside in tree.all:
        if a.get("id") in ("nowStart", "nowEnd", "nowBar", "liveBtn", "recLive", "sleepLive", "recText"):
            assert not [x for _t, x in inside if x.get("aria-live")], a["id"]
    live = {a["id"] for _t, a, _in in tree.all if a.get("aria-live") and "id" in a}
    assert "nowTitle" in live, "a change of channel is"


# -- the scripts --------------------------------------------------------------------------

_DOM = r"""
const document = {activeElement: null, documentElement: {dir: "ltr"}};
class El {
  constructor(tag, id) { this.tag = tag; this.id = id || ""; this.children = []; this.attrs = {}; this.dataset = {};
    this.on = {}; this.parent = null; this.own = ""; this.classList = {add() {}, toggle() {}}; }
  get isConnected() { let x = this; while (x.parent) x = x.parent; return x === body; }
  get hidden() { return "hidden" in this.attrs; }
  set hidden(v) { this.toggleAttribute("hidden", v); }
  getClientRects() { let x = this; while (x) { if (x.hidden) return []; x = x.parent; } return this.isConnected ? [1] : []; }
  get textContent() { return this.own + this.children.map((c) => c.textContent).join(""); }
  set textContent(t) { for (const c of this.children) c.parent = null; this.children = []; this.own = t; lost(); }
  append(...els) { for (const e of els) { e.parent = this; this.children.push(e); } }
  appendChild(e) { this.append(e); return e; }
  contains(e) { while (e) { if (e === this) return true; e = e.parent; } return false; }
  get firstElementChild() { return this.children[0] || null; }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  hasAttribute(k) { return k in this.attrs; }
  toggleAttribute(k, v) { if (v) this.attrs[k] = ""; else delete this.attrs[k]; lost(); }
  addEventListener(k, fn) { this.on[k] = fn; }
  click() { this.on.click({target: this}); }
  focus() { if (this.getClientRects().length) document.activeElement = this; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  querySelectorAll(sel) { return this.all().filter((e) => e.tag === sel); }
  querySelector(sel) { return this.all().find((e) => e.tag === sel
    || sel === '[aria-checked="true"]' && e.attrs["aria-checked"] === "true") || null; }
}
// As a browser does it: what is taken away or hidden loses the keyboard.
function lost() { const a = document.activeElement; if (a && a !== body && !a.getClientRects().length) document.activeElement = body; }
const body = new El("body"); document.body = body; document.activeElement = body;
document.createElement = (t) => new El(t);
const known = {};
const $ = (id) => { if (!known[id]) { known[id] = new El("div", id); body.append(known[id]); } return known[id]; };
const make = (tag, into) => { const e = new El(tag); into.append(e); return e; };
const eq = (a, b, why) => { if (a !== b) throw new Error(why); };
"""


def _function(script: str, name: str) -> str:
    found = re.search(rf"^(async )?function {name}\(.*?^}}$|^function {name}\(.*}}$", script, re.S | re.M)
    assert found is not None, name
    return found.group(0)


def _run(tmp_path, script: str, names: list[str], before: str, test: str) -> None:
    node = shutil.which("node") or ("/opt/node22/bin/node" if os.path.exists("/opt/node22/bin/node") else None)
    if node is None:
        pytest.skip("no node here")
    file = tmp_path / "page.js"
    file.write_text(_DOM + before + "\n".join(_function(script, n) for n in names) + "\n"
                    + "(async () => {" + test + "})().catch((e) => { console.error(e.message); process.exit(1); });",
                    encoding="utf-8")
    out = subprocess.run([node, str(file)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr


def _words(name: str) -> str:
    return "const W = " + json.dumps({k: k for k in PAGES[name].WORDS}) + ";\n"


def test_the_devices_that_ask_are_not_drawn_again_under_the_keyboard(tmp_path):
    _tree, script = _page("server")
    _run(tmp_path, script, ["el", "fill", "showAsking"],
         _words("server") + 'const icon = () => new El("svg"); let askingKey = "";\n', """
      const plex = [{address: "10.0.0.9", player: "Plex"}];
      showAsking(plex);
      const yes = $("askingBox").querySelectorAll("button")[1];
      yes.focus();
      showAsking(JSON.parse(JSON.stringify(plex)));
      eq(document.activeElement, yes, "the next look took the keyboard");
      showAsking([]);
      eq($("askingBox").querySelectorAll("button").length, 0, "gone once answered");
    """)


def test_the_arrows_go_through_a_row_of_choices(tmp_path):
    _tree, script = _page("server")
    _run(tmp_path, script, ["segKeys"], "", """
      const seg = $("seg"), picked = [], b = [0, 1, 2].map((i) => {
        const x = make("button", seg); x.addEventListener("click", () => picked.push(i)); return x; });
      segKeys(seg); b[0].focus();
      const key = (k) => seg.on.keydown({key: k, target: document.activeElement, preventDefault() {}});
      key("ArrowRight"); eq(document.activeElement, b[1], "right");
      key("ArrowUp"); key("ArrowUp"); eq(document.activeElement, b[2], "round");
      eq(picked.join(), "1,0,2", "each is chosen as it is come to");
    """)


def test_a_sheet_takes_the_keyboard_and_hands_it_back(tmp_path):
    _tree, script = _page("phone")
    _run(tmp_path, script, ["hide", "focusOn", "under", "openSheet", "closeSheet"],
         "let sheet = null, skipPop = false, sheetFrom = null;\n"
         "const history = {pushState() {}, back() {}};\n", """
      const from = make("button", $("app")); $("dock"); from.focus();
      openSheet("sleep", "Sleep");
      eq(document.activeElement, $("sheet"), "in the sheet");
      eq($("app").inert && $("dock").inert, true, "the page under it takes no key");
      openSheet("rec", "Record");
      closeSheet();
      eq(document.activeElement, from, "back where it was opened");
      eq($("app").inert || $("dock").inert, false, "the page takes keys again");
    """)


def test_the_phones_profiles_open_and_close_by_keyboard(tmp_path):
    _tree, script = _page("phone")
    _run(tmp_path, script, ["hide", "focusOn", "profileMenu", "profileKeys"],
         _words("phone") + """const avatar = () => {}; let profileId = "b";
      const profiles = [{id: "a", name: "Anna"}, {id: "b", name: "Bo"}, {id: "c", name: "Cy"}];\n""", """
      hide($("pmenu"), true);
      profileMenu();
      const at = () => document.activeElement.dataset.id;
      const key = (k) => profileKeys({key: k, preventDefault() {}});
      eq(at(), "b", "on who is watching");
      key("ArrowDown"); eq(at(), "c", "down"); key("ArrowDown"); eq(at(), "a", "round");
      key("Escape");
      eq($("pmenu").hidden, true, "closed"); eq(document.activeElement, $("pchip"), "back on the chip");
    """)


@pytest.mark.parametrize("name", ["phone", "web"])
def test_buttons_drawn_again_keep_the_keyboard(tmp_path, name):
    _tree, script = _page(name)
    names = ["focusOn", "keepFocus"] if name == "phone" else ["keepFocus"]
    _run(tmp_path, script, names, "", """
      const box = $("chips"), draw = () => { box.textContent = ""; for (let i = 0; i < 3; i++) make("button", box); };
      draw(); box.children[1].focus(); keepFocus(box, draw);
      eq(document.activeElement, box.children[1], "the same one");
      $("filter").focus(); keepFocus(box, draw);
      eq(document.activeElement, $("filter"), "never taken from elsewhere");
    """)
    calls = {"phone": ["drawFolders", "drawSeasons"], "web": ['$("seasons")', '$("chips")']}[name]
    if name == "phone":
        for draw in calls:
            assert re.search(rf"keepFocus\([^\n]*{draw}", script)
            assert not re.search(rf"^\s*{draw}\(\); (draw|render)", script, re.M)
    else:
        for fn in ("fileChips", "drawSeason"):
            assert "keepFocus(box" in _function(script, fn)


def test_the_browser_players_menu_and_lists_hand_the_keyboard_back(tmp_path):
    _tree, script = _page("web")
    _run(tmp_path, script, ["el", "refocus", "toRow", "closeMenu", "menu"], 'let opener = null, left = "";\n', """
      $("menu").hidden = true;
      const cc = make("button", $("player")); $("menuBtn"); cc.focus();
      let picked = 0;
      menu([["Off", () => picked++], ["Svenska", () => picked++]]);
      eq(document.activeElement, $("menu").children[0], "in the menu");
      $("menu").children[1].click();
      eq(picked, 1, "picked"); eq(document.activeElement, cc, "back on what opened it");
      for (const k of ["a", "b", "c"]) make("button", $("list")).dataset.key = k;
      left = "b"; toRow(); eq(document.activeElement.dataset.key, "b", "on the row that was left");
      left = "gone"; toRow(); eq(document.activeElement.dataset.key, "a", "or the first");
    """)


def test_a_row_shows_the_keyboard_inside_its_list():
    # The list cuts off what is drawn outside a row: its mark is drawn inside.
    css = phone_page._CSS
    assert re.search(r"button\.row:focus-visible[^{]*{outline-offset:-2px}", css)
    assert ".search:focus-within{outline:" in css and "html{scroll-padding:" in css
