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
and the logins for players and Prometheus (services/server_xtream.py,
services/server_metrics.py: ``api/logins``) - listed by name and kind, one
made and its secret shown in that answer alone, one revoked after asking,
what the server refused said in its own words (plain text) -
with the two switches that turn the Xtream output and ``/metrics`` on.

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
         "srv_state_streaming", "srv_state_connecting", "srv_state_reconnecting", "srv_state_file",
         "strm_forget", "strm_forget_hint", "strm_forget_ask", "strm_forget_yes", "strm_forgotten",
         "srv_addresses", "srv_addr_tuner", "srv_addr_tuner_hint", "srv_addr_guide",
         "srv_addr_playlist", "problem_copy", "problem_copied", "settings_title",
         "nerd_remote_port", "srv_port_hint", "srv_tuners", "srv_tuners_hint", "srv_sources",
         "srv_sources_hint", "srv_all_categories", "common_save", "srv_saved", "srv_start",
         "srv_start_hint", "srv_offline", "srv_no_sources", "common_loading", "srv_minutes",
         "private_menu", "srv_adult", "srv_adult_hint", "nav_recordings",
         "rec_status_recording", "rec_waiting_room", "rec_upcoming", "rec_no_upcoming",
         "srv_rec_by_app", "notice_more", "srv_add_title", "srv_add_hint", "srv_add_pair",
         "srv_add_restore", "srv_sync_held", "srv_sync_held_one", "srv_pair_title",
         "srv_pair_hint", "srv_pair_scope", "srv_pair_watch", "srv_pair_record",
         "srv_pair_admin", "srv_pair_kids", "srv_pair_new", "srv_pair_end", "srv_pair_left",
         "srv_pair_elsewhere", "srv_pair_profile", "srv_pair_no_kids", "srv_pair_qr",
         "srv_pair_gives", "srv_pair_gives_kids", "srv_ask_title",
         "srv_ask_code", "srv_ask_how", "srv_ask_gone", "srv_ask_busy", "srv_ask_again",
         "srv_xtream", "srv_xtream_hint", "srv_metrics", "srv_metrics_hint", "srv_logins_title",
         "srv_logins_hint", "srv_login_kind", "srv_login_xtream", "srv_login_metrics",
         "srv_login_new", "srv_login_once", "srv_login_none", "srv_login_revoke",
         "srv_login_revoke_ask", "playlist_name", "login_server", "login_username",
         "login_password", "nerd_remote_token", "hs_adm_port_refused",
         "hs_adm_port_taken")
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
  <section><h2 id="hWatch"></h2><div class="card" id="watch"></div></section>
  <section id="sRec" hidden><h2 id="hRec"></h2><div class="card" id="recs"></div></section>
  <section><h2 id="hAddr"></h2>
    <div class="card">
      <div class="row"><div class="what"><b id="lTuner"></b><small id="lTunerHint"></small></div>
        <code id="aTuner" dir="ltr"></code><button class="btn" data-copy="aTuner"></button></div>
      <div class="row"><div class="what"><b id="lPlaylist"></b></div>
        <code id="aPlaylist" dir="ltr"></code><button class="btn" data-copy="aPlaylist"></button></div>
      <div class="row"><div class="what"><b id="lGuide"></b></div>
        <code id="aGuide" dir="ltr"></code><button class="btn" data-copy="aGuide"></button></div>
    </div>
  </section>
  <section id="sPair" hidden><h2 id="hPair"></h2>
    <div class="card">
      <div class="row col"><small id="lPairHint"></small></div>
      <div id="pairHere">
        <div class="row"><div class="what"><b id="lPairScope"></b></div>
          <select id="pairScope" autocomplete="off"><option value="watch" id="oWatch" selected></option><option value="record" id="oRecord"></option><option value="admin" id="oAdmin"></option></select></div>
        <div class="row"><div class="what"><b id="lPairKids"></b><small id="lPairNoKids" hidden></small></div>
          <label class="check"><input type="checkbox" id="pairKids"></label></div>
        <div class="row" id="pairProfileRow" hidden><div class="what"><b id="lPairProfile"></b></div>
          <select id="pairProfile"></select></div>
        <div class="row" id="pairCodeRow" hidden><div class="what"><code class="code" id="pairCode" dir="ltr"></code><small id="pairLeft"></small><small id="pairGives"></small></div>
          <button class="btn" id="pairEnd"></button></div>
        <div class="row" id="pairQrRow" hidden><img class="qr" id="pairQr" alt=""><small id="lPairQr"></small></div>
        <div class="row end"><button class="btn primary" id="pairNew"></button></div>
      </div>
      <div class="row col" id="pairElsewhere" hidden><small id="lPairElsewhere"></small><code class="block" id="cPairCmd" dir="ltr"></code></div>
    </div>
  </section>
  <section id="sLogins" hidden><h2 id="hLogins"></h2>
    <div class="card">
      <div class="row col"><small id="lLoginsHint"></small></div>
      <div id="logins"></div>
      <div class="row"><div class="what"><b id="lLoginName"></b></div>
        <input type="text" id="loginName" maxlength="64" autocomplete="off"></div>
      <div class="row"><div class="what"><b id="lLoginKind"></b></div>
        <select id="loginKind"><option value="xtream" id="oXtream"></option><option value="metrics" id="oMetrics"></option></select></div>
      <div class="row" id="loginKidsRow"><div class="what"><b id="lLoginKids"></b><small id="lLoginNoKids" hidden></small></div>
        <label class="check"><input type="checkbox" id="loginKids"></label></div>
      <div class="row" id="loginProfileRow" hidden><div class="what"><b id="lLoginProfile"></b></div>
        <select id="loginProfile"></select></div>
      <div class="row end"><button class="btn primary" id="loginNew"></button></div>
      <div class="row col" id="loginMade" hidden><small id="lLoginOnce"></small><code class="block" id="cLoginMade" dir="ltr"></code></div>
    </div>
  </section>
  <section><h2 id="hSet"></h2>
    <div class="card">
      <div class="row"><div class="what"><b id="lPort"></b><small id="lPortHint"></small></div>
        <input type="number" id="port" min="1024" max="65535" inputmode="numeric"></div>
      <div class="row"><div class="what"><b id="lTuners"></b><small id="lTunersHint"></small></div>
        <input type="number" id="tuners" min="0" max="64" inputmode="numeric"></div>
      <div class="row col"><div class="what"><b id="lSources"></b><small id="lSourcesHint"></small></div>
        <div id="sources"></div></div>
      <div class="row"><div class="what"><b id="lAdult"></b><small id="lAdultHint"></small></div>
        <label class="check"><input type="checkbox" id="adult"></label></div>
      <div class="row"><div class="what"><b id="lXtream"></b><small id="lXtreamHint"></small></div>
        <label class="check"><input type="checkbox" id="xtream"></label></div>
      <div class="row"><div class="what"><b id="lMetrics"></b><small id="lMetricsHint"></small></div>
        <label class="check"><input type="checkbox" id="metrics"></label></div>
      <div class="row end"><span class="note" id="savedNote" hidden></span><button class="btn primary" id="save"></button></div>
      <div class="row"><div class="what"><b id="lStrm"></b><small id="lStrmHint"></small></div>
        <span class="note" id="strmNote" hidden></span><button class="btn" id="strmForget"></button></div>
    </div>
  </section>
  <section><h2 id="hStart"></h2>
    <div class="card"><div class="row col"><small id="lStartHint"></small><code class="block" id="cmd" dir="ltr"></code></div></div>
  </section>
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
.chan b{display:block}
.chan .meta{color:var(--muted);font-size:13px}
.viewer{font-size:13px;color:var(--text2);padding-top:4px;font-variant-numeric:tabular-nums}
.empty{padding:14px;color:var(--muted)}
.note{color:var(--ok);font-size:13px}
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

