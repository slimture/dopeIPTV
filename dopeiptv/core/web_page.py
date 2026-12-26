"""The web player's page (services/web_player.py serves it at ``/web/``):
the home server watched in a browser - Live TV, Movies, Series, My files and
Recordings, each only when the browser's device may see it and the server
has it; a list or a grid of posters, a filter, and a player with the
browser's own ``<video controls>``; what the server's own window plays over
the lists, with Watch along (services/web_live.py), the channels that
cannot be opened now dimmed, and the subtitles of a shared file or a
recording in the player's own menu. No Qt.

HTML, CSS and JavaScript in one answer, nothing from anywhere else (a home
network may have no internet; no library from a CDN), styled as the app is
- flat surfaces, hairlines, filled controls - in its dark palette, or its
light one when the browser asks for light; the colours as #rrggbb only, the
words in the browser's own language where the app speaks it (i18n.tr_in),
mirrored right to left, fluid from a phone to a TV, usable from the keyboard
(Tab, Enter, Escape back). Its script is core/web_page_js.py; SHA-256 and
HMAC in plain script are the phone remote's (core/phone_page.CRYPTO_JS),
since the browser's own crypto is there only over https.

The Content-Security-Policy allows exactly the page's own script and style
(by their hashes), pictures and requests to itself, and media from itself
and from the ``blob:`` a Media Source Extensions player hands its <video>
- nothing else (``csp``).
"""
from __future__ import annotations

import re
from typing import Any

from .own_convert import WHY
from .phone_page import CRYPTO_JS, _js_literal, _sha, css_vars

#: The words the page shows (i18n keys).
WORDS = ("btn_back", "card_scroll_on", "common_cancel", "common_loading", "common_ok",
         "local_season", "mitt_filter_a11y", "nav_movies", "nav_series",
         "profile_who_short", "sp_specials", "webp_browser_name", "webp_busy",
         "webp_cant_play", "webp_code", "webp_code_bad", "webp_continue", "webp_failed",
         "webp_forget", "webp_forget_ask", "webp_from_start", "webp_grid", "webp_menu",
         "webp_minutes", "webp_next", "webp_nothing", "webp_offline",
         "webp_ask_again", "webp_ask_denied", "webp_ask_expired", "webp_ask_go",
         "webp_ask_hint", "webp_ask_instead", "webp_ask_left", "webp_ask_wait_hint",
         "webp_have_code",
         "webp_pair_failed", "webp_pair_go", "webp_pair_gone", "webp_pair_hint",
         "webp_pair_title", "webp_pair_wrong", "webp_pairing", "webp_pin",
         "webp_pin_wrong", "webp_source", "webp_starting", "webp_unpaired",
         "webp_videos", "webp_live", "webp_files", "nav_recordings",
         "webp_server_plays", "webp_watch_along", "webp_taken", "webp_follow",
         "webp_server_stopped", "hs_rec_where", "hs_join_only", "hsw_full_status",
         "cast_subtitles", "cast_subs_off", "webp_sub_forced", "webp_full", "webp_quality",
         "webp_quality_own", *sorted(set(WHY.values())))
_HEX = re.compile(r"#[0-9A-Fa-f]{6}")


def render(dark: dict[str, Any], light: dict[str, Any], words: dict[str, str],
           lang: str = "en", rtl: bool = False) -> tuple[bytes, str]:
    """The page as UTF-8 and its Content-Security-Policy."""
    from . import server_pair, together
    from .web_page_hls import JS as HLS
    from .web_page_js import JS
    style = _CSS.replace("@@DARK@@", css_vars(dark)).replace("@@LIGHT@@", css_vars(light))
    cfg = {"alphabet": together.ALPHABET, "code_len": together.CODE_LEN,
           "salt": server_pair.SALT.decode("ascii"), "f_label": F_LABEL}
    script = (JS.replace("@@CRYPTO@@\n", CRYPTO_JS).replace("@@HLS@@\n", HLS)
              .replace("@@CFG@@", _js_literal(cfg))
              .replace("@@WORDS@@", _js_literal({k: str(words.get(k) or "") for k in WORDS})))
    lang = lang if re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?", lang or "") else "en"
    bg_dark = str(dark.get("bg") or "")
    bg_light = str(light.get("bg") or "")
    html = (_HTML.replace("@@LANG@@", lang).replace("@@DIR@@", "rtl" if rtl else "ltr")
            .replace("@@BG_DARK@@", bg_dark if _HEX.fullmatch(bg_dark) else "")
            .replace("@@BG_LIGHT@@", bg_light if _HEX.fullmatch(bg_light) else "")
            .replace("@@STYLE@@", style).replace("@@SCRIPT@@", script))
    return html.encode("utf-8"), csp(script, style)


