"""Browsers asking to watch in the web player, asked about in the server's
own window (services/web_asks.py keeps them; ui/mw_server.py hears them):
a decision card in the notices - "A browser at 192.168.1.20 asks to watch
with the web player." - whose Review… asks about each one waiting, one
after another. Imported only once a browser asks.

The question names the code the browser shows, its address and what its
User-Agent says it is - said as unproven -, Deny the default (Enter and
Escape), then Allow, and - while the household has kids profiles - Allow
for a child…, which asks which kids profile it watches as. Never asked, nor
answered, in a kids profile; never allowed by itself. While Settings > Home
server's window for a web browser is open, the browsers are answered there
(ui/home_connect.py's ``WebDialog``) and no card is shown (``hold``).
"""
from __future__ import annotations

from typing import Any

from ..core.log import log
from ..i18n import tr

#: The card's key in the notices.
CARD_KEY = "server-web-ask"


def _asks(win: Any) -> Any:
    """The server's asks, or None while there is no web player to ask."""
    srv = getattr(win, "_home", None)
    if srv is None or getattr(srv, "api", None) is None \
            or not getattr(getattr(srv, "config", None), "web", False):
        return None
    from ..services.web_player import web_of
    return web_of(srv).asks


def asks_of(win: Any) -> Any:
    """The browsers' asks to answer here: None while there is no web player
    or the profile in use is a kids profile."""
    return None if _kids_here(win) else _asks(win)


def hold(win: Any, on: bool) -> None:
    """While a window answers the browsers itself (*on*): no card, the one
    there taken away; once it closes, a card for any still waiting."""
    from .notices import hub_of
    win._web_asking = bool(on)
    if on:
        hub_of(win).dismiss_key(CARD_KEY)
    else:
        asked(win)


def _kids_here(win: Any) -> bool:
    kids = getattr(win, "_profile_kids", None)
    return bool(callable(kids) and kids())


def where(who: str) -> str:
    """A browser's address as the question says it."""
    from ..core import home_gate
    return "localhost (127.0.0.1)" if home_gate.this_computer(who) else who


def asked(win: Any) -> None:
    """(the window's thread) A browser waits to be allowed: a card that asks
    on a click - none in a kids profile, none once nobody waits."""
    from .notices import hub_of
    if getattr(win, "_web_asking", False):
        return
    asks = _asks(win)
    waiting = [] if asks is None or _kids_here(win) else asks.pending()
    if not waiting:
        hub_of(win).dismiss_key(CARD_KEY)
        return
    win._show_action_toast(tr("webp_ask_card", where=where(waiting[-1].who)), 0,
                           lambda: review(win), label=tr("srv_allow_review"),
                           decide=True, key=CARD_KEY)


def question(ask: Any, kids_profiles: bool) -> tuple[str, str, list[tuple[str, str]]]:
    """The question for *ask*: its title, its words, and the answers -
    Allow, Allow for a child… (*kids_profiles*), Deny last, the default."""
    from .message_box import NORMAL, PRIMARY
    text = tr("webp_ask_q", where=where(ask.who))
    if ask.browser:
        text += "\n\n" + tr("webp_ask_says", browser=ask.browser)
    options = [(tr("srv_allow"), NORMAL)]
    if kids_profiles:
        options.append((tr("webp_ask_allow_kid"), NORMAL))
    options.append((tr("srv_deny"), PRIMARY))
    return tr("webp_ask_q_title", code=ask.code), text, options


def pick_child(parent: Any, profiles: list[Any]) -> str:
    """Which kids profile the browser watches as: its id, "" for none
    picked."""
    from . import message_box
    names = [str(p.name) for p in profiles]
    got, ok = message_box.get_item(parent, tr("webp_ask_kid_title"), tr("webp_ask_kid_label"),
                                   names)
    if not ok or got not in names:
        return ""
    return str(profiles[names.index(got)].id)


def review(win: Any) -> None:
    """Each browser waiting, one after another: Deny the default - and
    Escape's -, Allow, Allow for a child…"""
    from . import message_box
    from .notices import hub_of
    from ..services.home_server import ASKS_MAX
    if getattr(win, "_web_asking", False):
        return
    win._web_asking = True
    hub_of(win).dismiss_key(CARD_KEY)
    try:
        seen: set[str] = set()
        for _ in range(ASKS_MAX * 2):
            asks = _asks(win)
            if asks is None or _kids_here(win):
                break
            ask = next((a for a in asks.pending() if a.code not in seen), None)
            if ask is None:
                break
            seen.add(ask.code)
            srv = win._home
            profiles = list(srv.api.kids_profiles()) if srv is not None and srv.api else []
            title, text, options = question(ask, bool(profiles))
            deny = len(options) - 1
            got = message_box.choose(win, title, text, options, default=deny, escape=deny)
            if got is None or got == deny:
                asks.decide(ask.code, False)
                log.info("web player: a browser at %s denied here", ask.who)
                continue
            profile = ""
            if got == 1 and profiles:
                profile = pick_child(win, profiles)
                if not profile:
                    seen.discard(ask.code)      # asked again: nothing was answered
                    continue
            if _kids_here(win):
                break                           # a kids profile came meanwhile
            if asks.decide(ask.code, True, profile):
                log.info("web player: a browser at %s allowed here%s", ask.who,
                         " (for a kids profile)" if profile else "")
            else:
                win._flash_status(tr("webp_ask_ran_out"))
    finally:
        win._web_asking = False
    asked(win)
