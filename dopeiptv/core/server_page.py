"""Server mode's page in a browser (services/home_server.py serves it at
``/``, with no secret in its address): what it is doing - the tuners in
use, who watches what from which address, the provider connection of each
channel, and without a window
what it records, waits to record and records next (services/server_recorder.py;
what the window plays privately unnamed) - the addresses to
give Plex, Jellyfin, VLC or Kodi, and its few settings: port, channels at
once, the sources and categories it serves; how to start it with the
computer; and, while it has no source, the two commands that bring one from
a terminal (dopeiptv/terminal.py: ``--pair``, ``--restore``) with a line on
what each does - shown, never run, and nothing typed here: the page is plain
http on the home network, no place for a code or a password; Pair a
device, a code for the API's pairing (services/server_api.py) and its QR
beside it (``qr_image``: the code, the server's key and its addresses at
home, docs/design/server-api.md 7.3) - shown only
to the page opened on the server's own computer, for the same reason: a
code read on its way would let someone else pair in a device's place;
elsewhere the page shows the dopeiptvctl command that makes one there; and while
connection settings from sync wait for a person (``api/status``'
``sync_held``), how many and the command that shows them
(``dopeiptv --sync-review``) - the answer is given on the terminal too;
and the logins for players, music apps and Prometheus
(services/server_xtream.py, services/server_subsonic.py,
services/server_metrics.py: ``api/logins``) - listed by name and kind, one
made and its secret shown in that answer alone, one revoked after asking,
what the server refused said in its own words (plain text) -
with the two switches that turn the Xtream output and ``/metrics`` on; and
the paired devices apart from them (``api/logins``' ``devices``: the
dopeIPTV apps and the web browsers), each by its name - set as text - what
it is, what it may do and the day it was last used, with Remove after
asking, looked at again now and then.

HTML, CSS and JavaScript in one answer, nothing from anywhere else (a home
network may have no internet), styled as the app is - flat surfaces,
hairlines, filled controls - in its dark palette, or its light one when the
browser asks for light; the colours as #rrggbb only, the words in the
app's language (i18n.py). It holds no secret: opened with none, it asks to
be allowed and shows its code (services/home_server.py PageKeys), and once
the person allowed it keeps its session in its tab's sessionStorage - its
origin's, so this port's alone; never a cookie - and sends it in a header
of its own with each request; opened by its address with the admin token,
it sends that token as a header instead. The Content-Security-Policy allows exactly its
own script and style (by their hashes) and requests to itself, like the
phone remote's (core/phone_page.py).
"""

from __future__ import annotations

import re
from typing import Any

from .phone_page import _js_literal, _sha, css_vars

#: The words the page shows (i18n keys, as the server passes them).
WORDS = ("srv_page_title", "srv_in_use", "srv_watching", "srv_nobody", "srv_shared",
         "srv_traffic", "srv_desktop", "srv_phone", "srv_tablet", "srv_join_media",
         "srv_lib_card", "srv_lib_found", "srv_lib_walking", "music_walking", "set_card_folder",
         "music_songs", "music_count_songs", "music_count_songs_one", "music_count_albums",
         "music_count_albums_one", "music_count_artists", "music_count_artists_one",
         "srv_music_empty", "srv_music_failed", "srv_music_limited", "srv_video_limited", "srv_left_out",
         "nav_movies", "nav_series", "nav_local",
         "srv_state_streaming", "srv_state_connecting", "srv_state_reconnecting", "srv_state_file",
         "strm_forget", "strm_forget_hint", "strm_forget_ask", "strm_forget_yes", "strm_forgotten",
         "problem_copy", "problem_copied", "settings_title", "srv_name", "srv_name_hint",
         "nerd_remote_port", "srv_port_hint", "srv_tuners", "srv_tuners_hint", "srv_sources",
         "srv_sources_hint", "srv_all_categories", "common_save", "srv_saved", "srv_start",
         "srv_start_hint", "srv_offline", "srv_no_sources", "common_loading", "srv_minutes",
         "private_menu", "srv_adult", "srv_adult_hint", "nav_recordings",
         "rec_status_recording", "rec_waiting_room", "rec_upcoming", "rec_no_upcoming",
         "srv_rec_by_app", "notice_more", "srv_add_title", "srv_add_hint", "srv_add_pair",
         "srv_add_restore", "srv_sync_held", "srv_sync_held_one", "srv_pair_title",
         "srv_pair_hint", "srv_pair_what", "hs_dev_recordings", "hs_dev_recordings_hint",
         "srv_pair_watch", "srv_pair_record",
         "srv_pair_admin", "srv_pair_kids", "srv_pair_new", "srv_pair_end", "srv_pair_left",
         "srv_pair_elsewhere", "srv_pair_profile", "srv_pair_no_kids", "srv_pair_qr",
         "srv_pair_gives", "srv_pair_gives_kids", "srv_pair_away", "srv_pair_away_hint",
         "srv_pair_control", "srv_pair_control_hint", "srv_pair_control_gives",
         "srv_pair_away_on", "srv_pair_away_gives", "srv_pair_done", "srv_connect", "srv_app",
         "srv_app_sub", "srv_recommended", "srv_app_hint", "srv_plex_steps", "srv_plex_then",
         "srv_jellyfin_hint", "srv_addr_guide_if", "srv_xtream_make", "srv_iptv", "srv_iptv_sub",
         "srv_media_sub", "srv_iptv_hint", "srv_iptv_link", "srv_at_home", "srv_iptv_away",
         "srv_iptv_away_hint", "srv_away_off", "srv_away_qr", "srv_password_once", "hs_title",
         "guide_away_title", "guide_away_add", "guide_away_name_example", "guide_away_step_install", "guide_away_step_scan",
         "guide_away_step_on", "guide_away_step_app", "guide_away_once", "guide_away_waiting",
         "guide_away_connected", "sp_more", "srv_tuner_asks",
         "srv_a_device", "srv_let_in", "srv_let_in_ask", "option_no", "srv_advanced",
         "srv_ask_title",
         "srv_ask_code", "srv_ask_how", "srv_ask_gone", "srv_ask_busy", "srv_ask_again",
         "srv_xtream", "srv_xtream_hint", "srv_metrics", "srv_metrics_hint", "srv_logins_title",
         "srv_logins_hint", "srv_login_kind", "srv_login_xtream", "srv_login_metrics",
         "srv_login_new", "srv_login_once", "srv_login_none", "srv_login_revoke",
         "srv_login_revoke_ask", "srv_login_subsonic", "srv_login_api_key",
         "srv_subsonic_once", "playlist_name", "login_server", "login_username",
         "login_password", "nerd_remote_token", "hs_adm_port_refused",
         "hs_adm_port_taken", "srv_web", "srv_web_hint", "srv_login_browser", "srv_pair_web",
         "hs_card_devices", "hs_adm_no_devices", "hs_dev_app_desktop", "hs_dev_app_phone",
         "hs_dev_app_tablet", "hs_dev_app_apple_tv", "hs_dev_app_android_tv", "hs_dev_app_web",
         "hs_dev_cli", "hs_dev_other", "hs_dev_may_watch", "hs_dev_may_record",
         "hs_dev_may_admin", "hs_dev_may_control", "hs_dev_kids", "hs_dev_used_today",
         "hs_dev_used_yesterday", "hs_dev_used_days", "hs_dev_used_on", "hs_dev_used_never",
         "hs_dev_remove", "hs_dev_remove_name", "hs_dev_remove_q")
_HEX = re.compile(r"#[0-9A-Fa-f]{6}")


def render(dark: dict[str, Any], light: dict[str, Any], words: dict[str, str],
           lang: str = "en", rtl: bool = False) -> tuple[bytes, str]:
    """The page as UTF-8 and its Content-Security-Policy."""
    style = _CSS.replace("@@DARK@@", css_vars(dark)).replace("@@LIGHT@@", css_vars(light))
    script = _JS.replace("@@WORDS@@", _js_literal({k: str(words.get(k) or "") for k in WORDS}))
    lang = lang if re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?", lang or "") else "en"
    bg = str(dark.get("bg") or "")
    html = (_HTML.replace("@@LANG@@", lang).replace("@@DIR@@", "rtl" if rtl else "ltr")
            .replace("@@BG@@", bg if _HEX.fullmatch(bg) else "")
            .replace("@@STYLE@@", style).replace("@@SCRIPT@@", script))
    return html.encode("utf-8"), csp(script, style)


def qr_image(text: str) -> str:
    """The pairing QR's picture for the page (docs/design/server-api.md 7.3):
    *text* as an SVG made here (core/qr.py), as a data: address the page's
    Content-Security-Policy lets an <img> show - a picture runs nothing."""
    import base64

    from . import qr
    svg = qr.encode(text, "M").svg()
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("ascii")).decode("ascii")


def csp(script: str, style: str) -> str:
    return ("default-src 'none'; "
            f"script-src {_sha(script)}; style-src {_sha(style)}; "
            "img-src data:; connect-src 'self'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'")


