"""What a pairing code gives, said wherever the code is shown
(docs/design/server-api.md 6.3 and step 4): the server's page and
dopeiptvctl pair new make a code for a device that may only watch unless the
person chooses more, and each says what a device that pairs with it may - the
page beside its code, from the server's own answer, whatever its choice says
now."""
from __future__ import annotations

import io
import re

from dopeiptv import ctl
from dopeiptv.core import server_page
from dopeiptv.i18n import tr
from tests.test_server_api import _page, served  # noqa: F401 - the fixture


def _html() -> str:
    html, _csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                    {k: tr(k) for k in server_page.WORDS})
    return html.decode("utf-8")


def test_the_page_s_pair_a_device_chooses_watch_unless_more_is_chosen():
    html = _html()
    select = re.search(r'<select id="pairScope"[^>]*>(.*?)</select>', html, re.S)
    assert select and 'autocomplete="off"' in select.group(0), "never a choice a reload kept"
    first = re.search(r"<option[^>]*>", select.group(1)).group(0)
    assert 'value="watch"' in first and "selected" in first


def test_the_page_says_what_its_code_gives_from_the_server_s_answer():
    html = _html()
    start = html.index("pair = p.code ? {")
    made = html[start:html.index("} : null;", start)]
    keys = re.findall(r"(?:\{|,)\s*(\w+):", made)
    assert keys == ["code", "until", "scope", "kids", "away", "control", "recordings", "qr", "web"], \
        "the pair object keeps today's fields, whether it reaches from away and changes the " \
        "channel, and the web player's address while it is on"
    assert 'id="pairGives"' in html
    assert "W.srv_pair_gives_kids : W.srv_pair_gives" in html
    assert "srv_pair_gives" in server_page.WORDS and "srv_pair_gives_kids" in server_page.WORDS
    assert "{scope}" in tr("srv_pair_gives") and "{scope}" in tr("srv_pair_gives_kids")


def test_the_page_s_answer_names_the_code_s_scope(served):  # noqa: F811
    home, api, _host, _s = served
    status, state = _page(home, "POST", {"scope": "watch", "kids": False})
    assert status == 200 and state["scope"] == "watch" and state["kids"] is False
    status, state = _page(home, "POST", {"scope": "admin", "kids": False})
    assert state["scope"] == "admin"
    _page(home, "POST", {"end": True})


def test_the_page_s_code_may_change_this_computer_s_channel_never_a_child_s(served):  # noqa: F811
    home, api, _host, _s = served
    status, state = _page(home, "POST", {"scope": "watch", "kids": False, "control": True})
    assert status == 200 and state["control"] is True
    assert api.pairing.live().scopes == ("watch", "control")
    status, state = _page(home, "POST", {"scope": "watch", "kids": False, "control": False})
    assert state["control"] is False and api.pairing.live().scopes == ("watch",)
    assert _page(home, "POST", {"scope": "watch", "control": "yes"})[0] == 400
    from tests.test_server_api import KIDS_ID
    status, state = _page(home, "POST", {"scope": "watch", "kids": True, "profile": KIDS_ID,
                                         "control": True})
    assert state["control"] is False and api.pairing.live().scopes == ("watch",)
    _page(home, "POST", {"end": True})
    html = _html()
    assert re.search(r'<input type="checkbox" id="pairControl" checked', html), \
        "ticked for an ordinary device"
    assert 'body.control = !kids && $("pairControl").checked;' in html
    assert '$("pairControlRow").hidden = kids;' in html
    for key in ("srv_pair_control", "srv_pair_control_hint", "srv_pair_control_gives"):
        assert key in server_page.WORDS


def test_the_page_s_code_lets_a_device_see_the_recordings_only_when_ticked(served):  # noqa: F811
    home, api, _host, _s = served
    status, state = _page(home, "POST", {"scope": "watch", "recordings": True})
    assert status == 200 and state["recordings"] is True
    assert api.pairing.live().scopes == ("watch", "recordings")
    assert _page(home, "POST", {"scope": "watch"})[1]["recordings"] is False
    assert _page(home, "POST", {"scope": "watch", "recordings": "yes"})[0] == 400
    _page(home, "POST", {"end": True})
    box = re.search(r'<input type="checkbox" id="pairRec"[^>]*>', _html()).group(0)
    assert " checked" not in box, "off for a new device"
    out = io.StringIO()
    assert ctl.main(["pair", "new", "--recordings"], folder=api.folder, out=out, err=out) == 0
    assert api.pairing.live().scopes == ("watch", "control", "recordings")
    api.pairing.end()


def test_dopeiptvctl_pair_new_gives_watch_and_says_so(served):  # noqa: F811
    _home, api, _host, _s = served
    out, err = io.StringIO(), io.StringIO()
    assert ctl.main(["pair", "new"], folder=api.folder, out=out, err=err) == 0, err.getvalue()
    assert api.pairing.live().scopes == ("watch", "control"), \
        "watch, and changing this computer's channel ticked as on the page"
    assert "It may: watch, control" in out.getvalue()
    api.pairing.end()
