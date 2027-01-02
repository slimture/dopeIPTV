"""The web player page's script (core/web_page.py puts it in its page). No
Qt.

* **Pairing**: the code typed is made into the keys as the apps make them
  (core/server_pair.keys: PBKDF2-HMAC-SHA256 - its rounds in slices, so the
  page stays alive -, then HKDF), the proof sent over the web player's own
  F (``F_WEB``), the server's proof checked back, and the browser's key
  derived (``web_key``) and kept in localStorage - never sent, never in an
  address.
* **Every request signed** as the phone remote's are (core/phone_remote's
  ``signature`` over the method, the address, the time, a nonce and the
  body), the device in ``X-Remote-Device``; a 401 with the server's clock
  sets the page's right and asks once more; one without it means the
  browser is no longer paired - its key forgotten, the code asked for.
* **The lists** of what the device may see, the player (``<video
  controls>``: a file as it is, HLS natively or through core/web_page_hls),
  "keep" every quarter of a minute (where a title got to), "stop" as the
  player closes or the page goes, who is watching and Forget this browser in
  the menu.
* **The server's own use** (``live``, services/web_live.py): what its
  window plays over the lists with Watch along, which joins it and follows
  it as it changes channel (``following``: a channel the person picks ends
  it); a channel that cannot be opened now - the window holds its account,
  or every connection is in use - dimmed, and why said when it is picked,
  nothing asked of the server. Looked at every ten seconds, five while the
  player shows; never while the page is hidden.
* **Subtitles** of a shared file or a recording (``subs*``): off until one
  is picked from the player's CC menu, the language picked last taken
  again; their cues added to one text track of the page's own, those of a
  track still being read asked for again until it is whole.
"""
from __future__ import annotations