_HTML = """<!doctype html>
<html lang="@@LANG@@" dir="@@DIR@@">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="@@BG@@">
<meta name="referrer" content="no-referrer">
<link rel="icon" href="data:,">
<title>dopeIPTV</title>
<style>@@STYLE@@</style>
</head>
<body>
<main>
  <header><h1 id="title"></h1><span class="pill" id="usage"></span></header>
  <div class="banner" id="banner" role="status" hidden></div>
  <section id="sAsk" hidden><h2 id="hAsk"></h2>
    <div class="card">
      <div class="row col" id="askCodeRow"><small id="lAskCode"></small><code class="code" id="askCode" dir="ltr"></code><small id="askLeft"></small></div>
      <div class="row col" id="askGoneRow" hidden><small id="lAskGone" role="status"></small></div>
      <div class="row col"><small id="lAskHow"></small><code class="block" id="cAsk" dir="ltr"></code></div>
      <div class="row end" id="askAgainRow" hidden><button class="btn primary" id="askAgain"></button></div>
    </div>
  </section>
  <div id="app" hidden>
  <section id="sAdd" hidden><h2 id="hAdd"></h2>
    <div class="card">
      <div class="row col"><small id="lAddHint"></small></div>
      <div class="row col"><small id="lAddPair"></small><code class="block" id="cPair" dir="ltr"></code></div>
      <div class="row col"><small id="lAddRestore"></small><code class="block" id="cRestore" dir="ltr"></code></div>
    </div>
  </section>
  <section id="sHeld" hidden>
    <div class="card"><div class="row col"><small id="lHeld"></small><code class="block" id="cHeld" dir="ltr"></code></div></div>
  </section>
  <section id="sAsking" hidden><div class="card" id="askingBox"></div></section>
  <section>
    <div class="watchHead"><h2 id="hWatch"></h2>
      <div class="traffic"><span id="sentLabel"></span> <b id="sentTotal" dir="ltr"></b></div>
    </div>
    <div class="card" id="watch"></div>
  </section>
  <section id="sRec" hidden><h2 id="hRec"></h2><div class="card" id="recs"></div></section>
  <section id="sLibrary" hidden><h2 id="hLibrary"></h2>
    <div class="card"><div class="row col">
      <small id="videoCounts"></small>
      <span id="musicCounts" role="status" hidden></span>
      <progress id="musicProgress" aria-labelledby="musicCounts" hidden></progress>
    </div></div>
  </section>
  <section id="sConnect"><h2 id="hAddr"></h2>
    <div class="tiles">
      <button class="tile" type="button" data-panel="pApp" aria-expanded="false" aria-controls="pApp"><span class="ic" data-icon="app"></span><span class="tt"><span class="head"><b id="lApp"></b><span class="badge" id="lRecommended"></span></span><small id="lAppSub"></small></span></button>
      <button class="tile" type="button" data-panel="pIptv" aria-expanded="false" aria-controls="pIptv"><span class="ic" data-icon="tv"></span><span class="tt"><b id="lIptv"></b><small id="lIptvSub" dir="ltr"></small></span></button>
      <button class="tile" type="button" data-panel="pMedia" aria-expanded="false" aria-controls="pMedia"><span class="ic" data-icon="server"></span><span class="tt"><b dir="ltr">Plex · Jellyfin · Emby</b><small id="lMediaSub"></small></span></button>
    </div>
    <div class="card panel" id="pApp" hidden>
      <div class="row col"><small id="lAppHint"></small></div>
      <div id="sPair" hidden>
        <div class="row col" hidden><small id="lPairHint"></small></div>
        <div id="pairHere">
          <div class="row"><div class="what"><b id="lPairScope"></b></div>
            <div class="seg" id="pairSeg" role="radiogroup"></div>
            <select id="pairScope" autocomplete="off" hidden><option value="watch" id="oWatch" selected></option><option value="record" id="oRecord"></option><option value="admin" id="oAdmin"></option></select></div>
          <div class="row"><div class="what"><b id="lPairKids"></b><small id="lPairNoKids" hidden></small></div>
            <label class="check"><input type="checkbox" id="pairKids" aria-labelledby="lPairKids" aria-describedby="lPairNoKids"></label></div>
          <div class="row" id="pairProfileRow" hidden><div class="what"><b id="lPairProfile"></b></div>
            <select id="pairProfile" aria-labelledby="lPairProfile"></select></div>
          <div class="row" id="pairRecRow"><div class="what"><b id="lPairRec"></b><small id="lPairRecHint"></small></div>
            <label class="check"><input type="checkbox" id="pairRec" autocomplete="off" aria-labelledby="lPairRec" aria-describedby="lPairRecHint"></label></div>
          <div class="row" id="pairControlRow"><div class="what"><b id="lPairControl"></b><small id="lPairControlHint"></small></div>
            <label class="check"><input type="checkbox" id="pairControl" checked autocomplete="off" aria-labelledby="lPairControl" aria-describedby="lPairControlHint"></label></div>
          <div class="row" id="pairAwayRow" hidden><div class="what"><b id="lPairAway"></b><small id="lPairAwayHint"></small></div>
            <label class="check"><input type="checkbox" id="pairAway" aria-labelledby="lPairAway" aria-describedby="lPairAwayHint"></label></div>
          <div class="row" id="pairCodeRow" hidden><div class="what"><code class="code" id="pairCode" role="status" dir="ltr"></code><small id="pairLeft"></small><small id="pairGives" class="lines"></small></div>
            <button class="btn" id="pairEnd"></button></div>
          <div class="row" id="pairQrRow" hidden><img class="qr" id="pairQr" alt=""><small id="lPairQr"></small></div>
          <div class="row" id="pairWebRow" hidden><small id="pairWeb"></small></div>
          <div class="row" id="pairDoneRow" hidden><span class="done" id="pairDone" role="status"></span></div>
          <div class="row end"><button class="btn primary" id="pairNew"></button></div>
        </div>
        <div class="row col" id="pairElsewhere" hidden><small id="lPairElsewhere"></small><code class="block" id="cPairCmd" dir="ltr"></code></div>
      </div>
    </div>
    <div class="card panel" id="pIptv" hidden>
      <div class="row"><div class="seg" id="iptvSeg" role="radiogroup"></div>
        <select id="iptvWhere" autocomplete="off" hidden><option value="home" id="oHome" selected></option><option value="away" id="oAway"></option></select></div>
      <div class="row col"><small id="lIptvHint"></small></div>
      <div class="row" id="iptvForm"><div class="what"><b id="lIptvName"></b></div>
        <input type="text" id="iptvName" maxlength="40" autocomplete="off"><button class="btn primary" id="iptvGo"></button></div>
      <div class="made" id="iptvMade" hidden>
        <div class="steps" id="awaySteps" hidden>
          <p id="lStep1"></p><p id="lStep2"></p>
          <img class="qr" id="awayQr" alt="">
          <p id="lStep3"></p>
        </div>
        <div class="login">
          <p id="lStep4" hidden></p>
          <div class="kv"><span id="lMadeServer"></span><code id="mServer" dir="ltr"></code><button class="btn" data-copy="mServer"></button></div>
          <div class="kv"><span id="lMadeUser"></span><code id="mUser" dir="ltr"></code><button class="btn" data-copy="mUser"></button></div>
          <div class="kv"><span id="lMadePass"></span><code id="mPass" dir="ltr"></code><button class="btn" data-copy="mPass"></button></div>
          <small id="lMadeOnce"></small>
          <div class="waiting" id="awayLine" role="status" hidden></div>
        </div>
      </div>
      <div class="row col" id="iptvLink"><small id="lIptvLink"></small>
        <div class="cp"><code id="aPlaylist" dir="ltr"></code><button class="btn" data-copy="aPlaylist"></button></div>
        <small id="lGuideIf"></small>
        <div class="cp"><code id="aGuide2" dir="ltr"></code><button class="btn" data-copy="aGuide2"></button></div></div>
    </div>
    <div class="card panel" id="pMedia" hidden>
      <div class="row col"><b dir="ltr">Plex</b><small id="lPlexSteps"></small>
        <div class="cp"><code id="aPlex" dir="ltr"></code><button class="btn" data-copy="aPlex"></button></div>
        <small id="lPlexThen"></small></div>
      <div class="row col"><b dir="ltr">Jellyfin · Emby</b><small id="lJellyHint"></small>
        <div class="cp"><code id="aTuner" dir="ltr"></code><button class="btn" data-copy="aTuner"></button></div>
        <div class="cp"><code id="aGuide" dir="ltr"></code><button class="btn" data-copy="aGuide"></button></div></div>
    </div>
  </section>
  <section id="sDevices" hidden><h2 id="hDevices"></h2>
    <div class="card" id="devices"></div>
  </section>
  <section id="sLogins" hidden><h2 id="hLogins"></h2>
    <div class="card">
      <div class="row col"><small id="lLoginsHint"></small></div>
      <div id="logins"></div>
      <details class="more" id="fLoginMore"><summary id="hLoginMore"></summary>
        <div class="row"><div class="what"><b id="lLoginName"></b></div>
          <input type="text" id="loginName" maxlength="64" autocomplete="off"></div>
        <div class="row"><div class="what"><b id="lLoginKind"></b></div>
          <select id="loginKind" aria-labelledby="lLoginKind"><option value="xtream" id="oXtream"></option><option value="metrics" id="oMetrics"></option><option value="subsonic" id="oSubsonic"></option></select></div>
        <div class="row" id="loginKidsRow"><div class="what"><b id="lLoginKids"></b><small id="lLoginNoKids" hidden></small></div>
          <label class="check"><input type="checkbox" id="loginKids" aria-labelledby="lLoginKids" aria-describedby="lLoginNoKids"></label></div>
        <div class="row" id="loginProfileRow" hidden><div class="what"><b id="lLoginProfile"></b></div>
          <select id="loginProfile" aria-labelledby="lLoginProfile"></select></div>
        <div class="row end"><button class="btn primary" id="loginNew"></button></div>
        <div class="row col" id="loginMade" hidden><small id="lLoginOnce"></small><code class="block" id="cLoginMade" dir="ltr"></code></div>
      </details>
    </div>
  </section>
  <details class="fold" id="fAdv"><summary id="hAdv"></summary>
  <section><h2 id="hSet"></h2>
    <div class="card">
      <div class="row"><div class="what"><b id="lName"></b><small id="lNameHint"></small></div>
        <input type="text" id="srvName" maxlength="40" autocomplete="off" spellcheck="false"
               placeholder="dopeIPTV" aria-labelledby="lName" aria-describedby="lNameHint"></div>
      <div class="row"><div class="what"><b id="lPort"></b><small id="lPortHint"></small></div>
        <input type="number" id="port" aria-labelledby="lPort" aria-describedby="lPortHint" min="1024" max="65535" inputmode="numeric"></div>
      <div class="row"><div class="what"><b id="lTuners"></b><small id="lTunersHint"></small></div>
        <input type="number" id="tuners" aria-labelledby="lTuners" aria-describedby="lTunersHint" min="0" max="64" inputmode="numeric"></div>
      <div class="row col"><div class="what"><b id="lSources"></b><small id="lSourcesHint"></small></div>
        <div id="sources"></div></div>
      <div class="row"><div class="what"><b id="lAdult"></b><small id="lAdultHint"></small></div>
        <label class="check"><input type="checkbox" id="adult" aria-labelledby="lAdult" aria-describedby="lAdultHint"></label></div>
      <div class="row"><div class="what"><b id="lXtream"></b><small id="lXtreamHint"></small></div>
        <label class="check"><input type="checkbox" id="xtream" aria-labelledby="lXtream" aria-describedby="lXtreamHint"></label></div>
      <div class="row"><div class="what"><b id="lWeb"></b><small id="lWebHint"></small></div>
        <label class="check"><input type="checkbox" id="web" aria-labelledby="lWeb" aria-describedby="lWebHint"></label></div>
      <div class="row"><div class="what"><b id="lMetrics"></b><small id="lMetricsHint"></small></div>
        <label class="check"><input type="checkbox" id="metrics" aria-labelledby="lMetrics" aria-describedby="lMetricsHint"></label></div>
      <div class="row end"><span class="note" id="savedNote" role="status" hidden></span><button class="btn primary" id="save"></button></div>
      <div class="row"><div class="what"><b id="lStrm"></b><small id="lStrmHint"></small></div>
        <span class="note" id="strmNote" role="status" hidden></span><button class="btn" id="strmForget"></button></div>
    </div>
  </section>
  <section><h2 id="hStart"></h2>
    <div class="card"><div class="row col"><small id="lStartHint"></small><code class="block" id="cmd" dir="ltr"></code></div></div>
  </section>
  </details>
  </div>
</main>
<script>@@SCRIPT@@</script>
</body>
</html>
"""