#: What F_WEB is the SHA-256 of (core/server_pair.F_WEB).
F_LABEL = "dopeIPTV web player v1"


def away_page(dark: dict[str, Any], light: dict[str, Any], title: str, text: str,
              lang: str = "en", rtl: bool = False) -> tuple[bytes, str]:
    """What a browser on a network the server does not let in is shown in
    place of the page (services/web_player.py): *title* and *text* as
    words - escaped, never markup -, the app's palettes, no script; its
    Content-Security-Policy its style's hash alone."""
    from html import escape
    style = _AWAY_CSS.replace("@@DARK@@", css_vars(dark)).replace("@@LIGHT@@", css_vars(light))
    lang = lang if re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?", lang or "") else "en"
    html = (_AWAY_HTML.replace("@@LANG@@", lang).replace("@@DIR@@", "rtl" if rtl else "ltr")
            .replace("@@STYLE@@", style).replace("@@TITLE@@", escape(title))
            .replace("@@TEXT@@", escape(text)))
    policy = (f"default-src 'none'; style-src {_sha(style)}; base-uri 'none'; "
              "form-action 'none'; frame-ancestors 'none'")
    return html.encode("utf-8"), policy


_AWAY_HTML = """<!doctype html>
<html lang="@@LANG@@" dir="@@DIR@@">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark light">
<meta name="referrer" content="no-referrer">
<link rel="icon" href="data:,">
<title>dopeIPTV</title>
<style>@@STYLE@@</style>
</head>
<body>
<main>
<p class="brand">dopeIPTV</p>
<h1>@@TITLE@@</h1>
<p>@@TEXT@@</p>
</main>
</body>
</html>
"""

_AWAY_CSS = """
:root{@@DARK@@;color-scheme:dark}
@media (prefers-color-scheme: light){:root{@@LIGHT@@;color-scheme:light}}
html,body{margin:0;background:var(--bg);color:var(--text);
  font:clamp(15px,0.45vw + 12px,20px)/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Noto Sans",Ubuntu,Cantarell,"Helvetica Neue",Arial,sans-serif}
main{max-width:36em;margin:12vh auto 0;padding:0 clamp(16px,4vw,32px);overflow-wrap:anywhere}
.brand{font-weight:700;color:var(--muted);margin:0 0 1.2em}
h1{font-size:1.35em;line-height:1.3;margin:0 0 .6em}
p{margin:0 0 1em}
"""