function showStatus(st) {
  const busy = st.in_use > 0;
  $("usage").textContent = fill(W.srv_in_use, {n: st.in_use, total: st.tuners});
  $("usage").classList.toggle("busy", busy);
  const box = $("watch");
  box.textContent = "";
  if (!st.channels.length) { box.appendChild(el("div", "empty", W.srv_nobody)); }
  for (const ch of st.channels) {
    const d = el("div", "chan");
    d.appendChild(el("b", "", ch.private ? W.private_menu : (ch.name || ch.stream)));
    const state = W["srv_state_" + ch.state] || ch.state;
    const meta = [ch.source_name || ch.source, state, mins(ch.since)];
    if (ch.shared) meta.push(W.srv_shared);
    d.appendChild(el("div", "meta", meta.join(" · ")));
    for (const v of ch.viewers) d.appendChild(el("div", "viewer", v.client + " · " + mins(v.since) + " · " + v.mb + " MB"));
    box.appendChild(d);
  }
  $("aTuner").textContent = st.addresses.tuner;
  $("aPlaylist").textContent = st.addresses.playlist;
  $("aGuide").textContent = st.addresses.guide;
  showRecordings(st.recordings);
  showHeld(st.sync_held);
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
  $("port").value = s.port; $("tuners").value = s.tuners; $("adult").checked = !!s.adult;
  $("xtream").checked = !!s.xtream; $("metrics").checked = !!s.metrics;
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
  const body = {port: Number($("port").value), tuners: Number($("tuners").value), sources: sources,
                adult: $("adult").checked, xtream: $("xtream").checked,
                metrics: $("metrics").checked};
  try {
    const r = await api("api/settings", body);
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
let pair = null, pairTimer = null;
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
  pair = p.code ? {code: p.code, until: Date.now() + p.left * 1000,
                   scope: ["watch", "record", "admin"].indexOf(p.scope) >= 0 ? p.scope : "",
                   kids: p.kids === true,
                   qr: typeof p.qr_image === "string" && p.qr_image.indexOf("data:image/svg+xml;base64,") === 0
                     ? p.qr_image : ""} : null;
  drawPair();
}
function drawPair() {
  const left = pair ? Math.max(0, Math.round((pair.until - Date.now()) / 1000)) : 0;
  if (pair && left <= 0) pair = null;
  $("pairCodeRow").hidden = !pair;
  // Its QR beside it (the code and this server's key in it), from the server
  // as a picture of its own: an <img> runs nothing.
  $("pairQrRow").hidden = !(pair && pair.qr);
  if (!(pair && pair.qr)) $("pairQr").removeAttribute("src");
  if (!pair) { if (pairTimer) clearInterval(pairTimer); pairTimer = null; return; }
  if (pair.qr && $("pairQr").getAttribute("src") !== pair.qr) $("pairQr").src = pair.qr;
  $("pairCode").textContent = pair.code;
  // What a device that pairs with it may - said with the code, whatever the
  // choice above says now.
  const may = {watch: W.srv_pair_watch, record: W.srv_pair_record, admin: W.srv_pair_admin}[pair.scope];
  $("pairGives").textContent = may ? fill(pair.kids ? W.srv_pair_gives_kids : W.srv_pair_gives, {scope: may}) : "";
  $("pairLeft").textContent = fill(W.srv_pair_left,
    {time: Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0")});
  if (!pairTimer) pairTimer = setInterval(drawPair, 1000);
}
function kidsChanged() {
  const kids = $("pairKids").checked;
  $("pairScope").disabled = kids;
  $("pairProfileRow").hidden = !kids;
}
async function pairNew() {
  const kids = $("pairKids").checked;
  const body = {scope: kids ? "watch" : $("pairScope").value, kids: kids};
  if (kids) body.profile = $("pairProfile").value;
  try { showPair(await api("api/pair", body)); }
  catch (e) { banner(W.srv_offline); }
}
async function pairEnd() {
  try { showPair(await api("api/pair", {end: true})); } catch (e) { banner(W.srv_offline); }
}

// Logins for players and Prometheus: listed, one made - its secret in that
// answer alone, shown once -, one revoked after asking.
function showLogins(st) {
  $("sLogins").hidden = false;
  const box = $("logins");
  box.textContent = "";
  if (!st.logins.length) box.appendChild(el("div", "empty", W.srv_login_none));
  for (const d of st.logins) {
    const r = el("div", "row");
    const w = el("div", "what");
    w.appendChild(el("b", "", d.name));
    const kind = d.kind === "metrics" ? W.srv_login_metrics : W.srv_login_xtream;
    w.appendChild(el("small", "", [kind, d.seen || ""].filter(Boolean).join(" · ")));
    const b = el("button", "btn", W.srv_login_revoke);
    b.addEventListener("click", async () => {
      if (!confirm(fill(W.srv_login_revoke_ask, {name: d.name}))) return;
      try { $("loginMade").hidden = true; showLogins(await api("api/logins", {revoke: d.id})); }
      catch (e) { banner(e.words || W.srv_offline); }
    });
    r.append(w, b);
    box.appendChild(r);
  }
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
      : [W.login_server + ": " + st.base, W.login_username + ": " + m.username,
         W.login_password + ": " + m.password];
    $("cLoginMade").textContent = lines.join("\n");
    $("loginMade").hidden = false;
  }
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

let pollTimer = null;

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
  if (!document.hidden && $("sAsk").hidden) pollTimer = setTimeout(poll, 3000);
}

function init() {
  $("title").textContent = W.srv_page_title; document.title = W.srv_page_title;
  $("hWatch").textContent = W.srv_watching; $("hAddr").textContent = W.srv_addresses;
  $("hRec").textContent = W.nav_recordings;
  $("hSet").textContent = W.settings_title; $("hStart").textContent = W.srv_start;
  $("hAdd").textContent = W.srv_add_title; $("lAddHint").textContent = W.srv_add_hint;
  $("lAddPair").textContent = W.srv_add_pair; $("lAddRestore").textContent = W.srv_add_restore;
  $("lTuner").textContent = W.srv_addr_tuner; $("lTunerHint").textContent = W.srv_addr_tuner_hint;
  $("lPlaylist").textContent = W.srv_addr_playlist; $("lGuide").textContent = W.srv_addr_guide;
  $("lPort").textContent = W.nerd_remote_port; $("lPortHint").textContent = W.srv_port_hint;
  $("lTuners").textContent = W.srv_tuners; $("lSources").textContent = W.srv_sources;
  $("lSourcesHint").textContent = W.srv_sources_hint;
  $("lAdult").textContent = W.srv_adult; $("lAdultHint").textContent = W.srv_adult_hint; $("lStartHint").textContent = W.srv_start_hint;
  $("lXtream").textContent = W.srv_xtream; $("lXtreamHint").textContent = W.srv_xtream_hint;
  $("lMetrics").textContent = W.srv_metrics; $("lMetricsHint").textContent = W.srv_metrics_hint;
  $("hLogins").textContent = W.srv_logins_title; $("lLoginsHint").textContent = W.srv_logins_hint;
  $("lLoginName").textContent = W.playlist_name; $("lLoginKind").textContent = W.srv_login_kind;
  $("oXtream").textContent = W.srv_login_xtream; $("oMetrics").textContent = W.srv_login_metrics;
  $("lLoginKids").textContent = W.srv_pair_kids; $("lLoginNoKids").textContent = W.srv_pair_no_kids;
  $("lLoginProfile").textContent = W.srv_pair_profile; $("loginNew").textContent = W.srv_login_new;
  $("lLoginOnce").textContent = W.srv_login_once;
  $("loginName").setAttribute("aria-label", W.playlist_name);
  $("loginKind").addEventListener("change", loginKindChanged);
  $("loginKids").addEventListener("change", loginKindChanged);
  $("loginNew").addEventListener("click", loginNew);
  $("save").textContent = W.common_save; $("usage").textContent = W.common_loading;
  for (const b of document.querySelectorAll("[data-copy]")) {
    b.textContent = W.problem_copy;
    b.addEventListener("click", async () => {
      const text = $(b.dataset.copy).textContent;
      try { await navigator.clipboard.writeText(text); }
      catch (e) { const r = document.createRange(); r.selectNodeContents($(b.dataset.copy));
                  const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); return; }
      b.textContent = W.problem_copied; setTimeout(() => { b.textContent = W.problem_copy; }, 1500);
    });
  }
  $("hPair").textContent = W.srv_pair_title; $("lPairHint").textContent = W.srv_pair_hint;
  $("lPairScope").textContent = W.srv_pair_scope; $("oWatch").textContent = W.srv_pair_watch;
  $("oRecord").textContent = W.srv_pair_record; $("oAdmin").textContent = W.srv_pair_admin;
  $("lPairKids").textContent = W.srv_pair_kids; $("pairNew").textContent = W.srv_pair_new;
  $("pairEnd").textContent = W.srv_pair_end; $("lPairElsewhere").textContent = W.srv_pair_elsewhere;
  $("lPairQr").textContent = W.srv_pair_qr; $("pairQr").alt = W.srv_pair_qr;
  $("lPairProfile").textContent = W.srv_pair_profile; $("lPairNoKids").textContent = W.srv_pair_no_kids;
  $("pairKids").addEventListener("change", kidsChanged);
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