_CSS = """
:root{@@DARK@@;color-scheme:dark;--r:12px}
@media (prefers-color-scheme: light){:root{@@LIGHT@@;color-scheme:light}}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--text);
  font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Noto Sans",Ubuntu,Cantarell,Arial,sans-serif}
main{max-width:760px;margin:0 auto;padding:20px 16px 48px}
header{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:8px}
h1{font-size:22px;margin:0;flex:1;min-width:0}
h2{font-size:12px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;color:var(--muted);margin:26px 4px 8px}
[hidden]{display:none!important}
.pill{background:var(--btn);color:var(--text2);border-radius:999px;padding:5px 12px;font-size:13px;font-weight:600}
.pill.busy{background:var(--accent);color:var(--on-accent)}
.banner{background:var(--pane);color:var(--error);border-radius:var(--r);padding:12px 14px;margin:12px 0}
.card{background:var(--pane);border-radius:var(--r);overflow:hidden}
.row{display:flex;align-items:center;gap:12px;padding:12px 14px;flex-wrap:wrap}
.row+.row{box-shadow:inset 0 1px 0 var(--border)}
.row.col{flex-direction:column;align-items:stretch}
.row.col .what{flex:none}
.row.end{justify-content:flex-end}
.what{flex:1 1 220px;min-width:0;display:flex;flex-direction:column;gap:2px}
small{color:var(--muted);font-size:13px}
.lines{white-space:pre-line}
code{font:13px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--input);color:var(--text2);
  border-radius:8px;padding:7px 10px;word-break:break-all;flex:1 1 260px;min-width:0;user-select:all}
code.block{white-space:pre-wrap;flex:none}
.btn{font:inherit;font-size:14px;font-weight:600;border:0;border-radius:9px;padding:8px 14px;cursor:pointer;
  background:var(--btn);color:var(--text)}
.btn:hover{background:var(--btn-hover)}
.btn.primary{background:var(--accent);color:var(--on-accent)}
.btn:focus-visible,input:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
input[type=number]{font:inherit;width:120px;border:0;border-radius:9px;padding:8px 10px;background:var(--input);color:var(--text)}
input[type=text]{font:inherit;width:220px;max-width:100%;border:0;border-radius:9px;padding:8px 10px;background:var(--input);color:var(--text)}
input[type=text]:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
select{font:inherit;border:0;border-radius:9px;padding:8px 10px;background:var(--input);color:var(--text)}
select:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
code.code{font-size:26px;letter-spacing:3px;flex:none;align-self:flex-start;padding:6px 12px}
img.qr{width:200px;height:200px;flex:none;border-radius:8px;image-rendering:pixelated}
#pairQrRow small{flex:1 1 200px}
label.check{display:flex;align-items:center;gap:8px;padding:4px 0;cursor:pointer}
label.check input{accent-color:var(--accent);width:18px;height:18px}
.src{padding:6px 0}
.src+.src{box-shadow:inset 0 1px 0 var(--border)}
.cats{display:flex;flex-wrap:wrap;gap:2px 16px;padding:2px 0 6px 26px}
.chan{padding:12px 14px}
.chan+.chan{box-shadow:inset 0 1px 0 var(--border)}
.chan .body > b{display:block}
.chan .meta{color:var(--muted);font-size:13px}
.watchHead{display:flex;align-items:baseline;gap:4px 16px;flex-wrap:wrap;margin:24px 4px 8px}
.watchHead h2{flex:auto;margin:0}
.traffic,.viewer{font-size:13px;color:var(--text2);font-variant-numeric:tabular-nums}
.traffic b{font-size:16px;color:var(--text);margin-inline-start:6px;white-space:nowrap}
.viewer{display:flex;align-items:center;gap:10px;padding-top:10px;margin-top:10px;
  border-top:1px solid var(--border)}
.viewer .ic{width:32px;height:32px}
.viewer .ic svg{width:18px;height:18px}
.viewer .who{min-width:0;flex:auto;overflow-wrap:anywhere;unicode-bidi:plaintext}
.viewer b{color:var(--text)}
.viewer small{display:block;font-size:12px}
.viewer strong{white-space:nowrap}
.empty{padding:14px;color:var(--muted)}
.note{color:var(--ok);font-size:13px}
/* What it is doing: a dot that says it runs */
.pill::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;
  background:var(--ok);margin-inline-end:7px;vertical-align:1px}
.pill.busy::before{background:var(--on-accent)}
/* What plays: a card per channel, its letters on the accent, what is on and how far */
.chan{display:flex;gap:12px;align-items:flex-start}
.chan .body{flex:1;min-width:0}
.logo{flex:none;width:44px;height:44px;border-radius:10px;background:var(--accent);color:var(--on-accent);
  display:flex;align-items:center;justify-content:center;font-weight:700;font-size:15px;letter-spacing:.3px}
.logo.priv{background:var(--btn);color:var(--muted)}
.prog{margin-top:4px;font-size:14px;color:var(--text2)}
.bar{height:4px;border-radius:2px;background:var(--btn);margin-top:6px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--accent);border-radius:2px}
#musicProgress{width:100%;height:6px;accent-color:var(--accent)}
/* Connect a player: tiles, one panel open under them */
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}
.tile{font:inherit;color:var(--text);text-align:start;border:0;cursor:pointer;background:var(--pane);
  border-radius:var(--r);padding:14px;display:flex;align-items:center;gap:12px;position:relative;
  box-shadow:inset 0 0 0 2px transparent}
.tile:hover{background:var(--btn)}
.tile[aria-expanded=true]{box-shadow:inset 0 0 0 2px var(--accent)}
.tile:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.tile .tt{display:flex;flex-direction:column;gap:2px;min-width:0;flex:1}
.ic{flex:none;width:40px;height:40px;border-radius:50%;display:flex;align-items:center;justify-content:center;
  background:var(--btn);color:var(--accent)}
.ic svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.badge{background:var(--accent);color:var(--on-accent);border-radius:999px;padding:2px 8px;font-size:11px;font-weight:700}
input[type=number],input[type=text],select{box-shadow:inset 0 0 0 1px var(--border)}
.num{color:var(--muted);font-weight:600;margin-inline-end:8px;font-variant-numeric:tabular-nums;unicode-bidi:isolate}
.nm{unicode-bidi:isolate}
.logo.small{font-size:12px}
.badge:empty{display:none}
.panel{margin-top:10px}
/* A login made for an IPTV app, and a phone away's tunnel beside it */
.made{display:flex;flex-wrap:wrap;gap:12px 28px;padding:14px;box-shadow:inset 0 1px 0 var(--border)}
.made .steps{flex:0 1 260px}
.made .login{flex:1 1 300px;min-width:0}
.made p{margin:0 0 10px;color:var(--text)}
.made .steps img.qr{margin:2px 0 12px}
.cp{display:flex;align-items:center;gap:12px}
#iptvLink{box-shadow:inset 0 1px 0 var(--border)}
.kv{display:flex;align-items:center;gap:10px;padding:4px 0}
.kv > span{flex:none;width:88px;color:var(--muted);font-size:13px}
.kv code{font-size:15px;color:var(--text);flex:1 1 auto;word-break:normal;overflow-wrap:anywhere}
/* The logins' own form - a child's device, Prometheus - folded in their card */
details.more{box-shadow:inset 0 1px 0 var(--border)}
details.more > summary{cursor:pointer;list-style:none;display:flex;align-items:center;gap:8px;padding:12px 14px;
  font-weight:600;color:var(--text2)}
details.more > summary::-webkit-details-marker{display:none}
details.more > summary::before{content:"";width:7px;height:7px;border-inline-end:2px solid currentColor;
  border-bottom:2px solid currentColor;transform:rotate(-45deg);transition:transform .15s;margin-inline-end:4px}
[dir=rtl] details.more > summary::before{transform:rotate(45deg)}
details.more[open] > summary::before{transform:rotate(45deg)}
details.more > .row:first-of-type{box-shadow:inset 0 1px 0 var(--border)}
details.more > summary:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.login small{display:block;margin-top:8px}
.waiting{display:flex;align-items:center;gap:10px;margin-top:14px;color:var(--text)}
.waiting::before{content:"";flex:none;width:16px;height:16px;border-radius:50%;
  border:2px solid var(--btn);border-top-color:var(--accent);animation:spin 1s linear infinite}
.waiting.ok::before{animation:none;border:0;width:18px;height:18px;background:var(--ok)}
.waiting.ok{color:var(--ok);font-weight:600}
@keyframes spin{to{transform:rotate(360deg)}}
/* A choice of a few, side by side */
.seg{display:inline-flex;background:var(--input);border-radius:10px;padding:3px;gap:2px;flex-wrap:wrap}
.seg button{font:inherit;font-size:14px;border:0;background:transparent;color:var(--text2);border-radius:8px;
  padding:6px 12px;cursor:pointer}
.seg button[aria-checked=true]{background:var(--accent);color:var(--on-accent);font-weight:600}
.seg button:disabled{opacity:.45;cursor:default}
.seg button:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
/* Switches where a setting is on or off */
.row > label.check input{appearance:none;-webkit-appearance:none;width:42px;height:24px;border-radius:12px;
  background:var(--btn);position:relative;cursor:pointer;margin:0;transition:background .15s}
.row > label.check input::after{content:"";position:absolute;top:3px;inset-inline-start:3px;width:18px;height:18px;
  border-radius:50%;background:var(--text2);transition:transform .15s}
.row > label.check input:checked{background:var(--accent)}
.row > label.check input:checked::after{transform:translateX(18px);background:var(--on-accent)}
[dir=rtl] .row > label.check input:checked::after{transform:translateX(-18px)}
.row > label.check input:disabled{opacity:.45;cursor:default}
.row > label.check input:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
/* A device that asked for the tuner, to be let in */
.ask{display:flex;align-items:center;gap:12px;padding:12px 14px;flex-wrap:wrap}
.ask+.ask{box-shadow:inset 0 1px 0 var(--border)}
.ask .what{flex:1 1 240px}
.done{color:var(--ok);font-weight:600}
/* The rest, folded away */
details.fold{margin-top:26px}
details.fold > summary{cursor:pointer;list-style:none;display:flex;align-items:center;gap:8px;
  font-size:15px;font-weight:600;color:var(--text2);padding:12px 14px;background:var(--pane);border-radius:var(--r)}
details.fold > summary::-webkit-details-marker{display:none}
details.fold > summary::before{content:"";width:8px;height:8px;border-inline-end:2px solid currentColor;
  border-bottom:2px solid currentColor;transform:rotate(-45deg);transition:transform .15s;margin-inline-end:4px}
[dir=rtl] details.fold > summary::before{transform:rotate(45deg)}
details.fold[open] > summary::before{transform:rotate(45deg)}
details.fold > summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
@media (prefers-reduced-motion: reduce){*{transition:none!important}}
@media (max-width:520px){.tiles{grid-template-columns:1fr}main{padding:16px 12px 40px}
  .kv{flex-wrap:wrap;gap:4px 10px}.kv > span{width:100%}}
"""