JS = r"""
"use strict";
const W = @@WORDS@@;
const CFG = @@CFG@@;
const $ = (id) => document.getElementById(id);
@@CRYPTO@@
@@HLS@@
const enc = new TextEncoder();
const hex = (b) => Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
const cat = (...parts) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let i = 0;
  for (const p of parts) { out.set(p, i); i += p.length; }
  return out;
};
const b64 = (b) => btoa(String.fromCharCode(...b));
const unb64 = (s) => { try { return Uint8Array.from(atob(String(s || "")), (c) => c.charCodeAt(0)); } catch (e) { return new Uint8Array(0); } };
const random = (n) => { const b = new Uint8Array(n); crypto.getRandomValues(b); return b; };
const same = (a, b) => { if (a.length !== b.length) return false; let d = 0; for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i]; return d === 0; };
const LANG = document.documentElement.lang || "en";
const clock = new Intl.DateTimeFormat(LANG, {hour: "2-digit", minute: "2-digit"});
const day = new Intl.DateTimeFormat(LANG, {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
const store = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch (e) { /* private mode: this visit only */ } },
};

// -- the keys, as core/server_pair makes them ----------------------------------------------
const IV = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
const WS = new Int32Array(64);
function compress(h, m) {
  const w = WS;
  for (let i = 0; i < 16; i++) w[i] = m[i];
  for (let i = 16; i < 64; i++) {
    const a = w[i - 15], b = w[i - 2];
    const s0 = ((a >>> 7) | (a << 25)) ^ ((a >>> 18) | (a << 14)) ^ (a >>> 3);
    const s1 = ((b >>> 17) | (b << 15)) ^ ((b >>> 19) | (b << 13)) ^ (b >>> 10);
    w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
  }
  let a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], k = h[7];
  for (let i = 0; i < 64; i++) {
    const s1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
    const t1 = (k + s1 + ((e & f) ^ (~e & g)) + K256[i] + w[i]) | 0;
    const s0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
    const t2 = (s0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
    k = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
  }
  h[0] = (h[0] + a) | 0; h[1] = (h[1] + b) | 0; h[2] = (h[2] + c) | 0; h[3] = (h[3] + d) | 0;
  h[4] = (h[4] + e) | 0; h[5] = (h[5] + f) | 0; h[6] = (h[6] + g) | 0; h[7] = (h[7] + k) | 0;
}
function words(bytes) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.length), m = new Int32Array(bytes.length >> 2);
  for (let i = 0; i < m.length; i++) m[i] = dv.getInt32(i * 4);
  return m;
}
function padState(key, byte) {
  const blk = new Uint8Array(64);
  blk.set(key);
  for (let i = 0; i < 64; i++) blk[i] ^= byte;
  const h = Int32Array.from(IV);
  compress(h, words(blk));
  return h;
}
// PBKDF2-HMAC-SHA256, one block, in slices so the page stays alive. Each
// round is two compressions from the pad states worked out once.
function pbkdf2(pass, salt, rounds) {
  return new Promise((done) => {
    const inner = padState(pass, 0x36), outer = padState(pass, 0x5c);
    const u = words(hmac(pass, cat(salt, new Uint8Array([0, 0, 0, 1]))));
    const t = Int32Array.from(u), m = new Int32Array(16), s = new Int32Array(8);
    m[8] = -0x80000000; m[15] = (64 + 32) * 8;
    let left = rounds - 1;
    const slice = () => {
      const stop = Math.max(0, left - 20000);
      while (left > stop) {
        for (let i = 0; i < 8; i++) m[i] = u[i];
        s.set(inner); compress(s, m);
        for (let i = 0; i < 8; i++) m[i] = s[i];
        s.set(outer); compress(s, m);
        for (let i = 0; i < 8; i++) { u[i] = s[i]; t[i] ^= s[i]; }
        left--;
      }
      if (left > 0) { setTimeout(slice, 0); return; }
      const out = new Uint8Array(32), ov = new DataView(out.buffer);
      for (let i = 0; i < 8; i++) ov.setInt32(i * 4, t[i]);
      done(out);
    };
    slice();
  });
}
const one = new Uint8Array([1]);
async function pairKeys(raw, sid, rounds) {
  const salt = enc.encode(CFG.salt);
  const prk = hmac(salt, await pbkdf2(enc.encode(raw), cat(salt, sid), rounds));
  return {device: hmac(prk, cat(enc.encode("device"), one)), server: hmac(prk, cat(enc.encode("server"), one))};
}
function rawCode(text) {
  const s = Array.from(String(text || "").toUpperCase()).filter((c) => /[\p{L}\p{N}]/u.test(c)).join("");
  return s.length === CFG.code_len && Array.from(s).every((c) => CFG.alphabet.includes(c)) ? s : "";
}
function browserName() {
  const ua = navigator.userAgent || "";
  const b = /Edg\//.test(ua) ? "Edge" : /OPR\//.test(ua) ? "Opera" : /Firefox\//.test(ua) ? "Firefox"
    : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "";
  const o = /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iOS" : /Mac OS X/.test(ua) ? "macOS"
    : /Windows/.test(ua) ? "Windows" : /CrOS/.test(ua) ? "ChromeOS" : /Linux/.test(ua) ? "Linux" : "";
  return [b, o].filter(Boolean).join(" · ") || W.webp_browser_name;
}

// The proofs and the key as core/server_pair makes them, over the web
// player's own F: the device's proof, the server's back, the browser's key.
const F_WEB = () => sha256(enc.encode(CFG.f_label));
const canonical = (device) => '{"kind":"browser","name":' + JSON.stringify(device.name) + "}";
function pairProof(k, sid, nd, device) {
  return hmac(k.device, cat(enc.encode("pair-request"), F_WEB(), sid, nd, sha256(enc.encode(canonical(device)))));
}
function serverProof(k, sid, nd, ns, id) {
  return hmac(k.server, cat(enc.encode("pair-answer"), F_WEB(), sid, nd, ns, enc.encode(id)));
}
const webKey = (k, sid, nd, ns) => hex(hmac(k.server, cat(enc.encode("web-key"), sid, nd, ns)));

// -- signed requests (core/phone_remote.signature) -----------------------------------------
let DEV = null, KEY = null, skew = 0;
(function () {
  try {
    const d = JSON.parse(store.get("web.device") || "null");
    if (d && /^d_[0-9a-f]{16}$/.test(d.device) && /^[0-9a-f]{64}$/.test(d.key)) { DEV = d; KEY = enc.encode(d.key); }
  } catch (e) { DEV = null; }
})();
const where = (path) => { const u = new URL(path, location.href); return u.pathname + u.search; };
function signed(method, path, body) {
  if (!KEY) return {};
  const t = String(Date.now() + skew), n = hex(random(18));
  const msg = enc.encode(method + "\n" + where(path) + "\n" + t + "\n" + n + "\n" + (body || ""));
  return {"X-Remote-Device": DEV.device, "X-Remote-Time": t, "X-Remote-Nonce": n, "X-Remote-Sign": hex(hmac(KEY, msg))};
}
// A picture's address, signed until a quarter of an hour on (the same for
// five minutes at a time, so the browser keeps the picture it has).
function picture(path) {
  if (!KEY || !path || !String(path).startsWith("/web/pic/")) return "";
  const x = String(Math.ceil((Date.now() + skew) / 300000) * 300000 + 600000);
  return path + "?x=" + x + "&s=" + hex(hmac(KEY, enc.encode("GET\n" + where(path) + "\n" + x + "\npicture\n")));
}
// What is signed is what is sent: the address as the browser writes it
// ("?" with nothing after it is no query to the server either).
async function signedFetch(path, opt, again) {
  const target = where(path), sent = Object.assign({}, opt);
  sent.headers = Object.assign({}, opt.headers || {}, signed(sent.method || "GET", target, opt.body));
  const r = await fetch(target, sent);
  if (r.status === 401 && !again) {
    const now = Number(r.headers.get("X-Remote-Now"));
    if (now > 0 && Math.abs(now - Date.now() - skew) > 20000) { skew = now - Date.now(); return signedFetch(path, opt, true); }
  }
  return r;
}
class Failed extends Error { constructor(status, data) { super(String(status)); this.status = status; this.data = data; } }
async function call(route, body) {
  const opt = body === undefined ? {cache: "no-store"}
    : {method: "POST", cache: "no-store", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)};
  let r;
  try { r = await signedFetch("/web/api/" + route, opt); } catch (e) { throw new Failed(0, null); }
  if (r.status === 401) {
    // Forgotten only when the server no longer knows this browser at all:
    // one request refused is not the pairing gone.
    let known = false;
    if (route !== "info") { try { known = (await signedFetch("/web/api/info", {cache: "no-store"})).ok; } catch (e) { known = false; } }
    if (!known) unpaired(W.webp_unpaired);
    throw new Failed(401, null);
  }
  let data = null;
  try { data = await r.json(); } catch (e) { data = null; }
  if (!r.ok) throw new Failed(r.status, data);
  return data;
}
const q = (o) => Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== "")
  .map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(v)).join("&");
function why(e) {
  const code = e && e.data && e.data.error ? String(e.data.error.code || e.data.error) : "";
  if (e && e.status === 0) return W.webp_offline;
  if (code === "host_playing") return W.hs_join_only;
  if (code === "connection_limit" || code === "too_many_sessions") return W.hsw_full_status;
  if (code === "busy" && e.data.error.limit) return W.webp_full;
  if (e && (e.status === 503 || e.status === 429)) return W.webp_busy;
  if (e && (e.status === 415 || e.status === 501)) return W.webp_cant_play;
  return W.webp_failed;
}

// -- where the keyboard is ------------------------------------------------------------------
// Buttons drawn again keep it, the menu gives it back to what opened it, and
// a list left for the player or a series gets it back on the row it was on.
function keepFocus(box, draw) {
  const at = Array.from(box.querySelectorAll("button")).indexOf(document.activeElement);
  draw();
  const b = at < 0 ? null : box.querySelectorAll("button")[at];
  if (b) b.focus();
}
let opener = null, left = "";
function refocus() {
  const to = opener && opener.isConnected && opener.getClientRects().length ? opener : $("menuBtn");
  to.focus();
}
function toRow() {
  const all = Array.from($("list").querySelectorAll("button"));
  const b = all.find((x) => x.dataset.key === left) || all[0];
  if (b) b.focus();
}
const keyOf = (r) => tab === "live" ? liveKey(r.source, r.stream)
  : [r.source, r.id, r.film, r.series, r.episode].filter((x) => x !== undefined && x !== null).join("\t");

// -- what shows ---------------------------------------------------------------------------
function show(id) {
  for (const s of ["pair", "browse", "player"]) $(s).hidden = s !== id;
  $("menuBtn").hidden = id === "pair";
  closeMenu();
}
function say(id, text, bad) { const el = $(id); el.textContent = text || ""; el.classList.toggle("bad", !!bad); }
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; }
function clockOf(s) { const n = Number(s); return n > 0 ? clock.format(new Date(n * 1000)) : ""; }
function minutes(s) { const n = Math.round(Number(s) / 60); return n > 0 ? W.webp_minutes.replace("{n}", n) : ""; }
function at(s) {
  const n = Math.max(0, Math.floor(Number(s) || 0)), h = Math.floor(n / 3600), m = Math.floor(n / 60) % 60, x = n % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : String(m)) + ":" + String(x).padStart(2, "0");
}
function resumeOf(r) {
  const p = r && Number(r.position), l = r && Number(r.length);
  return p > 30 && l > 0 && p < l * 0.95 ? p : 0;
}

// -- let in: asking to watch, or a pairing code -------------------------------------------------
function unpaired(words) {
  stopPlay();
  askStop();
  liveStop();
  DEV = null; KEY = null;
  store.set("web.device", null);
  $("server").textContent = "";
  show("pair");
  way("ask");
  say("askSay", words || "");
  $("askGo").focus();
}
// The first way is asking (services/web_asks.py); a pairing code is the
// second, behind its link.
function way(which) {
  $("askWay").hidden = which !== "ask";
  $("codeWay").hidden = which !== "code";
  if (which === "code") { say("pairSay", ""); $("code").focus(); }
  else { askView("start"); $("askGo").textContent = W.webp_ask_go; }
}
function askView(which) {
  $("askStart").hidden = which !== "start";
  $("askWait").hidden = which !== "wait";
  $("haveCode").hidden = which !== "start";
}
function keepDevice(d) {
  DEV = d; KEY = enc.encode(d.key);
  store.set("web.device", JSON.stringify(d));
}
let asking = null;
function askStop() {
  if (asking) { clearInterval(asking.tick); clearTimeout(asking.look); }
  asking = null;
}
function askLeft() {
  if (!asking) return;
  const left = Math.max(0, Math.ceil((asking.until - Date.now()) / 1000));
  $("askLeft").textContent = W.webp_ask_left.replace("{time}", at(left));
  if (left <= 0) askOver(W.webp_ask_expired);
}
function askOver(words) {
  askStop();
  askView("start");
  $("askGo").textContent = W.webp_ask_again;
  say("askSay", words, true);
  $("askGo").focus();
}
async function askToWatch() {
  askStop();
  say("askSay", "");
  $("askGo").disabled = true;
  try {
    const r = await fetch("/web/api/ask", {method: "POST", cache: "no-store", headers: {"Content-Type": "application/json"}, body: "{}"});
    if (r.status === 503 || r.status === 429) { say("askSay", W.webp_busy, true); return; }
    if (!r.ok) throw new Error(String(r.status));
    const a = await r.json(), request = String(a.request || ""), code = String(a.code || "");
    if (!/^[A-Za-z0-9_-]{32}$/.test(request) || !/^[2-9A-Z]{4,6}$/.test(code)) throw new Error("ask");
    const secs = Math.min(600, Math.max(10, Number(a.seconds) || 120));
    asking = {request, until: Date.now() + secs * 1000, tick: setInterval(askLeft, 1000), look: 0};
    $("askCode").textContent = code;
    $("askCode").setAttribute("aria-label", code.split("").join(" "));
    askView("wait");
    askLeft();
    $("askCancel").focus();
    asking.look = setTimeout(askLook, 2000);
  } catch (e) {
    say("askSay", e instanceof TypeError ? W.webp_offline : W.webp_failed, true);
  } finally { $("askGo").disabled = false; }
}
async function askLook() {
  const mine = asking;
  if (!mine) return;
  let r = null, a = null;
  try {
    r = await fetch("/web/api/wait", {cache: "no-store", headers: {"X-Dopeiptv-Request": mine.request}});
    a = await r.json();
  } catch (e) { r = null; }
  if (asking !== mine) return;
  if (r && r.status === 410) { askOver(W.webp_ask_expired); return; }
  const state = a && a.state;
  if (r && r.ok && state === "denied") { askOver(W.webp_ask_denied); return; }
  if (r && r.ok && state === "allowed") {
    const id = String(a.device_id || ""), key = String(a.key || "");
    if (/^d_[0-9a-f]{16}$/.test(id) && /^[0-9a-f]{64}$/.test(key)) {
      askStop();
      keepDevice({device: id, key});
      say("askSay", "");
      begin();
      return;
    }
    askOver(W.webp_failed);
    return;
  }
  // Waiting, or a look that did not come back: looked at again while the
  // code lasts.
  mine.look = setTimeout(askLook, 2000);
}
async function askCancel() {
  const mine = asking;
  askStop();
  askView("start");
  $("askGo").textContent = W.webp_ask_go;
  say("askSay", "");
  $("askGo").focus();
  if (!mine) return;
  try { await fetch("/web/api/cancel", {method: "POST", cache: "no-store", headers: {"X-Dopeiptv-Request": mine.request}}); }
  catch (e) { /* it runs out by itself */ }
}
async function pair(ev) {
  ev.preventDefault();
  const raw = rawCode($("code").value);
  if (!raw) { say("pairSay", W.webp_code_bad, true); return; }
  $("pairGo").disabled = true;
  say("pairSay", W.webp_pairing);
  try {
    const h = await (await fetch("/web/api/hello", {cache: "no-store"})).json();
    const sid = unb64(h.sid), rounds = Math.min(5000000, Math.max(1, Number(h.rounds) | 0));
    if (sid.length !== 16) throw new Error("hello");
    if (!h.code) { say("pairSay", W.webp_pair_gone, true); return; }
    const k = await pairKeys(raw, sid, rounds), nd = random(32);
    const device = {kind: "browser", name: browserName()};
    const proof = pairProof(k, sid, nd, device);
    const r = await fetch("/web/api/pair", {method: "POST", cache: "no-store", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({nonce: b64(nd), device, proof: b64(proof)})});
    if (r.status === 401) { say("pairSay", W.webp_pair_wrong, true); return; }
    if (r.status === 410) { say("pairSay", W.webp_pair_gone, true); return; }
    if (r.status === 429) { say("pairSay", W.webp_busy, true); return; }
    if (!r.ok) throw new Error(String(r.status));
    const a = await r.json(), ns = unb64(a.nonce), id = String(a.device_id || "");
    if (!/^d_[0-9a-f]{16}$/.test(id) || ns.length !== 32 || !same(unb64(a.proof), serverProof(k, sid, nd, ns, id))) throw new Error("proof");
    keepDevice({device: id, key: webKey(k, sid, nd, ns)});
    $("code").value = "";
    say("pairSay", "");
    begin();
  } catch (e) {
    say("pairSay", W.webp_pair_failed, true);
  } finally { $("pairGo").disabled = false; }
}

// -- the lists ----------------------------------------------------------------------------
const TABS = {live: "webp_live", films: "nav_movies", series: "nav_series", files: "webp_files", recordings: "nav_recordings"};
const STEP = 300;
let INFO = null, tab = "", view = null, rows = [], shown = STEP, next = null, nowOf = new Map(), timer = 0, ask = 0;
// Each pick's number, apart from the lists' own (ask): what was picked last is
// what plays, and a list still being read goes on behind the player.
let plays = 0;
let layout = {};
try { layout = JSON.parse(store.get("web.layout") || "{}") || {}; } catch (e) { layout = {}; }
const kindOf = {films: "films", series: "series", videos: "videos"};
let fileKind = store.get("web.files") || "films", source = store.get("web.source") || "";
async function begin() {
  show("browse");
  say("listSay", W.common_loading);
  try { INFO = await call("info"); } catch (e) { if (e.status !== 401 || KEY) say("listSay", why(e), true); return; }
  $("server").textContent = INFO.server && INFO.server.name ? INFO.server.name : "";
  const tabs = $("tabs");
  tabs.textContent = "";
  for (const s of INFO.sections || []) {
    if (!TABS[s]) continue;
    const b = el("button", "", W[TABS[s]]);
    b.type = "button"; b.setAttribute("role", "tab"); b.dataset.tab = s;
    b.addEventListener("click", () => openTab(s));
    tabs.appendChild(b);
  }
  if (!tabs.children.length) { say("listSay", W.webp_nothing); return; }
  const kept = store.get("web.tab");
  openTab((INFO.sections || []).includes(kept) && TABS[kept] ? kept : tabs.children[0].dataset.tab);
  liveLook();
}
function grid() { return layout[tab] ? layout[tab] === "grid" : ["films", "series"].includes(tab) || (tab === "files" && fileKind !== "videos"); }
function openTab(s) {
  tab = s; view = null; store.set("web.tab", s);
  for (const b of $("tabs").children) b.setAttribute("aria-selected", String(b.dataset.tab === s));
  $("filter").value = "";
  $("head").hidden = true; $("seasons").hidden = true;
  $("source").hidden = !["films", "series"].includes(s);
  $("chips").hidden = s !== "files";
  if (s === "files") fileChips();
  if (["films", "series"].includes(s)) { sources(); return; }
  load();
}
async function sources() {
  const sel = $("source"), mine = ++ask;
  rows = []; next = null; $("list").textContent = "";     // the tab's before are not this one's
  sel.textContent = "";
  try {
    const got = await call("sources");
    if (mine !== ask) return;
    const kind = tab === "films" ? "films" : "series";
    for (const it of (got.items || []).filter((x) => x[kind])) {
      const o = el("option", "", it.name || it.id);
      o.value = it.id; sel.appendChild(o);
    }
  } catch (e) { if (mine === ask && (e.status !== 401 || KEY)) say("listSay", why(e), true); return; }
  sel.hidden = sel.options.length < 2;
  if (!sel.options.length) { draw(); return; }
  if (Array.from(sel.options).some((o) => o.value === source)) sel.value = source;
  source = sel.value;
  load();
}
function fileChips() {
  const box = $("chips");
  keepFocus(box, () => {
    box.textContent = "";
    for (const [k, words] of [["films", W.nav_movies], ["series", W.nav_series], ["videos", W.webp_videos]]) {
      const b = el("button", "", words);
      b.type = "button"; b.setAttribute("aria-pressed", String(k === fileKind));
      b.addEventListener("click", () => { fileKind = k; store.set("web.files", k); fileChips(); load(); });
      box.appendChild(b);
    }
  });
}
// Films, series and files are asked for by the words typed; the channels
// and the recordings are read whole and filtered here.
function server() { return ["films", "series", "files"].includes(tab); }
async function load(more) {
  const mine = ++ask;
  if (!more) { rows = []; next = null; shown = STEP; $("list").textContent = ""; }
  say("listSay", W.common_loading);
  const words = $("filter").value.trim();
  try {
    if (tab === "live") {
      let cursor = null, pages = 0;
      do {
        const got = await call("channels?" + q({cursor}));
        if (mine !== ask) return;
        rows = rows.concat(got.items || []); cursor = got.next; pages++;
      } while (cursor && pages < 20);
      guideNow(mine);
    } else if (tab === "recordings") {
      const got = await call("recordings");
      if (mine !== ask) return;
      rows = got.items || [];
    } else {
      const route = tab === "files" ? "files?" + q({kind: kindOf[fileKind], q: words, limit: 60, cursor: more ? next : null})
        : tab + "?" + q({source, q: words, limit: 60, cursor: more ? next : null});
      const got = await call(route);
      if (mine !== ask) return;
      rows = rows.concat(got.items || []); next = got.next || null;
    }
  } catch (e) { if (mine === ask && (e.status !== 401 || KEY)) say("listSay", why(e), true); return; }
  if (mine === ask) draw();
}
async function guideNow(mine) {
  const ids = Array.from(new Set(rows.map((r) => r.source)));
  for (const id of ids) {
    let cursor = null, pages = 0;
    do {
      let got;
      try { got = await call("now?" + q({source: id, limit: 500, cursor})); } catch (e) { return; }
      if (mine !== ask) return;
      for (const it of got.items || []) nowOf.set(it.source + "\t" + it.stream, it);
      cursor = got.next; pages++;
    } while (cursor && pages < 8);
    if (tab === "live" && !view) draw();
  }
}
function matches(r, words) {
  if (!words) return true;
  const hay = [r.name, r.title, r.channel, r.number].filter(Boolean).join(" ").toLocaleLowerCase(LANG);
  return words.toLocaleLowerCase(LANG).split(/\s+/).every((w) => hay.includes(w));
}
function draw() {
  const list = $("list"), words = server() ? "" : $("filter").value.trim();
  const had = list.contains(document.activeElement) ? document.activeElement.dataset.key : "";
  const items = view ? view.items : rows.filter((r) => matches(r, words));
  list.classList.toggle("grid", !view && grid());
  $("layout").setAttribute("aria-pressed", String(!view && grid()));
  $("layout").hidden = !!view;
  list.textContent = "";
  const part = server() || view ? items : items.slice(0, shown);
  for (const r of part) list.appendChild(row(r));
  if (had) { const again = Array.from(list.querySelectorAll("button")).find((b) => b.dataset.key === had); if (again) again.focus(); }
  const more = view ? false : server() ? !!next : items.length > shown;
  $("more").hidden = !more;
  say("listSay", items.length ? "" : W.webp_nothing);
}
function row(r) {
  const li = el("li"), b = el("button", "item");
  b.type = "button";
  // No picture, or one that does not come: the title's first letter on a
  // tile of its own, so a grid keeps its shape.
  const src = picture(r.logo || r.poster || r.still);
  const ph = () => { const t = el("span", "pic ph", Array.from(lineOf(r).trim())[0] || ""); t.setAttribute("aria-hidden", "true"); return t; };
  let img = ph();
  if (src) {
    img = el("img", "pic"); img.alt = ""; img.loading = "lazy"; img.decoding = "async"; img.src = src;
    img.addEventListener("error", () => { if (img.isConnected) img.replaceWith(ph()); });
  }
  const num = el("span", "num", r.number !== undefined && r.number !== null ? String(r.number) : "");
  const w = el("span", "words"), title = el("b", "", lineOf(r)), sub = el("small", "", subOf(r));
  w.append(title, sub);
  const res = r.resume && resumeOf(r.resume);
  if (res) { const bar = el("span", "bar1"), fill = el("i"); fill.style.width = Math.round(100 * res / r.resume.length) + "%"; bar.appendChild(fill); w.appendChild(bar); }
  if (tab === "live" && !view) { b.append(num); }
  b.dataset.key = keyOf(r);
  b.append(img, w);
  const mark = tab === "live" && !view ? liveMark(r) : null;
  if (mark) {
    b.append(el("span", mark.off ? "pill" : "pill on", mark.off ? W.webp_taken : W.hs_rec_where));
    if (mark.off) { b.classList.add("off"); b.setAttribute("aria-disabled", "true"); }
  }
  b.setAttribute("aria-label", [title.textContent, sub.textContent, mark ? (mark.off ? W.webp_taken : W.hs_rec_where) : ""].filter(Boolean).join(", "));
  b.addEventListener("click", () => picked(r));
  li.appendChild(b);
  return li;
}
function lineOf(r) {
  if (view && view.kind === "episodes") {
    const n = r.number !== undefined ? r.number : r.episode;
    return (n ? "E" + n + " · " : "") + (r.title || r.name || "");
  }
  return r.name || r.title || "";
}
function subOf(r) {
  if (tab === "live" && !view) {
    const g = nowOf.get(r.source + "\t" + r.stream);
    if (g && g.now) return clockOf(g.now.start) + "–" + clockOf(g.now.stop) + " " + g.now.title;
    if (g && g.next) return W.webp_next + " " + clockOf(g.next.start) + " " + g.next.title;
    return "";
  }
  if (tab === "recordings") return [r.channel, r.start ? day.format(new Date(Number(r.start) * 1000)) : ""].filter(Boolean).join(" · ");
  return [r.year, minutes((r.minutes || 0) * 60)].filter(Boolean).join(" · ");
}

// -- a series' seasons ----------------------------------------------------------------------
async function openSeries(r) {
  const mine = ++ask;
  say("listSay", W.common_loading);
  let got;
  try {
    got = tab === "files" ? await call("files/series/" + encodeURIComponent(r.id))
      : await call("series/" + encodeURIComponent(r.source) + "/" + encodeURIComponent(r.series));
  } catch (e) { if (e.status !== 401 || KEY) say("listSay", why(e), true); return; }
  if (mine !== ask) return;
  const seasons = tab === "files"
    ? (got.seasons_list || []).map((s) => ({number: s.season, specials: !s.season, episodes: s.episodes || []}))
    : (got.seasons || []);
  view = {kind: "episodes", series: r, name: got.name || r.name || "", seasons, season: 0};
  const firstUnfinished = seasons.findIndex((s) => s.episodes.some((e) => resumeOf(e.resume)));
  view.season = firstUnfinished >= 0 ? firstUnfinished : 0;
  $("head").hidden = false; $("headTitle").textContent = view.name;
  $("source").hidden = true; $("chips").hidden = true;
  drawSeason();
  $("up").focus();
}
function drawSeason() {
  const box = $("seasons");
  keepFocus(box, () => {
    box.textContent = "";
    view.seasons.forEach((s, i) => {
      const b = el("button", "", s.specials ? W.sp_specials : W.local_season.replace("{n}", s.number));
      b.type = "button"; b.setAttribute("aria-pressed", String(i === view.season));
      b.addEventListener("click", () => { view.season = i; drawSeason(); });
      box.appendChild(b);
    });
  });
  box.hidden = view.seasons.length < 2;
  view.items = view.seasons.length ? view.seasons[view.season].episodes : [];
  draw();
}
function up() {
  view = null;
  $("head").hidden = true; $("seasons").hidden = true;
  $("source").hidden = !["films", "series"].includes(tab) || $("source").options.length < 2;
  $("chips").hidden = tab !== "files";
  draw();
}

// -- what a pick does ------------------------------------------------------------------------
async function picked(r) {
  if (!view) left = keyOf(r);
  if (view && view.kind === "episodes") {
    const s = view.series, title = view.name, sub = lineOf(r), res = resumeOf(r.resume);
    const ask2 = tab === "files" ? {what: "file", id: r.id} : {what: "episode", source: s.source, series: s.series, episode: r.episode};
    return choose(res, (from) => play(ask2, title, sub, from));
  }
  if (tab === "live") {
    const mark = liveMark(r);
    if (mark && mark.off) { say("listSay", mark.why, true); return; }
    return play({what: "live", source: r.source, stream: r.stream}, r.name, subOf(r), 0);
  }
  if (tab === "recordings") return play({what: "rec", id: r.id}, r.title || r.name, r.channel || "", 0);
  if (tab === "series" || (tab === "files" && r.kind === "series")) return openSeries(r);
  const mine = ++plays, at = tab;
  let res = 0;
  try {
    const d = tab === "films" ? await call("films/" + encodeURIComponent(r.source) + "/" + encodeURIComponent(r.film))
      : await call("files/item/" + encodeURIComponent(r.id));
    res = resumeOf(d && d.resume);
  } catch (e) { if (e.status === 401) return; }
  if (mine !== plays || tab !== at) return;          // another was picked meanwhile
  const ask2 = tab === "films" ? {what: "film", source: r.source, film: r.film} : {what: "file", id: r.id};
  return choose(res, (from) => play(ask2, r.name, r.year ? String(r.year) : "", from));
}
function choose(res, go) {
  if (!res) { go(0); return; }
  menu([[W.webp_continue.replace("{time}", at(res)), () => go(res)], [W.webp_from_start, () => go(0)]]);
}

// -- the player -----------------------------------------------------------------------------
// *native*: the play handed to the browser's own HLS while a Media Source
// player could still take it over - a browser that says it plays HLS and
// then cannot.
let CUR = null, hls = null, keeper = 0, seekTo = 0, native = null;
const video = $("video");
// What this browser plays besides H.264 and AAC, in the server's words:
// that much of a stream is copied to it, not made over.
function playsBesides() {
  const ask = {hevc: ['video/mp4; codecs="hvc1.1.6.L120.90"', 'video/mp4; codecs="hvc1.2.4.L153.B0"'],
    ac3: ['audio/mp4; codecs="ac-3"'], eac3: ['audio/mp4; codecs="ec-3"']};
  const yes = (t) => (!MSE || MSE.isTypeSupported(t)) && !!video.canPlayType(t);
  return Object.keys(ask).filter((k) => ask[k].every(yes));
}
// A live channel the browser asked for itself ends following the server;
// one the server's window changed to (*body.follow*) keeps it.
async function play(body, title, sub, from) {
  stopPlay();
  if (!body.follow) following = false;
  show("player");
  $("pTitle").textContent = title || ""; $("pSub").textContent = sub || "";
  say("pSay", W.webp_starting);
  followSync();
  const sent = Object.assign({can: playsBesides()}, QUALITY[store.get("web.quality")] || {}, body);
  if (from && (body.what === "file" || body.what === "rec")) sent.start = Math.floor(from);
  const mine = ++plays;
  let p;
  try { p = await call("play", sent); } catch (e) {
    if ((e.status !== 401 || KEY) && mine === plays) say("pSay", why(e), true);
    // The server's window changed meanwhile, or its channel was a moment
    // from streaming: the next look tries it again, a few times at most.
    const k = body.follow ? liveKey(body.source, body.stream) : "";
    if (k && following && followed === k && (followTries.get(k) || 0) < 3) followed = "";
    return;
  }
  if (mine !== plays) { stopOne(p.play); return; }
  if (body.follow) followTries.clear();
  CUR = {play: p.play, live: !!p.live, base: p.how === "file" ? 0 : Number(p.start) || 0, duration: Number(p.duration) || 0,
    key: body.what === "live" ? liveKey(body.source, body.stream) : "", again: {body, title, sub}, far: sent.start !== undefined || body.what === "file" || body.what === "rec"};
  $("qBtn").hidden = !!p.fixed;
  followSync();
  subsOffer(p.subtitles, p.drawable, p.burn);
  seekTo = from && sent.start === undefined ? from : 0;
  if (p.how === "file") video.src = p.url;
  else if (nativeHls(video)) { native = MSE ? p : null; video.src = p.master || p.url; }
  else if (MSE) hls = viaMse(p);
  else { say("pSay", W.webp_cant_play, true); return; }
  video.play().catch(() => { /* the controls are there to start it */ });
  keeper = setInterval(keep, 15000);
  video.focus();
}
function viaMse(p) {
  return new HlsPlay(video, p.url, {live: CUR.live, duration: CUR.duration - CUR.base, master: p.master || "",
    onFar: (t) => { if (!CUR || !CUR.far) return false; replay({}, CUR.base + t); return true; },
    onFail: (kind) => { hls = null; if (kind === "cant") say("pSay", W.webp_cant_play, true); else sayFailed(); }});
}
// Why it stopped, when the server knows.
async function sayFailed() {
  const mine = CUR;
  say("pSay", W.webp_failed, true);
  if (!mine) return;
  try { const r = await call("keep", kept()); if (CUR === mine && r && r.why && W[r.why]) say("pSay", W[r.why], true); } catch (e) { /* said already */ }
}
// What plays begun again where it is, asked for another way.
function replay(change, from) {
  if (!CUR) return;
  const g = CUR.again, at = CUR.live ? 0 : from === undefined ? CUR.base + (video.currentTime || 0) : from;
  play(Object.assign({}, g.body, change), g.title, g.sub, at);
}
// The picture's quality: as it is, or at most so many lines and bits - kept
// for all this browser plays.
const QUALITY = {"1080": {max_height: 1080, max_bitrate: 8000000}, "720": {max_height: 720, max_bitrate: 3500000},
  "480": {max_height: 480, max_bitrate: 1200000}};
function qualityName(k) { return QUALITY[k] ? k + "p" : W.webp_quality_own; }
function qualityShown() {
  const b = $("qBtn"), name = qualityName(store.get("web.quality"));
  b.textContent = name; b.setAttribute("aria-label", W.webp_quality + ": " + name);
}
function qualityMenu() {
  const now = store.get("web.quality") || "";
  menu(["", "1080", "720", "480"].map((k) => [qualityName(k), () => {
    if (k === now) return;
    store.set("web.quality", k); qualityShown(); replay({});
  }, k === now]), W.webp_quality);
  $("menuBtn").setAttribute("aria-expanded", "false");
  $("qBtn").setAttribute("aria-expanded", "true");
}
function seekWhenReady() {
  if (!seekTo) return;
  const r = video.seekable;
  if (r.length && r.end(r.length - 1) >= seekTo) { video.currentTime = seekTo; seekTo = 0; }
}
for (const ev of ["loadedmetadata", "durationchange", "progress"]) video.addEventListener(ev, seekWhenReady);
video.addEventListener("playing", () => say("pSay", ""));
// The browser's own HLS has shown a picture: it keeps the play.
video.addEventListener("timeupdate", () => { if (native && video.currentTime > 0.5) native = null; });
video.addEventListener("waiting", () => { if (CUR) say("pSay", W.common_loading); });
video.addEventListener("error", () => {
  if (CUR && native) {
    const p = native;
    native = null;
    video.removeAttribute("src"); video.load();
    hls = viaMse(p);
    video.play().catch(() => { /* the controls are there to start it */ });
    return;
  }
  if (CUR && !hls) sayFailed();
});
// What "keep" says: the play, and for a title where it is.
function kept() {
  const b = {play: CUR.play};
  if (!CUR.live) {
    const len = CUR.duration || (isFinite(video.duration) ? CUR.base + video.duration : 0);
    const pos = CUR.base + (video.currentTime || 0);
    if (len > 0 && pos <= len) { b.position = Math.round(pos * 10) / 10; b.length = Math.round(len * 10) / 10; }
  }
  return b;
}
async function keep() {
  if (!CUR) return;
  try { const r = await call("keep", kept()); if (CUR && r && r.failed && (video.readyState < 3 || video.ended)) say("pSay", W[r.why] || W.webp_failed, true); } catch (e) { if (e.status === 404 && CUR) say("pSay", W.webp_failed, true); }
}
function stopOne(id) {
  if (!KEY || !id) return;
  const body = JSON.stringify({play: id});
  const headers = Object.assign({"Content-Type": "application/json"}, signed("POST", "/web/api/stop", body));
  fetch("/web/api/stop", {method: "POST", cache: "no-store", keepalive: true, headers, body}).catch(() => { /* it ends by itself */ });
}
function stopPlay() {
  clearInterval(keeper); keeper = 0; seekTo = 0; native = null;
  subsClear();
  if (hls) { hls.destroy(); hls = null; }
  if (CUR) {
    const id = CUR.play, last = CUR.live ? null : kept();
    CUR = null;
    (last && last.position !== undefined ? call("keep", last) : Promise.resolve()).catch(() => null).finally(() => stopOne(id));
  }
  video.pause();
  video.removeAttribute("src");
  video.load();
}
function back() {
  plays++;
  following = false;
  stopPlay();
  show("browse");
  if (view) $("up").focus(); else toRow();
}
window.addEventListener("pagehide", () => { if (CUR) { stopOne(CUR.play); CUR = null; } });

// -- what the server plays, and what can be opened now (services/web_live.py) -------------------
// Asked every ten seconds while the lists show, five while the player does
// or follows the server - never while the page is hidden.
let LIVE = null, liveTimer = 0, liveAsk = 0, following = false, followed = "", liveMarks = "";
const followTries = new Map();
const liveKey = (source, stream) => String(source) + "\t" + String(stream);
function liveStop() { clearTimeout(liveTimer); liveTimer = 0; liveAsk++; LIVE = null; following = false; liveShown(); }
async function liveLook() {
  clearTimeout(liveTimer); liveTimer = 0;
  if (!KEY || !INFO || !(INFO.sections || []).includes("live") || document.hidden) return;
  const mine = ++liveAsk;
  let got = null;
  try { got = await call("live"); } catch (e) { got = null; }
  if (mine !== liveAsk) return;
  if (got && typeof got === "object") {
    got.on = new Set((got.streaming || []).map((x) => liveKey(x.source, x.stream)));
    LIVE = got;
    liveShown();
  }
  liveTimer = setTimeout(liveLook, following || !$("player").hidden ? 5000 : 10000);
}
// How a channel of the lineup stands: the server's own (Watch along), or
// one that cannot be opened now and why; null for one that can.
function liveMark(r) {
  if (!LIVE || !LIVE.known) return null;
  const p = LIVE.playing, key = liveKey(r.source, r.stream);
  if (p && liveKey(p.source, p.stream) === key && p.shared !== false) return {off: false};
  const s = (LIVE.sources || {})[r.source];
  if (!s) return null;
  if (s.window) return {off: true, why: W.hs_join_only};
  if (LIVE.on.has(key)) return null;
  if (!(Number(s.free) > 0)) return {off: true, why: W.hsw_full_status};
  return null;
}
function nameOf(p) {
  const c = p.channel || {};
  return [c.number !== undefined && c.number !== null ? String(c.number) : "", c.name || ""].filter(Boolean).join(" ");
}
function nowLine(p) {
  const n = p.now;
  return n && n.title ? clockOf(n.start) + "–" + clockOf(n.stop) + " " + n.title : "";
}
function liveShown() {
  const p = LIVE && LIVE.playing, box = $("onServer"), logo = $("osLogo");
  box.hidden = !(p || (LIVE && LIVE.title));
  if (p) {
    $("osLabel").textContent = W.webp_server_plays;
    $("osName").textContent = nameOf(p);
    $("osNow").textContent = nowLine(p);
    const src = picture(p.channel && p.channel.logo);
    logo.hidden = !src;
    if (src && logo.getAttribute("src") !== src) logo.src = src;
    $("osJoin").hidden = p.shared === false;
  } else if (LIVE && LIVE.title) {
    $("osLabel").textContent = W.webp_server_plays;
    $("osName").textContent = LIVE.title;
    $("osNow").textContent = "";
    logo.hidden = true; $("osJoin").hidden = true;
  }
  if (following && !$("player").hidden && LIVE && LIVE.known) {
    if (!p || p.shared === false) {
      following = false;
      if (CUR) say("pSay", W.webp_server_stopped);
    } else if (liveKey(p.source, p.stream) !== followed) {
      joinServer();
      return;
    }
  }
  followSync();
  // The list drawn again only when what it marks changed.
  const marks = LIVE ? JSON.stringify([LIVE.known, p ? [p.source, p.stream, p.shared] : null, LIVE.sources, LIVE.streaming]) : "";
  if (marks !== liveMarks) {
    liveMarks = marks;
    if (tab === "live" && !view && !$("browse").hidden) draw();
  }
}
// Watch along: the server's own channel, joined - never a connection of
// its own - and followed as the server changes channel.
function joinServer() {
  const p = LIVE && LIVE.playing;
  if (!p) return;
  following = true;
  followed = liveKey(p.source, p.stream);
  followTries.set(followed, (followTries.get(followed) || 0) + 1);
  if (CUR && CUR.live && CUR.key === followed) { followSync(); return; }
  play({what: "live", source: p.source, stream: p.stream, follow: true}, nameOf(p), nowLine(p), 0);
}
function followSync() {
  const b = $("followBtn"), p = LIVE && LIVE.playing;
  const liveNow = !!(CUR ? CUR.live : !$("player").hidden && following);
  b.hidden = !liveNow || !(following || (p && p.shared !== false));
  b.setAttribute("aria-pressed", String(following));
}

// -- subtitles: a shared file's and a recording's (services/web_play._subtitles) ------------------
// Off until one is picked; the language picked last is taken again for the
// next title that has it. One text track of the page's own, its cues
// changed with each pick - a <video> keeps every track ever added to it.
let SUBS = [], subOn = "", subAsk = 0, subTrack = null;
function subsTrack() {
  if (!subTrack) subTrack = video.addTextTrack("subtitles", W.cast_subtitles, "");
  return subTrack;
}
function subsEmpty() {
  if (!subTrack) return;
  subTrack.mode = "hidden";
  while (subTrack.cues && subTrack.cues.length) subTrack.removeCue(subTrack.cues[0]);
  subTrack.mode = "disabled";
}
function subsClear() { subAsk++; SUBS = []; subOn = ""; subsEmpty(); $("ccBtn").hidden = true; $("qBtn").hidden = true; }
// *drawn*: those that are pictures, shown only drawn into the video - the
// play is begun again with one (*burn* the one in it now).
function subsOffer(list, drawn, burn) {
  SUBS = (Array.isArray(list) ? list : []).filter((t) => t && /^s\d{1,2}$/.test(t.id) && typeof t.url === "string"
    && t.url.startsWith("/web/media/"));
  for (const t of Array.isArray(drawn) ? drawn : []) if (Number.isInteger(t.burn)) SUBS.push(Object.assign({id: "b" + t.burn}, t));
  $("ccBtn").hidden = !SUBS.length;
  if (Number.isInteger(burn)) { subOn = "b" + burn; return; }
  const want = store.get("web.subs") || "";
  if (!want || want === "off") return;
  const t = SUBS.find((x) => x.url && (x.lang || x.name) === want && !x.forced) || SUBS.find((x) => x.url && (x.lang || x.name) === want);
  if (t) subsPick(t, false);
}
function subsPick(t, kept) {
  const burnt = subOn[0] === "b";
  if (burnt || (t && t.burn !== undefined)) {
    if (kept && !(t && t.burn !== undefined)) store.set("web.subs", t ? t.lang || t.name : "off");
    if (!t || t.id !== subOn) replay({burn: t && t.burn !== undefined ? t.burn : undefined});
    return;
  }
  subAsk++;
  subsEmpty();
  subOn = t ? t.id : "";
  if (kept) store.set("web.subs", t ? (t.lang || t.name) : "off");
  if (!t) return;
  subsTrack().mode = "showing";
  subsFetch(t, 0, subAsk);
}
async function subsFetch(t, from, mine) {
  let got = null;
  try {
    const r = await fetch(t.url + "?from=" + from, {cache: "no-store"});
    if (r.ok) got = await r.json();
  } catch (e) { got = null; }
  if (mine !== subAsk) return;
  const Cue = window.VTTCue || window.TextTrackCue;
  const track = subsTrack();
  let n = from;
  if (got && Array.isArray(got.cues)) {
    for (const c of got.cues) {
      if (!Array.isArray(c) || c.length !== 3) continue;
      const a = Number(c[0]), b = Number(c[1]);
      if (!(a >= 0 && b > a) || typeof c[2] !== "string") continue;
      try { track.addCue(new Cue(a, b, c[2])); } catch (e) { /* one cue less */ }
    }
    n = Number(got.next) || from;
    if (got.done) return;
    if (n > from && got.cues.length >= 2000) { subsFetch(t, n, mine); return; }
  }
  setTimeout(() => { if (mine === subAsk) subsFetch(t, n, mine); }, 15000);
}
// A track named by its language alone named in the page's own language.
function subsName(t) {
  let name = t.name || t.lang || t.id;
  if (t.by_lang && t.lang) {
    try {
      const said = new Intl.DisplayNames([LANG], {type: "language"}).of(t.lang);
      if (said && said !== t.lang) {
        name = said.charAt(0).toLocaleUpperCase(LANG) + said.slice(1);
        if (t.forced) name += " (" + W.webp_sub_forced + ")";
        else if (t.sdh) name += " (SDH)";
      }
    } catch (e) { /* the server's name */ }
  }
  return name;
}
function subsMenu() {
  if (!SUBS.length) return;
  menu([[W.cast_subs_off, () => subsPick(null, true), !subOn],
    ...SUBS.map((t) => [subsName(t), () => subsPick(t, true), subOn === t.id])], W.cast_subtitles);
  $("menuBtn").setAttribute("aria-expanded", "false");
  $("ccBtn").setAttribute("aria-expanded", "true");
}

// -- the menu: who is watching, forget this browser ---------------------------------------------
function closeMenu() { $("menu").hidden = true; $("menuBtn").setAttribute("aria-expanded", "false"); $("ccBtn").setAttribute("aria-expanded", "false"); $("qBtn").setAttribute("aria-expanded", "false"); }
function menu(entries, heading) {
  const m = $("menu");
  if (m.hidden) opener = document.activeElement;
  m.textContent = "";
  if (heading) m.appendChild(el("h3", "", heading));
  for (const [words, act, checked] of entries) {
    const b = el("button", "", words);
    b.type = "button";
    if (checked !== undefined) { b.setAttribute("role", "menuitemradio"); b.setAttribute("aria-checked", String(!!checked)); }
    b.addEventListener("click", () => { closeMenu(); refocus(); act(); });
    m.appendChild(b);
  }
  m.hidden = false;
  $("menuBtn").setAttribute("aria-expanded", "true");
  const first = m.querySelector("button");
  if (first) first.focus();
}
function mainMenu() {
  menu([[W.profile_who_short, viewers], [W.webp_forget, () => menu([[W.webp_forget, forget], [W.common_cancel, () => {}]], W.webp_forget_ask)]]);
}
async function viewers() {
  let got;
  try { got = await call("viewers"); } catch (e) { return; }
  menu((got.items || []).map((p) => [p.name, () => pick(p), p.id === got.chosen]), W.profile_who_short);
}
async function pick(p, pin) {
  if (p.pin && pin === undefined) {
    const m = $("menu");
    if (m.hidden) opener = document.activeElement;
    m.textContent = "";
    m.appendChild(el("h3", "", p.name));
    const row = el("form", "pinRow"), input = el("input"), go = el("button", "primary", W.common_ok);
    input.type = "password"; input.inputMode = "numeric"; input.autocomplete = "off"; input.setAttribute("aria-label", W.webp_pin); input.placeholder = W.webp_pin;
    go.type = "submit";
    row.append(input, go);
    row.addEventListener("submit", (ev) => { ev.preventDefault(); const v = input.value; input.value = ""; closeMenu(); refocus(); pick(p, v); });
    m.appendChild(row);
    m.hidden = false; input.focus();
    return;
  }
  try { await call("viewer", pin ? {profile: p.id, pin} : {profile: p.id}); }
  catch (e) { if (e.status === 403 || e.status === 429) say(CUR ? "pSay" : "listSay", W.webp_pin_wrong, true); return; }
  if (tab) openTab(tab);
}
async function forget() {
  try { await call("forget", {}); } catch (e) { /* forgotten here either way */ }
  unpaired("");
}

// -- the keys and the controls ----------------------------------------------------------------
$("pairTitle").textContent = W.webp_pair_title;
$("askHint").textContent = W.webp_ask_hint;
$("askGo").textContent = W.webp_ask_go;
$("askWaitHint").textContent = W.webp_ask_wait_hint;
$("askCancel").textContent = W.common_cancel;
$("haveCode").textContent = W.webp_have_code;
$("askInstead").textContent = W.webp_ask_instead;
$("pairHint").textContent = W.webp_pair_hint;
$("codeLabel").textContent = W.webp_code;
$("pairGo").textContent = W.webp_pair_go;
$("filter").placeholder = W.mitt_filter_a11y; $("filter").setAttribute("aria-label", W.mitt_filter_a11y);
$("source").setAttribute("aria-label", W.webp_source);
$("layout").setAttribute("aria-label", W.webp_grid);
$("up").setAttribute("aria-label", W.btn_back); $("back").setAttribute("aria-label", W.btn_back);
$("menuBtn").setAttribute("aria-label", W.webp_menu);
$("osJoin").textContent = W.webp_watch_along;
$("followBtn").textContent = W.webp_follow;
$("ccBtn").setAttribute("aria-label", W.cast_subtitles);
$("more").textContent = W.card_scroll_on;
$("pairForm").addEventListener("submit", pair);
$("askGo").addEventListener("click", askToWatch);
$("askCancel").addEventListener("click", askCancel);
$("haveCode").addEventListener("click", () => way("code"));
$("askInstead").addEventListener("click", () => { way("ask"); $("askGo").focus(); });
$("menuBtn").addEventListener("click", () => { if ($("menu").hidden) mainMenu(); else closeMenu(); });
$("back").addEventListener("click", back);
$("osJoin").addEventListener("click", joinServer);
$("followBtn").addEventListener("click", () => { if (following) { following = false; followSync(); } else joinServer(); });
$("ccBtn").addEventListener("click", () => { if ($("menu").hidden) subsMenu(); else closeMenu(); });
$("qBtn").addEventListener("click", () => { if ($("menu").hidden) qualityMenu(); else closeMenu(); });
qualityShown();
document.addEventListener("visibilitychange", () => { if (!document.hidden) liveLook(); });
$("up").addEventListener("click", () => { up(); toRow(); });
$("source").addEventListener("change", () => { source = $("source").value; store.set("web.source", source); load(); });
$("layout").addEventListener("click", () => { layout[tab] = grid() ? "rows" : "grid"; store.set("web.layout", JSON.stringify(layout)); draw(); });
$("more").addEventListener("click", () => { if (server()) load(true); else { shown += STEP; draw(); } });
$("filter").addEventListener("input", () => {
  clearTimeout(timer);
  if (view) up();
  if (server()) timer = setTimeout(() => load(), 300); else { shown = STEP; draw(); }
});
document.addEventListener("click", (ev) => {
  if ($("menu").hidden || $("menu").contains(ev.target)) return;
  for (const b of [$("menuBtn"), $("ccBtn"), $("qBtn")]) if (ev.target === b || b.contains(ev.target)) return;
  closeMenu();
});
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape") return;
  if (!$("menu").hidden) { closeMenu(); refocus(); }
  else if (asking) askCancel();
  else if (!$("codeWay").hidden && !$("pair").hidden) { way("ask"); $("askGo").focus(); }
  else if (!$("player").hidden) back();
  else if (view) { up(); toRow(); }
  else return;
  ev.preventDefault();
});
if (DEV) begin(); else unpaired("");
"""
