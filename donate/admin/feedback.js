/* The admin page's Inbox and Reviews.
 *
 * The Inbox: questions from the website, feedback and error reports from
 * the app (Send feedback…, and the offer after an error or a crash) in one
 * list beside the one open. Its filters over the page: To answer (what was
 * written and not read or answered yet, what they replied, the problems
 * nobody has looked at), Questions, Feedback (by what it is about),
 * Crashes (the problems grouped by what went wrong - the same error from
 * many people is one row), Answered and Archived; how far back it reaches
 * over the list, everything kept to begin with. The one open shows the
 * whole conversation - report, answer, reply, answer… - with the answer box
 * under it; a problem shows its latest report under the answer to everyone
 * who has it. Each can be marked seen or fixed, archived (out of the lists
 * and the count, under Archived) or deleted for good, and copied - as plain
 * text from its row (Copy; the service writes the text, feedback.py
 * plain(), the conversation after it included), the whole list as shown
 * (Copy all shown), or as a block to paste into a conversation with whoever
 * fixes it. Which build sent a report: "source" is marked, and the lists
 * filter by build. From the website only what was written is kept, and the
 * page's language: no browser or system is shown for it.
 *
 * A conversation, still anonymous: an answer may let the person reply once
 * ("Let them reply", on by default for "Need more details"); their reply
 * shows in the thread and makes the report unread again.
 *
 * New reports and replies come in by themselves: while the page is in
 * front the service is asked every EVERY ms with the revision the page has
 * (nothing read when nothing changed), and what is new is drawn in place -
 * the one open stays open with what is typed in it, the filters and the
 * scroll stay, the count beside Inbox follows.
 *
 * Several at once: a box before each row (Shift for a run of them), and
 * over the list what is picked - marked seen (fixed, for problems),
 * archived or deleted together, deletion asked first. What people wrote
 * can be ordered the latest, the oldest or the unread first. The numbers -
 * a bar a day, by version, system and build - folded under the list.
 *
 * Reviews (AdminReviews): what people rate the app, from the app and the
 * website, waiting until shown on the site or hidden - nothing shows on
 * dopeiptv.org before it is approved here; deleted for good when it is
 * spam, asked first. The rating counts every review read, shown or hidden -
 * never one still waiting, as the site's.
 *
 * /admin/feedback, /admin/feedback-item, /admin/feedback-copy,
 * /admin/feedback-mark, /admin/feedback-reply, /admin/feedback-archive,
 * /admin/feedback-delete in donate.py (feedback.py); /admin/reviews,
 * /admin/review-mark, /admin/review-delete for the reviews (a service
 * without them: said quietly). The app scrubs a report before the person
 * sends it; the service scrubs it again. An external file for the CSP.
 */