_JS = r"""
"use strict";
const W = @@WORDS@@;
const $ = (id) => document.getElementById(id);
const token = new URLSearchParams(location.search).get("token") || "";
// The session the person allowed this browser: this tab's alone, and this
// origin's - so this port's - in sessionStorage; never a cookie.
const KEPT = "dopeiptv_session";
function keptSession() { try { return sessionStorage.getItem(KEPT) || ""; } catch (e) { return ""; } }
function keepSession(v) {
  try { if (v) sessionStorage.setItem(KEPT, v); else sessionStorage.removeItem(KEPT); } catch (e) {}
}
let session = token ? "" : keptSession();
let settings = null, cats = {}, asking = null, askTimer = null, started = false;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function fill(s, vals) { return s.replace(/\{(\w+)\}/g, (m, k) => (k in vals ? String(vals[k]) : m)); }
async function api(path, body) {
  // Opened by its address with the token: that token; else the session
  // the person allowed this browser (ask).
  const opts = {headers: {}, cache: "no-store", credentials: "omit"};
  if (token) opts.headers["X-Dopeiptv-Token"] = token;
  else if (session) opts.headers["X-Dopeiptv-Session"] = session;
  if (body !== undefined) {
    opts.method = "POST"; opts.body = JSON.stringify(body);
    opts.headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, opts);
  if (r.status === 401 && !token) { session = ""; keepSession(""); ask(); }
  if (!r.ok) {
    // What the server says it refused, for the places that show it (words).
    const e = new Error(String(r.status));
    try {
      const j = await r.json();
      if (j && typeof j.error === "string") e.words = j.error;
      if (j && typeof j.code === "string") e.code = j.code;
    } catch (x) {}
    throw e;
  }
  return r.json();
}

// No session yet: ask to be allowed, show the code, look again until the
// person allowed this browser on the server's computer (or it ran out).
function askShow(gone) {
  $("app").hidden = true; $("sAsk").hidden = false; banner("");
  $("askCodeRow").hidden = !!gone; $("askGoneRow").hidden = !gone; $("askAgainRow").hidden = !gone;
  if (gone) $("lAskGone").textContent = gone;
}
async function ask() {
  if (asking) return;
  asking = {request: "", until: 0};
  askShow("");
  $("askCode").textContent = ""; $("askLeft").textContent = "";
  let r;
  try {
    r = await fetch("api/page/ask", {method: "POST", cache: "no-store", body: "{}", credentials: "omit",
                                     headers: {"Content-Type": "application/json"}});
  } catch (e) { asking = null; askShow(W.srv_offline); return; }
  if (!r.ok) { asking = null; askShow(r.status === 429 || r.status === 503 ? W.srv_ask_busy : W.srv_offline); return; }
  const a = await r.json();
  asking = {request: String(a.request || ""), until: Date.now() + Number(a.seconds || 0) * 1000};
  $("askCode").textContent = String(a.code || ""); $("cAsk").textContent = String(a.command || "");
  if (!askTimer) askTimer = setInterval(askLeft, 1000);
  askLeft();
  setTimeout(askWait, 1500);
}
function askLeft() {
  if (!asking || !asking.until) return;
  const left = Math.max(0, Math.round((asking.until - Date.now()) / 1000));
  $("askLeft").textContent = fill(W.srv_pair_left,
    {time: Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0")});
}
function askGone(words) {
  asking = null; if (askTimer) clearInterval(askTimer); askTimer = null;
  askShow(words);
}
async function askWait() {
  if (!asking || !asking.request) return;
  if (Date.now() > asking.until + 5000) { askGone(W.srv_ask_gone); return; }
  let r;
  try {
    r = await fetch("api/page/wait", {cache: "no-store", credentials: "omit",
                                      headers: {"X-Dopeiptv-Request": asking.request}});
  } catch (e) { setTimeout(askWait, 3000); return; }
  if (!r.ok) { askGone(W.srv_ask_gone); return; }
  const a = await r.json();
  if (a.state === "allowed" && a.session) { allowed(a); return; }
  setTimeout(askWait, 1500);
}
function allowed(a) {
  session = String(a.session); keepSession(session);
  asking = null; if (askTimer) clearInterval(askTimer); askTimer = null;
  $("sAsk").hidden = true; $("app").hidden = false;
  start();
}
function banner(text) { $("banner").textContent = text || ""; $("banner").hidden = !text; }
function mins(s) { return fill(W.srv_minutes, {n: Math.max(1, Math.round(s / 60))}); }

function initials(name) {
  // A short first word is the channel's own short name ("SVT1"); else the
  // first letters of its first two words.
  const words = String(name || "").replace(/[^\p{L}\p{N} ]+/gu, " ").trim().split(/\s+/).filter(Boolean);
  if (!words.length) return "?";
  if (words[0].length <= 4) return words[0].toUpperCase();
  return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
}
function hm(t) {
  try { return new Date(t * 1000).toLocaleTimeString(document.documentElement.lang || undefined,
                                                      {hour: "2-digit", minute: "2-digit"}); }
  catch (e) { return ""; }
}
function share(a, b) { return Math.max(0, Math.min(100, (Date.now() / 1000 - a) / Math.max(1, b - a) * 100)); }
function tick() {
  // How far what is on has got, moved on each second between the polls.
  for (const i of document.querySelectorAll(".bar i[data-a]")) {
    i.style.width = share(Number(i.dataset.a), Number(i.dataset.b)).toFixed(1) + "%";
  }
}
function dataSize(n) {
  const [scale, unit] = n >= 1e12 ? [1e12, "TB"] : n >= 1e9 ? [1e9, "GB"] : [1e6, "MB"];
  return (n / scale).toLocaleString(document.documentElement.lang || undefined,
    {maximumFractionDigits: 2}) + " " + unit;
}
function viewer(v, direct) {
  const labels = new Map([["phone", W.srv_phone], ["desktop", W.srv_desktop], ["tablet", W.srv_tablet],
    ["apple-tv", "Apple TV"], ["android-tv", "Android TV"], ["xtream", "Xtream"],
    ["hdhr", "HDHomeRun"], ["m3u", "M3U"], ["web", "Web"], ["cli", "CLI"]]);
  const kind = labels.get(v.kind), line = el("div", "viewer"), who = el("div", "who");
  const badge = el("span", "ic");
  badge.appendChild(icon(v.kind === "phone" ? "app" : v.kind === "tablet" ? "tablet" : "tv"));
  who.appendChild(el("b", "", v.device || kind || W.srv_a_device));
  const details = [v.device && kind, v.client, mins(v.since)].filter(Boolean);
  who.appendChild(el("small", "", details.join(" · ")));
  line.append(badge, who);
  if (!direct) {
    const sent = el("strong", "", dataSize(v.bytes ?? (v.mb || 0) * 1e6));
    sent.dir = "ltr"; line.appendChild(sent);
  }
  return line;
}
function showLibrary(lib) {
  $("sLibrary").hidden = !lib;
  if (!lib) return;
  $("hLibrary").textContent = W.srv_lib_card;
  $("videoCounts").textContent = fill(lib.walking ? W.srv_lib_walking : W.srv_lib_found, lib);
  if (!lib.walking && lib.video_limited) $("videoCounts").textContent += " · " + W.srv_video_limited;
  const m = lib.music, line = $("musicCounts"), bar = $("musicProgress");
  line.hidden = !m;
  bar.hidden = !(m && m.walking && m.total);
  if (!m) return;
  const words = [];
  if (m.walking) {
    words.push(W.music_walking);
    if (m.folders > 1) words.push(W.set_card_folder + " " + m.folder + "/" + m.folders);
    if (m.total) {
      words.push(W.music_songs + " " + m.read + "/" + m.total);
      bar.max = m.total;
      bar.value = m.read;
    }
  } else {
    if (m.tracks) {
      for (const [k, n] of [["artists", m.artists], ["albums", m.albums], ["songs", m.tracks]]) {
        words.push(fill(W["music_count_" + k + (n === 1 ? "_one" : "")], {n}));
      }
    } else if (!m.failed) words.push(W.srv_music_empty);
    if (m.failed) words.push(m.limited ? W.srv_music_limited : W.srv_music_failed);
    if (m.left_out) words.push(fill(W.srv_left_out, {n: m.left_out}));
  }
  const text = words.join(" · ");
  if (line.textContent !== text) line.textContent = text;
}
function showStatus(st) {
  showLibrary(st.library);
  const busy = st.in_use > 0;
  $("usage").textContent = fill(W.srv_in_use, {n: st.in_use, total: st.tuners});
  $("usage").classList.toggle("busy", busy);
  const box = $("watch");
  box.textContent = "";
  $("sentTotal").textContent = dataSize(st.sent_bytes || 0);
  const readers = st.readers || [];
  if (!st.channels.length && !readers.length) { box.appendChild(el("div", "empty", W.srv_nobody)); }
  for (const ch of st.channels) {
    const d = el("div", "chan");
    const name = ch.private ? W.private_menu : (ch.name || ch.stream);
    const short = ch.private ? "·" : initials(name);
    d.appendChild(el("div", (ch.private ? "logo priv" : "logo") + (short.length > 2 ? " small" : ""), short));
    const body = el("div", "body"), title = el("b");
    if (ch.number && !ch.private) title.appendChild(el("span", "num", String(ch.number)));
    title.appendChild(el("span", "nm", name));
    body.appendChild(title);
    if (ch.now && typeof ch.now.title === "string") {
      body.appendChild(el("div", "prog", ch.now.title + " · " + hm(ch.now.start) + "–" + hm(ch.now.stop)));
      const bar = el("div", "bar"), fillBar = el("i");
      fillBar.dataset.a = String(ch.now.start); fillBar.dataset.b = String(ch.now.stop);
      bar.appendChild(fillBar); body.appendChild(bar);
    }
    const state = W["srv_state_" + ch.state] || ch.state;
    const meta = [ch.source_name || ch.source, state, mins(ch.since)];
    if (ch.shared) meta.push(W.srv_shared);
    body.appendChild(el("div", "meta", meta.join(" · ")));
    for (const v of ch.viewers) body.appendChild(viewer(v, ch.state === "direct"));
    d.appendChild(body);
    box.appendChild(d);
  }
  for (const [type, name] of [["library", W.nav_local], ["recording", W.nav_recordings],
                              ["movie", W.nav_movies + " · " + W.nav_series]]) {
    const active = readers.filter(v => v.type === type);
    if (!active.length) continue;
    const d = el("div", "chan"), body = el("div", "body");
    body.appendChild(el("b", "", name));
    for (const v of active) body.appendChild(viewer(v, false));
    d.appendChild(body); box.appendChild(d);
  }
  tick();
  $("aTuner").textContent = st.addresses.tuner;
  $("aPlaylist").textContent = st.addresses.playlist;
  $("aGuide").textContent = st.addresses.guide;
  $("aGuide2").textContent = st.addresses.guide;
  $("aPlex").textContent = st.addresses.plex || "";
  showAsking(st.asking || []);
  showRecordings(st.recordings);
  showHeld(st.sync_held);
}

// A home device the tuner turned down for want of its token - Plex, say -
// let in by its address with a click, after asking; or not asked again.
let askingKey = "";
function showAsking(list) {
  // Drawn again only when it changed: every look, three seconds apart, took
  // the keyboard off its buttons.
  const key = JSON.stringify(list), box = $("askingBox");
  if (key === askingKey) return;
  askingKey = key;
  box.textContent = "";
  $("sAsking").hidden = !list.length;
  for (const a of list) {
    if (typeof a.address !== "string") continue;
    const who = typeof a.player === "string" && a.player ? a.player : W.srv_a_device;
    const r = el("div", "ask");
    r.appendChild(el("span", "ic", "")).appendChild(icon("server"));
    const w = el("div", "what");
    w.appendChild(el("b", "", fill(W.srv_tuner_asks, {player: who, address: a.address})));
    r.appendChild(w);
    const no = el("button", "btn", W.option_no), yes = el("button", "btn primary", W.srv_let_in);
    no.addEventListener("click", () => letIn(a.address, false));
    yes.addEventListener("click", () => {
      if (confirm(fill(W.srv_let_in_ask, {player: who, address: a.address}))) letIn(a.address, true);
    });
    r.append(no, yes);
    box.appendChild(r);
  }
}
async function letIn(address, allow) {
  try { showAsking((await api("api/let_in", {address: address, allow: allow})).asking || []); }
  catch (e) { banner(W.srv_offline); }
}

// The players' tiles: one panel open under them at a time.
const ICONS = {
  tablet: ["M3 5h18v14H3z", "M12 16h.01"],
  app: ["M7 3h10a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z", "M11 18h2"],
  plex: ["M8 5l11 7-11 7z"],
  server: ["M4 5h16v5H4z", "M4 14h16v5H4z", "M8 7.5h.01", "M8 16.5h.01"],
  tv: ["M3 6h18v11H3z", "M8 21h8", "M12 17v4"],
  key: ["M15 7a4 4 0 1 1-3.5 6L5 19.5V22h3v-2h2v-2h2l1-1", "M16 8h.01"],
};
function icon(name) {
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  for (const d of ICONS[name] || []) {
    const path = document.createElementNS(ns, "path"); path.setAttribute("d", d); svg.appendChild(path);
  }
  return svg;
}
function openPanel(id) {
  for (const t of document.querySelectorAll(".tile")) {
    const mine = t.dataset.panel === id && t.getAttribute("aria-expanded") !== "true";
    t.setAttribute("aria-expanded", mine ? "true" : "false");
    $(t.dataset.panel).hidden = !mine;
  }
  if ($("pIptv").hidden) iptvForget();
}

// A choice of a few as a row of buttons, for a select kept as it was.
function segmented(select, holder) {
  holder.textContent = "";
  for (const o of select.options) {
    const b = el("button", "", o.textContent);
    b.type = "button"; b.setAttribute("role", "radio"); b.dataset.value = o.value;
    b.addEventListener("click", () => {
      select.value = o.value; segSync(select, holder); select.dispatchEvent(new Event("change"));
    });
    holder.appendChild(b);
  }
  segSync(select, holder);
}
function segKeys(holder) {
  // The arrows go from one choice to the next, as in any row of radio buttons.
  holder.addEventListener("keydown", (e) => {
    const rtl = document.documentElement.dir === "rtl", all = [...holder.children].filter((b) => !b.disabled);
    const by = {ArrowRight: rtl ? -1 : 1, ArrowLeft: rtl ? 1 : -1, ArrowDown: 1, ArrowUp: -1}[e.key];
    const at = all.indexOf(e.target);
    if (!by || at < 0) return;
    e.preventDefault();
    const to = all[(at + by + all.length) % all.length];
    to.click(); to.focus();
  });
}
function segSync(select, holder) {
  for (const b of holder.children) {
    b.setAttribute("aria-checked", b.dataset.value === select.value ? "true" : "false");
    b.disabled = select.disabled;
  }
}

// Other IPTV apps: a login of their own (Xtream Codes, server_api's
// new_credential), at home, or with a WireGuard tunnel for a phone away
// (away_phone) while WireGuard runs - its QR and password in that answer
// alone, shown once and forgotten as the choice changes. Xtream turned on
// first where it is off, as the page's settings stand; nothing else saved.
let awayOn = false, awayWait = "", awayTimer = null, awayUntil = 0;
function iptvSync() {
  const away = $("iptvWhere").value === "away", off = away && !awayOn;
  $("lIptvHint").textContent = !away ? W.srv_iptv_hint
    : off ? fill(W.srv_away_off, {where: [W.settings_title, W.hs_title, W.guide_away_title].join(" › ")})
    : W.srv_iptv_away_hint;
  $("iptvForm").hidden = off;
  $("iptvGo").textContent = away ? W.guide_away_add : W.srv_xtream_make;
  $("iptvLink").hidden = away;
  $("iptvName").placeholder = away ? W.guide_away_name_example : "";
}
function iptvForget() {
  // What was shown once, gone: the password, the tunnel's QR, the wait.
  $("iptvMade").hidden = true;
  for (const id of ["mServer", "mUser", "mPass"]) $(id).textContent = "";
  $("awayQr").removeAttribute("src");
  awayWait = "";
  if (awayTimer) { clearTimeout(awayTimer); awayTimer = null; }
}
async function xtreamOn() {
  if (!settings || settings.xtream) return true;
  const sources = {};
  for (const src of settings.sources) if (src.served) sources[src.id] = src.categories || [];
  try {
    await api("api/settings", {port: settings.port, tuners: settings.tuners, sources: sources,
                               adult: !!settings.adult, xtream: true, metrics: !!settings.metrics});
    settings.xtream = true; $("xtream").checked = true; loginsShown();
    return true;
  } catch (e) { banner(W.srv_offline); return false; }
}
async function iptvGo() {
  const away = $("iptvWhere").value === "away", name = $("iptvName").value.trim();
  if (!name) { $("iptvName").focus(); return; }
  if (!(await xtreamOn())) return;
  iptvForget();
  let st;
  try {
    banner("");
    st = await api("api/logins", away ? {away: true, name: name} : {kind: "xtream", name: name});
  } catch (e) {
    if (e.code === "wg_off") { awayOn = false; iptvSync(); return; }
    banner(e.words || W.srv_offline); return;
  }
  const m = st.made;
  showLogins(Object.assign({}, st, {made: null}));
  $("iptvName").value = "";
  if (!m) return;
  $("mServer").textContent = away ? m.server : st.base;
  $("mUser").textContent = m.username; $("mPass").textContent = m.password;
  $("awaySteps").hidden = !away; $("lStep4").hidden = !away;
  $("lMadeOnce").textContent = away ? W.guide_away_once : W.srv_password_once;
  $("awayLine").hidden = !away;
  if (away) {
    $("awayQr").src = m.qr_image;
    awayWait = m.public; awayUntil = Date.now() + 15 * 60 * 1000;
    awayShow(false); awayTimer = setTimeout(awayLook, 3000);
  }
  $("iptvMade").hidden = false;
}
function awayShow(come) {
  $("awayLine").textContent = come ? W.guide_away_connected : W.guide_away_waiting;
  $("awayLine").classList.toggle("ok", come);
}
async function awayLook() {
  // The phone away come in: its handshake, asked every few seconds while
  // the page waits for it - for a quarter of an hour at most.
  awayTimer = null;
  if (!awayWait) return;
  let come = false;
  try {
    const st = await api("api/logins");
    awayOn = !!(st.away && st.away.running);
    come = !!(st.away && (st.away.connected || []).includes(awayWait));
  } catch (e) {}
  if (!awayWait) return;
  awayShow(come);
  if (!come && Date.now() < awayUntil) awayTimer = setTimeout(awayLook, 3000);
}

function showHeld(h) {
  // Connection settings from sync that wait for a person: how many, and the
  // command on this computer that shows them - nothing to answer here.
  $("sHeld").hidden = !h;
  if (!h) return;
  $("lHeld").textContent = fill(h.n === 1 ? W.srv_sync_held_one : W.srv_sync_held, {n: h.n});
  $("cHeld").textContent = h.command;
}

function when(t) {
  try {
    return new Date(t * 1000).toLocaleString(document.documentElement.lang || undefined,
      {weekday: "short", hour: "2-digit", minute: "2-digit"});
  } catch (e) { return new Date(t * 1000).toLocaleString(); }
}
function showRecordings(r) {
  // What the server records (dopeiptv --server): none for the window's server.
  $("sRec").hidden = !r;
  if (!r) return;
  const box = $("recs");
  box.textContent = "";
  const rows = (r.now || []).concat(r.next || []);
  if (!rows.length) { box.appendChild(el("div", "empty", W.rec_no_upcoming)); return; }
  for (const j of rows) {
    const d = el("div", "chan");
    d.appendChild(el("b", "", j.private ? W.private_menu : (j.title || j.channel)));
    const meta = [];
    if (j.channel && !j.private && j.title) meta.push(j.channel);
    if (j.source_name) meta.push(j.source_name);
    if (j.state === "recording") meta.push(W.rec_status_recording + " · " + mins(j.since));
    else if (j.state === "held") meta.push(W.rec_waiting_room);
    else meta.push(W.rec_upcoming + " · " + when(j.start));
    if (j.by === "window") meta.push(W.srv_rec_by_app);
    d.appendChild(el("div", "meta", meta.join(" · ")));
    box.appendChild(d);
  }
  if (r.more) box.appendChild(el("div", "empty", fill(W.notice_more, {n: r.more})));
}

function catList(src, holder) {
  holder.textContent = "";
  const all = !src.categories;
  const allBox = el("label", "check");
  const a = el("input"); a.type = "checkbox"; a.checked = all;
  allBox.append(a, el("span", "", W.srv_all_categories));
  holder.appendChild(allBox);
  const wrap = el("div", "cats"); wrap.hidden = all;
  holder.appendChild(wrap);
  a.addEventListener("change", async () => {
    wrap.hidden = a.checked;
    src.categories = a.checked ? null : (src.categories || []);
    if (!a.checked && !cats[src.id]) {
      try { cats[src.id] = (await api("api/categories?source=" + encodeURIComponent(src.id))).categories; }
      catch (e) { cats[src.id] = []; }
      drawCats(src, wrap);
    }
  });
  if (!all) {
    api("api/categories?source=" + encodeURIComponent(src.id))
      .then((r) => { cats[src.id] = r.categories; drawCats(src, wrap); }).catch(() => {});
  }
}
function drawCats(src, wrap) {
  wrap.textContent = "";
  for (const c of cats[src.id] || []) {
    const l = el("label", "check");
    const b = el("input"); b.type = "checkbox";
    b.checked = (src.categories || []).includes(c.id);
    b.addEventListener("change", () => {
      const set = new Set(src.categories || []);
      if (b.checked) set.add(c.id); else set.delete(c.id);
      src.categories = [...set];
    });
    l.append(b, el("span", "", c.name));
    wrap.appendChild(l);
  }
}

function showSettings(s) {
  settings = s;
  $("srvName").value = s.name || "";
  $("port").value = s.port; $("tuners").value = s.tuners; $("adult").checked = !!s.adult;
  $("xtream").checked = !!s.xtream; $("metrics").checked = !!s.metrics; $("web").checked = !!s.web;
  loginsShown();
  $("lTunersHint").textContent = W.srv_tuners_hint;
  $("cmd").textContent = s.command;
  // No source yet: how one comes in, from a terminal on this computer.
  $("sAdd").hidden = s.sources.length > 0;
  $("cPair").textContent = (s.add || {}).pair || "";
  $("cRestore").textContent = (s.add || {}).restore || "";
  const box = $("sources");
  box.textContent = "";
  if (!s.sources.length) { box.appendChild(el("div", "empty", W.srv_no_sources)); return; }
  for (const src of s.sources) {
    const d = el("div", "src");
    const l = el("label", "check");
    const b = el("input"); b.type = "checkbox"; b.checked = src.served;
    l.append(b, el("b", "", src.name));
    d.appendChild(l);
    const inner = el("div"); inner.hidden = !src.served;
    d.appendChild(inner);
    b.addEventListener("change", () => { src.served = b.checked; inner.hidden = !b.checked; });
    catList(src, inner);
    box.appendChild(d);
  }
}

async function save() {
  const sources = {};
  for (const src of settings.sources) if (src.served) sources[src.id] = src.categories || [];
  const body = {name: $("srvName").value, port: Number($("port").value),
                tuners: Number($("tuners").value), sources: sources,
                adult: $("adult").checked, xtream: $("xtream").checked,
                metrics: $("metrics").checked, web: $("web").checked};
  try {
    const r = await api("api/settings", body);
    // The name as the server keeps it: made plain, the default for none.
    if (typeof r.name === "string") { $("srvName").value = r.name; settings.name = r.name; }
    $("savedNote").textContent = W.srv_saved; $("savedNote").hidden = false;
    setTimeout(() => { $("savedNote").hidden = true; }, 2500);
    if (r.port && r.port !== Number(location.port || 80)) {
      setTimeout(() => { location.port = String(r.port); }, 800);
    }
  } catch (e) {
    // A port the API or another of the app's servers holds, or one in use
    // on the server's computer: said so, the field left as typed - nothing
    // was stored.
    const said = {port_refused: W.hs_adm_port_refused, port_taken: W.hs_adm_port_taken};
    banner(said[e.code] || W.srv_offline);
  }
}

// Pair a device: a code for the API's pairing - made and shown only to this
// page opened on the server's own computer (the server says "here"); else
// the command that makes one there.
let pair = null, pairTimer = null, pairLooking = false;
function showPair(p) {
  $("sPair").hidden = !p.running;
  if (!p.running) return;
  $("pairHere").hidden = !p.here;
  $("pairElsewhere").hidden = !!p.here;
  $("cPairCmd").textContent = p.command || "";
  // A kids device belongs to one of the household's kids profiles.
  const profiles = p.profiles || [], sel = $("pairProfile"), was = sel.value;
  sel.textContent = "";
  for (const k of profiles) {
    const o = el("option", "", k.name); o.value = k.id; sel.appendChild(o);
  }
  if (was) sel.value = was;
  $("pairKids").disabled = !profiles.length;
  if (!profiles.length) $("pairKids").checked = false;
  $("lPairNoKids").hidden = profiles.length > 0;
  kidsChanged();
  // "Also from away": asked here, unticked until the person ticks it; on
  // once the device has paired. Said as on when it is already.
  const awayOn = p.away_on === true;
  $("pairAwayRow").hidden = p.away_offered !== true;
  $("pairAway").disabled = awayOn;
  if (awayOn) $("pairAway").checked = true;
  else if ($("pairAway").dataset.on === "1") $("pairAway").checked = false;
  $("pairAway").dataset.on = awayOn ? "1" : "";
  $("lPairAwayHint").textContent = awayOn ? W.srv_pair_away_on : W.srv_pair_away_hint;
  if (pair && !p.code && pair.until - Date.now() > 3000) {
    // The code went before its time: a device paired with it.
    $("pairDone").textContent = W.srv_pair_done; $("pairDoneRow").hidden = false;
    setTimeout(() => { $("pairDoneRow").hidden = true; }, 8000);
    lookAtDevices();
  }
  pair = p.code ? {code: p.code, until: Date.now() + p.left * 1000,
                   scope: ["watch", "record", "admin"].indexOf(p.scope) >= 0 ? p.scope : "",
                   kids: p.kids === true, away: p.away === true, control: p.control === true,
                   recordings: p.recordings === true,
                   qr: typeof p.qr_image === "string" && p.qr_image.indexOf("data:image/svg+xml;base64,") === 0
                     ? p.qr_image : "",
                   web: typeof p.web === "string" ? p.web : ""} : null;
  drawPair();
}
function drawPair() {
  const left = pair ? Math.max(0, Math.round((pair.until - Date.now()) / 1000)) : 0;
  if (pair && left <= 0) pair = null;
  $("pairCodeRow").hidden = !pair;
  // Its QR beside it (the code and this server's key in it), from the server
  // as a picture of its own: an <img> runs nothing.
  $("pairQrRow").hidden = !(pair && pair.qr);
  // A web browser pairs with the same code, where the web player is on.
  $("pairWebRow").hidden = !(pair && pair.web);
  $("pairWeb").textContent = pair && pair.web ? fill(W.srv_pair_web, {address: pair.web}) : "";
  if (!(pair && pair.qr)) $("pairQr").removeAttribute("src");
  if (!pair) { if (pairTimer) clearInterval(pairTimer); pairTimer = null; return; }
  // Looked at again every few seconds while it shows: paired, or ended elsewhere.
  if (left % 3 === 0 && !pairLooking) {
    pairLooking = true;
    api("api/pair").then(showPair).catch(() => {}).finally(() => { pairLooking = false; });
  }
  if (pair.qr && $("pairQr").getAttribute("src") !== pair.qr) $("pairQr").src = pair.qr;
  if ($("pairCode").textContent !== pair.code) $("pairCode").textContent = pair.code;
  // What a device that pairs with it may - said with the code, whatever the
  // choice above says now.
  const may = {watch: W.srv_pair_watch, record: W.srv_pair_record, admin: W.srv_pair_admin}[pair.scope];
  // Each further thing it may on a line of its own: the sentences end
  // differently in every language.
  const more = [];
  if (pair.recordings && pair.scope === "watch" && !pair.kids) more.push(W.hs_dev_recordings);
  if (pair.control && pair.scope !== "admin") more.push(W.srv_pair_control_gives);
  if (pair.away) more.push(W.srv_pair_away_gives);
  $("pairGives").textContent = may ? [fill(pair.kids ? W.srv_pair_gives_kids : W.srv_pair_gives,
                                           {scope: may}), ...more].join("\n") : "";
  $("pairLeft").textContent = fill(W.srv_pair_left,
    {time: Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0")});
  if (!pairTimer) pairTimer = setInterval(drawPair, 1000);
}
function kidsChanged() {
  const kids = $("pairKids").checked;
  $("pairScope").disabled = kids;
  if (kids) $("pairScope").value = "watch";
  segSync($("pairScope"), $("pairSeg"));
  $("pairProfileRow").hidden = !kids;
  // Changing this computer's channel: ticked for any device but a child's,
  // which never may; a device that may run the server may anyway.
  const admin = $("pairScope").value === "admin";
  $("pairControlRow").hidden = kids;
  $("pairControl").disabled = admin;
  if (admin) $("pairControl").checked = true;
  // Seeing the recordings: asked for one that watches alone - one that
  // records or runs the server sees them, a child's device never.
  const watches = $("pairScope").value === "watch";
  $("pairRecRow").hidden = kids;
  $("pairRec").disabled = !watches;
  if (!watches) $("pairRec").checked = true;
  else if ($("pairRec").dataset.held === "1") $("pairRec").checked = false;
  $("pairRec").dataset.held = watches ? "" : "1";
}
async function pairNew() {
  $("pairDoneRow").hidden = true;
  const kids = $("pairKids").checked;
  const body = {scope: kids ? "watch" : $("pairScope").value, kids: kids};
  if (kids) body.profile = $("pairProfile").value;
  body.recordings = !kids && $("pairRec").checked;
  body.control = !kids && $("pairControl").checked;
  if (!$("pairAwayRow").hidden && !$("pairAway").disabled && $("pairAway").checked) body.away = true;
  try { showPair(await api("api/pair", body)); }
  catch (e) { banner(W.srv_offline); }
}
async function pairEnd() {
  try { showPair(await api("api/pair", {end: true})); } catch (e) { banner(W.srv_offline); }
}

// Logins for players and Prometheus: listed, one made - its secret in that
// answer alone, shown once -, one revoked after asking.
function showLogins(st) {
  loginCount = st.logins.length; musicShared = !!st.music; loginsShown();
  if (st.away) { const was = awayOn; awayOn = !!st.away.running; if (was !== awayOn) iptvSync(); }
  const box = $("logins");
  box.textContent = "";
  if (!st.logins.length) box.appendChild(el("div", "empty", W.srv_login_none));
  for (const d of st.logins) {
    const r = el("div", "row");
    const w = el("div", "what");
    w.appendChild(el("b", "", d.name));
    const kind = d.kind === "metrics" ? W.srv_login_metrics : d.kind === "subsonic" ? W.srv_login_subsonic
      : W.srv_login_xtream;
    w.appendChild(el("small", "", [kind, usedWords(d.seen)].join(" · ")));
    const b = el("button", "btn", W.srv_login_revoke);
    b.setAttribute("aria-label", W.srv_login_revoke + ": " + d.name);
    b.addEventListener("click", async () => {
      if (!confirm(fill(W.srv_login_revoke_ask, {name: d.name}))) return;
      try { $("loginMade").hidden = true; showLogins(await api("api/logins", {revoke: d.id})); }
      catch (e) { banner(e.words || W.srv_offline); }
    });
    r.append(w, b);
    box.appendChild(r);
  }
  showDevices(st.devices || []);
  const profiles = st.profiles || [], sel = $("loginProfile"), was = sel.value;
  sel.textContent = "";
  for (const k of profiles) { const o = el("option", "", k.name); o.value = k.id; sel.appendChild(o); }
  if (was) sel.value = was;
  $("loginKids").disabled = !profiles.length;
  if (!profiles.length) $("loginKids").checked = false;
  $("lLoginNoKids").hidden = profiles.length > 0;
  loginKindChanged();
  const m = st.made;
  if (m) {
    const lines = m.token ? [W.nerd_remote_token + ": " + m.token]
      : m.key ? [W.login_server + ": " + st.base, W.srv_login_api_key + ": " + m.key]
      : [W.login_server + ": " + st.base, W.login_username + ": " + m.username,
         W.login_password + ": " + m.password];
    $("lLoginOnce").textContent = m.key ? W.srv_subsonic_once : W.srv_login_once;
    $("cLoginMade").textContent = lines.join("\n");
    $("loginMade").hidden = false;
  }
}
// The paired devices - the dopeIPTV apps and the web browsers -, each in
// words with Remove after asking; drawn again only when they changed, so a
// button under the pointer stays where it is. Every name set as text.
const KIND_WORDS = {desktop: "hs_dev_app_desktop", phone: "hs_dev_app_phone",
  tablet: "hs_dev_app_tablet", "apple-tv": "hs_dev_app_apple_tv",
  "android-tv": "hs_dev_app_android_tv", web: "hs_dev_app_web", cli: "hs_dev_cli",
  browser: "srv_login_browser"};
function usedWords(day) {
  if (typeof day !== "string" || !/^\d{4}-\d\d-\d\d$/.test(day)) return W.hs_dev_used_never;
  const n = Math.round((Date.parse(new Date().toISOString().slice(0, 10)) - Date.parse(day)) / 864e5);
  if (!Number.isFinite(n)) return W.hs_dev_used_never;
  if (n <= 0) return W.hs_dev_used_today;
  if (n === 1) return W.hs_dev_used_yesterday;
  if (n < 7) return fill(W.hs_dev_used_days, {n: n});
  let when = day;
  try { when = new Date(day + "T00:00:00Z").toLocaleDateString(document.documentElement.lang || undefined,
                                                              {timeZone: "UTC"}); } catch (e) {}
  return fill(W.hs_dev_used_on, {date: when});
}
function mayWords(d) {
  const s = Array.isArray(d.scopes) ? d.scopes : [];
  if (s.includes("admin")) return [W.hs_dev_may_admin];
  const may = s.includes("record") ? W.hs_dev_may_record : s.includes("watch") ? W.hs_dev_may_watch : "";
  return [may, s.includes("recordings") && !s.includes("record") ? W.hs_dev_recordings : "",
          may && s.includes("control") ? W.hs_dev_may_control : ""];
}
let devicesKey = null;
function showDevices(list) {
  $("sDevices").hidden = false;
  const key = new Date().toISOString().slice(0, 10) + JSON.stringify(list);
  if (key === devicesKey) return;
  devicesKey = key;
  const box = $("devices");
  box.textContent = "";
  if (!list.length) box.appendChild(el("div", "empty", W.hs_adm_no_devices));
  for (const d of list) {
    const name = typeof d.name === "string" ? d.name : "";
    const r = el("div", "row"), w = el("div", "what");
    w.appendChild(el("b", "", name));
    w.appendChild(el("small", "", [W[KIND_WORDS[d.kind]] || W.hs_dev_other, ...mayWords(d),
                                   d.kids === true ? W.hs_dev_kids : "", usedWords(d.seen)]
                                  .filter(Boolean).join(" · ")));
    const b = el("button", "btn", W.hs_dev_remove);
    b.setAttribute("aria-label", fill(W.hs_dev_remove_name, {name: name}));
    b.addEventListener("click", async () => {
      if (!confirm(fill(W.hs_dev_remove_q, {name: name}))) return;
      try { showLogins(await api("api/logins", {revoke: d.id})); }
      catch (e) { banner(e.words || W.srv_offline); }
    });
    r.append(w, b);
    box.appendChild(r);
  }
}
function lookAtDevices() {
  api("api/logins").then((st) => showDevices(st.devices || [])).catch(() => {});
}
// The logins only where they are wanted: some made, Xtream or the
// metrics turned on, or songs shared (a music app's key).
let loginCount = 0, musicShared = false;
function loginsShown() {
  $("sLogins").hidden = !(loginCount || musicShared
                          || (settings && (settings.xtream || settings.metrics)));
}
function loginKindChanged() {
  const xt = $("loginKind").value === "xtream";
  $("loginKidsRow").hidden = !xt;
  $("loginProfileRow").hidden = !(xt && $("loginKids").checked);
}
async function loginNew() {
  const kind = $("loginKind").value, kids = kind === "xtream" && $("loginKids").checked;
  const body = {kind: kind, name: $("loginName").value, kids: kids};
  if (kids) body.profile = $("loginProfile").value;
  try { banner(""); showLogins(await api("api/logins", body)); $("loginName").value = ""; }
  catch (e) { banner(e.words || W.srv_offline); }
}

let pollTimer = null, polls = 0;

async function forgetStrm() {
  if (!confirm(W.strm_forget_ask)) return;
  try {
    await api("api/forget_strm", {});
    $("strmNote").textContent = W.strm_forgotten; $("strmNote").hidden = false;
  } catch (e) { banner(W.srv_offline); }
}

async function poll() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  try { showStatus(await api("api/status")); banner(""); }
  catch (e) { if (e.message !== "401") banner(W.srv_offline); }
  // The paired devices looked at again now and then: one paired, or
  // removed from the app or dopeiptvctl.
  if (++polls % 4 === 0 && devicesKey !== null) lookAtDevices();
  if (!document.hidden && $("sAsk").hidden) pollTimer = setTimeout(poll, 3000);
}

function init() {
  $("title").textContent = W.srv_page_title; document.title = W.srv_page_title;
  $("hWatch").textContent = W.srv_watching;
  $("sentLabel").textContent = W.srv_traffic;
  $("hRec").textContent = W.nav_recordings;
  $("hSet").textContent = W.settings_title; $("hStart").textContent = W.srv_start;
  $("hAdd").textContent = W.srv_add_title; $("lAddHint").textContent = W.srv_add_hint;
  $("lAddPair").textContent = W.srv_add_pair; $("lAddRestore").textContent = W.srv_add_restore;
  $("lName").textContent = W.srv_name; $("lNameHint").textContent = W.srv_name_hint;
  $("lPort").textContent = W.nerd_remote_port; $("lPortHint").textContent = W.srv_port_hint;
  $("lTuners").textContent = W.srv_tuners; $("lSources").textContent = W.srv_sources;
  $("lSourcesHint").textContent = W.srv_sources_hint;
  $("lAdult").textContent = W.srv_adult; $("lAdultHint").textContent = W.srv_adult_hint; $("lStartHint").textContent = W.srv_start_hint;
  $("lXtream").textContent = W.srv_xtream; $("lXtreamHint").textContent = W.srv_xtream_hint;
  $("lWeb").textContent = W.srv_web; $("lWebHint").textContent = W.srv_web_hint;
  $("lMetrics").textContent = W.srv_metrics; $("lMetricsHint").textContent = W.srv_metrics_hint;
  $("hDevices").textContent = W.hs_card_devices;
  $("hLogins").textContent = W.srv_logins_title; $("lLoginsHint").textContent = W.srv_logins_hint;
  $("lLoginName").textContent = W.playlist_name; $("lLoginKind").textContent = W.srv_login_kind;
  $("oXtream").textContent = W.srv_login_xtream; $("oMetrics").textContent = W.srv_login_metrics;
  $("oSubsonic").textContent = W.srv_login_subsonic;
  $("lLoginKids").textContent = W.srv_pair_kids; $("lLoginNoKids").textContent = W.srv_pair_no_kids;
  $("lLoginProfile").textContent = W.srv_pair_profile; $("loginNew").textContent = W.srv_login_new;
  $("lLoginOnce").textContent = W.srv_login_once; $("hLoginMore").textContent = W.sp_more;
  $("loginName").setAttribute("aria-label", W.playlist_name);
  $("loginKind").addEventListener("change", loginKindChanged);
  $("loginKids").addEventListener("change", loginKindChanged);
  $("loginNew").addEventListener("click", loginNew);
  $("save").textContent = W.common_save; $("usage").textContent = W.common_loading;
  for (const b of document.querySelectorAll("[data-copy]")) {
    b.textContent = W.problem_copy;
    b.setAttribute("aria-describedby", b.dataset.copy);
    b.addEventListener("click", async () => {
      const text = $(b.dataset.copy).textContent;
      try { await navigator.clipboard.writeText(text); }
      catch (e) { const r = document.createRange(); r.selectNodeContents($(b.dataset.copy));
                  const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); return; }
      b.textContent = W.problem_copied; setTimeout(() => { b.textContent = W.problem_copy; }, 1500);
    });
  }
  $("lPairHint").textContent = W.srv_pair_hint;
  $("lPairScope").textContent = W.srv_pair_what; $("oWatch").textContent = W.srv_pair_watch;
  $("oRecord").textContent = W.srv_pair_record; $("oAdmin").textContent = W.srv_pair_admin;
  $("lPairKids").textContent = W.srv_pair_kids; $("pairNew").textContent = W.srv_pair_new;
  $("pairEnd").textContent = W.srv_pair_end; $("lPairElsewhere").textContent = W.srv_pair_elsewhere;
  $("lPairQr").textContent = W.srv_pair_qr; $("pairQr").alt = W.srv_pair_qr;
  $("lPairProfile").textContent = W.srv_pair_profile; $("lPairNoKids").textContent = W.srv_pair_no_kids;
  $("lPairAway").textContent = W.srv_pair_away;
  $("lPairRec").textContent = W.hs_dev_recordings;
  $("lPairRecHint").textContent = W.hs_dev_recordings_hint;
  $("lPairControl").textContent = W.srv_pair_control;
  $("lPairControlHint").textContent = W.srv_pair_control_hint;
  segmented($("pairScope"), $("pairSeg")); segKeys($("pairSeg"));
  $("pairSeg").setAttribute("aria-label", W.srv_pair_what);
  $("hAddr").textContent = W.srv_connect;
  $("lApp").textContent = W.srv_app; $("lAppSub").textContent = ["TV", W.nav_movies, W.nav_series].join(" · ");
  $("lRecommended").textContent = W.srv_recommended;
  $("lAppHint").textContent = W.srv_app_hint + " " + W.srv_join_media;
  $("lIptv").textContent = W.srv_iptv; $("lIptvSub").textContent = W.srv_iptv_sub;
  $("lMediaSub").textContent = W.srv_media_sub;
  $("lPlexSteps").textContent = W.srv_plex_steps; $("lPlexThen").textContent = W.srv_plex_then;
  $("lJellyHint").textContent = W.srv_jellyfin_hint; $("lGuideIf").textContent = W.srv_addr_guide_if;
  $("lIptvLink").textContent = W.srv_iptv_link;
  $("oHome").textContent = W.srv_at_home; $("oAway").textContent = W.srv_iptv_away;
  segmented($("iptvWhere"), $("iptvSeg")); segKeys($("iptvSeg"));
  $("iptvSeg").setAttribute("aria-label", W.srv_iptv);
  $("iptvWhere").addEventListener("change", () => { iptvForget(); iptvSync(); });
  $("lIptvName").textContent = W.playlist_name; $("iptvName").setAttribute("aria-label", W.playlist_name);
  $("iptvName").addEventListener("keydown", (e) => { if (e.key === "Enter") iptvGo(); });
  $("iptvGo").addEventListener("click", iptvGo);
  $("lStep1").textContent = "1.  " + W.guide_away_step_install;
  $("lStep2").textContent = "2.  " + W.guide_away_step_scan;
  $("lStep3").textContent = "3.  " + W.guide_away_step_on;
  $("lStep4").textContent = "4.  " + W.guide_away_step_app;
  $("awayQr").alt = W.srv_away_qr;
  $("lMadeServer").textContent = W.login_server; $("lMadeUser").textContent = W.login_username;
  $("lMadePass").textContent = W.login_password;
  iptvSync();
  $("hAdv").textContent = W.srv_advanced;
  for (const i of document.querySelectorAll("[data-icon]")) i.appendChild(icon(i.dataset.icon));
  for (const t of document.querySelectorAll(".tile")) t.addEventListener("click", () => openPanel(t.dataset.panel));
  setInterval(tick, 1000);
  $("pairKids").addEventListener("change", kidsChanged);
  $("pairScope").addEventListener("change", kidsChanged);
  $("pairNew").addEventListener("click", pairNew);
  $("pairEnd").addEventListener("click", pairEnd);
  $("save").addEventListener("click", save);
  $("hAsk").textContent = W.srv_ask_title; $("lAskCode").textContent = W.srv_ask_code;
  $("lAskHow").textContent = W.srv_ask_how; $("askAgain").textContent = W.srv_ask_again;
  $("askAgain").addEventListener("click", ask);
  $("lStrm").textContent = W.strm_forget; $("lStrmHint").textContent = W.strm_forget_hint;
  $("strmForget").textContent = W.strm_forget_yes;
  $("strmForget").addEventListener("click", forgetStrm);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && started) poll(); });
  start();
}
function start() {
  // Its first request says whether this browser may: a 401 asks (api).
  $("app").hidden = false;
  api("api/settings").then((s) => {
    showSettings(s);
    if (!started) {
      started = true; api("api/pair").then(showPair).catch(() => {});
      api("api/logins").then(showLogins).catch(() => {});
    }
    poll();
  }).catch((e) => { if (e.message !== "401") banner(W.srv_offline); });
}
init();
"""