def csp(script: str, style: str) -> str:
    return ("default-src 'none'; "
            f"script-src {_sha(script)}; style-src {_sha(style)}; "
            "img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


_HTML = """<!doctype html>
<html lang="@@LANG@@" dir="@@DIR@@">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="@@BG_DARK@@" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="@@BG_LIGHT@@" media="(prefers-color-scheme: light)">
<meta name="referrer" content="no-referrer">
<link rel="icon" href="data:,">
<title>dopeIPTV</title>
<style>@@STYLE@@</style>
</head>
<body>
<header class="top">
  <span class="brand" role="heading" aria-level="1">dopeIPTV</span>
  <span class="server" id="server"></span>
  <button class="round" id="menuBtn" type="button" aria-haspopup="true" aria-expanded="false" hidden>
    <svg viewBox="0 0 24 24" aria-hidden="true"><circle class="fill" cx="5" cy="12" r="2"/><circle class="fill" cx="12" cy="12" r="2"/><circle class="fill" cx="19" cy="12" r="2"/></svg>
  </button>
</header>
<div class="menu" id="menu" hidden></div>
<main>
<section id="pair" class="pair" hidden>
  <h1 id="pairTitle"></h1>
  <div id="askWay">
    <div id="askStart">
      <p id="askHint" class="muted"></p>
      <button id="askGo" class="primary" type="button"></button>
    </div>
    <div id="askWait" hidden>
      <p id="askWaitHint" class="muted"></p>
      <p id="askCode" class="bigcode" dir="ltr"></p>
      <p id="askLeft" class="muted"></p>
      <button id="askCancel" class="second" type="button"></button>
    </div>
    <p id="askSay" class="say" role="status" aria-live="polite"></p>
    <button id="haveCode" class="link" type="button"></button>
  </div>
  <div id="codeWay" hidden>
    <p id="pairHint" class="muted"></p>
    <form id="pairForm" autocomplete="off" novalidate>
      <label for="code" id="codeLabel"></label>
      <div class="row">
        <input id="code" autocapitalize="characters" spellcheck="false" maxlength="24" autocomplete="off" dir="ltr">
        <button id="pairGo" class="primary" type="submit"></button>
      </div>
    </form>
    <p id="pairSay" class="say" role="status" aria-live="polite"></p>
    <button id="askInstead" class="link" type="button"></button>
  </div>
</section>
<section id="browse" hidden>
  <nav class="tabs" id="tabs" role="tablist"></nav>
  <div class="onserver" id="onServer" hidden>
    <img id="osLogo" class="oslogo" alt="" hidden>
    <div class="oswords"><small id="osLabel" class="muted"></small><b id="osName"></b><small id="osNow" class="muted"></small></div>
    <button id="osJoin" class="primary small" type="button" hidden></button>
  </div>
  <div class="bar">
    <select id="source" hidden></select>
    <div class="chips" id="chips" role="group" hidden></div>
    <input id="filter" type="search" autocomplete="off" spellcheck="false">
    <button class="round" id="layout" type="button" aria-pressed="false">
      <svg viewBox="0 0 24 24" aria-hidden="true" id="layoutIcon"><path d="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z"/></svg>
    </button>
  </div>
  <div class="head" id="head" hidden>
    <button class="round" id="up" type="button"><svg class="flip" viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>
    <h2 id="headTitle"></h2>
  </div>
  <div class="chips seasons" id="seasons" role="group" hidden></div>
  <p class="say" id="listSay" role="status" aria-live="polite"></p>
  <ul id="list" class="list"></ul>
  <button id="more" class="more" type="button" hidden></button>
</section>
<section id="player" class="player" hidden>
  <div class="head">
    <button class="round" id="back" type="button"><svg class="flip" viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>
    <div class="ptitle"><b id="pTitle" role="heading" aria-level="2"></b><small id="pSub" class="muted"></small></div>
    <button class="chipbtn" id="followBtn" type="button" aria-pressed="false" hidden></button>
    <button class="chipbtn" id="qBtn" type="button" aria-haspopup="true" aria-expanded="false" hidden></button>
    <button class="round" id="ccBtn" type="button" aria-haspopup="true" aria-expanded="false" hidden>
      <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10.5 10.2a2.3 2.3 0 1 0 0 3.6M17 10.2a2.3 2.3 0 1 0 0 3.6"/></svg>
    </button>
  </div>
  <video id="video" controls playsinline preload="auto"></video>
  <p id="pSay" class="say" role="status" aria-live="polite"></p>
</section>
</main>
<script>@@SCRIPT@@</script>
</body>
</html>
"""

_CSS = """
:root{@@DARK@@;color-scheme:dark;--radius:12px;
  --gut:max(clamp(12px,3vw,32px),env(safe-area-inset-left,0px),env(safe-area-inset-right,0px))}
@media (prefers-color-scheme: light){:root{@@LIGHT@@;color-scheme:light}}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;background:var(--bg);color:var(--text);
  font:clamp(15px,0.45vw + 12px,20px)/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Noto Sans",Ubuntu,Cantarell,"Helvetica Neue",Arial,sans-serif;
  -webkit-text-size-adjust:100%;text-size-adjust:100%}
main{max-width:1800px;margin:0 auto;padding:0 var(--gut) 40px}
button,select,input{font:inherit;color:inherit}
button{border:0;background:none;padding:0;cursor:pointer}
button:focus-visible,input:focus-visible,select:focus-visible,a:focus-visible,video:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
svg .fill{fill:currentColor;stroke:none}
[hidden]{display:none!important}
[dir=rtl] .flip{transform:scaleX(-1)}
.muted{color:var(--muted)}
.top{display:flex;align-items:center;gap:12px;padding:12px var(--gut);border-bottom:1px solid var(--border);
  position:sticky;top:0;z-index:3;background:var(--bg)}
.brand{font-weight:700}
.server{flex:1 1 0;min-width:0;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.round{flex:none;display:inline-flex;align-items:center;justify-content:center;min-width:44px;height:44px;
  border-radius:999px;background:var(--btn);color:var(--text2)}
.round:hover{background:var(--btn-hover)}
.round[aria-pressed=true]{background:var(--accent);color:var(--on-accent)}
.menu{position:fixed;inset-inline-end:var(--gut);top:64px;z-index:5;min-width:240px;max-width:calc(100vw - 2*var(--gut));
  background:var(--pane);border-radius:var(--radius);padding:6px;display:flex;flex-direction:column;gap:2px}
.menu h3{margin:6px 10px;font-size:.8em;color:var(--muted);font-weight:600}
.menu button{text-align:start;padding:10px 12px;border-radius:8px;min-height:44px}
.menu button:hover,.menu button[aria-checked=true]{background:var(--hover)}
.menu .pinRow{display:flex;gap:6px;padding:4px 6px}
.pair{max-width:560px;margin:8vh auto 0}
.pair h1{font-size:1.5em;margin:0 0 8px}
.pair label{display:block;margin:20px 0 6px;color:var(--text2)}
.row{display:flex;gap:8px;flex-wrap:wrap}
input,select{min-height:44px;border:0;border-radius:10px;background:var(--input);padding:0 12px}
#code{flex:1 1 200px;font-size:1.3em;letter-spacing:.08em;text-transform:uppercase}
.primary{min-height:44px;padding:0 22px;border-radius:10px;background:var(--accent);color:var(--on-accent);font-weight:600}
.primary:disabled{opacity:.6;cursor:default}
.second{min-height:44px;padding:0 22px;border-radius:10px;background:var(--btn);color:var(--text)}
.second:hover{background:var(--btn-hover)}
.link{min-height:44px;margin-top:8px;color:var(--accent);text-decoration:underline;text-underline-offset:3px}
.bigcode{margin:18px 0 6px;font-size:clamp(56px,16vmin,168px);font-weight:700;line-height:1.05;
  letter-spacing:.14em;font-variant-numeric:tabular-nums;color:var(--text)}
.say{min-height:1.4em;color:var(--text2);margin:12px 0}
.say.bad{color:var(--error)}
#listSay:empty{display:none}
.tabs{display:flex;gap:6px;overflow-x:auto;padding:14px 0 6px;scrollbar-width:none}
.tabs button{flex:none;min-height:44px;padding:0 16px;border-radius:999px;background:var(--pane);color:var(--text2);white-space:nowrap}
.tabs button[aria-selected=true]{background:var(--accent);color:var(--on-accent);font-weight:600}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:8px 0}
#filter{flex:1 1 220px;min-width:0}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chips button{min-height:40px;padding:0 14px;border-radius:999px;background:var(--btn);color:var(--text2)}
.chips button[aria-pressed=true]{background:var(--sel);color:var(--text)}
.head{display:flex;align-items:center;gap:12px;padding:10px 0}
.head h2{margin:0;font-size:1.2em;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column}
.list li{border-bottom:1px solid var(--border)}
.list .item{display:flex;align-items:center;gap:12px;width:100%;min-height:56px;padding:8px 6px;text-align:start;border-radius:8px}
.list .item:hover{background:var(--hover)}
.item .pic{flex:none;width:72px;height:48px;border-radius:6px;background:var(--pane);object-fit:contain}
.item .ph{display:flex;align-items:center;justify-content:center;color:var(--muted);font-weight:700}
.item .num{flex:none;min-width:2.4em;color:var(--muted);text-align:end;font-variant-numeric:tabular-nums}
.item .words{flex:1 1 0;min-width:0;display:flex;flex-direction:column}
.item .words b{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.item .words small{color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.item .bar1{height:3px;border-radius:2px;background:var(--border);margin-top:4px;overflow:hidden}
.item .bar1 i{display:block;height:100%;background:var(--accent)}
.list.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(clamp(120px,14vw,220px),1fr));gap:14px}
.list.grid li{border:0}
.list.grid .item{flex-direction:column;align-items:stretch;padding:6px;gap:6px}
.list.grid .pic{width:100%;height:auto;aspect-ratio:2/3;object-fit:cover}
.list.grid .ph{font-size:2.4em}
.list.grid .num{display:none}
.list.grid .words b,.list.grid .words small{white-space:normal}
.more{display:block;margin:18px auto;min-height:44px;padding:0 22px;border-radius:999px;background:var(--btn)}
.player video{display:block;width:100%;max-height:calc(100vh - 160px);background:black;border-radius:8px}
.ptitle{flex:1 1 0;min-width:0;display:flex;flex-direction:column}
.onserver{display:flex;align-items:center;gap:12px;margin:8px 0 2px;padding:10px 12px;border-radius:var(--radius);background:var(--pane)}
.oslogo{flex:none;width:64px;height:42px;border-radius:6px;object-fit:contain;background:var(--bg)}
.oswords{flex:1 1 0;min-width:0;display:flex;flex-direction:column}
.oswords b,.oswords small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.primary.small{flex:none;min-height:40px;padding:0 16px}
.pill{flex:none;font-size:.75em;font-weight:600;line-height:1.5;padding:1px 8px;border-radius:999px;background:var(--sel);color:var(--text2);white-space:nowrap}
.pill.on{background:var(--accent);color:var(--on-accent)}
.list .item.off{opacity:.5}
.list.grid .pill{align-self:flex-start}
.chipbtn{flex:none;min-height:40px;padding:0 14px;border-radius:999px;background:var(--btn);color:var(--text2);white-space:nowrap}
.chipbtn:hover{background:var(--btn-hover)}
.chipbtn[aria-pressed=true]{background:var(--accent);color:var(--on-accent);font-weight:600}
.ptitle b,.ptitle small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
@media (max-width:480px){.item .pic{width:56px;height:38px}.top{padding:10px var(--gut)}.oslogo{display:none}
  .chipbtn{padding:0 10px}}
"""