(function () {
  "use strict";
  const K = window.AdminKit;
  if (!K) { return; }
  const { $, mk, num } = K;
  const when = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const KIND = { error: "Error", crash: "Crash", feedback: "Feedback" };
  // What the person picked in the app: what it is about, where, how often.
  const TOPIC = { bug: "Not working", idea: "Idea", like: "Likes", question: "Question" };
  const AREA = { playback: "Playback", guide: "Guide", recording: "Recording", lists: "Channels and lists",
                 settings: "Settings", cast: "Casting", updates: "Updates", other: "Something else",
                 website: "The website" };
  const OFTEN = { always: "every time", sometimes: "sometimes", once: "once" };
  // Which build sent it (X-dopeIPTV-Build; reports from before it are unknown).
  const BUILD = { official: "Official", source: "From source", unknown: "Unknown" };
  // What the Inbox shows: its filters over the page.
  const VIEWS = [["todo", "To answer"], ["questions", "Questions"], ["feedback", "Feedback"],
                 ["crashes", "Crashes"], ["answered", "Answered"], ["archived", "Archived"]];
  let view = "todo";
  // How far back it reaches: everything kept, unless narrowed.
  const SPANS = [[0, "Any time"], [7, "The last 7 days"], [30, "The last 30 days"], [90, "The last 90 days"],
                 [365, "The last 12 months"]];
  let span = 0;
  const spanText = () => (span ? (span === 365 ? "the last 12 months" : "the last " + span + " days") : "everything kept");
  // Feedback by what it is about, and every list by the build that sent it.
  let topic = "", build = "";
  // A list's sorting and filtering, folded away until asked for.
  const tools = { g: false, i: false };
  // Answers the app shows in its own language (feedback.py REPLY_CODES);
  // words of one's own go with any of them, or alone as a note.
  const REPLY = [["thanks", "Thanks, noted"], ["known", "Known problem, being worked on"],
                 ["fixed", "Fixed in…"], ["needinfo", "Need more details"], ["note", "Own words only"]];
  const SAID = { thanks: "Thanks - read and noted.", known: "A known problem, being worked on.",
                 fixed: "Fixed in {v}.", needinfo: "More details would help.", note: "" };
  let res = null, loading = false, again = false, refill = false;
  // The report or problem open beside the list ("i:" + id, "g:" + key): kept
  // open, with what is typed in it, when the lists are drawn again.
  let open = null, openKey = "";
  // Rows that came or changed since the last look: lit up for a moment.
  let fresh = new Set();
  // How the problems are ordered and which show: most people hit first,
  // fixed ones out of the way, one version at a time if wanted.
  const SORTS = [["count", "Most reported"], ["recent", "Most recent"], ["versions", "Most versions"],
                 ["new", "Newest problem"]];
  let sort = "count", only = "open", version = "";
  // What people wrote, in the order picked: the latest first (a reply
  // brings its report up), the oldest first, or what is not read first.
  const WORD_SORTS = [["recent", "Latest first"], ["oldest", "Oldest first"], ["unread", "Unread first"]];
  let wordSort = "recent";
  // Rows picked to act on together, per list ("g:" + a problem's key,
  // "i:" + a report's id): kept while the lists are drawn again, dropped
  // once their row is no longer shown - nothing is done to a row out of sight.
  const picked = { g: new Set(), i: new Set() };
  const lastPick = { g: "", i: "" };
  const bars = { g: null, i: null };

  const LOGIN = "/admin/login?next=" + encodeURIComponent("/admin/#inbox");
  function get(url) {
    return fetch(url, { credentials: "same-origin", cache: "no-store" }).then((r) => {
      if (r.status === 401) { location.replace(LOGIN); }
      if (!r.ok) { throw new Error("HTTP " + r.status); }
      return r.json();
    });
  }
  function post(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(body) }).then((r) => r.ok);
  }
  const plural = (n, one, more) => num.format(n) + " " + (n === 1 ? one : more);

  // What was written (feedback, a question from the website) against an
  // error or a crash; a question: one picked as such in the app, or asked
  // on the website.
  const written = (i) => i.kind === "feedback";
  const isQuestion = (i) => i.topic === "question" || (i.from === "site" && !i.topic);
  // What waits for an answer: not read yet, a reply to an answer, or asked
  // for one in the app and not given it - until answered or archived.
  const waitsForMe = (i) => written(i) && !i.archived && (i.state === "new" || !!i.waiting || (i.answerable && !i.replies));
  const newProblem = (g) => !g.archived && g.state === "new";
  // How many wait in a summary: the count beside Inbox.
  function toAnswer(r) {
    return (r.items || []).filter(waitsForMe).length + (r.groups || []).filter(newProblem).length;
  }
  // What a row is, in a word or three.
  function label(i) {
    if (i.waiting) { return "Reply to your answer"; }
    if (isQuestion(i)) { return "Question"; }
    if (i.topic && TOPIC[i.topic]) { return "Feedback · " + TOPIC[i.topic]; }
    return KIND[i.kind] || "Feedback";
  }
  function langName(code) {
    try { return code && K.langNames ? K.langNames.of(code) : code || ""; } catch (e) { return code; }
  }
  // Where it came from: the website (and the page's language), or the app
  // and its version - never the browser or the system of a question asked
  // on the website.
  function origin(i) {
    if (i.from === "site") { return "site" + (i.lang ? " · " + langName(i.lang) : ""); }
    return "app" + (i.version && i.version !== "?" ? " " + i.version : "");
  }
  // How many each filter holds, before a list's own filters.
  function viewCount(v) {
    const items = (res.items || []).filter(written), groups = res.groups || [];
    const n = {
      todo: () => items.filter(waitsForMe).length + groups.filter(newProblem).length,
      questions: () => items.filter((i) => !i.archived && isQuestion(i)).length,
      feedback: () => items.filter((i) => !i.archived && !isQuestion(i)).length,
      crashes: () => groups.filter((g) => !g.archived && g.state !== "fixed").length,
      answered: () => items.filter((i) => !i.archived && i.replies && !i.waiting).length +
                      groups.filter((g) => !g.archived && g.replies).length,
      archived: () => items.filter((i) => i.archived).length + groups.filter((g) => g.archived).length,
    }[v];
    return n ? n() : 0;
  }
  const saidText = (a) => (SAID[a.code] || "").replace("{v}", a.version || "the next version") + (a.text ? " " + a.text : "");

  // -- copying, phones included -----------------------------------------------
  // The clipboard takes text only during a tap: the Clipboard API where the
  // page may use it, else a selected textarea and execCommand. Text still to
  // be fetched goes in as a promise (ClipboardItem - Safari keeps the tap for
  // it); where that is not taken, the button asks for a second tap, with the
  // text at hand by then.
  function copyByHand(text) {
    const was = document.activeElement;
    const ta = mk("textarea", "copy-buffer");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.setAttribute("aria-hidden", "true");
    document.body.append(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);        // iOS selects nothing without it
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    ta.remove();
    if (was && was.focus) { was.focus(); }
    return ok;
  }
  function copyNow(text) {
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(() => true, () => copyByHand(text));
    }
    return Promise.resolve(copyByHand(text));
  }
  function copyLater(promise) {
    let tried = Promise.resolve(false);
    if (window.ClipboardItem && navigator.clipboard && navigator.clipboard.write && window.isSecureContext) {
      try {
        const item = new ClipboardItem({ "text/plain": promise.then((t) => new Blob([t], { type: "text/plain" })) });
        tried = navigator.clipboard.write([item]).then(() => true, () => false);
      } catch (e) { tried = Promise.resolve(false); }
    }
    return tried.then((ok) => ok || promise.then(copyNow));
  }
  // A button that copies what *text()* gives - a string, or a promise of
  // one - and says so for a moment.
  function copyButton(label, cls, text) {
    const b = mk("button", cls, label);
    b.type = "button";
    let ready = null, timer = 0;
    const say = (words, cls2, stay) => {
      clearTimeout(timer);
      b.textContent = words;
      b.classList.remove("done", "again");
      if (cls2) { b.classList.add(cls2); }
      if (!stay) { timer = setTimeout(() => { b.textContent = label; b.classList.remove("done", "again"); }, 2200); }
    };
    const said = (ok) => say(ok ? "Copied \u2713" : "Could not copy - select the text and copy it", ok ? "done" : "");
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      if (ready === null) {
        const got = text();
        if (typeof got === "string") { ready = got; }
        else {
          const p = Promise.resolve(got);
          p.then((t) => { ready = t; }, () => {});
          copyLater(p).then((ok) => (ok ? said(true) : say("Tap again to copy", "again", true)),
                            (err) => say("Could not load it" + (err && err.message ? ": " + err.message : "")));
          return;
        }
      }
      copyNow(ready).then(said);
    });
    return b;
  }
  // The plain text of reports (feedback.py plain(), with their conversation),
  // fetched once each - again once the report has something new.
  const copies = new Map();
  function fetchCopies(ids) {
    const want = ids.filter((id) => id && !copies.has(id));
    if (!want.length) { return Promise.resolve(copies); }
    return get("/admin/feedback-copy?ids=" + want.map(encodeURIComponent).join(",")).then((r) => {
      (r.items || []).forEach((i) => copies.set(i.id, i.copy));
      return copies;
    });
  }
  const utc = (t) => new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC";
  const buildsText = (b) => Object.keys(b || {}).filter((k) => b[k]).map((k) => k + " " + b[k]).join(", ") || "unknown";
  // A problem's line above its latest report.
  function groupHead(g) {
    return "Problem: " + (g.sig || "(no message)") + "\n" +
      "Reported " + g.count + (g.count === 1 ? " time" : " times") + " in " + spanText() + " - versions " +
      g.versions.join(", ") + " - " + g.systems.join(", ") + " - builds " + buildsText(g.builds) +
      " - first " + utc(g.first) + ", last " + utc(g.last) + " - " + g.state + "\n\nThe latest report:\n";
  }
  function groupCopy(g) {
    return () => fetchCopies([g.latest]).then((c) => groupHead(g) + (c.get(g.latest) || "(not found)\n"));
  }
  function itemCopy(it) {
    return () => copies.get(it.id) || fetchCopies([it.id]).then((c) => c.get(it.id) || "(not found)\n");
  }
  const RULE = "\n" + "-".repeat(60) + "\n\n";
  // Everything the list shows, in its order, as one text.
  function copyAll(what, shown, ids, one) {
    return copyButton("Copy all shown", "btn btn-small quiet fb-copy-all", () => fetchCopies(ids).then((c) =>
      "dopeIPTV " + what + " - " + shown.length + " shown, " + spanText() + (build ? ", build " + BUILD[build].toLowerCase() : "") +
      RULE + shown.map((x) => one(x, c)).join(RULE)));
  }
  function buildSelect() {
    const sel = mk("select", "fb-select");
    sel.setAttribute("aria-label", "Build");
    [["", "Every build"], ["official", "Official"], ["source", "From source"], ["unknown", "Unknown build"]]
      .forEach(([v, t]) => { const o = mk("option", "", t); o.value = v; o.selected = build === v; sel.append(o); });
    sel.addEventListener("change", () => { build = sel.value; lists(); });
    return sel;
  }
  function sourceChip(n, total) {
    const c = mk("span", "chip b-source", "Source");
    c.title = n === undefined ? "Sent from an app run from source (a checkout)"
      : num.format(n) + " of " + num.format(total) + " from an app run from source (a checkout)";
    return c;
  }
  function show() {
    if (loading) { again = true; return; }
    loading = true;
    later();
    $("fb-status").textContent = res ? "" : "Loading…";
    const asked = span;
    get("/admin/feedback?days=" + asked).then((r) => {
      if (asked !== span) { return; }                // narrowed meanwhile: asked again
      res = r;
      waiting = null;
      if (!span) { allRes = r; badgeRev = r.rev; }
      draw();
    })
      .catch((e) => { $("fb-status").textContent = "Could not load the reports: " + e.message; })
      .finally(() => { loading = false; if (again) { again = false; show(); } });
    K.writeHash();
  }
  // After a change made here (a mark, an answer, the archive): the lists
  // again, and the one open drawn again with them.
  function reload() { refill = true; show(); }

  function big(label, value, note, cls) {
    const b = mk("div", "big" + (cls ? " " + cls : ""));
    const row = mk("div", "row");
    row.append(mk("span", "value", value));
    b.append(mk("span", "label", label), row, mk("span", "note", note));
    return b;
  }

  function draw() {
    $("fb-status").textContent = "";
    const k = res.kinds || {};
    const head = mk("div", "sum-head");
    const line = mk("p", "sentence");
    const strong = (t) => mk("strong", "", t);
    line.append(strong(num.format(res.total)), document.createTextNode(res.total === 1 ? " report, " : " reports, "),
                strong(num.format(res.open_groups)), document.createTextNode(res.open_groups === 1 ? " problem not yet fixed." : " problems not yet fixed."));
    head.append(mk("div", "when", spanText().replace(/^./, (c) => c.toUpperCase())), line,
                mk("div", "today", num.format(res.new) + " not read yet"));
    const bigs = mk("div", "bigs");
    bigs.append(big("Errors", num.format(k.error || 0), "caught by the app"),
                big("Crashes", num.format(k.crash || 0), "the app went down", "crash"),
                big("Feedback", num.format(k.feedback || 0), "in people's own words", "fb"));
    $("fb-summary").replaceChildren(head, bigs);
    chart();
    $("fb-versions").replaceChildren(K.listCard("By version", res.by_version || [], (v) => v),
                                     K.listCard("By system", res.by_os || [], (v) => v),
                                     K.listCard("By build", res.by_build || [], (v) => BUILD[v] || v));
    filtersBar();
    spanBar();
    lists();
    if (refill) {
      refill = false;
      const a = open && open.fbArgs;
      if (a) {
        const g = a.group ? (res.groups || []).find((x) => x.key === a.key) : null;
        if (!a.group || g) { load(open, a.id, a.key, g, false); }
      }
    }
    if (!open) { blank(); }
    openWanted();
  }
  // The filters over the page, each with how many it holds.
  function filtersBar() {
    $("ib-filters").replaceChildren(...VIEWS.map(([v, name]) => {
      const n = viewCount(v);
      const b = mk("button", "chip-btn", name);
      b.type = "button";
      b.setAttribute("aria-pressed", v === view ? "true" : "false");
      if (n || v === "todo") { b.append(mk("span", "c", num.format(n))); }
      b.addEventListener("click", () => {
        if (view === v) { return; }
        view = v;
        topic = "";
        filtersBar();
        lists();
      });
      return b;
    }));
  }
  // How far back the Inbox reaches, over the list.
  function spanBar() {
    const sel = mk("select", "fb-select");
    sel.setAttribute("aria-label", "How far back");
    SPANS.forEach(([v, t]) => { const o = mk("option", "", t); o.value = String(v); o.selected = span === v; sel.append(o); });
    sel.addEventListener("change", () => { span = Number(sel.value) || 0; show(); });
    $("ib-tools").replaceChildren(sel, buildSelect());
  }
  // The lists the filter shows - what was written first, then the
  // problems - and a word when neither holds anything.
  function lists() {
    const a = words(), b = problems();
    const none = $("ib-none");
    none.hidden = a || b;
    if (!none.hidden) {
      none.replaceChildren(mk("strong", "", view === "todo" ? "Nothing waits for you" : "Nothing here"),
        document.createTextNode(view === "todo" ? "Everything is read and answered." :
          build ? "Nothing from this build " + (span ? "in " + spanText() : "kept") + "." :
          "Nothing like this " + (span ? "in " + spanText() : "kept") + "."));
    }
  }
  // A list as a section of the Inbox: its name, how many, and behind a
  // link its sorting and filtering and the boxes to pick several.
  function section(box, p, title, n, controlsBar, ...rest) {
    const sec = mk("div", "ib-sec" + (tools[p] ? " tools" : ""));
    const head = mk("div", "ib-sec-head");
    const h = mk("h3", "", title);
    h.append(mk("span", "c", num.format(n)));
    const more = mk("button", "link", tools[p] ? "Done" : "Select and sort");
    more.type = "button";
    more.setAttribute("aria-expanded", tools[p] ? "true" : "false");
    more.addEventListener("click", () => {
      tools[p] = !tools[p];
      if (p === "g") { problems(); } else { words(); }
      const again = box.querySelector(".ib-sec-head .link");
      if (again) { again.focus(); }
    });
    head.append(h, more);
    controlsBar.hidden = !tools[p];
    sec.append(head, controlsBar, ...rest);
    box.replaceChildren(sec);
    box.hidden = false;
  }

  // A bar a day, errors and crashes on feedback.
  function chart() {
    const days = res.per_day || [];
    const box = $("fb-chart");
    if (!days.length) { box.replaceChildren(mk("p", "empty", "No reports in this period.")); return; }
    const W = 760, H = 140, pad = 18, n = days.length, bw = Math.max(3, Math.min(26, (W - 2 * pad) / n - 3));
    const top = Math.max(1, ...days.map((d) => d[1] + d[2] + d[3]));
    const svg = K.svg("svg", { viewBox: "0 0 " + W + " " + (H + 22), class: "fb-bars", role: "img",
                               "aria-label": "Reports per day" });
    days.forEach((d, i) => {
      const x = pad + i * ((W - 2 * pad) / n);
      let y = H;
      [[d[3], "fb"], [d[1], "err"], [d[2], "crash"]].forEach(([v, cls]) => {
        if (!v) { return; }
        const h = Math.max(2, v / top * (H - 10));
        y -= h;
        const r = K.svg("rect", { x: x, y: y, width: bw, height: h, rx: 2, class: cls });
        r.addEventListener("mouseenter", (e) => K.showTip(e, d[0] + ": " + d[1] + " errors, " + d[2] + " crashes, " +
                                                            d[3] + " feedback"));
        r.addEventListener("mouseleave", K.hideTip);
        svg.append(r);
      });
    });
    const first = K.svg("text", { x: pad, y: H + 16, class: "axis" }); first.textContent = days[0][0];
    const last = K.svg("text", { x: W - pad, y: H + 16, class: "axis", "text-anchor": "end" }); last.textContent = days[n - 1][0];
    svg.append(first, last);
    const legend = mk("div", "legend");
    [["err", "Errors"], ["crash", "Crashes"], ["fb", "Feedback"]].forEach(([c, t]) => {
      const s = mk("span", "key " + c); s.append(mk("i"), document.createTextNode(t)); legend.append(s);
    });
    box.replaceChildren(legend, svg);
  }

  function stateChip(state) {
    return mk("span", "chip st-" + state, state === "fixed" ? "Fixed" : state === "seen" ? "Seen" : "New");
  }
  function chip(cls, text, title) {
    const c = mk("span", "chip " + cls, text);
    if (title) { c.title = title; }
    return c;
  }

  // A row of a list: its key on it (the scroll is kept by it), lit up when
  // it is new since the last look.
  function row(rk, state) {
    const li = mk("li", "fb-row st-" + state + (fresh.has(rk) ? " fresh" : "") + (openKey === rk ? " sel" : ""));
    li.dataset.key = rk;
    return li;
  }
  // A row's conversation, in the pane beside the list: the one open stays
  // open, with what is typed in it; *list* says it found its row again.
  function bodyFor(rk, list) {
    if (open && openKey === rk) { list.kept = true; return open; }
    const body = mk("div", "fb-body");
    body.hidden = true;
    return body;
  }
  // The one open whose row a filter leaves out stays open (an answer just
  // sent moves it to Answered); gone from the service, it closes.
  function letGo(prefix, list) {
    if (openKey.charAt(0) !== prefix || list.kept || !res) { return; }
    const id = openKey.slice(2);
    const there = prefix === "g" ? (res.groups || []).some((g) => g.key === id) : (res.items || []).some((i) => i.id === id);
    if (!there) { open = null; openKey = ""; blank(); }
  }

  // -- picking several ---------------------------------------------------------
  // A box before each row; Shift picks every row between it and the one
  // picked before. The bar over the list says how many and does to them all
  // what a report's own buttons do to one (delete asks first, naming what goes).
  const keyOf = (p, x) => p + ":" + (p === "g" ? x.key : x.id);
  function prune(p, shown) {
    const keep = new Set(shown.map((x) => keyOf(p, x)));
    picked[p].forEach((k) => { if (!keep.has(k)) { picked[p].delete(k); } });
  }
  function setPicked(p, li, on) {
    const set = picked[p];
    if (on) { set.add(li.dataset.key); } else { set.delete(li.dataset.key); }
    li.classList.toggle("picked", on);
    const b = li.querySelector(".fb-line .fb-pick input");
    if (b) { b.checked = on; }
  }
  function pickLine(p, rk, li, btn, what) {
    const line = mk("div", "fb-line");
    const lab = mk("label", "fb-pick");
    const box = mk("input");
    box.type = "checkbox";
    box.checked = picked[p].has(rk);
    box.setAttribute("aria-label", "Select: " + what);
    li.classList.toggle("picked", box.checked);
    box.addEventListener("click", (e) => {
      const from = lastPick[p];
      lastPick[p] = rk;
      const rows = li.parentNode ? [].slice.call(li.parentNode.children) : [];
      const a = rows.findIndex((x) => x.dataset.key === from);
      if (!e.shiftKey || a < 0 || from === rk) { return; }
      const b = rows.indexOf(li);
      rows.slice(Math.min(a, b), Math.max(a, b) + 1).forEach((x) => setPicked(p, x, box.checked));
    });
    box.addEventListener("change", () => { setPicked(p, li, box.checked); refreshBar(p); });
    lab.append(box);
    line.append(lab, btn);
    return line;
  }
  function refreshBar(p) {
    const old = bars[p];
    if (!old || !old.isConnected) { return null; }
    const bar = pickBar(p, old.fbShown);
    old.replaceWith(bar);
    return bar;
  }
  // What goes when the rows picked are deleted, said before they go.
  function deleteManyWords(p, chosen) {
    const n = chosen.length;
    const sum = (f) => chosen.reduce((s, x) => s + (f(x) || 0), 0);
    if (p === "g") {
      const all = sum((g) => g.all || g.count);
      const outside = all - sum((g) => g.count);
      return "Delete " + (n === 1 ? "this problem" : "these " + num.format(n) + " problems") + " for good: " +
        (all === 1 ? "its one report" : "all " + plural(all, "report", "reports")) +
        (outside > 0 ? " (" + num.format(outside) + " of them outside the period shown)" : "") +
        ", the answers to " + (n === 1 ? "it" : "them") + " and every reply to those? Whoever asked for answers in" +
        " the app finds nothing any more. This cannot be undone.";
    }
    const parts = [];
    const answers = sum((i) => i.replies), replies = sum((i) => i.thread), codes = sum((i) => (i.answerable ? 1 : 0));
    if (answers) { parts.push(plural(answers, "answer", "answers")); }
    if (replies) { parts.push(plural(replies, "reply from them", "replies from them")); }
    return "Delete " + (n === 1 ? "this feedback" : "these " + plural(n, "feedback report", "feedback reports")) +
      " for good" + (parts.length ? ", with " + parts.join(" and ") : "") +
      (codes ? " - and " + (codes === 1 ? "its code, so their app finds" : "their codes, so their apps find") +
               " nothing for " + (codes === 1 ? "it" : "them") + " any more" : "") +
      "? This cannot be undone.";
  }
  function pickBar(p, shown) {
    const set = picked[p];
    const keys = shown.map((x) => keyOf(p, x));
    const chosen = shown.filter((x) => set.has(keyOf(p, x)));
    const n = chosen.length;
    const bar = mk("div", "fb-pick-bar" + (n ? " on" : ""));
    bar.fbShown = shown;
    bars[p] = bar;
    const all = mk("label", "fb-pick-all");
    const span = mk("span", "fb-pick");
    const box = mk("input");
    box.type = "checkbox";
    box.checked = n > 0 && n === keys.length;
    box.indeterminate = n > 0 && n < keys.length;
    box.setAttribute("aria-label", n === keys.length ? "Select none" : "Select all shown");
    span.append(box);
    all.append(span, mk("span", "", n ? num.format(n) + " of " + num.format(keys.length) + " selected"
                                      : "Select all " + num.format(keys.length)));
    box.addEventListener("change", () => {
      // Some or none picked: all of them; all of them: none.
      const on = n < keys.length;
      const list = bar.parentNode;
      keys.forEach((k) => (on ? set.add(k) : set.delete(k)));
      if (list) { list.querySelectorAll(".fb-row").forEach((li) => setPicked(p, li, set.has(li.dataset.key))); }
      const again = refreshBar(p);
      const f = again && again.querySelector(".fb-pick-all input");
      if (f) { f.focus(); }
    });
    bar.append(all);
    if (!n) { return bar; }
    const ids = chosen.map((x) => (p === "g" ? x.key : x.id));
    const inArchive = view === "archived" || (p === "g" && view === "crashes" && only === "archived");
    const act = (label, cls, title, run) => {
      const b = mk("button", "btn btn-small quiet" + (cls ? " " + cls : ""), label);
      b.type = "button";
      if (title) { b.title = title; }
      b.addEventListener("click", () => run(b));
      bar.append(b);
    };
    // Done to them all: the picks let go and the lists asked again.
    const send = (b, url, body) => {
      b.disabled = true;
      post(url, body).catch(() => false).then((ok) => {
        if (!ok) { b.disabled = false; b.textContent = "Could not do it - try again"; return; }
        set.clear();
        reload();
      });
    };
    act("Mark seen", "", "", (b) => send(b, "/admin/feedback-mark", { keys: ids, state: "seen", threads: p === "i" }));
    if (p === "g") { act("Mark fixed", "", "", (b) => send(b, "/admin/feedback-mark", { keys: ids, state: "fixed" })); }
    act(inArchive ? "Unarchive" : "Archive", "", inArchive ? "Back into the lists"
        : "Out of the lists and the unread count - under Archived",
        (b) => send(b, "/admin/feedback-archive", { keys: ids, archived: !inArchive }));
    act("Delete…", "danger", "", (b) => {
      if (!window.confirm(deleteManyWords(p, chosen))) { return; }
      b.disabled = true;
      post("/admin/feedback-delete", p === "g" ? { groups: ids } : { keys: ids }).catch(() => false).then((ok) => {
        if (!ok) { b.disabled = false; b.textContent = "Could not delete them"; return; }
        if (open && chosen.some((x) => keyOf(p, x) === openKey)) { open.hidden = true; open = null; openKey = ""; blank(); }
        chosen.forEach((x) => copies.delete(p === "g" ? x.latest : x.id));
        set.clear();
        show();
      });
    });
    act("Clear", "", "Select none", () => { set.clear(); if (p === "g") { problems(); } else { words(); } });
    return bar;
  }

  function controls(shown) {
    const bar = mk("div", "fb-controls");
    const chips = mk("div", "fb-chips");
    SORTS.forEach(([key, label]) => {
      const b = mk("button", "chip-f" + (sort === key ? " on" : ""), label);
      b.type = "button";
      b.setAttribute("aria-pressed", sort === key ? "true" : "false");
      b.addEventListener("click", () => { sort = key; problems(); });
      chips.append(b);
    });
    const which = mk("select", "fb-select");
    which.setAttribute("aria-label", "Which problems");
    [["open", "Not fixed"], ["all", "All"], ["fixed", "Fixed"], ["archived", "Archived"]].forEach(([v, t]) => {
      const o = mk("option", "", t); o.value = v; o.selected = only === v; which.append(o);
    });
    which.addEventListener("change", () => { only = which.value; filtersBar(); lists(); });
    which.hidden = view !== "crashes";
    const ver = mk("select", "fb-select");
    ver.setAttribute("aria-label", "Version");
    const all = mk("option", "", "Every version"); all.value = ""; ver.append(all);
    (res.by_version || []).forEach(([v]) => { const o = mk("option", "", v); o.value = v; o.selected = version === v; ver.append(o); });
    ver.addEventListener("change", () => { version = ver.value; problems(); });
    bar.append(chips, which, ver);
    if (shown.length) {
      bar.append(copyAll("problems", shown, shown.map((g) => g.latest),
                         (g, c) => groupHead(g) + (c.get(g.latest) || "(not found)\n")));
    }
    return bar;
  }

  // The problems: one row per kind of error (the same error from many
  // people is one row), ordered as chosen - most reported first to begin
  // with, so what hits the most people is at the top. Under To answer the
  // ones nobody has looked at, under Crashes as chosen (not fixed to begin
  // with), and those answered or archived under theirs. How many it shows.
  function problems() {
    const box = $("fb-problems");
    let groups = res.groups || [];
    if (view === "todo") { groups = groups.filter(newProblem); }
    else if (view === "answered") { groups = groups.filter((g) => !g.archived && g.replies); }
    else if (view === "archived") { groups = groups.filter((g) => g.archived); }
    else if (view === "crashes") {
      groups = groups.filter((g) => (only === "archived") === !!g.archived);
      if (only === "open") { groups = groups.filter((g) => g.state !== "fixed"); }
      if (only === "fixed") { groups = groups.filter((g) => g.state === "fixed"); }
    } else { groups = []; }
    if (version) { groups = groups.filter((g) => g.versions.indexOf(version) >= 0); }
    if (build) { groups = groups.filter((g) => (g.builds || {})[build]); }
    const by = {
      count: (a, b) => b.count - a.count || b.last - a.last,
      recent: (a, b) => b.last - a.last,
      versions: (a, b) => b.versions.length - a.versions.length || b.count - a.count,
      new: (a, b) => b.first - a.first,
    }[sort];
    groups.sort(by);
    prune("g", groups);
    const list = { kept: false };
    const title = view === "todo" ? "New problems" : view === "crashes" ? "Problems" :
      view === "answered" ? "Problems answered" : "Problems archived";
    if (!groups.length) {
      letGo("g", list);
      if (view !== "crashes" || !(res.groups || []).length) { box.replaceChildren(); box.hidden = true; return 0; }
      section(box, "g", title, 0, controls([]), mk("p", "empty", only === "archived" ? "Nothing archived " +
        (span ? "in " + spanText() : "") + "." : "Nothing matches - try All" + (build || version ? " and Every build and version." : ".")));
      return 1;
    }
    const ul = mk("ul", "fb-list");
    groups.forEach((g) => {
      const rk = "g:" + g.key;
      const li = row(rk, g.state);
      const btn = mk("button", "fb-head");
      btn.type = "button";
      const who = mk("span", "who");
      who.append(mk("span", "what", (KIND[g.kind] || "Report") + " · " + plural(g.count, "report", "reports")),
                 chip("red", g.versions[g.versions.length - 1] || "?", "Versions " + g.versions.join(", ")));
      if ((g.builds || {}).source) { who.append(sourceChip(g.builds.source, g.count)); }
      if (g.state === "fixed") { who.append(stateChip(g.state)); }
      if (g.replies) { who.append(mk("span", "chip answered", "Answered")); }
      if (g.archived) { who.append(chip("archived", "Archived")); }
      who.append(mk("span", "when", K.since(g.last)));
      const t = mk("span", "t");
      t.append(who, mk("span", "pv sig", g.sig || "(no message)"));
      btn.append(mk("span", "dot " + (g.state === "new" ? "err" : "read")), t);
      btn.title = g.systems.join(", ") + " · first " + when.format(new Date(g.first * 1000)) +
        " · last " + when.format(new Date(g.last * 1000));
      const body = bodyFor(rk, list);
      btn.addEventListener("click", () => toggle(body, rk, g.latest, g.key, g));
      const line = pickLine("g", rk, li, btn, g.sig || "(no message)");
      line.append(copyButton("Copy", "fb-copy", groupCopy(g)));
      li.append(line);
      ul.append(li);
    });
    letGo("g", list);
    section(box, "g", title, groups.length, controls(groups), pickBar("g", groups), ul);
    return groups.length;
  }

  // What people wrote, in the order picked (the latest first to begin
  // with: a reply to an answer brings its report up). Feedback by what it
  // is about too.
  function topicChips(shown) {
    const t = res.topics || {};
    const chips = mk("div", "fb-chips ib-topics");
    chips.setAttribute("role", "group");
    chips.setAttribute("aria-label", "About");
    const live = (res.items || []).filter((i) => written(i) && !i.archived && !isQuestion(i));
    [["", "All", live.length]].concat(Object.keys(TOPIC).filter((k) => k !== "question").map((k) => [k, TOPIC[k], t[k] || 0]))
      .forEach(([key, name, n]) => {
        if (key && !n) { return; }
        const on = topic === key;
        const b = mk("button", "chip-f" + (on ? " on" : ""), name + " " + num.format(n));
        b.type = "button";
        b.setAttribute("aria-pressed", on ? "true" : "false");
        b.addEventListener("click", () => { topic = key; words(); });
        chips.append(b);
      });
    return chips;
  }
  function wordControls(shown) {
    const bar = mk("div", "fb-controls");
    const order = mk("select", "fb-select");
    order.setAttribute("aria-label", "Order");
    WORD_SORTS.forEach(([v, t]) => { const o = mk("option", "", t); o.value = v; o.selected = wordSort === v; order.append(o); });
    order.addEventListener("change", () => { wordSort = order.value; words(); });
    bar.append(order);
    if (shown.length) { bar.append(copyAll("feedback", shown, shown.map((i) => i.id), (i, c) => c.get(i.id) || "(not found)\n")); }
    return bar;
  }

  function words() {
    const box = $("fb-words");
    const every = (res.items || []).filter(written);
    const list = { kept: false };
    const pick = {
      todo: waitsForMe,
      questions: (i) => !i.archived && isQuestion(i),
      feedback: (i) => !i.archived && !isQuestion(i) && (!topic || i.topic === topic),
      answered: (i) => !i.archived && i.replies && !i.waiting,
      archived: (i) => i.archived,
    }[view];
    if (!pick) { letGo("i", list); box.replaceChildren(); box.hidden = true; return 0; }
    const unread = (i) => (i.state === "new" ? 1 : 0);
    const by = {
      recent: (a, b) => b.last - a.last,
      oldest: (a, b) => a.t - b.t,
      unread: (a, b) => unread(b) - unread(a) || b.last - a.last,
    }[wordSort] || ((a, b) => b.last - a.last);
    const items = every.filter(pick).filter((i) => !build || i.build === build).sort(by);
    prune("i", items);
    const title = { todo: "Written to you", questions: "Questions", feedback: "Feedback",
                    answered: "Answered", archived: "Archived" }[view];
    if (!items.length && (view !== "feedback" || !topic)) { letGo("i", list); box.replaceChildren(); box.hidden = true; return 0; }
    const ul = mk("ul", "fb-list");
    items.forEach((it) => {
      const rk = "i:" + it.id;
      const li = row(rk, it.state);
      const btn = mk("button", "fb-head");
      btn.type = "button";
      const who = mk("span", "who");
      who.append(mk("span", "what", label(it)),
                 chip(it.from === "site" ? "blue" : "", origin(it), it.from === "site" ? "Asked on the website" : "Sent from the app"));
      if (it.build === "source") { who.append(sourceChip()); }
      if (it.open && !it.waiting) { who.append(chip("can", "Can reply", "Your answer lets them reply - they have not yet")); }
      else if (it.replies && !it.waiting) { who.append(mk("span", "chip answered", "Answered")); }
      if (it.archived) { who.append(chip("archived", "Archived")); }
      who.append(mk("span", "when", K.since(it.last)));
      const t = mk("span", "t");
      t.append(who, mk("span", "pv", it.preview || "(empty)"));
      btn.append(mk("span", "dot" + (it.state === "new" || it.waiting ? "" : " read")), t);
      btn.title = when.format(new Date(it.t * 1000)) + (it.thread ? " · " + plural(it.thread, "reply", "replies") : "");
      const body = bodyFor(rk, list);
      btn.addEventListener("click", () => toggle(body, rk, it.id, it.id));
      const line = pickLine("i", rk, li, btn, it.preview || "(empty)");
      line.append(copyButton("Copy", "fb-copy", itemCopy(it)));
      li.append(line);
      ul.append(li);
    });
    letGo("i", list);
    const rest = items.length ? [pickBar("i", items), ul] : [mk("p", "empty", build ? "Nothing from this build on this topic."
      : "Nothing on this topic " + (span ? "in " + spanText() : "kept") + ".")];
    if (view === "feedback") { rest.unshift(topicChips(items)); }
    section(box, "i", title, items.length, wordControls(items), ...rest);
    return 1;
  }

  // Answering: one report, or a group (everyone who reported that problem,
  // and whoever reports it later). Only reports whose sender asked for
  // answers in the app can be told; the rest are counted. One report's
  // answer may let them reply, once ("Let them reply"; never a group's) -
  // in a problem too, answered to the sender of the report shown alone.
  function answerBox(r, key, group) {
    const box = mk("div", "fb-answer");
    let one = !group;                         // to one report's sender
    const head = mk("p", "fb-answer-head");
    const headText = () => {
      if (one) {
        if (!r.answerable) {
          return r.from === "site" ? "Asked on the website, with no way to answer it there - nothing can be sent back."
                                   : "This person did not ask for answers in the app.";
        }
        return group ? "Answer only the person behind the latest report - shown in their app, in their language."
                     : "Answer - shown in their app, in their language (your own words as written).";
      }
      const can = group.answerable;
      return can ? "Answer everyone with this problem - " + num.format(can) + " of " + num.format(group.count) +
                   " asked for answers in the app, and anyone who reports it later is told too."
                 : "Nobody who reported this asked for answers in the app - an answer still reaches whoever reports it later.";
    };
    head.textContent = headText();
    box.append(head);
    if (group) {
      (r.replies || []).forEach((a) => {
        box.append(mk("p", "fb-said", when.format(new Date(a.t * 1000)) + " · " + saidText(a)));
      });
    }
    if (!group && !r.answerable) { return box; }
    // Nothing picked at first: often the answer is words of one's own. A
    // picked one picked again goes back to none; none with words sends them
    // as they are ("note").
    let code = "", touched = false;
    const chips = mk("div", "fb-chips");
    const version = mk("input", "fb-version");
    Object.assign(version, { placeholder: "1.5.1 (empty: the next version)", autocomplete: "off", spellcheck: false });
    version.hidden = true;
    // Let them reply: on for "Need more details", off for the rest, until
    // flipped by hand - then as flipped.
    const letReply = mk("label", "fb-open");
    const tick = mk("input");
    tick.type = "checkbox";
    tick.addEventListener("change", () => { touched = true; });
    letReply.append(tick, mk("span", "", "Let them reply"),
                    mk("span", "muted", "once, in the app - then it waits for your next answer"));
    letReply.hidden = !one;
    const byCode = () => { if (!touched) { tick.checked = code === "needinfo"; } };
    REPLY.filter(([k]) => k !== "note").forEach(([k, label]) => {
      const b = mk("button", "chip-f", label);
      b.type = "button";
      b.setAttribute("aria-pressed", "false");
      b.addEventListener("click", () => {
        code = code === k ? "" : k;
        [].forEach.call(chips.children, (c) => {
          const on = c === b && code === k;
          c.classList.toggle("on", on);
          c.setAttribute("aria-pressed", on ? "true" : "false");
        });
        version.hidden = code !== "fixed";
        byCode();
      });
      chips.append(b);
    });
    byCode();
    const words = mk("textarea", "fb-words-in");
    Object.assign(words, { rows: 3, maxLength: 1500,
                           placeholder: "Your own words - shown as written (after the answer picked above, if any)" });
    const send = mk("button", "btn fb-send", one ? "Send answer" : "Send to all of them");
    send.type = "button";
    const said = mk("span", "muted");
    send.addEventListener("click", () => {
      if (!code && !words.value.trim()) { said.textContent = "Pick an answer or write something first."; return; }
      send.disabled = true;
      const body = { target: one ? "report" : "group", key: one ? r.id : key, code: code || "note",
                     text: words.value, version: version.value.trim() };
      if (one) { body.open = tick.checked; }
      post("/admin/feedback-reply", body).then((ok) => {
        if (!ok) { said.textContent = "Could not save it."; send.disabled = false; return; }
        if (open) { open.fbForm = null; }        // a fresh box for the next answer
        copies.delete(r.id);
        reload();
      });
    });
    const line = mk("div", "fb-actions");
    line.append(said, send);
    // A problem whose latest report asked for answers: everyone with it, or
    // that one person - who may then reply.
    let who = null;
    if (group && r.answerable) {
      who = mk("div", "fb-chips fb-who");
      who.setAttribute("role", "group");
      who.setAttribute("aria-label", "Who the answer goes to");
      who.append(mk("span", "fb-who-to", "To:"));
      const whoBtns = [];
      [[false, "Everyone with this problem"], [true, "Only the sender of the latest report"]].forEach(([v, label]) => {
        const b = mk("button", "chip-f" + (v === one ? " on" : ""), label);
        b.type = "button";
        b.setAttribute("aria-pressed", v === one ? "true" : "false");
        whoBtns.push([v, b]);
        b.addEventListener("click", () => {
          one = v;
          whoBtns.forEach(([w, c]) => {
            const on = w === one;
            c.classList.toggle("on", on);
            c.setAttribute("aria-pressed", on ? "true" : "false");
          });
          head.textContent = headText();
          letReply.hidden = !one;
          send.textContent = one ? "Send answer" : "Send to all of them";
          byCode();
        });
        who.append(b);
      });
    }
    box.append(...[who, chips, version, letReply, words, line].filter(Boolean));
    return box;
  }

  // A report's conversation, in order: the report, each answer, each reply
  // to one - with their times; a reply has its own Copy.
  function thread(r) {
    const box = mk("div", "fb-thread");
    const entry = (cls, label, ...extra) => {
      const el = mk("div", "fb-entry " + cls);
      const top = mk("div", "fb-entry-head");
      top.append(mk("span", "fb-entry-who", label), ...extra.filter(Boolean));
      el.append(top);
      box.append(el);
      return el;
    };
    entry("report", (r.from === "site" ? "Asked on the website" : (KIND[r.kind] || "Report")) + " · " +
          when.format(new Date(r.t * 1000)))
      .append(mk("pre", "fb-text" + (r.kind === "feedback" ? " words" : ""), r.text));
    (r.conversation || []).forEach((e) => {
      const at = when.format(new Date(e.t * 1000));
      if (e.who === "reply") {
        entry("reply", "They replied · " + at + " · " + e.version + " · " + e.os,
              e.state === "new" ? stateChip("new") : null, copyButton("Copy", "fb-copy", () => e.copy))
          .append(mk("p", "fb-reply-text", e.text));
        return;
      }
      entry("answer", (e.group ? "You answered everyone with this problem · " : "You answered · ") + at,
            e.can ? chip("can", "Waiting for their reply", "They may reply to this answer, once") : null)
        .append(mk("p", "fb-said", saidText(e) || "(no words)"));
    });
    return box;
  }

  // What goes when a report or a problem is deleted, said before it goes.
  function deleteWords(r, group) {
    if (group) {
      const n = group.all || group.count;
      const outside = n - group.count;
      return "Delete this problem for good: " + (n === 1 ? "its one report" : "all " + plural(n, "report", "reports")) +
        (outside > 0 ? " (" + num.format(outside) + " of them outside the period shown)" : "") +
        ", the answers to it and every reply to those? Whoever asked for answers in the app finds nothing any more." +
        " This cannot be undone.";
    }
    const talk = r.conversation || [];
    const answers = talk.filter((e) => e.who === "answer" && !e.group).length;
    const replies = talk.filter((e) => e.who === "reply").length;
    const parts = ["the report"];
    if (answers) { parts.push(plural(answers, "answer", "answers")); }
    if (replies) { parts.push(plural(replies, "reply from them", "replies from them")); }
    const list = parts.length > 1 ? parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1] : parts[0];
    return "Delete this " + (r.kind === "feedback" ? "feedback" : (KIND[r.kind] || "report").toLowerCase() + " report") +
      " for good: " + list + (r.answerable ? " - and its code, so their app finds nothing for it any more" : "") +
      "? This cannot be undone.";
  }

  // The buttons over an open report or problem.
  function actions(r, key, group) {
    const bar = mk("div", "fb-actions fb-marks");
    // The same plain text, fenced, to paste into a conversation about a fix.
    bar.append(copyButton("Copy for a bug fix", "btn", () => "```\n" + (r.copy || r.text || "").replace(/\n+$/, "") + "\n```\n"));
    [["seen", "Mark seen"], ["fixed", "Mark fixed"], ["new", "Mark new"]].forEach(([state, label]) => {
      const b = mk("button", "btn quiet", label);
      b.type = "button";
      b.addEventListener("click", () => post("/admin/feedback-mark", { key: key, state: state }).then((ok) => {
        if (ok) { reload(); }
      }));
      bar.append(b);
    });
    const isArchived = group ? !!group.archived : !!r.archived;
    const arch = mk("button", "btn quiet", isArchived ? "Unarchive" : "Archive");
    arch.type = "button";
    arch.title = isArchived ? "Back into the lists" : "Out of the lists and the unread count - under Archived";
    arch.addEventListener("click", () => post("/admin/feedback-archive", { key: key, archived: !isArchived })
      .then((ok) => { if (ok) { reload(); } }));
    const del = mk("button", "btn quiet danger", "Delete…");
    del.type = "button";
    del.addEventListener("click", () => {
      if (!window.confirm(deleteWords(r, group))) { return; }
      del.disabled = true;
      post("/admin/feedback-delete", { key: key, group: !!group }).then((ok) => {
        if (!ok) { del.disabled = false; del.textContent = "Could not delete it"; return; }
        if (open) { open.hidden = true; }
        open = null; openKey = "";
        copies.delete(r.id);
        show();
      });
    });
    bar.append(arch, del);
    return bar;
  }

  // The pane beside the list with nothing open.
  function blank() {
    const pane = $("ib-conv");
    if (!pane) { return; }
    const box = mk("div", "ib-empty");
    box.append(mk("strong", "", "Nothing open"), document.createTextNode("Pick a message to read it and answer."));
    pane.replaceChildren(box);
    const inbox = $("inbox");
    if (inbox) { inbox.classList.remove("reading"); }
  }
  // What the one open is: its name, where it came from, its facts.
  function headOf(r, group) {
    const head = mk("div", "ib-head");
    const back = mk("button", "link ib-back", "\u2039 All messages");
    back.type = "button";
    back.addEventListener("click", () => {
      $("inbox").classList.remove("reading");
      const li = [].slice.call(document.querySelectorAll("#tab-feedback .fb-row")).find((x) => x.dataset.key === openKey);
      if (li) { li.scrollIntoView({ block: "center" }); const b = li.querySelector(".fb-head"); if (b) { b.focus(); } }
    });
    const words = mk("div");
    const at = when.format(new Date((group ? group.last : r.t) * 1000));
    if (group) {
      words.append(mk("h2", "", (KIND[group.kind] || "Report") + " · " + plural(group.count, "report", "reports")),
                   mk("div", "sub", "First " + when.format(new Date(group.first * 1000)) + " · the latest " + at));
    } else {
      const it = (res && (res.items || []).find((i) => i.id === r.id)) || r;
      words.append(mk("h2", "", label(it) + (r.from === "site" ? " from the website" : " from the app")),
                   mk("div", "sub", (r.from === "site" ? (r.lang ? langName(r.lang) + " · " : "") : "") + at));
    }
    head.append(back, words);
    const facts = mk("div", "ib-facts");
    if (group) {
      facts.append(chip("red", "Versions " + group.versions.join(", ")), chip("", group.systems.join(", ")),
                   stateChip(group.state));
      if ((group.builds || {}).source) { facts.append(sourceChip(group.builds.source, group.count)); }
      facts.append(chip("", plural(group.answerable || 0, "asked for answers", "asked for answers")));
      if (group.archived) { facts.append(chip("archived", "Archived")); }
    } else {
      if (r.from === "site") { facts.append(chip("blue", "From the website")); }
      else {
        facts.append(chip("", "App " + (r.version || "?")), chip("", r.os || "?"));
        if (r.build === "source") { facts.append(sourceChip()); }
      }
      const it = (res && (res.items || []).find((i) => i.id === r.id)) || {};
      if (it.area && AREA[it.area]) { facts.append(chip("", AREA[it.area])); }
      if (it.often && OFTEN[it.often]) { facts.append(chip("", "Happens " + OFTEN[it.often])); }
      if (it.archived) { facts.append(chip("archived", "Archived")); }
    }
    return [head, facts];
  }
  // A report in full: its conversation, the answer box under it, and the
  // marks, the archive, the copies at the foot; a problem: the answer to
  // all of them over its latest report.
  function fill(body, r, key, group, first) {
    if (r.copy) { copies.set(r.id, r.copy); }
    const bar = actions(r, key, group);
    const [head, facts] = headOf(r, group);
    if (group) {
      // The answer being written - to everyone or to one - stays as it is
      // when the problem is drawn again, as one report's does.
      const kept = !first && body.fbForm && body.fbForm.fbFor === r.id ? body.fbForm : null;
      const form = kept || answerBox(r, key, group);
      form.fbFor = r.id;                        // a newer latest report: a fresh box
      body.fbForm = form;
      const latest = mk("div", "fb-entry report");
      const top = mk("div", "fb-entry-head");
      top.append(mk("span", "fb-entry-who", "The latest report · " + when.format(new Date(r.t * 1000)) + " · " +
                    r.version + " · " + r.os));
      latest.append(top, mk("pre", "fb-text", r.text));
      const talk = mk("div", "fb-thread");
      talk.append(latest);
      body.replaceChildren(head, facts, talk, form, bar);
    } else {
      // The answer being written stays as it is when the conversation is
      // drawn again (a reply came, a mark changed).
      const form = (!first && body.fbForm) || answerBox(r, key, null);
      body.fbForm = form;
      body.replaceChildren(head, facts, thread(r), form, bar);
    }
    if (r.state === "new" && key === r.id) { post("/admin/feedback-mark", { key: r.id, state: "seen" }); }
    // Its replies read now too.
    if ((r.unread || []).length) { post("/admin/feedback-mark", { keys: r.unread, state: "seen" }); }
  }
  function load(body, id, key, group, first) {
    return get("/admin/feedback-item?id=" + encodeURIComponent(id)).then((r) => {
      if (open !== body) { return; }              // closed meanwhile
      fill(body, r, key, group, first);
    }).catch((e) => {
      if (first && open === body) { body.replaceChildren(mk("p", "error", "Could not load it: " + e.message)); }
    });
  }
  // A row picked: its conversation in the pane beside the list (on a
  // narrow screen in the list's place, with the way back over it). Picked
  // again, it stays.
  function toggle(body, rk, id, key, group) {
    const inbox = $("inbox"), pane = $("ib-conv");
    inbox.classList.add("reading");
    if (open === body && openKey === rk && !body.hidden) { return; }
    if (open && open !== body) { open.hidden = true; }
    open = body;
    openKey = rk;
    document.querySelectorAll("#tab-feedback .fb-row").forEach((li) => li.classList.toggle("sel", li.dataset.key === rk));
    body.fbArgs = { id: id, key: key, group: !!group };
    body.fbForm = null;
    body.hidden = false;
    body.replaceChildren(mk("p", "muted", "Loading…"));
    pane.replaceChildren(body);
    pane.scrollTop = 0;
    if (window.matchMedia && window.matchMedia("(max-width: 1100px)").matches) {
      const y = inbox.getBoundingClientRect().top;
      if (y < 0) { window.scrollBy(0, y - 12); }
    }
    load(body, id, key, group, true);
  }
  // Opened from elsewhere (Home): the filter that holds it, its row, its
  // conversation.
  let wanted = "";
  function openWanted() {
    if (!wanted || !res) { return; }
    const rk = wanted, id = rk.slice(2), isGroup = rk.charAt(0) === "g";
    const x = isGroup ? (res.groups || []).find((g) => g.key === id) : (res.items || []).find((i) => i.id === id);
    if (!x) {
      if (span) { span = 0; show(); return; }       // further back than the list reaches
      wanted = "";
      return;
    }
    wanted = "";
    const shows = (v) => {
      view = v;
      if (v === "crashes") { only = x.archived ? "archived" : "all"; }
      lists();
      return [].slice.call(document.querySelectorAll("#tab-feedback .fb-row")).find((li) => li.dataset.key === rk);
    };
    const order = isGroup ? [view, "todo", "crashes", "answered", "archived"]
                          : [view, "todo", isQuestion(x) ? "questions" : "feedback", "answered", "archived"];
    let li = null;
    for (const v of order) { topic = ""; li = shows(v); if (li) { break; } }
    filtersBar();
    if (!li) { return; }
    li.scrollIntoView({ block: "nearest" });
    const b = li.querySelector(".fb-head");
    if (b) { b.click(); }
  }

  // -- what comes in by itself ---------------------------------------------------
  // While the page is in front: asked every EVERY ms with the revision the
  // page has - the tab's own period while it shows, else everything for the
  // tab's count - and told "same" when nothing changed. Signed out: no more
  // asking (and on the tab, the sign-in page, as everywhere).
  const EVERY = 45000;
  let timer = 0, asking = false, stopped = false, badgeRev = "", waiting = null, allRes = null;
  function onTab() { const t = $("tab-feedback"); return !!t && !t.hidden; }
  // An answer being typed or a list being chosen from on the tab: a redraw
  // now would take it away - it waits until the field is left.
  function busy() {
    const ae = document.activeElement;
    const tab = $("tab-feedback");
    return !!ae && !!tab && tab.contains(ae) && (/^(SELECT|TEXTAREA)$/.test(ae.tagName) ||
      (ae.tagName === "INPUT" && ae.type !== "checkbox"));
  }
  function later() {
    clearTimeout(timer);
    if (!stopped && document.visibilityState === "visible") { timer = setTimeout(tick, EVERY); }
  }
  function tick() {
    clearTimeout(timer);
    if (stopped || document.visibilityState !== "visible") { return; }
    if (asking || loading) { later(); return; }
    const here = onTab() && !!res;
    const days = here ? span : 0;
    asking = true;
    fetch("/admin/feedback?days=" + days + "&rev=" + encodeURIComponent((here ? res.rev : badgeRev) || ""),
          { credentials: "same-origin", cache: "no-store" })
      .then((r) => {
        if (r.status === 401) {
          stopped = true;
          if (onTab()) { location.replace(LOGIN); }
          return null;
        }
        return r.ok ? r.json() : null;
      })
      .then((r) => {
        if (r) { reviewsSaid(r); }
        if (!r || r.same) { return; }
        if (!here) { badgeRev = r.rev; allRes = r; count(toAnswer(r)); K.home(); return; }
        if (!days) { allRes = r; badgeRev = r.rev; }
        if (onTab() && res && !loading && span === days) { update(r); }
      })
      .catch(() => { /* asked again at the next tick */ })
      .then(() => { asking = false; later(); });
  }
  // The row at the top of the window, and where it is: the same row at the
  // same place once the lists are drawn again.
  function topRow() {
    const rows = [].slice.call(document.querySelectorAll("#tab-feedback .fb-row"));
    const top = rows.find((li) => li.getBoundingClientRect().bottom > 0);
    return top ? { key: top.dataset.key, y: top.getBoundingClientRect().top } : null;
  }
  function keepPlace(a) {
    if (!a) { return; }
    const li = [].slice.call(document.querySelectorAll("#tab-feedback .fb-row")).find((x) => x.dataset.key === a.key);
    if (li) { window.scrollBy(0, li.getBoundingClientRect().top - a.y); }
  }
  // The newer summary drawn in place: what is new lights up, the report
  // open stays open (its conversation again when a reply came, the answer
  // being typed kept), the filters and the scroll stay.
  function update(r) {
    count(toAnswer(r));
    if (busy()) { waiting = r; return; }
    waiting = null;
    const items = new Map((res.items || []).map((i) => [i.id, i]));
    const counts = new Map((res.groups || []).map((g) => [g.key, g.count]));
    fresh = new Set();
    (r.items || []).forEach((i) => {
      const was = items.get(i.id);
      if (!was || was.last < i.last) { fresh.add("i:" + i.id); }
    });
    (r.groups || []).forEach((g) => { if (!counts.has(g.key) || counts.get(g.key) < g.count) { fresh.add("g:" + g.key); } });
    const wasOpen = openKey.charAt(0) === "i" ? items.get(openKey.slice(2)) : null;
    (r.items || []).forEach((i) => { const was = items.get(i.id); if (was && was.last < i.last) { copies.delete(i.id); } });
    const anchor = topRow();
    res = r;
    draw();
    fresh = new Set();
    keepPlace(anchor);
    if (open && wasOpen && open.fbArgs) {
      const now = (res.items || []).find((i) => i.id === wasOpen.id);
      if (now && (now.last !== wasOpen.last || now.replies !== wasOpen.replies || now.open !== wasOpen.open)) {
        load(open, open.fbArgs.id, open.fbArgs.key, null, false);
      }
    }
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") { tick(); } else { clearTimeout(timer); }
  });
  // Left the field it waited for: drawn now.
  document.addEventListener("focusout", () => setTimeout(() => {
    if (waiting && !busy() && onTab()) { update(waiting); }
  }, 0));

  // Inbox says how many wait for you, from the start.
  function count(n) {
    const c = $("fb-count");
    if (!c) { return; }
    c.hidden = !n;
    c.textContent = n > 99 ? "99+" : String(n || "");
  }
  const draw0 = draw;
  draw = function () { draw0(); count(toAnswer(res)); };
  // The bar over what is picked stays at the window's top: nothing is held
  // over the page any more (the places are beside it, or under it on a
  // phone).
  document.documentElement.style.setProperty("--fb-top", "0px");
  setTimeout(tick, 1200);

  // For Home: everything kept (the Inbox's own when it reaches that far),
  // asked once and then kept fresh by the ticks.
  function latest() {
    if (res && !span) { return Promise.resolve(res); }
    if (allRes) { return Promise.resolve(allRes); }
    return get("/admin/feedback?days=0").then((r) => {
      allRes = r;
      badgeRev = r.rev;
      count(toAnswer(r));
      reviewsSaid(r);
      return r;
    });
  }
  window.AdminFeedback = {
    show: show,
    badge: () => (res ? toAnswer(res) : 0),
    latest: latest,
    // What waits for an answer, the latest first.
    waiting: (r) => (r.items || []).filter(waitsForMe).sort((a, b) => b.last - a.last),
    label: label,
    origin: origin,
    open: (rk) => { wanted = rk; if (res && !loading) { openWanted(); } },
  };

  // -- Reviews -------------------------------------------------------------------
  // Waiting until approved, on the site, or hidden; the rating over the
  // ones read, shown or hidden - as the site's. A service without the reviews (404) is said quietly, on the page
  // and on Home, and not asked again until the page is loaded anew.
  const RV_STATES = [["waiting", "Waiting"], ["shown", "On the site"], ["hidden", "Hidden"]];
  const RV_TOPICS = { picture: "Picture quality", stability: "Stability", design: "Design",
                      server: "Home server", features: "Features", usability: "Ease of use" };
  let rvRes = null, rvAsk = null, rvAt = 0, rvOff = false, rvState = "waiting", rvInSummary = false;
  const rvSaid = new Map();                      // a review's word after a click that failed
  function rvBadge(n) {
    const c = $("rv-count");
    if (!c) { return; }
    c.hidden = !n;
    c.textContent = n > 99 ? "99+" : String(n || "");
  }
  // The feedback summary says how many reviews wait, once the service
  // counts them: the reviews themselves need not be asked for then.
  function reviewsSaid(r) {
    // The waiting list's addresses not yet invited, from the same summary.
    if (r.waitlist_waiting !== undefined && r.waitlist_waiting !== null && K.navCount) {
      K.navCount(["wl-count", "wl-count-more"], Number(r.waitlist_waiting) || 0);
      K.homeCount("waitlist", Number(r.waitlist_waiting) || 0);
    }
    // The tips not yet seen on Tips: gone as Tips is opened.
    if (r.tips_waiting !== undefined && r.tips_waiting !== null && K.navCount) {
      K.tipsSaid(Number(r.tips_waiting) || 0);
    }
    if (r.reviews_waiting !== undefined && r.reviews_waiting !== null) {
      rvInSummary = true;
      rvBadge(Number(r.reviews_waiting) || 0);
    } else if (!rvInSummary && !rvOff) {
      rvLatest();
    }
  }
  function rvLatest(force) {
    if (rvOff) { return Promise.resolve({ off: true }); }
    if (rvAsk && !force && Date.now() - rvAt < 20000) { return rvAsk; }
    rvAt = Date.now();
    rvAsk = fetch("/admin/reviews", { credentials: "same-origin", cache: "no-store" }).then((r) => {
      if (!r.ok) { r.text().catch(() => ""); }          // read, so the connection is let go
      if (r.status === 401) { location.replace("/admin/login?next=" + encodeURIComponent("/admin/#reviews")); return { error: "signed out" }; }
      if (r.status === 404) { rvOff = true; return { off: true }; }
      if (!r.ok) { throw new Error("the service answered " + r.status); }
      return r.json();
    }).then((r) => {
      if (!r.off && !r.error) {
        rvRes = r;
        rvBadge((r.counts || {}).waiting || 0);
      }
      return r;
    }, (e) => { rvAsk = null; return { error: e.message }; });
    return rvAsk;
  }
  function rvPost(url, body) {
    return post(url, body).catch(() => false).then((ok) => {
      if (!ok) { throw new Error("not saved"); }
      return true;
    });
  }
  const rvStars = (n) => (K.stars ? K.stars(n) : mk("span", "stars", "\u2605".repeat(Math.round(n))));
  // Who wrote it and from where: the app (its system and version) or the
  // website (the page's language) - nothing more is kept.
  function byLine(r, short) {
    const where = r.from === "site" ? "from the site" + (r.lang ? " · " + langName(r.lang) : "")
      : "from the app" + (r.os ? " · " + r.os : "") + (r.version ? " · " + r.version : "");
    return (r.name || "No name") + " · " + where + " · " + (short ? K.since(r.t) : when.format(new Date(r.t * 1000)));
  }
  // Both Home and Reviews keep the private topics separate from the public comment.
  function rvDetails(r, short) {
    const topics = Array.isArray(r.topics) ? Object.keys(RV_TOPICS).filter((id) => r.topics.includes(id)) : [];
    const by = mk("div", short ? "meta" : "by");
    if (topics.length) {
      by.append(mk("div", "", "Private topics · " + topics.map((id) => RV_TOPICS[id]).join(", ")));
    }
    by.append(byLine(r, short));
    const empty = topics.length ? "No comment." : "No words - stars only.";
    return [mk("p", short ? "p" : "txt" + (r.text ? "" : " none"), r.text || empty), by];
  }
  function rvFilters() {
    const c = (rvRes && rvRes.counts) || {};
    $("rv-filters").replaceChildren(...RV_STATES.map(([v, name]) => {
      const b = mk("button", "chip-btn", name);
      b.type = "button";
      b.setAttribute("aria-pressed", v === rvState ? "true" : "false");
      b.append(mk("span", "c", num.format(c[v] || 0)));
      b.addEventListener("click", () => { rvState = v; rvFilters(); rvList(); });
      return b;
    }));
  }
  function rvAct(r, label, cls, run, ask) {
    const b = mk("button", "pill-btn" + (cls ? " " + cls : ""), label);
    b.type = "button";
    b.addEventListener("click", () => {
      if (ask && !ask()) { return; }
      b.closest(".acts").querySelectorAll("button").forEach((x) => { x.disabled = true; });
      run().then(() => { rvSaid.delete(r.id); return rvLatest(true); }, () => {
        rvSaid.set(r.id, "Not saved - try again.");
        return rvRes;
      }).then(() => { rvDraw(rvRes || {}); K.home(); });
    });
    return b;
  }
  function rvList() {
    const box = $("rv-list");
    const all = (rvRes.reviews || []).filter((r) => r.state === rvState).sort((a, b) => b.t - a.t);
    if (!all.length) {
      box.replaceChildren(mk("p", "quiet-note rv-off", {
        waiting: "Nothing waits for approval.", shown: "No review shows on the site yet.", hidden: "Nothing hidden." }[rvState]));
      return;
    }
    box.replaceChildren(...all.map((r) => {
      const el = mk("article", "rv");
      const top = mk("div", "rv-top");
      top.append(rvStars(r.stars));
      const acts = mk("div", "acts");
      const mark = (state) => () => rvPost("/admin/review-mark", { id: r.id, state: state });
      if (r.state !== "shown") { acts.append(rvAct(r, "Show on site", r.state === "waiting" ? "primary" : "", mark("shown"))); }
      if (r.state !== "hidden") { acts.append(rvAct(r, "Hide", "", mark("hidden"))); }
      acts.append(rvAct(r, "Delete…", "danger", () => rvPost("/admin/review-delete", { id: r.id }),
                        () => window.confirm("Delete this review for good? It leaves the list and the rating, and " +
                                             "cannot be brought back - for spam. To keep it off the site, Hide is enough.")));
      el.append(top, ...rvDetails(r), acts);
      const said = rvSaid.get(r.id);
      if (said) { el.append(mk("p", "said", said)); }
      return el;
    }));
  }
  function rvRating() {
    const g = rvRes.rating || {}, box = $("rv-rating");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "Rating"), mk("span", "sub", "the ones you have read, shown or hidden - as on the site"));
    if (!g.n) {
      const w = (rvRes.counts || {}).waiting || 0;
      box.replaceChildren(head, mk("p", "quiet-note", w ? "None read yet - " + plural(w, "review waits", "reviews wait") +
                                   " for you." : "No reviews yet."));
      return;
    }
    const sum = mk("div", "summary-rating");
    const left = mk("div");
    left.append(mk("div", "big-n", (g.avg || 0).toFixed(1)), rvStars(g.avg || 0),
                mk("div", "sub", plural(g.n, "review", "reviews")));
    const dist = mk("div", "dist");
    const by = g.by_star || {}, top = Math.max(1, ...[1, 2, 3, 4, 5].map((s) => by[s] || 0));
    [5, 4, 3, 2, 1].forEach((s) => {
      const row = mk("div", "hbar"), track = mk("span", "track"), fill = mk("i");
      fill.style.width = ((by[s] || 0) / top * 100) + "%";
      track.append(fill);
      row.title = plural(by[s] || 0, "review", "reviews") + " with " + plural(s, "star", "stars");
      row.append(mk("span", "k", String(s)), track, mk("span", "v", num.format(by[s] || 0)));
      dist.append(row);
    });
    sum.append(left, dist);
    box.replaceChildren(head, sum);
  }
  function rvDraw(r) {
    $("rv-status").textContent = "";
    const reviews = $("reviews");
    if (r.off) {
      $("rv-filters").replaceChildren();
      $("rv-rating").hidden = true;
      const box = mk("div", "rv-off");
      box.append(mk("p", "quiet-note", "Reviews aren't switched on yet."),
                 mk("p", "muted", "Once the site takes them, each waits here until you show it - nothing appears on its own."));
      $("rv-list").replaceChildren(box);
      reviews.classList.add("off");
      return;
    }
    if (r.error || !rvRes) {
      $("rv-status").textContent = "Could not load the reviews" + (r.error ? ": " + r.error : "") + ".";
      return;
    }
    reviews.classList.remove("off");
    $("rv-rating").hidden = false;
    rvFilters();
    rvList();
    rvRating();
  }
  function rvShow() {
    if (!rvRes && !rvOff) { $("rv-status").textContent = "Loading…"; }
    rvLatest(true).then(rvDraw);
  }
  window.AdminReviews = {
    show: rvShow,
    latest: (force) => rvLatest(force),
    mark: (id, state) => rvPost("/admin/review-mark", { id: id, state: state }),
    del: (id) => rvPost("/admin/review-delete", { id: id }),
    byLine: byLine,
    details: rvDetails,
  };
}());
