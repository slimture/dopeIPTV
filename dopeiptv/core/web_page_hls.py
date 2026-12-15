"""The web player's own HLS player (core/web_page.py puts it in its page):
the server's HLS - fMP4, one picture and one sound, as
services/server_transcode.py makes it - played through Media Source
Extensions where the browser plays no HLS itself (Firefox, Chrome on a
computer), with no library from anywhere else. No Qt.

``HlsPlay`` reads the playlist, the init segment and each segment into one
SourceBuffer of the codecs the playlist's master names (ffmpeg writes them:
``CODECS``), or - a file of the library, which has no master - the init
segment's own sample entries (``initCodecs``: avcC's profile and level,
esds' audio object type). A live playlist is asked again every half segment
from three segments behind its end and caught up with when the picture
falls behind; an EVENT one is read ahead of the picture by ``AHEAD`` seconds
alone, a seek anywhere in its length taken to its segment - waiting while
the server has not made it yet -, the picture behind it let go.
"""
from __future__ import annotations

JS = r"""
// The server's own HLS through Media Source Extensions (core/web_page_hls.py).
const MSE = window.ManagedMediaSource || window.MediaSource || null;
const AHEAD = 30, LIVE_AHEAD = 12, BEHIND = 60;
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
function nativeHls(v) { return !!(v.canPlayType && v.canPlayType("application/vnd.apple.mpegurl")); }
function parseList(text) {
  const out = {seq: 0, target: 4, ended: false, map: "", segs: []};
  let dur = 0;
  for (const raw of String(text).split("\n")) {
    const line = raw.trim();
    if (line.startsWith("#EXT-X-MEDIA-SEQUENCE:")) out.seq = parseInt(line.slice(22), 10) || 0;
    else if (line.startsWith("#EXT-X-TARGETDURATION:")) out.target = Math.min(30, Math.max(1, parseFloat(line.slice(22)) || 4));
    else if (line.startsWith("#EXT-X-ENDLIST")) out.ended = true;
    else if (line.startsWith("#EXT-X-MAP:")) { const m = /URI="([^"]*)"/.exec(line); if (m) out.map = m[1]; }
    else if (line.startsWith("#EXTINF:")) dur = Math.max(0, parseFloat(line.slice(8)) || 0);
    else if (line && !line.startsWith("#") && /^[A-Za-z0-9._-]+$/.test(line)) {
      out.segs.push({uri: line, dur, seq: out.seq + out.segs.length}); dur = 0;
    }
  }
  return out;
}
function codecsOf(master) {
  const m = /CODECS="([A-Za-z0-9., ]*)"/.exec(master || "");
  return m ? m[1].replace(/\s/g, "") : "";
}
// The codecs an init segment's sample entries say.
function initCodecs(buf) {
  const b = new Uint8Array(buf), dv = new DataView(buf), out = [];
  const four = (i) => String.fromCharCode(b[i], b[i + 1], b[i + 2], b[i + 3]);
  const h2 = (x) => (x | 0).toString(16).padStart(2, "0");
  const OPEN = new Set(["moov", "trak", "mdia", "minf", "stbl"]);
  function boxes(start, end, each) {
    let i = start;
    while (i + 8 <= end) {
      const size = dv.getUint32(i);
      if (size < 8 || i + size > end) return;
      each(four(i + 4), i, i + size);
      i += size;
    }
  }
  function child(start, end, want) {
    let at = -1;
    boxes(start, end, (t, i) => { if (at < 0 && t === want) at = i; });
    return at;
  }
  function aot(p, end) {
    const len = () => { let n = 0; for (let k = 0; k < 4 && p < end; k++) { const c = b[p++]; n = (n << 7) | (c & 0x7f); if (!(c & 0x80)) break; } return n; };
    if (b[p++] !== 3) return 2;
    len(); p += 2;
    const fl = b[p++];
    if (fl & 0x80) p += 2;
    if (fl & 0x40) p += 1 + b[p];
    if (fl & 0x20) p += 2;
    if (b[p++] !== 4) return 2;
    len();
    const oti = b[p]; p += 13;
    if (oti !== 0x40 || b[p++] !== 5) return 2;
    len();
    const a = p < end ? b[p] >> 3 : 0;
    return a > 0 && a < 31 ? a : 2;
  }
  function walk(start, end) {
    boxes(start, end, (t, i, e) => {
      if (OPEN.has(t)) walk(i + 8, e);
      else if (t === "stsd") boxes(i + 16, e, (s, j, f) => {
        if (s === "avc1" || s === "avc3") {
          const c = child(j + 86, f, "avcC");
          if (c >= 0 && c + 12 <= f) out.push(s + "." + h2(b[c + 9]) + h2(b[c + 10]) + h2(b[c + 11]));
        } else if (s === "mp4a") {
          const c = child(j + 36, f, "esds");
          out.push("mp4a.40." + (c >= 0 ? aot(c + 12, Math.min(f, c + dv.getUint32(c))) : 2));
        }
      });
    });
  }
  try { walk(0, b.length); } catch (e) { return []; }
  return out;
}
class HlsPlay {
  // opts: live, duration (s), master (its address or ""), onFail(kind).
  constructor(video, url, opts) {
    this.v = video; this.o = opts; this.gen = 0; this.target = null;
    this.base = url.slice(0, url.lastIndexOf("/") + 1); this.name = url.slice(this.base.length);
    this.list = null; this.next = 0; this.busy = false; this.gone = false; this.ended = false; this.timer = 0;
    this.ms = new MSE();
    if (MSE === window.ManagedMediaSource) video.disableRemotePlayback = true;
    this.src = URL.createObjectURL(this.ms);
    video.src = this.src;
    this.onSeek = () => this.seeking();
    video.addEventListener("seeking", this.onSeek);
    this.ms.addEventListener("sourceopen", () => this.open(), {once: true});
  }
  async fetchOk(path, text) {
    for (let tries = 0; ; tries++) {
      if (this.gone) throw new Error("gone");
      const r = await fetch(this.base + path, {cache: "no-store"});
      if (r.ok) return text ? r.text() : r.arrayBuffer();
      if ((r.status === 503 || r.status === 404) && tries < 30) { await sleep(r.status === 503 ? 2000 : 1000); continue; }
      throw new Error(String(r.status));
    }
  }
  async refresh() { this.list = parseList(await this.fetchOk(this.name, true)); return this.list; }
  async open() {
    try {
      const list = await this.refresh();
      let codecs = this.o.master ? codecsOf(await this.fetchOk(this.o.master.slice(this.base.length), true)) : "";
      const init = await this.fetchOk(list.map || "init.mp4", false);
      if (!codecs) codecs = initCodecs(init).join(",");
      const type = 'video/mp4; codecs="' + codecs + '"';
      if (!codecs || !MSE.isTypeSupported(type)) { this.fail("cant"); return; }
      this.sb = this.ms.addSourceBuffer(type);
      if (!this.o.live && this.o.duration > 0) this.ms.duration = this.o.duration;
      await this.append(init);
      const segs = list.segs;
      this.next = segs.length ? segs[this.o.live ? Math.max(0, segs.length - 3) : 0].seq : list.seq;
      this.pump();
    } catch (e) { this.fail("failed"); }
  }
  buffered(t) {
    const r = this.v.buffered;
    for (let i = 0; i < r.length; i++) if (r.start(i) <= t + 0.3 && t < r.end(i)) return r.end(i) - t;
    return 0;
  }
  seeking() {
    if (this.gone || !this.list || this.buffered(this.v.currentTime) > 0.5) return;
    this.gen++; this.target = this.v.currentTime; this.ended = false;
    clearTimeout(this.timer);
    this.pump();
  }
  findTarget() {
    const segs = this.list.segs;
    if (this.o.live) { if (segs.length) this.next = segs[Math.max(0, segs.length - 3)].seq; this.target = null; return true; }
    let at = 0;
    for (const s of segs) { if (this.target < at + s.dur) { this.next = s.seq; this.target = null; return true; } at += s.dur; }
    return false;
  }
  async pump() {
    if (this.busy || this.gone) return;
    this.busy = true;
    let wait = 1000;
    try {
      while (!this.gone) {
        this.tick();
        if (this.target !== null && !this.findTarget()) {
          if (this.list.ended) { this.target = null; continue; }
          wait = 2000; await this.refresh(); break;
        }
        if (this.buffered(this.v.currentTime) > (this.o.live ? LIVE_AHEAD : AHEAD)) break;
        const segs = this.list.segs, seg = segs.find((s) => s.seq === this.next);
        if (!seg) {
          if (segs.length && this.next < segs[0].seq) { this.next = segs[0].seq; continue; }
          if (this.list.ended) { this.finish(); break; }
          wait = Math.max(500, this.list.target * 500);
          const before = segs.length ? segs[segs.length - 1].seq : -1;
          await this.refresh();
          const now = this.list.segs;
          if ((now.length ? now[now.length - 1].seq : -1) === before && !this.list.ended) break;
          continue;
        }
        const gen = this.gen;
        let data;
        try { data = await this.fetchOk(seg.uri, false); } catch (e) {
          if (this.o.live && !this.gone) { await this.refresh(); continue; }
          throw e;
        }
        if (gen !== this.gen || this.gone) continue;
        await this.trim();
        await this.append(data);
        if (gen === this.gen) this.next = seg.seq + 1;
      }
    } catch (e) { if (!this.gone) this.fail("failed"); }
    finally { this.busy = false; }
    if (!this.gone && !this.ended) { clearTimeout(this.timer); this.timer = setTimeout(() => this.pump(), wait); }
  }
  // A live picture behind - or stopped before a small gap - brought on.
  tick() {
    const v = this.v, r = v.buffered;
    if (!r.length || v.paused || this.target !== null) return;
    const t = v.currentTime, end = r.end(r.length - 1);
    if (this.o.live && this.list && end - t > 3 * this.list.target + LIVE_AHEAD) { v.currentTime = end - this.list.target; return; }
    if (v.readyState < 3) for (let i = 0; i < r.length; i++) if (r.start(i) > t && r.start(i) - t < 1) { v.currentTime = r.start(i) + 0.05; return; }
  }
  wait() {
    return new Promise((ok) => {
      if (!this.sb.updating) { ok(); return; }
      this.sb.addEventListener("updateend", () => ok(), {once: true});
    });
  }
  async trim() {
    const t = this.v.currentTime, r = this.v.buffered;
    if (!r.length || t - r.start(0) < BEHIND + 10) return;
    await this.wait();
    try { this.sb.remove(0, t - BEHIND); } catch (e) { return; }
    await this.wait();
  }
  async append(data, again) {
    await this.wait();
    try {
      this.sb.appendBuffer(data);
    } catch (e) {
      if (e.name !== "QuotaExceededError" || again) throw e;
      await this.wait();
      const t = this.v.currentTime;
      if (t > 5) { this.sb.remove(0, t - 5); await this.wait(); }
      return this.append(data, true);
    }
    await this.wait();
  }
  finish() {
    this.ended = true;
    if (this.ms.readyState === "open" && !this.sb.updating) { try { this.ms.endOfStream(); } catch (e) { /* closed meanwhile */ } }
  }
  fail(kind) {
    if (this.gone) return;
    const said = this.o.onFail;
    this.destroy();
    if (said) said(kind);
  }
  destroy() {
    this.gone = true; this.gen++;
    clearTimeout(this.timer);
    this.v.removeEventListener("seeking", this.onSeek);
    try { URL.revokeObjectURL(this.src); } catch (e) { /* gone already */ }
  }
}
"""
