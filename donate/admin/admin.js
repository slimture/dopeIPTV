/* The admin page: the places beside it (on a phone a bar at the foot of the
 * screen) - Home, Inbox, Reviews; Statistics and Tips; Builds, the waiting
 * list and the account. Home says what waits (questions and feedback to
 * answer, reviews to approve, new problems) and how the week went against
 * the one before; Statistics is /admin/data drawn as tiles, two charts and
 * top lists - each card's longer words behind its "?", a card with nothing
 * in it yet left out and named in one line at the end - and the visitor log
 * (/admin/visits, /admin/visitor) one visit at a time; Tips the tips and
 * monthly support and the way to them. The Analysis tab is analysis.js, the
 * log's sort, groups and filters logtools.js, the Inbox and Reviews
 * feedback.js, all built on window.AdminKit below. The page and what it
 * shows live in the address (#visitors?span=month...), so a reload stays
 * where it was, while the page opened afresh starts on Home; each move to
 * another view is a step in the browser's history, so Back (the browser's,
 * the phone's, or the page's own) returns to the last one.
 * An external file for the site's CSP (script-src 'self'); the charts are
 * SVG made here, sizes set through the DOM, never inline styles.
 */
(function () {
  "use strict";
  // Signed out meanwhile (another device signed out everywhere, an admin
  // removed): any of the page's own calls answering 401 goes to the sign-in
  // page, which brings the page back to where it was.
  const pageFetch = window.fetch.bind(window);
  window.fetch = function (url, opts) {
    return pageFetch(url, opts).then((r) => {
      if (r.status === 401 && /^\/admin\//.test(String(url)) && !/^\/admin\/auth\//.test(String(url))) {
        location.replace("/admin/login?next=" + encodeURIComponent(location.pathname + location.hash));
      }
      return r;
    });
  };
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const ZERO_DECIMAL = /^(bif|clp|djf|gnf|jpy|kmf|krw|mga|pyg|rwf|ugx|vnd|vuv|xaf|xof|xpf)$/i;
  const num = new Intl.NumberFormat();
  const dayFmt = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short" });
  const longDay = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
  const stamp = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const monthFmt = new Intl.DateTimeFormat(undefined, { month: "short", year: "2-digit" });
  // A month beside days, not to be read as one ("Nov 2026", never "Nov 26").
  const monthYear = new Intl.DateTimeFormat(undefined, { month: "short", year: "numeric" });
  const longMonth = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" });
  const dateFmt = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
  const RANGES = [7, 30, 90, 182, 365, 0];          // 0: everything kept
  const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
  let langNames = null, regionNames = null;
  try { langNames = new Intl.DisplayNames(["en"], { type: "language" }); } catch (e) { /* codes then */ }
  try { regionNames = new Intl.DisplayNames(["en"], { type: "region" }); } catch (e) { /* codes then */ }
  function countryName(code) {
    if (!code || code === "unknown") { return "Unknown"; }
    try { return regionNames ? regionNames.of(code) : code; } catch (e) { return code; }
  }
  function flag(code) {
    if (!/^[A-Z]{2}$/.test(code || "")) { return ""; }
    return String.fromCodePoint(...[...code].map((c) => 0x1F1E6 + c.charCodeAt(0) - 65)) + " ";
  }
  function duration(secs) {
    secs = Math.round(secs || 0);
    if (secs < 60) { return secs + " s"; }
    const m = Math.floor(secs / 60), r = secs % 60;
    if (m < 60) { return m + " min" + (r ? " " + r + " s" : ""); }
    return Math.floor(m / 60) + " h " + (m % 60) + " min";
  }
  const PAGE_NAMES = { "/": "Home", "/help/": "Help", "/features/": "Features", "/server/": "Home server",
    "/support/": "Support (tips)", "/transparency/": "Behind the scenes", "/apple/": "Apple apps",
    "/apple/support/": "Apple apps' help", "/apple/privacy/": "Apple apps' privacy",
    "/apple/source/": "Apple apps' FFmpeg source", "/apple/waitlist": "Apple waiting list (sent)",
    "/apple/leave": "Apple waiting list (left)", "/android/": "Android app",
    "/android/privacy/": "Android app's privacy",
    "/android/waitlist": "Android waiting list (sent)", "/android/leave": "Android waiting list (left)",
    "/player/": "The player", "/player/tech/": "The player's technology",
    "/privacy/": "Privacy", "/terms/": "Terms",
    "/payments/": "Payment terms", "/about/": "About", "/404/": "Page not found" };

  let days = 30, data = null, tab = "home";
  try {
    const saved = localStorage.getItem("admin-days");
    if (saved !== null && RANGES.indexOf(Number(saved)) >= 0) { days = Number(saved); }
  } catch (e) { /* default */ }
  // The page's places: Statistics holds three views, the rest are one
  // each. The period applies where it says (the visitor log has its own,
  // the Inbox too).
  const STATS = ["overview", "trends", "visitors", "analysis"];
  const WITH_RANGE = ["overview", "trends", "analysis", "tips"];
  // Each place's name over it, and a line on what it holds.
  const PAGES = {
    home: ["Home", ""],
    feedback: ["Inbox", ""],
    reviews: ["Reviews", "Nothing shows on dopeiptv.org until you approve it."],
    overview: ["Statistics", "The site and the app in numbers."],
    trends: ["Statistics", "How the app's popularity moves, week by week or month by month."],
    visitors: ["Statistics", "Every visit, one at a time."],
    analysis: ["Statistics", "Every visit kept in detail, summed any way you like."],
    tips: ["Tips", "Tips and monthly support, and the way to them."],
    builds: ["Builds", "The release on the site and the newest test builds, built from testing after each change. " +
                       "Every link goes through dopeiptv.org/dl.php and works for anyone; the site lists no test build."],
    waitlist: ["Waiting list", "Who asked to test the Apple and Android apps."],
    account: ["Account", "How you sign in, the other admins, and this device."],
  };
  // Statistics opens where it was left, in this browser.
  let lastStats = "overview";
  try {
    const saved = localStorage.getItem("admin-stats-view");
    if (STATS.indexOf(saved) >= 0) { lastStats = saved; }
  } catch (e) { /* the overview then */ }

  function mk(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text !== undefined && text !== null) { n.textContent = text; }
    return n;
  }
  function svg(tag, attrs, parent) {
    const n = document.createElementNS(SVG, tag);
    for (const k in attrs) { n.setAttribute(k, attrs[k]); }
    if (parent) { parent.appendChild(n); }
    return n;
  }
  function money(minor, cur) {
    const major = ZERO_DECIMAL.test(cur) ? minor : minor / 100;
    try {
      return new Intl.NumberFormat(undefined, { style: "currency", currency: cur,
        maximumFractionDigits: major % 1 ? 2 : 0 }).format(major);
    } catch (e) { return major + " " + cur; }
  }
  function sums(byCur) {
    const parts = Object.keys(byCur || {}).sort().map((c) => money(byCur[c], c));
    return parts.length ? parts.join(" · ") : "–";
  }
  function day(iso) { return new Date(iso + "T12:00:00"); }
  // One point of the series: a day, a week (from its Monday) or a month.
  function per() { return data.step === "week" ? "week" : data.step === "month" ? "month" : "day"; }
  function tickLabel(iso) { return per() === "month" ? monthFmt.format(day(iso)) : dayFmt.format(day(iso)); }
  // A day, week or month still under way, or one the period begins in the
  // middle of (admin.py: "part"), is drawn dashed and pale, and says so.
  function partial(i) { return !!(data.series[i] || {}).part; }
  function pointLabel(iso, i) {
    const soFar = i === undefined || !partial(i) ? "" : i === data.series.length - 1 ? " (so far)" : " (part of it)";
    if (per() === "month") { return longMonth.format(day(iso)) + soFar; }
    if (per() === "week") { return "Week of " + dateFmt.format(day(iso)) + soFar; }
    return longDay.format(day(iso)) + soFar;
  }
  function periodText() {
    return days === 365 ? "the 12 months before" : days === 182 ? "the 6 months before" : "the " + (days - 1) + " days before";
  }
  function status(text) { $("status").textContent = text || ""; }

  // -- loading -------------------------------------------------------------------
  // Analysis reads visits one by one, and those are kept KEPT days and no
  // longer (stats_collect.py: VISITS_DAYS_MAX): there it offers no more than
  // that, and what is chosen for Statistics stays chosen there.
  // Trends draws weeks and months: there it offers no less than 90 days.
  const KEPT = 365, TREND = 90;
  const reach = () => (tab === "analysis" && (!days || days > KEPT) ? KEPT
    : tab === "trends" && days && days < TREND ? TREND : days);
  // A period in words: "the last 6 months".
  function periodWords(n) {
    return !n ? "everything kept" : n === 365 ? "the last 12 months" : n === 182 ? "the last 6 months" : "the last " + n + " days";
  }
  function markRange() {
    document.querySelectorAll(".range button").forEach((b) => {
      const n = Number(b.dataset.days);
      b.hidden = (tab === "analysis" && (!n || n > KEPT)) || (tab === "trends" && n && n < TREND);
      b.setAttribute("aria-checked", n === reach() ? "true" : "false");
    });
  }
  function setRange(n) {
    days = n;
    try { localStorage.setItem("admin-days", String(n)); } catch (e) { /* fine */ }
    markRange();
    load();
    if (tab === "analysis" && window.AdminAnalysis) { window.AdminAnalysis.show(); }
    if (tab === "trends" && window.AdminTrends) { window.AdminTrends.show(); }
  }
  // Tips and monthly support seen here are not shown again in the note on the site's own
  // pages (public/nav.js, the same browser's storage).
  function markSeen() {
    try {
      const newest = Math.max(0, ...((data.donations || {}).recent || []).map((r) => r.t || 0));
      if (newest > (+localStorage.getItem("dn-admin-seen") || 0)) { localStorage.setItem("dn-admin-seen", String(newest)); }
    } catch (e) { /* no storage: the note shows them once more */ }
  }
  // The period being asked for (Home waits for it when it is its own).
  let asking = null;
  function load() {
    status(data ? "" : "Loading…");
    asking = days;
    fetch("/admin/data?days=" + days, { credentials: "same-origin", cache: "no-store" })
      .then((r) => { if (!r.ok) { throw new Error("the service answered " + r.status); } return r.json(); })
      .then((d) => {
        if (d.days !== undefined && d.days !== days) { return; }     // another period chosen meanwhile
        asking = null;
        data = d; status(""); render(); markSeen();
        if (d.dl) { dlCounts = d.dl; drawDl(); }
        if (tab === "home" && d.days === 30) { home(); }
      })
      .catch((e) => { asking = null; status("Could not load the numbers: " + e.message + "."); });
  }

  // -- tiles -----------------------------------------------------------------------
  function delta(now, before) {
    if (before === undefined) { return ""; }
    if (!before) { return now ? "new" : ""; }
    const p = Math.round((now - before) / before * 100);
    if (!p) { return "as many"; }
    return (p > 0 ? "▲ " : p < 0 ? "▼ " : "") + Math.abs(p) + "%";
  }
  // *also*: a line under the note that shows with the comparison too.
  function tile(label, value, note, d, small, also) {
    const t = mk("div", "kpi");
    t.append(mk("div", "label", label));
    t.append(mk("div", "value" + (small ? " small" : ""), value));
    const n = mk("div", "note");
    if (d) { n.append(mk("span", "delta", d), document.createTextNode(" vs " + periodText())); }
    else if (note) { n.textContent = note; }
    t.append(n);
    if (also) { t.append(mk("div", "note also", also)); }
    return t;
  }
  // -- the summary: what the period came to, in one sentence and three numbers --
  function spark(values, cls) {
    const W = 132, H = 36, n = values.length;
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "spark " + cls, "aria-hidden": "true" });
    if (n < 2) { return s; }
    const max = Math.max(1, ...values);
    const pts = values.map((v, i) => [i * W / (n - 1), H - 3 - (H - 6) * v / max]);
    const line = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join("");
    svg("path", { d: line + `L${W} ${H}L0 ${H}Z`, class: "area" }, s);
    svg("path", { d: line, class: "stroke" }, s);
    return s;
  }
  function change(now, before, looser) {
    if (before === undefined || before === null) { return null; }
    if (!before) { return now ? { text: "new", cls: "up" } : null; }
    const p = Math.round((now - before) / before * 100);
    return { text: (looser ? "≈ " : "") + (p > 0 ? "▲ " : p < 0 ? "▼ " : "") + Math.abs(p) + "%", cls: p > 0 ? "up" : p < 0 ? "down" : "" };
  }
  function bigStat(label, value, ch, sparkline, cls, note) {
    const b = mk("div", "big " + (cls || ""));
    b.append(mk("div", "label", label));
    const row = mk("div", "row");
    row.append(mk("div", "value", value));
    if (ch) { row.append(mk("span", "chip " + ch.cls, ch.text)); }
    b.append(row);
    if (note) { b.append(mk("div", "note", note)); }
    if (sparkline) { b.append(sparkline); }
    return b;
  }
  // How many showed they were people, and what was left out as likely
  // robots (stats_collect.py: kept and marked, never deleted).
  function judgedLine() {
    const J = data.judged;
    if (!J || !J.since || !(J.people || J.robots)) { return ""; }
    // Visitors who neither moved, touched nor typed are counted, and said
    // to be neither: nothing shows which they were.
    const T = data.totals, rest = T.unique === null || T.unique === undefined ? 0 : T.unique - J.people;
    let text = num.format(J.people) + " of them clearly people";
    if (rest > 0 && J.all) { text += " · " + num.format(rest) + " not sure"; }
    if (J.robots) {
      text += " · " + num.format(J.robots) + (J.robots === 1 ? " likely robot" : " likely robots") + " not counted";
      const also = [];
      if (J.views) { also.push(num.format(J.views) + (J.views === 1 ? " page view" : " page views")); }
      if (J.downloads) { also.push(num.format(J.downloads) + (J.downloads === 1 ? " download" : " downloads")); }
      if (also.length) { text += " (" + also.join(", ") + ")"; }
    }
    if (!J.all) { text += " · judged since " + dayFmt.format(day(J.since)); }
    return text;
  }
  // When each thing began to be counted, and how much of the period it is:
  // over the views of Statistics, so no number is read as more than it is.
  function sinceLine() {
    const box = $("since"), C = data && data.since;
    box.hidden = !C || (tab !== "overview" && tab !== "trends" && tab !== "analysis");
    if (box.hidden) { return; }
    const on = (iso) => dateFmt.format(day(iso)), parts = [];
    if (tab === "analysis") {
      if (C.kept) { parts.push(["Oldest visit here", C.kept]); }
    } else {
      if (C.visits) { parts.push(["Visits", C.visits]); }
      if (C.downloads) { parts.push(["Downloads", C.downloads]); }
      if (C.apps) { parts.push(["Apps in use", C.apps]); }
      if (C.copies) { parts.push(["New copies", C.copies]); }
    }
    if (C.robots) { parts.push(["Today's robot check", C.robots]); }
    const line = mk("p", "since-line");
    if (tab !== "analysis") { line.append(mk("strong", "", "Counted since")); }
    // Those that began the same day under one date.
    const byDay = new Map();
    parts.forEach(([name, iso]) => byDay.set(iso, (byDay.get(iso) || []).concat(byDay.has(iso) ? name.charAt(0).toLowerCase() + name.slice(1) : name)));
    byDay.forEach((names, iso) => {
      const one = mk("span", "since-one");
      one.append(mk("span", "", names.join(", ") + " "), mk("b", "", on(iso)));
      line.append(one);
    });
    const kids = [line];
    // The period asked for reaches back before the counting.
    const n = reach(), start = tab === "analysis" ? C.kept : C.visits;
    if (n && start) {
      const had = Math.round((day(todayIso()) - day(start)) / 864e5) + 1;
      if (had < n) {
        kids.push(mk("p", "since-short", "Only " + num.format(had) + (had === 1 ? " day" : " days") + " of " + periodWords(n) +
          (tab === "analysis" ? " are kept" : " have been counted") + " so far - nothing is missing, there was nothing before."));
      }
    }
    box.replaceChildren(...kids);
  }
  function summary() {
    const T = data.totals, B = data.before || {}, S = data.series, A = data.apps;
    const unique = T.unique !== null && T.unique !== undefined;
    const people = unique ? T.unique : T.visitors;
    // Whole days against as many whole days before them, today left out;
    // nothing to say where the days before were not all counted. People by
    // the visitors a day had: that is counted the same way in every period.
    const N = data.whole || {};
    const when = days === 0 ? "Since counting began" : periodWords(days).replace(/^t/, "T");
    const box = $("summary");
    const head = mk("div", "sum-head");
    const line = mk("p", "sentence");
    const strong = (t) => mk("strong", "", t);
    line.append(strong(num.format(people)), document.createTextNode(!unique ? (people === 1 ? " visitor-day on the site, and " : " visitor-days on the site, and ")
                  : people === 1 ? " visitor came to dopeiptv.org, and " : " different visitors came to dopeiptv.org, and "),
                strong(num.format(T.downloads)), document.createTextNode(T.downloads === 1 ? " download was made." : " downloads were made."));
    head.append(mk("div", "when", when), line);
    const judged = judgedLine();
    if (judged) { head.append(mk("div", "judged", judged)); }
    if (B.rules) {
      head.append(mk("div", "today", "≈ The robot check became stricter within the days compared: some of a fall can be robots no longer counted."));
    }
    head.append(mk("div", "today", "Today so far: " + num.format(data.today.visitors) + " visitors · " +
                   num.format(data.today.views) + " page views"));
    const vs = data.before ? "a day, vs " + periodText() : "";
    const whole = (S) => S.filter((d) => !d.part);
    const stats = mk("div", "bigs");
    stats.append(
      bigStat(unique ? "Visitors" : "Visits", num.format(people), change(N.visitors, B.visitors, B.rules),
              spark(whole(S).map((d) => d.visitors), "s1"), "", vs),
      bigStat("Downloads", num.format(T.downloads), change(N.downloads, B.downloads, B.rules),
              spark(whole(S).map((d) => d.downloads), "s3"), "", num.format(data.downloads_all_time) + " all time"));
    // The app in use: different copies that asked in the period.
    if (A) {
      stats.append(bigStat("Apps in use", num.format(A.total || 0), null, spark(whole(A.series || []).map((d) => d.apps), "s1"), "",
                           num.format(A.new || 0) + ((A.new || 0) === 1 ? " new copy" : " new copies")));
    }
    box.replaceChildren(head, stats);
  }

  // -- from visit to support -----------------------------------------------------
  function funnel() {
    const rows = data.by_channel || [];
    const t = { visits: 0, more: 0, downloaded: 0, donate: 0 };
    rows.forEach(([, r]) => { t.visits += r.visits; t.more += r.more; t.downloaded += r.downloaded; t.donate += r.donate; });
    const donated = data.donations && !data.donations.error ? data.donations.count || 0 : null;
    const box = $("funnel");
    // No visit kept: the card waits out of sight.
    $("funnel-card").hidden = !t.visits;
    if (!t.visits) { box.replaceChildren(); $("funnel-note").textContent = ""; return; }
    $("funnel-note").textContent = "share of all visits";
    const steps = [["Visits", t.visits], ["Read more than one page", t.more], ["Downloaded", t.downloaded],
                   ["Clicked a support link", t.donate]];
    if (donated !== null) { steps.push(["Supported", donated]); }
    const ul = mk("ul", "funnel");
    steps.forEach(([label, n], i) => {
      const li = mk("li", "step-" + i + (i === steps.length - 1 && donated !== null ? " last" : ""));
      const bar = mk("span", "track"), fill = mk("i");
      fill.style.width = Math.min(100, Math.max(n ? 1.2 : 0, n / t.visits * 100)) + "%";
      bar.append(fill);
      li.append(mk("span", "k", label), bar, mk("span", "v", num.format(n)),
                mk("span", "p", i ? Math.round(n / t.visits * 1000) / 10 + "%" : ""));
      ul.append(li);
    });
    box.replaceChildren(ul);
  }

  function tiles() {
    const T = data.totals, B = data.before || {}, N = data.whole || {};
    // Different people over the whole span where the hashes reach (400
    // days); visits are a person on a day, summed.
    const unique = T.unique !== null && T.unique !== undefined;
    const visitorsNote = num.format(T.visits || T.visitors) + " visits · " + num.format(T.returning || 0) + " returning";
    // Time and quick leaves only from visits whose time is known: a page
    // closed without a word (phones do) or its message blocked is not a
    // visit of no seconds.
    const timed = T.timed !== undefined ? T.timed : T.visits;
    const avg = timed ? T.engaged / timed : 0;
    const bounce = timed ? Math.round(T.bounces / timed * 100) : 0;
    const untimed = Math.max(0, (T.visits || 0) - timed);
    // The secondary numbers, under the summary's three.
    $("kpis").replaceChildren(
      tile("Visits", num.format(T.visits || T.visitors), num.format(T.returning || 0) + " by returning visitors",
           delta(N.visits, B.visits)),
      tile("Page views", num.format(T.views), "from " + num.format(T.requests || 0) + " page requests, robots included",
           delta(N.views, B.views)),
      tile("Time per visit", timed ? duration(avg) : "–",
           timed ? bounce + "% left within 10 s" + (untimed ? " · " + num.format(untimed) + " without a time" : "") : "", "", true),
      // The app updating itself through dopeiptv.org: people who keep it,
      // never counted among the downloads above.
      tile("Updates from the app", num.format(T.updates || 0), "", delta(N.updates, B.updates), false, updatesNote())
    );
    void visitorsNote;
  }

  // A test build's file has a four-part version (dopeIPTV-1.4.5.78-...).
  const TEST_FILE = /^dopeiptv[-_](\d+(?:\.\d+){3})[-_.]/i;
  function fileVersion(n) { return (/^dopeiptv[-_](\d+(?:\.\d+)+)[-_.]/i.exec(n || "") || [, ""])[1]; }
  // The period's updates by channel: [release, test builds], from the files.
  function updateSplit(files) {
    let rel = 0, test = 0;
    (files || []).forEach(([k, v]) => { if (TEST_FILE.test(k)) { test += v; } else if (k !== "other") { rel += v; } });
    return [rel, test];
  }
  function splitText(rel, test) {
    return num.format(rel) + " to a release · " + num.format(test) + " to a test build";
  }
  function ownText(rows) {
    const own = (rows || []).reduce((a, r) => a + r[1], 0);
    return own ? num.format(own) + " from your own network, not counted" : "";
  }
  // "3 to a release · 1 to a test build": the period's updates by channel.
  function updatesNote() {
    const L = data.top;
    if (!(L.update_files || []).length && !(L.update_own || []).length) { return "the app fetches them from dopeiptv.org"; }
    const [rel, test] = updateSplit(L.update_files);
    return [splitText(rel, test), ownText(L.update_own)].filter(Boolean).join(" · ");
  }

  // -- charts ----------------------------------------------------------------------
  // Whole, round steps (1, 2, 5 x 10^n), at most five of them up the axis.
  function scale(max) {
    let step = 1;
    for (let p = 1; ; p *= 10) {
      const hit = [1, 2, 5].map((m) => m * p).find((st) => Math.ceil(max / st) <= 5);
      if (hit) { step = hit; break; }
    }
    return { step, top: Math.max(1, Math.ceil(max / step)) * step };
  }
  function frame(box, height, maxVal, right) {
    const W = Math.max(280, box.clientWidth), H = height;
    const m = { l: 40, r: right, t: 10, b: 26 };
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
    const { step, top } = scale(maxVal);
    const y = (v) => m.t + (H - m.t - m.b) * (1 - v / top);
    for (let v = 0; v <= top; v += step) {
      const yy = Math.round(y(v)) + .5;
      svg("line", { x1: m.l, x2: W - m.r, y1: yy, y2: yy, class: v ? "grid" : "base" }, s);
      svg("text", { x: m.l - 8, y: yy + 4, "text-anchor": "end", class: "tick" }, s).textContent = num.format(v);
    }
    return { s, W, H, m, y };
  }
  function xTicks(f, n, x) {
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((f.W - f.m.l - f.m.r) / 76))));
    for (let i = 0; i < n; i += every) {
      svg("text", { x: x(i), y: f.H - 6, "text-anchor": "middle", class: "tick" }, f.s).textContent =
        tickLabel(data.series[i].date);
    }
  }
  function showTip(ev, html) {
    const tip = $("tip");
    tip.replaceChildren(...html);
    tip.hidden = false;
    const r = tip.getBoundingClientRect();
    let x = ev.clientX + 14, y = ev.clientY - r.height - 12;
    if (x + r.width > window.innerWidth - 8) { x = ev.clientX - r.width - 14; }
    if (y < 8) { y = ev.clientY + 16; }
    tip.style.left = Math.max(8, x) + "px";
    tip.style.top = y + "px";
  }
  function hideTip() { $("tip").hidden = true; }
  function tipRow(cls, label, value) {
    const row = mk("div", "row"), k = mk("span");
    if (cls) { k.append(mk("i", cls)); }
    k.append(document.createTextNode(label));
    row.append(k, mk("strong", "", value));
    return row;
  }

  function visitsChart() {
    const box = $("chart-visits"), S = data.series;
    $("legend").replaceChildren(...[["s1", "Visitors"], ["s2", "Page views"]].map(([c, t]) => {
      const sp = mk("span"); sp.append(mk("i", c), document.createTextNode(t)); return sp;
    }));
    const max = Math.max(1, ...S.map((d) => Math.max(d.views, d.visitors)));
    const narrow = box.clientWidth < 520;
    const f = frame(box, narrow ? 220 : 260, max, narrow ? 12 : 86);
    const n = S.length;
    const x = (i) => f.m.l + (n === 1 ? 0 : (f.W - f.m.l - f.m.r) * i / (n - 1));
    xTicks(f, n, x);
    const done = partial(n - 1) && n > 1 ? n - 1 : n, from = partial(0) && done > 2 ? 1 : 0;
    const path = (key, from, to) => S.slice(from, to).map((d, j) =>
      (j ? "L" : "M") + x(from + j).toFixed(1) + " " + f.y(d[key]).toFixed(1)).join("");
    if (done > 1) {
      svg("path", { d: path("visitors", from, done) + `L${x(done - 1).toFixed(1)} ${f.y(0)}L${x(from).toFixed(1)} ${f.y(0)}Z`,
                    class: "area a1" }, f.s);
    }
    svg("path", { d: path("views", from, done), class: "line l2" }, f.s);
    svg("path", { d: path("visitors", from, done), class: "line l1" }, f.s);
    if (from) {
      svg("path", { d: path("views", 0, 2), class: "line l2 dash" }, f.s);
      svg("path", { d: path("visitors", 0, 2), class: "line l1 dash" }, f.s);
    }
    if (done < n) {
      svg("path", { d: path("views", n - 2, n), class: "line l2 dash" }, f.s);
      svg("path", { d: path("visitors", n - 2, n), class: "line l1 dash" }, f.s);
    }
    if (!narrow) {      // direct labels at the line ends, nudged apart
      let a = f.y(S[n - 1].visitors), b = f.y(S[n - 1].views);
      if (Math.abs(a - b) < 15) { const mid = (a + b) / 2; if (a <= b) { a = mid - 8; b = mid + 8; } else { a = mid + 8; b = mid - 8; } }
      svg("text", { x: x(n - 1) + 8, y: a + 4, class: "end" }, f.s).textContent = "Visitors";
      svg("text", { x: x(n - 1) + 8, y: b + 4, class: "end" }, f.s).textContent = "Page views";
    }
    const cross = svg("line", { y1: f.m.t, y2: f.H - f.m.b, class: "cross", visibility: "hidden" }, f.s);
    const d2 = svg("circle", { r: 4.5, class: "dot2", visibility: "hidden" }, f.s);
    const d1 = svg("circle", { r: 4.5, class: "dot1", visibility: "hidden" }, f.s);
    const hit = svg("rect", { x: f.m.l - 6, y: 0, width: f.W - f.m.l - f.m.r + 12, height: f.H, class: "hit" }, f.s);
    const move = (ev) => {
      const r = f.s.getBoundingClientRect(), px = (ev.clientX - r.left) * f.W / r.width;
      const i = Math.max(0, Math.min(n - 1, Math.round((px - f.m.l) / ((f.W - f.m.l - f.m.r) / Math.max(1, n - 1)))));
      const d = S[i], xx = x(i);
      cross.setAttribute("x1", xx); cross.setAttribute("x2", xx); cross.setAttribute("visibility", "visible");
      d1.setAttribute("cx", xx); d1.setAttribute("cy", f.y(d.visitors)); d1.setAttribute("visibility", "visible");
      d2.setAttribute("cx", xx); d2.setAttribute("cy", f.y(d.views)); d2.setAttribute("visibility", "visible");
      showTip(ev, [mk("b", "", pointLabel(d.date, i)),
                   tipRow("s1", "Visitors", num.format(d.visitors)),
                   tipRow("s2", "Page views", num.format(d.views))]);
    };
    hit.addEventListener("pointermove", move);
    hit.addEventListener("pointerdown", move);
    hit.addEventListener("pointerleave", () => {
      [cross, d1, d2].forEach((e) => e.setAttribute("visibility", "hidden")); hideTip();
    });
    f.s.setAttribute("aria-label", "Visitors and page views per " + per());
    box.replaceChildren(f.s);
  }

  function downloadsChart() {
    const box = $("chart-downloads"), S = data.series;
    const max = Math.max(...S.map((d) => d.downloads));
    if (!max) { box.replaceChildren(mk("p", "empty", "No downloads in this period yet.")); return; }
    const f = frame(box, box.clientWidth < 520 ? 170 : 200, max, 12);
    const n = S.length, step = (f.W - f.m.l - f.m.r) / n;
    const bw = Math.max(2, Math.min(24, step - 2));
    const x = (i) => f.m.l + step * (i + .5);
    xTicks(f, n, x);
    const base = f.y(0);
    const bars = S.map((d, i) => {
      if (!d.downloads) { return null; }
      const top = f.y(d.downloads), h = base - top, r = Math.min(4, bw / 2, h);
      const l = x(i) - bw / 2, rr = l + bw;
      return svg("path", { class: partial(i) ? "bar partial" : "bar", d: `M${l} ${base}V${top + r}Q${l} ${top} ${l + r} ${top}H${rr - r}Q${rr} ${top} ${rr} ${top + r}V${base}Z` }, f.s);
    });
    S.forEach((d, i) => {
      const hit = svg("rect", { x: f.m.l + step * i, y: f.m.t, width: step, height: base - f.m.t, class: "hit" }, f.s);
      const on = (ev) => {
        bars.forEach((b, j) => b && b.classList.toggle("on", j === i));
        showTip(ev, [mk("b", "", pointLabel(d.date, i)), tipRow("", "Downloads", num.format(d.downloads))]);
      };
      hit.addEventListener("pointermove", on);
      hit.addEventListener("pointerdown", on);
      hit.addEventListener("pointerleave", () => { bars.forEach((b) => b && b.classList.remove("on")); hideTip(); });
    });
    f.s.setAttribute("aria-label", "Downloads per " + per());
    box.replaceChildren(f.s);
  }

  function visitsTable() {
    const t = mk("table"), head = mk("tr");
    const first = { day: "Day", week: "Week", month: "Month" }[per()];
    [[first, ""], ["Visitors", "num"], ["Page views", "num"], ["Downloads", "num"]].forEach(([h, c]) => head.append(mk("th", c, h)));
    const thead = mk("thead"); thead.append(head);
    const tb = mk("tbody");
    data.series.map((d, i) => [d, i]).reverse().forEach(([d, i]) => {
      const tr = mk("tr");
      tr.append(mk("td", "", pointLabel(d.date, i)), mk("td", "num", num.format(d.visitors)),
                mk("td", "num", num.format(d.views)), mk("td", "num", num.format(d.downloads)));
      tb.append(tr);
    });
    t.append(thead, tb);
    $("table-visits").replaceChildren(t);
  }

  // -- top lists -------------------------------------------------------------------
  // by: what a row stands for in a visit (admin.py FIND_BY) - a row then
  // opens the visits it counted.
  function listCard(title, rows, name, more, by) {
    const c = mk("section", "card");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", title));
    c.append(head);
    c.append(rankList(rows, name, by, title));
    if (more) { subList(c, more[0], more[1], more[2], more[3]); }
    return c;
  }
  // A list under a card's own, under its name - left out while it has no rows.
  function subList(card, title, rows, name, by) {
    if (!rows || !rows.length) { return null; }
    const list = rankList(rows, name, by, title);
    card.append(mk("h3", "subhead", title), list);
    return list;
  }
  // A card's longer words behind a "?" in its head: the numbers stay in
  // sight, what they count a click away.
  // What was opened stays open when new numbers draw the cards again.
  let helpN = 0;
  const opened = new Set();
  function staysOpen(key, open) { if (open) { opened.add(key); } else { opened.delete(key); } }
  function explain(card, text) {
    let head = card.querySelector(".card-head");
    if (!head) { head = mk("div", "card-head"); card.prepend(head); }
    const p = typeof text === "string" ? mk("p", "explain", text) : text;
    p.classList.add("explain");
    p.id = p.id || "help-" + (++helpN);
    const named = card.querySelector("h2, h3"), key = "?" + (named ? named.textContent : "");
    p.hidden = !opened.has(key);
    const b = mk("button", "help-btn", "?");
    b.type = "button";
    b.title = "What this counts";
    b.setAttribute("aria-label", "What this counts");
    b.setAttribute("aria-controls", p.id);
    b.setAttribute("aria-expanded", p.hidden ? "false" : "true");
    b.addEventListener("click", () => {
      p.hidden = !p.hidden;
      staysOpen(key, !p.hidden);
      b.setAttribute("aria-expanded", p.hidden ? "false" : "true");
    });
    head.append(b);
    head.after(p);
    return card;
  }
  // The app's own updates: per system, to which file, from which version.
  function updatesCard(L) {
    const c = listCard("Updates from the app", L.updates || [], null,
                       ["Updated to", L.update_files || [], (k) => k === "other" ? "Other files"
                         : k.replace(/^dopeIPTV-/, "") + (TEST_FILE.test(k) ? " (test build)" : "")]);
    const [rel, test] = updateSplit(L.update_files);
    const split = mk("p", "upd-split", splitText(rel, test));
    c.querySelector(".card-head") ? c.querySelector(".card-head").after(split) : c.prepend(split);
    subList(c, "Updated from", L.update_from, (k) => k === "other" ? "Other versions" : k);
    const own = ownText(L.update_own);
    explain(c, "Fetched by the app itself from dopeiptv.org, once per address and file a day - not among the " +
      "downloads. A test build is one of the app's Test builds channel." + (own ? " Besides these: " + own + "." : ""));
    return c;
  }
  // A page elsewhere, opened in a new tab without telling it where from.
  function outLink(page) {
    const a = mk("a", "out", "\u2197");
    a.href = "https://" + page;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.title = "Open " + page;
    a.setAttribute("aria-label", "Open " + page);
    a.addEventListener("click", (e) => e.stopPropagation());
    a.addEventListener("keydown", (e) => e.stopPropagation());
    return a;
  }
  // A row each, its bar drawn behind it: as long as its share of the top one.
  // The first dozen show; the rest are a click away, never cut off unseen.
  // "other" - each day's names fewer than five visitors brought, counted
  // together and never by name (stats_collect.fold_day) - comes last and
  // sets no bar's length: over many days it adds up past any one name.
  const SHOWN = 12;
  const OTHER_TIP = "Once a month has ended, a version, site or tag fewer than five different visitors brought " +
    "that month is counted here, never by name - so many small ones add up over the days.";
  function rankList(rows, name, by, title) {
    if (!rows || !rows.length) { return mk("p", "empty", "Nothing yet."); }
    const nameOf = (k) => name ? name(k) : (k === "other" ? "Other" : k);
    rows = rows.filter(([k]) => k !== "other").concat(rows.filter(([k]) => k === "other"));
    const named = rows.filter(([k]) => k !== "other");
    const top = (named.length ? named[0][1] : rows[0][1]) || 1, ul = mk("ul", "rank");
    rows.forEach(([k, v], i) => {
      const other = k === "other";
      const li = mk("li", other ? "other" : i === 0 ? "first" : ""), fill = mk("i", "fill");
      li.dataset.k = k;
      fill.style.width = Math.max(2, Math.min(1, v / top) * 100) + "%";
      li.append(fill, mk("span", "k", nameOf(k)), mk("span", "v", num.format(v)));
      li.title = nameOf(k) + ": " + num.format(v) + (other ? " - " + OTHER_TIP : "");
      li.hidden = i >= SHOWN && !other;
      if (by && k !== "other") {
        li.classList.add("pick");
        li.tabIndex = 0;
        li.setAttribute("role", "button");
        li.title += " - show these visits";
        const go = () => { navStep(); showFiltered(by, k, title + " \u00b7 " + nameOf(k)); };
        li.addEventListener("click", go);
        li.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
      }
      ul.append(li);
    });
    if (rows.length <= SHOWN) { return ul; }
    const box = mk("div"), more = mk("button", "link more");
    more.type = "button";
    const key = "+" + title;
    let open = opened.has(key);
    const label = () => { more.textContent = open ? "Show the top " + SHOWN : "Show all " + num.format(rows.length); };
    const draw = () => {
      ul.querySelectorAll("li").forEach((li, i) => {
        if (i >= SHOWN && li.dataset.k !== "other") { li.hidden = !open; }
      });
      label();
    };
    more.addEventListener("click", () => { open = !open; staysOpen(key, open); draw(); });
    draw();
    box.append(ul, more);
    return box;
  }
  // A card holds something once a list has a row, a chart or a table its
  // numbers; one with nothing yet is left out and named at the page's end.
  let nothingYet = [];
  const holds = (c) => !!c.querySelector(".rank li, .chart, table, .statline, .funnel, .an-chips");
  function group(title, cards) {
    const shown = cards.filter((c) => {
      if (!c) { return false; }
      if (holds(c)) { return true; }
      const h = c.querySelector("h2");
      nothingYet.push(h ? h.textContent : title);
      return false;
    });
    if (!shown.length) { return null; }
    const g = mk("section", "group");
    g.append(mk("h3", "group-head", title));
    const grid = mk("div", "lists");
    grid.append(...shown);
    g.append(grid);
    return g;
  }
  // -- the app in use and the way to a tip ------------------------------------------
  // admin.py apps(): the app asking for the newest version, once a day per
  // copy (an address, a system and a processor under the month's key).
  const rows = (o) => Object.entries(o || {}).sort((a, b) => b[1] - a[1]);
  const pct = (a, b) => (b ? Math.round((100 * a) / b) + " %" : "–");
  const sumOf = (o) => Object.values(o || {}).reduce((a, b) => a + b, 0);
  function statLine(pairs) {
    const box = mk("div", "statline");
    pairs.forEach(([label, value, note]) => {
      const one = mk("div", "stat");
      one.append(mk("span", "stat-v", value), mk("span", "stat-l", label));
      if (note) { one.title = note; }
      box.append(one);
    });
    return box;
  }
  // Columns of one series - one axis, one colour, a period still under way
  // lighter - drawn once the card has its width, and again as it changes.
  function columnsChart(points, label, aria, cls) {
    const box = mk("div", "chart" + (cls ? " " + cls : ""));
    const draw = () => {
      const max = Math.max(0, ...points.map((p) => p.v));
      if (!max) { box.replaceChildren(mk("p", "empty", "Nothing yet.")); return; }
      const f = frame(box, box.clientWidth < 520 ? 170 : 200, max, 12);
      const n = points.length, step = (f.W - f.m.l - f.m.r) / n;
      const bw = Math.max(2, Math.min(24, step - 2));
      const x = (i) => f.m.l + step * (i + .5);
      const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((f.W - f.m.l - f.m.r) / 76))));
      for (let i = 0; i < n; i += every) {
        svg("text", { x: x(i), y: f.H - 6, "text-anchor": "middle", class: "tick" }, f.s).textContent = points[i].tick;
      }
      const base = f.y(0);
      const bars = points.map((p, i) => {
        if (!p.v) { return null; }
        const top = f.y(p.v), h = base - top, r = Math.min(4, bw / 2, h);
        const l = x(i) - bw / 2, rr = l + bw;
        return svg("path", { class: p.partial ? "bar partial" : "bar",
          d: `M${l} ${base}V${top + r}Q${l} ${top} ${l + r} ${top}H${rr - r}Q${rr} ${top} ${rr} ${top + r}V${base}Z` }, f.s);
      });
      points.forEach((p, i) => {
        const hit = svg("rect", { x: f.m.l + step * i, y: f.m.t, width: step, height: base - f.m.t, class: "hit" }, f.s);
        const on = (ev) => {
          bars.forEach((b, j) => b && b.classList.toggle("on", j === i));
          showTip(ev, [mk("b", "", p.label), tipRow("", label, num.format(p.v) + (p.partial ? " so far" : ""))]);
        };
        hit.addEventListener("pointermove", on);
        hit.addEventListener("pointerdown", on);
        hit.addEventListener("pointerleave", () => { bars.forEach((b) => b && b.classList.remove("on")); hideTip(); });
      });
      f.s.setAttribute("aria-label", aria);
      box.replaceChildren(f.s);
    };
    let width = 0;
    const again = () => {
      if (box.isConnected && box.clientWidth && box.clientWidth !== width) { width = box.clientWidth; draw(); }
    };
    requestAnimationFrame(again);
    if (window.ResizeObserver) { new ResizeObserver(again).observe(box); }
    return box;
  }
  // A small table under a chart: the same numbers, for reading and copying.
  function smallTable(head, body) {
    const wrap = mk("div", "table-wrap"), t = mk("table"), hr = mk("tr");
    head.forEach(([h, cl]) => hr.append(mk("th", cl, h)));
    const thead = mk("thead"); thead.append(hr);
    const tb = mk("tbody");
    body.forEach((cells) => {
      const tr = mk("tr");
      cells.forEach(([v, cl, title]) => { const td = mk("td", cl, v); if (title) { td.title = title; } tr.append(td); });
      tb.append(tr);
    });
    t.append(thead, tb);
    wrap.append(t);
    return wrap;
  }
  // admin.py installs(): copies of the app in use, from the words each
  // check says (its first check of the day, week, month, year, ever) - exact
  // sums, no id, nothing of an address.
  function installsGroup() {
    const I = data.installs;
    if (!I) { return null; }
    const mon = (m) => monthYear.format(new Date(m + "-15T12:00:00"));
    const thisMonth = (I.months.length ? I.months[I.months.length - 1].month : "");
    const now = mk("section", "card");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "Copies in use"),
                mk("span", "muted", I.since ? "counted since " + dayFmt.format(new Date(I.since + "T12:00:00"))
                                            : "not counted yet"));
    now.append(head, statLine([
      ["all copies ever", num.format(I.ever || 0), "Every copy once, from its first check with this count"],
      ["this year", num.format(I.year || 0), "Different copies that checked this year (UTC)"],
      ["this month", num.format(I.month || 0), "Different copies that checked this month (UTC)"],
      ["this week", num.format(I.week || 0), "Different copies this week, Monday to Sunday (UTC)"],
      ["today", num.format(I.today || 0), "Different copies today (UTC)"],
      ["new this month", num.format(I.new_month || 0), "First started and first counted this month"]]));
    subList(now, "By system, this month", rows(I.systems), null, null);
    if (I.own_today) {
      now.append(mk("p", "own-apps", "From your own network today: " + num.format(I.own_today) + " - not counted above."));
    }
    if (I.capped) {
      now.append(mk("p", "own-apps", num.format(I.capped) + " checks in the period past ten from one address in a " +
        "day - not counted."));
    }
    explain(now, "Each copy's update check says which periods it is its first of - its first ever, " +
      "the year, the month, the week, the day, in UTC - and the month it was first started: the same words from " +
      "every copy, so these are sums, with no id and nothing of an address. A copy with the update check off is " +
      "not counted; on Windows a copy installed again after uninstalling counts as new. Counting began with the " +
      "version that says these words, so its first weeks count the copies from before as they update.");
    if (!I.ever && !I.month) { now.querySelector(".statline").remove(); }
    const versions = listCard("Versions this month", I.versions, null);
    explain(versions, "Each copy once in the month, by the version it checked with first.");
    const where = listCard("Countries this month", I.countries,
                           (k) => k === "other" || k === "unknown" ? "Not known" : flag(k) + countryName(k));
    const growth = mk("section", "card wide");
    const gh = mk("div", "card-head");
    gh.append(mk("h2", "", "Over time"));
    growth.append(gh);
    const months = I.months || [];
    // A chart only with something to draw.
    const chartIn = (title, points, label, aria) => {
      if (points.some((x) => x.v)) { growth.append(mk("h3", "subhead", title), columnsChart(points, label, aria)); }
    };
    chartIn("All copies ever, at each month's end",
            months.map((m) => ({ v: m.ever, tick: mon(m.month), label: mon(m.month), partial: m.month === thisMonth })),
            "All copies ever", "All copies ever, month by month");
    chartIn("In use each month",
            months.map((m) => ({ v: m.active, tick: mon(m.month), label: mon(m.month), partial: m.month === thisMonth })),
            "Copies in use", "Copies in use, month by month");
    chartIn("In use each day",
            (I.days || []).map((d) => ({ v: d.active, tick: dayFmt.format(new Date(d.date + "T12:00:00")),
                                         label: dayFmt.format(new Date(d.date + "T12:00:00")) })),
            "Copies in use", "Copies in use, day by day, " + spanWords());
    if (months.length) {
      growth.append(smallTable([["Month", ""], ["In use", "num"], ["New", "num"], ["Counted first", "num"], ["All ever", "num"]],
        months.slice().reverse().map((m) => [[mon(m.month), ""], [num.format(m.active), "num"], [num.format(m.new), "num"],
          [num.format(m.first), "num", "Copies counted for the first time - new ones and, in the first weeks, those from before"],
          [num.format(m.ever), "num"]])));
    }
    const kept = mk("section", "card wide");
    const kh = mk("div", "card-head");
    kh.append(mk("h2", "", "How many stay, by the month they started"));
    kept.append(kh);
    const after = [1, 2, 3, 6, 12];
    const cohorts = (I.cohorts || []).slice().reverse();
    if (cohorts.length) {
      kept.append(smallTable([["Started", ""], ["Copies", "num"]].concat(after.map((n) => [n === 1 ? "After 1 month" : "After " + n, "num"])),
        cohorts.map((c) => [[mon(c.month), ""], [num.format(c.started), "num"]].concat(after.map((n) => {
          const got = c.kept[String(n)];
          if (got === undefined) { return ["–", "num", "Not yet " + n + (n === 1 ? " month" : " months") + " on"]; }
          // The month it is counted in is not over.
          const at = new Date(c.month + "-15T12:00:00"), today = new Date();
          at.setMonth(at.getMonth() + n);
          const soFar = at.getFullYear() === today.getFullYear() && at.getMonth() === today.getMonth() ? " so far" : "";
          return [num.format(got) + " · " + pct(got, c.started) + soFar, "num", num.format(got) + " of " + num.format(c.started) + " still in use" + soFar];
        })))));
    }
    explain(kept, "A copy belongs to the month it was first started, and counts as in use a month " +
      "on when it checks that month. Groups that started before counting began are left out - only their copies " +
      "still in use were ever counted.");
    return group("Copies in use", [now, versions, where, growth, kept]);
  }
  function appsGroup() {
    const A = data.apps;
    if (!A) { return null; }
    const inUse = mk("section", "card");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "Apps in use"), mk("span", "muted", spanWords()));
    inUse.append(head, statLine([
      ["different copies", num.format(A.total || 0), "Each copy once, however many days it asked - a month at a time"],
      ["new copies", num.format(A.new || 0), "Not seen this month or the one before"]]));
    subList(inUse, "By system", rows(A.systems), null, null);
    const ownToday = sumOf(A.own_today), ownAll = sumOf(A.own);
    if (ownAll) {
      inUse.append(mk("p", "own-apps", "From your own network: " + num.format(ownToday) + " today, " +
        num.format(ownAll) + " app-days in the period - not counted above."));
    }
    explain(inUse, "The app asks dopeiptv.org for the newest version when it starts - once a day for " +
      "releases, every six hours for test builds - unless the update check is off. One copy is an address, a system " +
      "and a processor: two computers alike behind one address are one, a laptop on several networks can be several.");
    if (!A.total && !A.new) { inUse.querySelector(".statline").remove(); }
    const T = A.top || {};
    const versions = listCard("Versions in use", T.app_versions, null,
                              ["Channel", T.app_channels, (k) => ({ release: "Releases", test: "Test builds" }[k] || k)]);
    subList(versions, "Processor", T.app_cpu);
    explain(versions, "App-days: each copy once a day it asked - a share of use, not a count of people.");
    const where = listCard("Where the apps are", T.app_countries,
                           (k) => k === "other" ? "Other countries" : flag(k) + countryName(k));
    subList(where, "New copies by country", T.apps_new_countries,
            (k) => k === "other" ? "Other countries" : flag(k) + countryName(k));
    explain(where, "App-days, as versions.");
    return group("The app in use", [inUse, versions, where, wayToApp(A)]);
  }
  // Week by week: visitors, downloads, new copies of the app and how many of
  // those were still in use 7 and 30 days on (admin.py apps()'s "cohorts").
  function wayToApp(A) {
    const c = mk("section", "card wide");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "The way to the app, week by week"));
    c.append(head);
    const weeks = (A.cohorts || []).slice().reverse();
    if (!weeks.length) { return c; }
    const wrap = mk("div", "table-wrap"), t = mk("table"), hr = mk("tr");
    [["Week", ""], ["Visitors", "num"], ["Downloads", "num"], ["New copies", "num"], ["In use after 7 days", "num"],
     ["After 30 days", "num"]].forEach(([h, cl]) => hr.append(mk("th", cl, h)));
    const thead = mk("thead"); thead.append(hr);
    const tb = mk("tbody");
    const split = (o) => rows(o).map(([k, v]) => k + " " + num.format(v)).join(" · ");
    const today = new Date();
    weeks.forEach((w) => {
      const tr = mk("tr");
      const fresh = sumOf(w.new), b7 = sumOf(w.back7), b30 = sumOf(w.back30), dl = sumOf(w.downloads);
      const cell = (v, title, cl) => { const td = mk("td", cl === undefined ? "num" : cl, v); if (title) { td.title = title; } return td; };
      // A week's copies can be back after N days only once N days have gone
      // since the week ended: before that the share would only look low.
      const back = (n, got, parts) => {
        const due = new Date(w.week + "T12:00:00");
        due.setDate(due.getDate() + 6 + n);
        if (!fresh) { return cell("–"); }
        if (due > today) { return cell(num.format(got) + " so far", "Not yet " + n + " days since every copy of this week"); }
        return cell(num.format(got) + " · " + pct(got, fresh), split(parts));
      };
      tr.append(cell(dayFmt.format(new Date(w.week + "T12:00:00")) + (w.days < 7 ? " (" + w.days + " d)" : ""), "", ""),
                cell(num.format(w.visitors || 0)),
                cell(num.format(dl), split(w.downloads)),
                cell(num.format(fresh), split(w.new)),
                back(7, b7, w.back7), back(30, b30, w.back30));
      tb.append(tr);
    });
    t.append(thead, tb);
    wrap.append(t);
    c.append(wrap);
    explain(c, "Point at a number for its systems. A copy counts as new in the week it was first " +
      "seen, and as still in use once it asks again 7 or 30 days later - shown in the week it was new." +
      (A.since ? " Counting began " + dayFmt.format(new Date(A.since + "T12:00:00")) + ": copies first seen in the " +
        "month after that include those that were there before." : ""));
    return c;
  }
  // admin.py tips(): the support page, the tip dialog and where it came from.
  function tipsGroup() {
    const T = data.tips;
    if (!T) { return null; }
    const way = mk("section", "card");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "The way to a tip"), mk("span", "muted", spanWords()));
    way.append(head, statLine([
      ["support page views", num.format(T.support_views || 0)],
      ["tip dialog opened", num.format(T.opened || 0), "On the front page's band or the support page"],
      ["tips paid", num.format(T.paid || 0), "Counted per day only, never on a visit"]]));
    subList(way, "How they came to it", T.came, (k) => (k === "app-heart" ? "The app's heart (app-heart)" : k));
    way.append(mk("p", "muted", "Of the visits still kept (" + keptFor() + "): " + num.format(T.visits || 0) +
      " reached the support page or the tip dialog, " + num.format(T.visits_opened || 0) + " opened the dialog."));
    const started = listCard("Where those visits began", T.started_on, (k) => PAGE_NAMES[k] || k || "A download");
    subList(started, "Went on to", T.went, (k) => ({ "buy.stripe.com": "Stripe (monthly support)",
      "checkout.stripe.com": "Stripe checkout", "github.com": "GitHub (sponsors and more)" }[k] || k));
    return group("On the way to a tip", [way, started]);
  }
  function spanWords() {
    return (window.AdminKit && AdminKit.spanText) ? AdminKit.spanText() : "";
  }
  function lists() {
    const L = data.top;
    const lang = (k) => {
      if (k === "other") { return "Other languages"; }
      try { return langNames ? langNames.of(k) : k; } catch (e) { return k; }
    };
    const countries = listCard("Countries", L.countries,
                               (k) => k === "other" ? "Other countries" : flag(k) + countryName(k), null, "country");
    const countryWords = [];
    if ((L.countries || []).some(([k]) => k === "other")) { countryWords.push("Other countries: " + OTHER_TIP); }
    if (!data.geo) { countryWords.push("The country database is fetched by the quarter-hour run (DB-IP, once a month)."); }
    if (countryWords.length) { explain(countries, countryWords.join(" ")); }
    const sites = listCard("Sites that linked here", L.refs, (k) => k === "other" ? "Other sites" : k,
                           ["Tagged links", L.sources, null, "source"], "ref");
    // The exact pages that linked here, before the tagged links: each one's
    // arrow opens the page itself.
    if ((L.ref_pages || []).length) {
      const pages = rankList(L.ref_pages, (k) => k === "other" ? "Other pages" : k, null, "Page that linked");
      pages.querySelectorAll("li").forEach((li) => {
        const k = li.dataset.k;
        if (k && k !== "other") { li.append(outLink(k)); }
      });
      const tagged = sites.querySelector("h3.subhead");
      sites.insertBefore(pages, tagged);
      sites.insertBefore(mk("h3", "subhead", "Exact pages" + (!days || days > (data.visits_days || KEPT) ? " \u00b7 " + periodWords(data.visits_days || KEPT) : "")), pages);
    }
    explain(sites, "The exact page shows when the site that linked sends it - many send only their " +
      "address (Google, Facebook and X always do). Tagged links carry ?ref=name, e.g. dopeiptv.org/?ref=github: " +
      "add one to a link you post yourself.");
    // In groups, by the question each answers; the cards with nothing yet
    // named in one quiet line at the end instead.
    nothingYet = [];
    $("lists").replaceChildren(...[
      group("Where they come from", [listCard("How they found the site", L.channels, null, null, "channel"), sites, countries]),
      installsGroup(), appsGroup(),
      group("What they read and get", [listCard("Pages", L.pages, (k) => PAGE_NAMES[k] || k, null, "page"),
        listCard("Languages", L.langs, lang, null, "lang"),
        listCard("Downloads", L.downloads, null,
                 ["Files", L.files, (k) => k === "other" ? "Other files" : k.replace(/^dopeIPTV-/, ""), "file"], "download"),
        updatesCard(L)]),
      group("What they use", [listCard("Systems", L.os_versions, null, null, "os_version"),
        listCard("Browsers", L.browsers, null, ["Versions", L.browser_versions, null, "browser_version"], "browser"),
        listCard("Devices", L.devices, null, ["Screens", L.screens, null, "screen"], "device")])
    ].filter(Boolean));
    sayNothingYet(nothingYet);
    // On the way to a tip: on the Tips page.
    nothingYet = [];
    $("tips-lists").replaceChildren(...[tipsGroup()].filter(Boolean));
  }
  // The overview's cards with nothing in them yet, named in one quiet line
  // at its end.
  let saidNothing = [];
  function sayNothingYet(names) {
    saidNothing = [...new Set(names)];
    $("nothing-yet").hidden = !saidNothing.length;
    $("nothing-yet").textContent = saidNothing.length ? "Nothing yet in " + spanWords() + ": " + saidNothing.join(", ") + "." : "";
  }

  // -- support ---------------------------------------------------------------------
  // Notifications of new tips and monthly support, turned on per device: the browser's own
  // push (donate.py signs and sends it, sw.js shows it). On an iPhone only
  // from the Home Screen, which is Apple's rule.
  const PUSH_OK = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  let pushSub = null, pushChecked = false;
  function deviceLabel() {
    const ua = navigator.userAgent;
    const br = /Edg\//.test(ua) ? "Edge" : /OPR\//.test(ua) ? "Opera" : /Firefox\//.test(ua) ? "Firefox"
      : /Chrome\//.test(ua) ? (navigator.brave ? "Brave" : "Chrome") : /Safari\//.test(ua) ? "Safari" : "Browser";
    const os = IOS ? (/iPad/.test(ua) || navigator.maxTouchPoints > 1 && !/iPhone/.test(ua) ? "iPad" : "iPhone")
      : /Android/.test(ua) ? "Android" : /Mac OS X/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows"
      : /Linux/.test(ua) ? "Linux" : "";
    return br + (os ? " on " + os : "");
  }
  function b64bytes(s) {
    const raw = atob((s + "=".repeat((4 - s.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }
  function post(path, body) {
    return fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}) }).then((r) => r.json().then((j) => [r.ok, j]));
  }
  // What this device holds, told to the service again on each visit (it
  // forgets a device whose push service has; this puts it back).
  function checkPush() {
    if (!PUSH_OK || pushChecked) { return Promise.resolve(); }
    pushChecked = true;
    return navigator.serviceWorker.getRegistration("/admin/")
      .then((reg) => (reg ? reg.pushManager.getSubscription() : null))
      .then((sub) => {
        pushSub = sub;
        if (sub) {                  // a browser drops it when the permission goes
          return post("/admin/push-subscribe", { subscription: sub.toJSON(), label: deviceLabel() }).catch(() => {});
        }
        return null;
      })
      .catch(() => { pushSub = null; });
  }
  function turnOn(say) {
    // Asked inside the click: Safari allows the question only there.
    const asked = Notification.requestPermission();
    say("Turning on…");
    Promise.resolve(asked).then((perm) => {
      if (perm !== "granted") { throw new Error(perm === "denied" ? "blocked" : "not allowed"); }
      return navigator.serviceWorker.register("/admin/sw.js", { scope: "/admin/" });
    })
      .then(() => navigator.serviceWorker.ready)
      .then((reg) => reg.pushManager.getSubscription().then((old) => old ||
        reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64bytes(data.push.key) })))
      .then((sub) => post("/admin/push-subscribe", { subscription: sub.toJSON(), label: deviceLabel() })
        .then(([ok, j]) => { if (!ok) { throw new Error(j.error || "the service said no"); } pushSub = sub; return j; }))
      .then((j) => { data.push.devices = data.push.devices.concat([{ label: deviceLabel() }]).slice(-j.devices); notifyRow(); })
      .catch((e) => say(e.message === "blocked"
        ? "Notifications are blocked for this site - allow them in the browser's site settings, then try again."
        : "Not turned on: " + e.message + "."));
  }
  function turnOff() {
    const sub = pushSub;
    pushSub = null;
    if (!sub) { notifyRow(); return; }
    post("/admin/push-unsubscribe", { endpoint: sub.endpoint }).catch(() => {});
    sub.unsubscribe().catch(() => {}).finally(() => {
      data.push.devices = data.push.devices.filter((d) => d.label !== deviceLabel());
      notifyRow();
    });
  }
  function notifyRow() {
    const box = $("notify"), P = data.push || {};
    const said = mk("span", "muted say");
    const say = (t) => { said.textContent = t; };
    const button = (text, cls, fn) => { const b = mk("button", cls, text); b.type = "button"; b.addEventListener("click", fn); return b; };
    const devices = (P.devices || []).length;
    const others = (n) => n ? n + (n === 1 ? " device gets them" : " devices get them") : "";
    const row = mk("div", "notify-row");
    if (!P.ready) {
      row.append(mk("span", "off", "Notifications need Python's cryptography package on the server"),
        mk("span", "muted", " (pkg install py311-cryptography, then service iptv_donate restart)."));
    } else if (!PUSH_OK && IOS) {
      row.append(mk("span", "off", "On iPhone and iPad: "), document.createTextNode("Share \u2192 Add to Home Screen, open dopeIPTV from there and sign in once - then turn notifications on here."));
    } else if (!PUSH_OK) {
      row.append(mk("span", "off", "This browser cannot show notifications from a site."));
    } else if (pushSub) {
      row.append(mk("span", "on", "Notifications are on for this device"), document.createTextNode(" · "),
        button("Send a test", "link", (e) => {
          e.target.disabled = true; say(" Sending…");
          post("/admin/notify-test").then(([ok, j]) => say(ok ? " Sent to " + j.sent + (j.sent === 1 ? " device." : " devices.") : " Not sent: " + (j.error || "no answer") + "."))
            .catch(() => say(" Not sent: the service did not answer.")).finally(() => { e.target.disabled = false; });
        }), document.createTextNode(" · "), button("Turn off", "link", turnOff));
    } else {
      row.append(button("Turn on notifications on this device", "btn-heart", () => turnOn(say)));
      if (devices) { row.append(mk("span", "muted", " " + others(devices))); }
    }
    row.append(said);
    const list = (P.devices || []).map((d) => d.label).filter(Boolean);
    box.replaceChildren(row);
    if (list.length && P.ready) { box.append(mk("div", "muted devices", "Getting them: " + [...new Set(list)].join(", "))); }
  }
  // What the statistics could not do as the privacy policy says
  // (stats_collect.trouble): a file that should be gone and is not - tried
  // again every run - and swap that keeps what it is given.
  function statsTrouble() {
    const T = data.trouble || [], warn = $("stats-warn");
    warn.hidden = !T.length;
    if (!T.length) { warn.textContent = ""; return; }
    const files = T.filter((t) => t.what === "delete"), swap = T.find((t) => t.what === "swap");
    const said = [];
    if (files.length) {
      said.push(files.length + (files.length === 1 ? " file that should be deleted is" : " files that should be deleted are") +
        " still there (" + files.slice(0, 3).map((t) => t.path + ": " + t.why).join("; ") +
        (files.length > 3 ? "; …" : "") + "). Tried again every run - delete by hand if it stays.");
    }
    // The logs of before that held visitors' addresses (stats_collect.address_logs).
    const logs = T.filter((t) => t.what === "log"), lp = (L) => L.slice(0, 3).map((t) => t.path).join(", ");
    const writing = logs.filter((t) => t.why === "written lately");
    const lying = logs.filter((t) => t.why === "holds addresses"), unasked = logs.filter((t) => t.why === "could not be asked");
    if (writing.length) {
      said.push("nginx still writes visitors' addresses to a log of before (" + lp(writing) + "): take its access_log " +
        "line out of the content server's nginx file, then delete the files (the server's runbook).");
    }
    if (lying.length) {
      said.push((lying.length === 1 ? "A log of before that holds visitors' addresses is" : lying.length +
        " logs of before that hold visitors' addresses are") + " still on the disk (" + lp(lying) +
        (lying.length > 3 ? ", …" : "") + "): delete " + (lying.length === 1 ? "it" : "them") + " (the server's runbook).");
    }
    if (unasked.length) {
      said.push("Whether the logs of before are gone could not be asked (" + lp(unasked) + "): check by hand.");
    }
    if (swap && swap.why === "could not be asked") {
      said.push("Whether swap is encrypted could not be asked of the system: check swapctl -l on the host (the server's runbook, encrypted swap).");
    } else if (swap) {
      said.push("Swap is not encrypted (" + swap.path + "): what is kept in memory could reach the disk. See the server's runbook, encrypted swap.");
    }
    T.filter((t) => t.what === "check").forEach((t) => said.push("The statistics' own check failed (" + t.why + ")."));
    warn.textContent = said.join(" ");
  }
  // Settings sync (donate/sync.py): the space all the copies take together,
  // and a word at the top of the page past 80 % of it.
  function syncSpace() {
    const S = data.sync, card = $("sync"), warn = $("sync-warn");
    // Nothing kept yet: not a card of its own.
    card.hidden = !S || (!S.slots && !S.bytes && !S.warn);
    warn.hidden = !(S && S.warn);
    if (!S) { return; }
    const gb = (b) => b >= 1073741824 ? (b / 1073741824).toFixed(1) + " GB" : Math.max(0, Math.round(b / 1048576)) + " MB";
    const pct = Math.round(S.share * 1000) / 10;
    $("sync-count").textContent = num.format(S.slots) + (S.slots === 1 ? " copy" : " copies");
    $("sync-used").textContent = gb(S.bytes) + " of " + gb(S.most) + " in use (" + pct + " %)";
    const bar = $("sync-bar");
    bar.style.width = Math.min(100, pct) + "%";
    bar.className = S.warn ? "warn" : "";
    warn.textContent = S.full
      ? "Settings sync is full (" + gb(S.bytes) + " of " + gb(S.most) + "): new copies are refused until there is room or MAX_TOTAL in donate/sync.py is raised."
      : "Settings sync has used " + pct + " % of its " + gb(S.most) + ". At 100 % new copies are refused - raise MAX_TOTAL in donate/sync.py or make room.";
  }
  // Modified builds refused (donate/official.py): how many requests in the
  // period, per service, and since counting began.
  const REFUSED_BY = [["together", "Watch together"], ["sync", "Settings sync"], ["feedback", "Feedback"], ["meet", "Meeting point"]];
  function refusedBuilds() {
    const R = data.refused, card = $("refused");
    // None ever refused: not a card of its own.
    card.hidden = !R || !(R.all || R.total);
    if (!R) { return; }
    $("refused-count").textContent = num.format(R.total) + (R.total === 1 ? " request" : " requests") +
      (days ? " in " + periodWords(days) : " in all");
    $("refused-by").textContent = REFUSED_BY.map(([k, t]) => t + " " + num.format((R.by || {})[k] || 0)).join(" · ") +
      " · " + num.format(R.all || 0) + " since counting began";
  }
  // This device's notifications, on the Account page: asked of the browser
  // once, drawn again as the numbers come.
  function notifyCard() {
    if (!data) { return; }
    checkPush().then(notifyRow);
    notifyRow();
  }
  function donations() {
    const D = data.donations, box = $("payments");
    $("payments-all").textContent = D.error ? "" :
      "All time: " + num.format(D.count_all) + (D.count_all === 1 ? " payment" : " payments") +
      (D.count_all ? " · " + sums(D.sums_all) : "");
    if (D.error) {
      box.replaceChildren(mk("p", "error", "Could not ask Stripe (" + D.error + "). The restricted key in " +
        "/usr/local/etc/iptv-donate.key needs PaymentIntents: Write and Checkout Sessions: Read."));
      return;
    }
    if (!D.recent.length) { box.replaceChildren(mk("p", "empty", "No tips or monthly support yet.")); return; }
    let rel = null;
    try { rel = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" }); } catch (e) { rel = null; }
    const ago = (t) => {
      const s = Date.now() / 1000 - t;
      if (!rel) { return ""; }
      if (s < 3600) { return rel.format(-Math.max(1, Math.round(s / 60)), "minute"); }
      if (s < 86400) { return rel.format(-Math.round(s / 3600), "hour"); }
      if (s < 86400 * 45) { return rel.format(-Math.round(s / 86400), "day"); }
      return rel.format(-Math.round(s / 86400 / 30), "month");
    };
    const ul = mk("ul", "don-list");
    D.recent.forEach((r) => {
      const li = mk("li");
      const when = mk("span", "don-when");
      when.append(mk("span", "", ago(r.t)), mk("small", "", stamp.format(new Date(r.t * 1000))));
      const who = mk("span", "don-who");
      who.append(mk("span", "don-name", r.who || "Anonymous"), mk("span", "chip " + (/Apple|Google/.test(r.how) ? "wallet" : "card"), r.how));
      li.append(mk("span", "don-heart", "\u2665"), mk("span", "don-amt", money(r.amount, r.currency)), who, when);
      ul.append(li);
    });
    box.replaceChildren(ul);
  }

  // -- what visitors did, by how they came ------------------------------------------
  function byChannel() {
    const rows = data.by_channel || [];
    $("by-channel-group").hidden = !rows.length;
    if (!rows.length) {
      $("by-channel").replaceChildren();
      sayNothingYet(saidNothing.concat(["What visitors did, by how they came"]));
      return;
    }
    const most = Math.max(1, ...rows.map(([, r]) => r.visits));
    const meter = (n, of, cls, label) => {
      const p = of ? Math.round(n / of * 100) : 0, cell = mk("span", "m " + cls), track = mk("span", "track"), fill = mk("i");
      fill.style.width = p + "%";
      track.append(fill);
      cell.append(mk("span", "ml", label), track, mk("span", "mv", of ? p + "%" : "–"));
      return cell;
    };
    const box = mk("div", "chan-rows");
    const head = mk("div", "chan-row head");
    head.append(mk("span", "c-name", "Came from"), mk("span", "c-visits", "Visits"), mk("span", "m", "Read more than one page"),
                mk("span", "m", "Downloaded"), mk("span", "m", "Support link"), mk("span", "c-time", "Time per visit"));
    box.append(head);
    rows.forEach(([name, r]) => {
      const row = mk("div", "chan-row"), v = mk("span", "c-visits"), vb = mk("i");
      vb.style.width = Math.max(4, r.visits / most * 100) + "%";
      v.append(mk("b", "", num.format(r.visits)), vb);
      row.append(mk("span", "c-name", name), v, meter(r.more, r.visits, "m1", "Read more"),
                 meter(r.downloaded, r.visits, "m2", "Downloaded"), meter(r.donate, r.visits, "m3", "Support link"),
                 mk("span", "c-time", (r.timed !== undefined ? r.timed : r.visits) ? duration(r.time / (r.timed !== undefined ? r.timed : r.visits)) : "–"));
      box.append(row);
    });
    $("by-channel").replaceChildren(box);
  }

  // -- calendar years ----------------------------------------------------------------
  function years() {
    const Y = data.years || [];
    if (!Y.length) { $("years").replaceChildren(); return; }
    $("years").replaceChildren(...Y.map((y) => {
      const c = mk("article", "card year");
      const unique = y.unique !== null && y.unique !== undefined;
      c.append(mk("h3", "", String(y.year)));
      const dl = mk("dl");
      [[unique ? "People" : "Visits", num.format(unique ? y.unique : y.visitors)], ["Page views", num.format(y.views)],
       ["Downloads", num.format(y.downloads)]].forEach(([k, v]) => {
        const d = mk("div"); d.append(mk("dt", "", k), mk("dd", "", v)); dl.append(d);
      });
      c.append(dl, mk("p", "year-heart", y.donations ? num.format(y.donations) + (y.donations === 1 ? " donation · " : " donations · ") + sums(y.sums)
                                                   : "No donations"));
      return c;
    }));
  }


  // -- Home: what waits for you, and how the week goes ------------------------------
  // What waits: questions and feedback not answered yet (feedback.js),
  // reviews not yet approved (AdminReviews), problems first reported this
  // week. The week: four numbers, the last seven whole days against the
  // seven before, each with its fourteen days drawn small; where the new
  // copies of the app are; the release, its share of the copies, the newest
  // test build and the rating. Nothing here is asked for itself: the
  // numbers are /admin/data for 30 days (the overview's own when that is
  // its period), the rest the other places' own answers.
  const longDate = new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "long" });
  function since(t) {
    const s = Math.max(0, Date.now() / 1000 - t);
    if (s < 60) { return "now"; }
    if (s < 3600) { return Math.floor(s / 60) + " min"; }
    if (s < 86400) { return Math.floor(s / 3600) + " h"; }
    const d = Math.floor(s / 86400);
    if (d === 1) { return "yesterday"; }
    if (d < 7) { return d + " days"; }
    return dayFmt.format(new Date(t * 1000));
  }
  function homeSub() { return longDate.format(new Date()) + " · what waits for you, and how the week goes"; }
  let homeData = null, homeAsked = 0, buildsRes = null, buildsAt = 0, reviewsRes = null;
  // A card's head: its name and the place it leads to.
  function cardHead(card, title, to, label, view) {
    const head = mk("div", "card-head");
    head.append(mk("h2", "", title));
    if (to) {
      const a = mk("a", "link", label + " \u203a");
      a.href = "#" + (to === "feedback" ? "inbox" : to === "overview" ? "statistics" : to);
      if (to === "overview") { a.dataset.section = "statistics"; } else { a.dataset.tab = to; }
      if (view) { a.dataset.view = view; a.href += "?view=" + view; }
      head.append(a);
    }
    card.replaceChildren(head);
    return card;
  }
  function todoCount(card, n, what, bad, done) {
    card.append(mk("div", "count" + (bad && n ? " bad" : ""), num.format(n)),
                mk("div", "what" + (!n ? " done" : ""), n ? what : done));
  }
  function stars(n) {
    const s = mk("span", "stars");
    s.setAttribute("role", "img");
    s.setAttribute("aria-label", n + (n === 1 ? " star" : " stars") + " of 5");
    const k = Math.max(0, Math.min(5, Math.round(n)));
    s.append(document.createTextNode("\u2605".repeat(k)));
    if (k < 5) { s.append(mk("span", "off", "\u2605".repeat(5 - k))); }
    return s;
  }
  function openInbox(key) {
    navStep();
    if (window.AdminFeedback) { window.AdminFeedback.open(key); }    // in the address from the start: Back leads here
    setTab("feedback");
    window.scrollTo(0, 0);
  }
  function homeInbox(fb) {
    const card = cardHead($("home-inbox"), "Questions and feedback", "feedback", "Inbox");
    if (!fb) { card.append(mk("p", "quiet-note", window.AdminFeedback ? "Loading…" : "The Inbox's script did not load.")); return; }
    if (fb.error) { card.append(mk("p", "quiet-note", "Could not load the inbox: " + fb.error)); return; }
    const FB = window.AdminFeedback;
    const items = FB.waiting(fb);
    todoCount(card, items.length, "waiting for an answer", false, "Nothing waits - all read and answered");
    items.slice(0, 2).forEach((it) => {
      const b = mk("button", "item");
      b.type = "button";
      const t = mk("div", "t");
      t.append(mk("span", "p", it.preview || "(empty)"), mk("span", "meta", FB.label(it) + " · " + FB.origin(it) + " · " + since(it.last)));
      b.append(mk("span", "dot"), t);
      b.addEventListener("click", () => openInbox("i:" + it.id));
      card.append(b);
    });
  }
  function homeProblems(fb) {
    const card = cardHead($("home-problems"), "Crashes and errors", "feedback", "Problems", "problems");
    if (!fb || fb.error) { card.append(mk("p", "quiet-note", fb ? "Could not load the reports." : "Loading…")); return; }
    const week = Date.now() / 1000 - 7 * 86400;
    const fresh = (fb.groups || []).filter((g) => !g.archived && g.state === "new" && g.first >= week)
      .sort((a, b) => b.count - a.count || b.last - a.last);
    const open = (fb.groups || []).filter((g) => !g.archived && g.state !== "fixed").length;
    todoCount(card, fresh.length, fresh.length === 1 ? "new problem this week" : "new problems this week", true,
              "No new problem this week" + (open ? " · " + num.format(open) + " not fixed yet" : ""));
    fresh.slice(0, 2).forEach((g) => {
      const b = mk("button", "item");
      b.type = "button";
      const t = mk("div", "t");
      t.append(mk("span", "p", g.sig || "(no message)"),
               mk("span", "meta", num.format(g.count) + (g.count === 1 ? " report" : " reports") + " · " +
                  g.systems.join(", ") + " · " + g.versions[g.versions.length - 1]));
      b.append(mk("span", "dot err"), t);
      b.addEventListener("click", () => openInbox("g:" + g.key));
      card.append(b);
    });
  }
  function homeReviews(rv) {
    reviewsRes = rv;
    const card = cardHead($("home-reviews"), "Reviews", "reviews", "Reviews");
    const RV = window.AdminReviews;
    if (!rv) { card.append(mk("p", "quiet-note", RV ? "Loading…" : "The Reviews' script did not load.")); return; }
    if (rv.off) { card.append(mk("p", "quiet-note", "Reviews aren't switched on yet.")); return; }
    if (rv.error) { card.append(mk("p", "quiet-note", "Could not load the reviews: " + rv.error)); return; }
    const waiting = (rv.reviews || []).filter((r) => r.state === "waiting").sort((a, b) => b.t - a.t);
    const n = (rv.counts && rv.counts.waiting !== undefined) ? rv.counts.waiting : waiting.length;
    todoCount(card, n, "to approve before they show", false, "Nothing waits for approval");
    const r = waiting[0];
    if (!r) { homeReleases(); return; }
    const box = mk("div", "item");
    const t = mk("div", "t");
    t.append(stars(r.stars), ...RV.details(r, true));
    box.append(t);
    const acts = mk("div", "row-btns");
    const said = mk("span", "muted");
    const act = (label, cls, state) => {
      const b = mk("button", "pill-btn" + (cls ? " " + cls : ""), label);
      b.type = "button";
      b.addEventListener("click", () => {
        acts.querySelectorAll("button").forEach((x) => { x.disabled = true; });
        RV.mark(r.id, state).then(() => RV.latest(true)).then(homeReviews, () => {
          said.textContent = "Not saved - try again.";
          acts.querySelectorAll("button").forEach((x) => { x.disabled = false; });
        });
      });
      return b;
    };
    acts.append(act("Show on site", "primary", "shown"), act("Hide", "", "hidden"), said);
    card.append(box, acts);
    homeReleases();
  }
  // The days of a daily series, whole ones only (today is not over): the
  // last seven and the seven before.
  function twoWeeks(list) {
    const whole = (list || []).slice(0, -1).slice(-14);
    return [whole.slice(-7), whole.slice(0, Math.max(0, whole.length - 7)), whole];
  }
  function homeKpi(label, value, ch, points, note) {
    const k = mk("div", "card kpi home-kpi");
    k.append(mk("div", "label", label), mk("div", "value", value));
    const d = mk("div", "delta" + (ch ? " " + ch.cls : ""), ch ? ch.text : note || "");
    if (ch && note) { d.title = note; }
    k.append(d);
    if (points && points.length > 1) { k.append(spark(points, "s1")); }
    return k;
  }
  function homeWeek() {
    const D = homeData;
    if (!D) { return; }
    const sum = (rows, key) => rows.reduce((a, r) => a + (r[key] || 0), 0);
    const [dl, dlBefore, dl14] = twoWeeks(D.series);
    const [ins, insBefore, ins14] = twoWeeks((D.installs || {}).days);
    const avg = (rows) => (rows.length ? Math.round(sum(rows, "active") / rows.length) : 0);
    const kpis = [
      homeKpi("Downloads", num.format(sum(dl, "downloads")),
              dlBefore.length === 7 ? change(sum(dl, "downloads"), sum(dlBefore, "downloads")) : null,
              dl14.map((d) => d.downloads), "the last 7 days"),
    ];
    if (ins14.some((d) => d.active)) {
      kpis.push(homeKpi("Copies in use", num.format(avg(ins)),
                        insBefore.length === 7 ? change(avg(ins), avg(insBefore)) : null,
                        ins14.map((d) => d.active), "a day, on average"));
    } else {
      const A = D.apps || {};
      kpis.push(homeKpi("Apps in use", num.format(A.total || 0), null, (A.series || []).map((d) => d.apps), "the last 30 days"));
    }
    kpis.push(homeKpi("Visitors", num.format(sum(dl, "visitors")),
                      dlBefore.length === 7 ? change(sum(dl, "visitors"), sum(dlBefore, "visitors")) : null,
                      dl14.map((d) => d.visitors), "different visitors each day, summed"));
    // Tips this month, from the newest Stripe gave (25 at most).
    const Dn = D.donations || {};
    if (Dn.error) {
      kpis.push(homeKpi("Tips this month", "–", null, null, "Stripe did not answer"));
    } else {
      const now = new Date(), first = new Date(now.getFullYear(), now.getMonth(), 1).getTime() / 1000;
      const month = (Dn.recent || []).filter((r) => r.t >= first);
      const byCur = {};
      month.forEach((r) => { byCur[r.currency] = (byCur[r.currency] || 0) + r.amount; });
      const capped = (Dn.recent || []).length >= 25 && month.length === (Dn.recent || []).length;
      const perDay = [];
      for (let i = 13; i >= 0; i--) {
        const end = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i + 1).getTime() / 1000;
        perDay.push((Dn.recent || []).filter((r) => r.t >= end - 86400 && r.t < end).length);
      }
      const k = homeKpi("Tips this month", month.length ? sums(byCur) : "–",
                        month.length ? { text: "\u25b2 " + num.format(month.length) + (capped ? "+" : "") +
                                         (month.length === 1 ? " tip" : " tips"), cls: "up" } : null,
                        perDay, month.length ? "" : "none yet this month");
      k.querySelector(".value").classList.toggle("small", Object.keys(byCur).length > 1);
      kpis.push(k);
    }
    $("home-kpis").replaceChildren(...kpis);
    homeWhere();
    homeReleases();
  }
  function homeWhere() {
    const D = homeData, card = cardHead($("home-where"), "Where the new copies are", "overview", "Statistics");
    if (!D) { return; }
    const T = (D.apps || {}).top || {};
    let list = (T.apps_new_countries || []).filter(([k]) => k !== "other");
    let sub = "new copies, the last 30 days";
    if (!list.length) {
      list = ((D.installs || {}).countries || []).filter(([k]) => k !== "other" && k !== "unknown");
      sub = "copies in use this month";
    }
    if (!list.length) { card.append(mk("p", "quiet-note", "No new copies counted yet.")); return; }
    card.querySelector(".card-head h2").after(mk("span", "sub", sub));
    const top = list[0][1] || 1, bars = mk("div", "hbars");
    list.slice(0, 6).forEach(([k, v]) => {
      const row = mk("div", "hbar"), track = mk("span", "track"), fill = mk("i");
      fill.style.width = Math.max(2, v / top * 100) + "%";
      track.append(fill);
      row.title = countryName(k) + ": " + num.format(v);
      row.append(mk("span", "k", flag(k) + countryName(k)), track, mk("span", "v", num.format(v)));
      bars.append(row);
    });
    card.append(bars);
  }
  function homeReleases() {
    const card = $("home-releases");
    if (!card || tab !== "home") { return; }
    cardHead(card, "Releases", "builds", "Builds");
    const B = buildsRes, rows = mk("div", "rel");
    const line = (label, ...value) => {
      const l = mk("div", "l"), r = mk("span", "r");
      r.append(...value);
      l.append(mk("span", "", label), r);
      rows.append(l);
    };
    if (!B) { card.append(mk("p", "quiet-note", "Loading…")); return; }
    const R = B.release;
    if (R) {
      const v = mk("b", "", R.version);
      line("Latest release", v, R.published_at ? mk("span", "muted", " · " + dayFmt.format(new Date(R.published_at))) : "");
      const vers = ((homeData || {}).installs || {}).versions || [];
      const all = vers.reduce((a, [, n]) => a + n, 0);
      const on = vers.filter(([k]) => String(k).replace(/^v/, "") === String(R.version).replace(/^v/, ""))
        .reduce((a, [, n]) => a + n, 0);
      const share = mk("b", "", all ? Math.round(on / all * 100) + " %" : "–");
      share.title = all ? num.format(on) + " of the " + num.format(all) + " copies that checked this month" : "Not counted yet";
      line("Copies on it", share);
    } else {
      line("Latest release", mk("span", "muted", "none on the site"));
    }
    const t = (B.tests || [])[0];
    if (t) {
      const built = (t.assets || []).length > 0;
      line("Latest test build", mk("span", built ? "ok" : "wait", t.version + (built ? " · built \u2713" : " · building…")));
    } else if (B.error) {
      line("Latest test build", mk("span", "muted", "GitHub did not answer"));
    }
    const rv = reviewsRes;
    if (rv && !rv.off && !rv.error && rv.rating) {
      const g = rv.rating;
      if (g.n) {
        line("Rating", stars(g.avg || 0), document.createTextNode(" "), mk("b", "", (g.avg || 0).toFixed(1)),
             mk("span", "muted", " · " + num.format(g.n)));
      } else {
        const w = (rv.counts || {}).waiting || 0;
        line("Rating", mk("span", "muted", w ? "none read yet" : "no reviews yet"));
      }
    }
    card.append(rows);
  }
  function home() {
    $("page-sub").textContent = homeSub();
    const FB = window.AdminFeedback, RV = window.AdminReviews;
    if (FB) {
      FB.latest().then((fb) => { if (tab === "home") { homeInbox(fb); homeProblems(fb); } },
                       (e) => { if (tab === "home") { homeInbox({ error: e.message }); homeProblems({ error: e.message }); } });
    }
    homeInbox(null); homeProblems(null);
    if (RV) { RV.latest().then((rv) => { if (tab === "home") { homeReviews(rv); } }); }
    homeReviews(reviewsRes);
    if (data && data.days === 30) { homeData = data; }
    if (homeData) { homeWeek(); } else { homeWhere(); }
    if (!(data && data.days === 30) && asking !== 30 && Date.now() - homeAsked > 60000) {
      homeAsked = Date.now();
      fetch("/admin/data?days=30", { credentials: "same-origin", cache: "no-store" })
        .then((r) => { if (!r.ok) { throw new Error("the service answered " + r.status); } return r.json(); })
        .then((d) => { homeData = d; if (tab === "home") { homeWeek(); } })
        .catch((e) => { homeAsked = 0; if (!homeData) { $("home-kpis").replaceChildren(mk("p", "quiet-note", "Could not load the numbers: " + e.message + ".")); } });
    }
    if (Date.now() - buildsAt > 300000) {
      buildsAt = Date.now();
      fetch("/admin/builds", { credentials: "same-origin", cache: "no-store" })
        .then((r) => (r.ok ? r.json() : null)).then((b) => { if (b) { buildsRes = b; } homeReleases(); })
        .catch(() => { buildsAt = 0; homeReleases(); });
    }
    homeReleases();
  }

  // -- Tips: the tips and monthly support, and the way to them ----------------------
  function tipsPage() {
    const D = data.donations || {}, T = data.tips || {};
    $("tips-kpis").replaceChildren(
      tile("Tips and support", D.error ? "–" : num.format(D.count || 0),
           D.error ? "Stripe did not answer" : (D.count ? sums(D.sums) : "none yet in this period"), "", false),
      tile("Support page views", num.format(T.support_views || 0), "the support page itself", "", false),
      tile("Tip dialog opened", num.format(T.opened || 0), "on any page", "", false),
      tile("Tips paid", num.format(T.paid || 0), "through the tip dialog", "", false));
    donations(); funnel(); years();
    $("years-group").hidden = !(data.years || []).length;
  }

  // -- the visitor log -------------------------------------------------------------
  let logDay = "", logDays = [], logList = [], showRobots = false;
  let logFilter = null;          // {by, value, label}: one row of the overview; {label, keys}: a group of the Analysis tab
  let logVisitor = "";           // the log shows every visit of one visitor
  let logSpan = "day", logEnd = "";  // the log shows a day, week, month or year
  // Whether it shows the period we are in (today, this week...): then it
  // moves on with the clock - past midnight to the new day, and a reload
  // opens the period of the day it is reloaded on. A period chosen in the
  // past stays where it is.
  let logNow = true;
  let dlCounts = null;               // admin.py download_counts, from the newest answer
  try { showRobots = localStorage.getItem("admin-robots") === "1"; } catch (e) { /* hidden then */ }
  function badge(text, cls) { return mk("span", "badge" + (cls ? " " + cls : ""), text); }
  // How long single visits are kept (donate.py: STATS_VISITS_DAYS), in words.
  function keptFor() {
    const n = (data && data.visits_days) || 365;
    return n >= 360 ? "a year" : n < 60 ? n + " days" : Math.round(n / 30.44) + " months";
  }
  // From iOS 26 Safari says iOS 18 for every newer system; its own version is
  // the system's. Visits counted before the collector knew it still say 18.
  function osText(v) {
    const m = /^(iOS|iPadOS) 18$/.exec(v.os || "");
    return m && v.browser === "Safari" && Number(v.bv) >= 26 ? m[1] + " " + v.bv : v.os;
  }
  const WHY = {
    acted: "a person: moved, touched, scrolled or typed",
    known: "a person: moved, touched or typed in another visit this month",
    download: "a person: downloaded after a page that day",
    dc: "likely a robot: came from a data centre, not from a home or a phone, and never moved, touched or typed",
    screen: "likely a robot: a screen no real device has, and never moved, touched or typed",
    daily: "likely a robot: here on six days or more this month and the one before, and never once moved, touched or typed",
    headless: "likely a robot: a browser without a screen",
    "no-page": "likely a robot: fetched a download without ever showing a page that day - the site's download " +
      "links are on its pages, and robots.txt asks robots not to fetch them",
  };
  function judgedText(v) {
    if (v.why === "admin") { return (v.kind === "robot" ? "a robot" : "a person") + " - you said so"; }
    if (v.why === "old") {
      return "likely a robot: " + v.browser + " " + v.bv + " is " + (v.behind ? v.behind + " versions" : "over two years") +
        " behind the newest people bring, on a system that could run it";
    }
    if (WHY[v.why]) { return WHY[v.why]; }
    if (!v.kind) { return ""; }
    const pages = (v.pages || []).length;
    return "not sure: " + (pages === 1 ? "one page" : pages + " pages") + ", " +
      (v.time ? duration(v.time) : "time unknown") + ", no pointer, touch or key" +
      (v.returning ? ", seen on another day" : ", not seen on another day");
  }
  // Your own word on a visit (stats_collect.set_judgement): a person, a
  // robot, or back to the rules - the day's counts follow at once.
  function judgeButtons(v, row) {
    const box = mk("div", "judge");
    box.append(mk("span", "muted", "Is this right?"));
    const choices = [["person", "A person"], ["robot", "A robot"]];
    if (v.set) { choices.push(["", "Back to the rules"]); }
    choices.forEach(([kind, label]) => {
      if (kind && v.kind === kind && v.set === kind) { return; }
      const b = mk("button", "btn btn-small" + (kind === "robot" ? " quiet" : ""), label);
      b.type = "button";
      b.addEventListener("click", () => {
        box.querySelectorAll("button").forEach((x) => { x.disabled = true; });
        fetch("/admin/judge", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ day: v.day, id: v.id, start: v.start, kind: kind }) })
          .then((r) => r.json().then((j) => [r.ok, j]))
          .then(([ok, j]) => {
            if (!ok || !j.ok) { throw new Error("not kept any more"); }
            v.set = kind || undefined;
            v.kind = kind || v.kind;
            v.why = kind ? "admin" : v.why;
            delete v.f;                          // the log tools' reading of it (logtools.js facts)
            if (window.AdminAnalysis) { window.AdminAnalysis.stale(); }
            box.replaceChildren(mk("span", "muted", kind ? "Saved: counted as " + (kind === "robot" ? "a robot" : "a person") +
              " from now on." : "Saved: the rules judge it again."));
            row.classList.toggle("robot", kind === "robot");
          })
          .catch((e) => {
            box.querySelectorAll("button").forEach((x) => { x.disabled = false; });
            box.append(mk("span", "error", " Could not save (" + e.message + ")."));
          });
      });
      box.append(b);
    });
    return box;
  }
  // The time of a visit; from several days, its date on a line above.
  function timeCell(when, showDay) {
    const cell = mk("span", "v-time");
    if (showDay) { cell.append(mk("span", "d", dayFmt.format(when))); }
    cell.append(document.createTextNode(clock.format(when)));
    return cell;
  }
  function visitRow(v, showDay, fromVisitor) {
    const row = mk("details", "visit" + (v.kind === "robot" ? " robot" : "") + (showDay ? " with-day" : ""));
    // Which visit this is across a redraw: the live loop keeps open ones open.
    row.dataset.id = (v.day || "") + "|" + (v.start || "") + "|" + (v.id || "");
    const sum = mk("summary");
    const when = new Date(v.start * 1000);
    const pages = v.pages.length, dls = v.downloads.length;
    sum.append(
      timeCell(when, showDay),
      mk("span", "v-where", flag(v.country) + countryName(v.country)),
      mk("span", "v-what", [v.browser + (v.bv ? " " + v.bv : ""), osText(v), v.device].join(" · ")),
      mk("span", "v-from", v.channel ? v.channel + (v.ref ? " · " + v.ref : "") : (dls ? "Straight to a download" : "")),
      mk("span", "v-pages", (pages ? pages + (pages === 1 ? " page" : " pages") : "") +
         (v.time ? " · " + duration(v.time) : pages ? " · time unknown" : "")));
    const tags = mk("span", "v-tags");
    if (v.kind === "robot") { tags.append(badge("Likely robot", "robot")); }
    else if (v.kind === "unknown") { tags.append(badge("Not sure")); }
    if (v.returning) { tags.append(badge("Returning · " + v.returning + (v.returning === 1 ? " day" : " days") + " before")); }
    if (dls) { tags.append(badge("Downloaded", "good")); }
    // A payment is never on a visit (counted per day only): what shows
    // is the dialog opened.
    (v.events || []).filter((e) => e[1] === "donate").forEach(() => tags.append(badge("Opened donate", "soft-heart")));
    sum.append(tags);
    row.append(sum);

    const body = mk("div", "v-body");
    const steps = [];
    v.pages.forEach((p) => steps.push([p[0], (PAGE_NAMES[p[1]] || p[1]) + (p[2] ? " · looked at " + duration(p[2]) : "")]));
    v.downloads.forEach((d) => steps.push([d[0], "Downloaded " + d[1]]));
    (v.events || []).filter((e) => e[1] === "donate").forEach((e) => steps.push([e[0], "Opened the donate dialog"]));
    (v.acts || []).forEach((a) => { const t = actText(a); if (t) { steps.push([a[0], t]); } });
    steps.sort((a, b) => a[0] - b[0]);
    const ol = mk("ol", "steps");
    // Each step as how long after the visit began (kept to the second from its
    // start, which is kept to the minute).
    steps.forEach(([t, text]) => {
      const li = mk("li");
      li.append(mk("span", "t", t > v.start ? "+" + duration(t - v.start) : clock.format(when)), mk("span", "", text));
      ol.append(li);
    });
    body.append(ol);
    body.append(mk("p", "muted", "Kept " + keptFor() + ", its start to the minute and its steps to the second, " +
                   "without the visitor's address; the visitor's name holds for this calendar month."));
    const facts = mk("dl", "facts");
    if (v.ref_page) {
      const dd = mk("dd", "", "");
      const a = mk("a", "ext", v.ref_page);
      a.href = "https://" + v.ref_page;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      dd.append(a);
      facts.append(mk("dt", "", "Linked from"), dd);
    }
    [["Screen", v.screen], ["Page language", v.lang && (langNames ? langNames.of(v.lang) : v.lang)],
     ["Browser language", v.blang], ["Tagged link", v.source], ["Judged", judgedText(v)],
     ["Visitor (this month)", v.id]].forEach(([k, val]) => {
      if (!val) { return; }
      facts.append(mk("dt", "", k), mk("dd", "", val));
    });
    body.append(facts);
    if (v.day && v.id && v.pages && v.pages.length) { body.append(judgeButtons(v, row)); }
    if (!fromVisitor) {
      const all = mk("button", "link", "This visitor's visits this month");
      all.type = "button";
      all.addEventListener("click", () => { navStep(); showVisitor(v.id); });
      body.append(all);
    }
    row.append(body);
    return row;
  }
  // An update the app fetched for itself (stats_collect.py _app_update,
  // admin.py visits: type "update"). No page was seen, so it is no visit:
  // never among the visits, visitors or downloads counted above it.
  const isUpdate = (v) => v.type === "update";
  function updateRow(u, showDay) {
    const row = mk("details", "visit app-update" + (u.own ? " own" : "") + (showDay ? " with-day" : ""));
    row.dataset.id = (u.day || "") + "|" + (u.start || "") + "|" + (u.file || "");
    const test = TEST_FILE.test(u.file || "");
    const to = fileVersion(u.file) || "?";
    const sum = mk("summary");
    sum.append(
      timeCell(new Date((u.start || 0) * 1000), showDay),
      mk("span", "v-where", flag(u.country) + countryName(u.country)),
      mk("span", "v-what", "dopeIPTV app · " + fileKind(u.file)),
      mk("span", "v-from", "Updated itself"),
      mk("span", "v-pages", (u.from ? u.from + " \u2192 " : "to ") + to));
    const tags = mk("span", "v-tags");
    tags.append(badge(test ? "Test build" : "Release", "update"));
    if (u.own) { tags.append(badge("Your network")); }
    sum.append(tags);
    row.append(sum);
    const body = mk("div", "v-body");
    const facts = mk("dl", "facts");
    [["Updated", (u.from ? "from " + u.from + " " : "") + "to " + to + (test ? ", a test build" : ", a release")],
     ["File", u.file], ["System", [u.os, u.cpu].filter(Boolean).join(" · ")]].forEach(([k, val]) => {
      if (val) { facts.append(mk("dt", "", k), mk("dd", "", val)); }
    });
    body.append(facts, mk("p", "muted", "Fetched by the app itself from dopeiptv.org. No page was seen, so it is not " +
      "a visit and not among the visitors or downloads" + (u.own ? " - and from your own network, so not among the " +
      "update counts either." : "; it is among the updates on the overview.")));
    row.append(body);
    return row;
  }
  // What a visitor did on a page (public/events.js, donate/stats_events.py):
  // [time, event, what, hits].
  // The front page's parts, as they come on it, each with the first whole
  // day it was counted (before, a visit could not say it got there).
  const FULL = "2026-12-31";
  const SECTIONS = [["tvmode", "TV mode", FULL], ["features", "Features"], ["own", "dopeplayer", FULL], ["server", "Home server", FULL],
    ["apps", "Phone and TV apps", FULL], ["music", "Music", FULL], ["reviews", "Reviews", FULL], ["download", "Download"],
    ["support", "Leave a tip"], ["built", "Built with", FULL]];
  const PART_NAMES = { shots: "Screenshots", donate: "Leave a tip", top: "the top", "pv-fast": "Less risk of stutter",
    "pv-numbers": "The numbers", "pv-cmp": "Beside FFmpeg", "pv-beside": "Beside mpv and VLC", "pv-plays": "The formats",
    "pv-how": "How it works", "pv-tests": "The tests", beside: "Beside mpv and VLC", ffmpeg: "Beside FFmpeg",
    "sp-faq-h": "Questions and answers", "aps-faq": "Questions and answers", "on-pc": "FFmpeg: PC", "on-mac": "FFmpeg: Mac",
    "view-1": "FFmpeg: 1 core", "view-2": "FFmpeg: 2 cores", "view-all": "FFmpeg: all cores", "view-4k": "FFmpeg: 4K",
    "dev-pc": "How it works: computer", "dev-apple": "How it works: Apple", "for-pc": "Formats: computer", "for-ap": "Formats: Apple",
    "g-1": "Tests: the computer app", "g-2": "Tests: dopeplayer", "g-3": "Tests: the Apple apps" };
  SECTIONS.forEach(([id, name]) => { PART_NAMES[id] = PART_NAMES[id] || name; });
  const slugOf = (path) => path.replace(/^\/|\/$/g, "").replace(/\//g, "-");
  const PAGE_OF = {};
  Object.keys(PAGE_NAMES).forEach((p) => { PAGE_OF[slugOf(p)] = p; });
  // "player:pv-beside": its page and its own name.
  function partOf(what) {
    const i = String(what).indexOf(":"), id = String(what).slice(i + 1);
    const plain = id.replace(/^(pv|ap|aps|apsrc|sp)-/, "").replace(/-h$/, "").replace(/-/g, " ");
    return { page: i < 0 ? "/" : PAGE_OF[what.slice(0, i)] || "/" + what.slice(0, i) + "/",
             name: PART_NAMES[id] || plain.charAt(0).toUpperCase() + plain.slice(1) };
  }
  function partName(what) { const p = partOf(what); return (p.page === "/" ? "" : (PAGE_NAMES[p.page] || p.page) + ": ") + p.name; }
  function goName(to) {
    const [path, part] = String(to).split("#");
    return (PAGE_NAMES[path] || path) + (part ? " \u2192 " + (path === "/help/" && data && data.help && data.help[part] || partOf(part).name) : "");
  }
  const OPENED = { feedback: "the feedback form", review: "the review form", mail: "the link to e-mail us" };
  const SYSTEMS = { linux: "Linux", macos: "macOS", windows: "Windows" };
  function helpName(id) { return (data && data.help && data.help[id]) || id; }
  function actText(a) {
    const lang = (k) => { try { return langNames ? langNames.of(k) : k; } catch (e) { return k; } };
    switch (a[1]) {
      case "q": return "Opened the help question \u201c" + helpName(a[2]) + "\u201d";
      case "s": return "Searched the help for \u201c" + a[2] + "\u201d" +
        (a[3] >= 0 ? " \u00b7 " + (a[3] === 0 ? "nothing found" : a[3] + (a[3] === 1 ? " answer" : " answers")) : "");
      case "sec": return "Scrolled down to " + partName(a[2]);
      case "fold": return "Folded out something under " + partName(a[2]);
      case "pick": return "Chose " + partName(a[2]);
      case "go": return "Followed the link to " + goName(a[2]);
      case "open": return "Opened " + (OPENED[a[2]] || a[2]);
      case "how": return "Opened the install steps for " + (SYSTEMS[a[2]] || a[2]);
      case "lang": { const p = String(a[2]).split(">"); return "Switched the language from " + lang(p[0]) + " to " + lang(p[1]); }
      case "out": return "Followed a link to " + a[2];
      default: return "";
    }
  }
  // What a period is called in the picker.
  function periodName(x) {
    if (logSpan === "week") {
      const s = day(x), e = day(x);
      e.setDate(e.getDate() + 6);
      return dayFmt.format(s) + " \u2013 " + dateFmt.format(e);
    }
    if (logSpan === "month") { return longMonth.format(day(x)); }
    if (logSpan === "year") { return x.slice(0, 4); }
    return longDay.format(day(x));
  }
  function loadDay(d) {
    $("visit-list").replaceChildren(mk("p", "muted", "Loading…"));
    fetch("/admin/visits?day=" + encodeURIComponent(d || "") + "&span=" + logSpan,
          { credentials: "same-origin", cache: "no-store" })
      .then((r) => { if (!r.ok) { throw new Error("the service answered " + r.status); } return r.json(); })
      .then((res) => {
        logDay = res.day; logEnd = res.end || res.day; logDays = res.periods || res.days || [];
        logNow = todayIso() >= logDay && todayIso() <= logEnd;
        if (res.dl) { dlCounts = res.dl; }
        const pick = $("day-pick");
        pick.replaceChildren(...(logDays.indexOf(logDay) < 0 ? [logDay].concat(logDays) : logDays).map((x) => {
          const o = mk("option", "", periodName(x)); o.value = x; return o;
        }));
        pick.value = logDay;
        const i = logDays.indexOf(logDay);
        $("day-prev").disabled = i < 0 || i >= logDays.length - 1;
        $("day-next").disabled = i <= 0;
        logList = res.visits || [];
        logFilter = null;
        logVisitor = "";
        $("visitor-head").hidden = true;
        if (window.LogTools) { window.LogTools.reset(); }
        drawLog();
      })
      .catch((e) => $("visit-list").replaceChildren(mk("p", "error", "Could not load the visits: " + e.message + ".")));
  }
  // Above the log: the downloads of today, yesterday, this week, month and
  // year, each a way to that period's visits, and the site's counter.
  const DL_CELLS = [["today", "Today", "day"], ["yesterday", "Yesterday", "day"], ["week", "This week", "week"],
                    ["month", "This month", "month"], ["year", "This year", "year"]];
  let liveNow = null;                // admin.py live: who is here, the newest downloads
  const dlSeen = {};                 // the counts last drawn, to show what came since
  // A release file as people know it: "dopeIPTV-1.4.4-macOS-arm64.dmg" -> "macOS, Apple silicon".
  function fileKind(f) {
    const n = String(f || "");
    if (/\.AppImage$/i.test(n)) { return "Linux AppImage" + (/aarch64|arm64/.test(n) ? " (ARM)" : ""); }
    if (/\.deb$/i.test(n)) { return "Linux .deb" + (/arm64/.test(n) ? " (ARM)" : ""); }
    if (/\.flatpak$/i.test(n)) { return "Flatpak"; }
    if (/macOS/i.test(n)) { return /arm64/.test(n) ? "macOS, Apple silicon" : "macOS, Intel"; }
    if (/windows/i.test(n)) { return "Windows" + (/arm64/.test(n) ? " (ARM)" : ""); }
    return n;
  }
  function ago(sec) {
    return sec < 60 ? "just now" : sec < 3600 ? Math.floor(sec / 60) + " min ago" : Math.floor(sec / 3600) + " h ago";
  }
  function drawDl() {
    const box = $("dl-strip"), c = dlCounts;
    box.hidden = !c;
    if (!c) { return; }
    const plain = !logFilter && !logVisitor;
    const cells = DL_CELLS.map(([key, label, span]) => {
      const p = c[key] || { n: 0, day: "" };
      const b = mk("button", "dl-cell");
      b.type = "button";
      const was = dlSeen[key + p.day];
      dlSeen[key + p.day] = p.n;
      b.append(mk("b", "", num.format(p.n)), mk("span", "", label));
      if (was !== undefined && p.n > was) {
        b.classList.add("up");
        b.append(mk("em", "dl-plus", "+" + num.format(p.n - was)));
      }
      b.setAttribute("aria-current", plain && logSpan === span && logDay === p.day ? "true" : "false");
      b.title = (p.day < c.since ? "Counted from " + longDay.format(day(c.since)) + ". " : "") + "Show these visits";
      b.addEventListener("click", () => {
        navStep();
        logSpan = span;
        loadDay(p.day);
        window.scrollTo({ top: 0 });
      });
      return b;
    });
    const all = mk("div", "dl-cell static");
    all.append(mk("b", "", num.format(c.all || 0)), mk("span", "", "All time"));
    all.title = "The site's own download counter since it began - likely robots included, unlike the rest";
    const title = mk("div", "dl-title");
    title.append(mk("span", "", "Downloads"));
    const L = liveNow;
    if (L) {
      const here = mk("span", "live", num.format(L.here) + " on the site now");
      here.prepend(mk("i", "", ""));
      here.title = "Visitors seen in the last " + Math.round(L.window / 60) + " minutes, likely robots left out. " +
        "Counts here update every 15 seconds while this page is open.";
      title.append(here);
    }
    const parts = [title, ...cells, all];
    if (L && L.updates_recent && L.updates_recent.length) {
      // [time, file, from version, country, own network]
      const upd = (u) => fileKind(u[1]) + ", " +
        (TEST_FILE.test(u[1]) ? "test build " : "release ") + fileVersion(u[1]) + (u[2] ? " (from " + u[2] + ")" : "") +
        (u[3] ? " · " + flag(u[3]) + " " + countryName(u[3]) : "") + (u[4] ? " · your own network" : "") +
        ", " + ago(Math.max(0, L.at - (u[0] || L.at)));
      const line = mk("p", "dl-latest");
      line.append(mk("span", "muted", "Latest update from the app: "), document.createTextNode(upd(L.updates_recent[0])));
      line.title = L.updates_recent.map(upd).join("\n");
      parts.push(line);
    }
    if (L && L.recent && L.recent.length) {
      const r = L.recent[0], line = mk("p", "dl-latest");
      line.append(mk("span", "muted", "Latest download: "), document.createTextNode(fileKind(r[1]) +
        (r[2] ? " from " + flag(r[2]) + " " + countryName(r[2]) : "") + ", " + ago(Math.max(0, L.at - r[0]))));
      line.title = L.recent.map((x) => fileKind(x[1]) + (x[2] ? " · " + countryName(x[2]) : "") + " · " +
        ago(Math.max(0, L.at - x[0]))).join("\n");
      parts.push(line);
    }
    box.replaceChildren(...parts);
  }
  // Live: the counts above the log and today's line on the overview, asked
  // again every 15 seconds while one of them is on screen - the service
  // reads the newest log lines first (stats_collect.collect_if_stale).
  let liveTimer = 0, liveBusy = false, liveRev = null, lastFull = Date.now(), overviewStale = false;
  function liveWanted() {
    return document.visibilityState === "visible" && (tab === "visitors" || tab === "overview" || tab === "analysis");
  }
  function todayIso() {
    const n = new Date();
    return n.getFullYear() + "-" + String(n.getMonth() + 1).padStart(2, "0") + "-" + String(n.getDate()).padStart(2, "0");
  }
  // Someone is choosing something (a list open, a field being typed in) or
  // reading a chart's tooltip: a redraw now would pull it away.
  // A value out of the address, which anyone can have typed: as it stands
  // where it is not what an address holds.
  function decoded(s) { try { return decodeURIComponent(s); } catch (e) { return s; } }
  function busyHere() {
    const ae = document.activeElement;
    return (ae && /^(SELECT|INPUT|TEXTAREA)$/.test(ae.tagName)) || !$("tip").hidden;
  }
  // The overview again, without "Loading…" and without moving the page.
  function quietLoad() {
    fetch("/admin/data?days=" + days, { credentials: "same-origin", cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!d || d.days !== days) { return; }          // another period chosen meanwhile
        data = d; overviewStale = false;
        if (tab === "overview" && !busyHere()) { render(); markSeen(); } else { overviewStale = true; }
        if (d.dl) { dlCounts = d.dl; drawDl(); }
      })
      .catch(() => { overviewStale = true; });
  }
  // The visits of the period shown again: open ones stay open, the one at
  // the top of the window stays where it is, and new ones light up briefly.
  function refreshLog() {
    const want = logDay, span = logSpan;
    fetch("/admin/visits?day=" + encodeURIComponent(want) + "&span=" + span, { credentials: "same-origin", cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => {
        if (!res || tab !== "visitors" || logFilter || logVisitor || logDay !== want || logSpan !== span || busyHere()) { return; }
        const box = $("visit-list");
        const known = new Set(logList.map((v) => (v.day || "") + "|" + (v.start || "") + "|" + (v.id || v.file || "")));
        const open = new Set([...box.querySelectorAll("details.visit[open]")].map((d) => d.dataset.id));
        const top = $("dl-strip").getBoundingClientRect().bottom > 0 ? null :
          [...box.querySelectorAll("details.visit")].find((d) => d.getBoundingClientRect().bottom > 80);
        const anchor = top ? { id: top.dataset.id, y: top.getBoundingClientRect().top } : null;
        if (res.dl) { dlCounts = res.dl; }
        logList = res.visits || [];
        drawLog();
        box.querySelectorAll("details.visit").forEach((d) => {
          if (open.has(d.dataset.id)) { d.open = true; }
          if (d.dataset.id && !known.has(d.dataset.id)) { d.classList.add("fresh"); }
        });
        if (anchor) {
          const again = [...box.querySelectorAll("details.visit")].find((d) => d.dataset.id === anchor.id);
          if (again) { window.scrollBy(0, again.getBoundingClientRect().top - anchor.y); }
        }
      })
      .catch(() => { /* the next change tries again */ });
  }
  function refreshView() {
    lastFull = Date.now();
    if (tab === "overview") { quietLoad(); } else { overviewStale = true; }
    if (window.AdminAnalysis) {
      if (tab === "analysis") { window.AdminAnalysis.refresh(); } else { window.AdminAnalysis.stale(); }
    }
    const today = todayIso();
    if (tab === "visitors" && !logFilter && !logVisitor && logDay && today >= logDay && today <= logEnd) { refreshLog(); }
    else { followClock(); }
  }
  // Past midnight (or into a new week, month, year) with the current period
  // shown: on to the new one.
  function followClock() {
    if (tab === "visitors" && !logFilter && !logVisitor && logNow && logEnd && todayIso() > logEnd && !busyHere()) {
      loadDay(todayIso());
    }
  }
  function liveTick() {
    clearTimeout(liveTimer);
    if (!liveWanted() || liveBusy) { return; }
    followClock();
    liveBusy = true;
    fetch("/admin/live", { credentials: "same-origin", cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((L) => {
        if (!L) { return; }
        liveNow = L;
        dlCounts = L.dl;
        drawDl();
        const changed = liveRev !== null && L.rev !== liveRev;
        liveRev = L.rev;
        // Donations come from Stripe, cached five minutes: the overview is
        // fetched again that often even when no visit changed.
        if (changed || Date.now() - lastFull > 300000) { refreshView(); }
        const t = document.querySelector(".sum-head .today");
        if (t && data) {
          data.today = L.today;
          t.textContent = "Today so far: " + num.format(L.today.visitors) + " visitors · " + num.format(L.today.views) +
            " page views · " + num.format(L.here) + " on the site now";
        }
      })
      .catch(() => { /* asked again at the next tick */ })
      .then(() => { liveBusy = false; if (liveWanted()) { liveTimer = setTimeout(liveTick, 15000); } });
  }
  document.addEventListener("visibilitychange", () => { if (liveWanted()) { liveTick(); } else { clearTimeout(liveTimer); } });
  // The day's visits - or one row of the overview's, across its days - the
  // likely robots hidden unless asked for; the count says how many there
  // were either way.
  function drawLog() {
    drawDl();
    const f = logFilter;
    ["day-prev", "day-pick", "day-next", "spans"].forEach((id) => { $(id).hidden = !!f; });
    $("filter-clear").hidden = !f;
    $("filter-clear").textContent = f && f.back === "analysis" ? "\u2039 Back to the analysis" : "\u2039 Back";
    $("analyse-this").hidden = !(f && f.by && FIND_DIMS[f.by] && window.AdminAnalysis);
    document.querySelectorAll("#spans button").forEach((b) => b.setAttribute("aria-checked", b.dataset.span === logSpan ? "true" : "false"));
    const ups = logList.filter(isUpdate).length;
    const counted = logList.filter((v) => v.kind !== "robot" && !isUpdate(v));
    const robots = logList.filter((v) => v.kind === "robot").length;
    const people = new Set(counted.map((v) => v.id)).size;
    let span = "";
    if (f) {
      const kept = (data && data.visits_days) || 365;
      span = !days || days > kept ? " in " + periodWords(kept) + " (single visits are kept that long)"
                                  : " in " + periodWords(days);
    }
    const visitsText = counted.length || !ups
      ? num.format(counted.length) + (counted.length === 1 ? " visit" : " visits") +
        " by " + num.format(people) + (people === 1 ? " visitor" : " visitors")
      : "No visits";
    $("day-sum").textContent = (f ? f.label + " \u00b7 " : "") + visitsText + span +
      (ups ? " · " + num.format(ups) + (ups === 1 ? " app update" : " app updates") : "") +
      (robots ? " · " + num.format(robots) + (robots === 1 ? " likely robot" : " likely robots") : "");
    // Each its own switch, named for what it does: the updates are the log
    // tools' filter "App update" (so the chip and the address agree).
    const LTools = window.LogTools;
    const upsHidden = !!LTools && LTools.flag("upd") === false;
    const ut = $("updates-toggle");
    ut.hidden = !ups || !LTools;
    ut.textContent = upsHidden ? "Show updates" : "Hide updates";
    ut.setAttribute("aria-pressed", upsHidden ? "false" : "true");
    const tog = $("robots-toggle");
    tog.hidden = !robots || !!(f && f.robots);
    tog.textContent = showRobots ? "Hide robots" : "Show robots";
    tog.setAttribute("aria-pressed", showRobots ? "true" : "false");
    const list = showRobots || (f && f.robots) ? logList : logList.filter((v) => v.kind !== "robot");
    const none = f ? "No visits kept for this." : "No visits this " + logSpan + ".";
    const many = !!f || logSpan !== "day";
    const row = (v) => (isUpdate(v) ? updateRow(v, many) : visitRow(v, many));
    const LT = window.LogTools, shownFor = f ? "group" : logSpan;
    if (LT) { LT.bar($("log-tools"), list, shownFor, drawLog); }
    $("visit-list").replaceChildren(...(!list.length ? [mk("p", "empty", robots ? "Only likely robots." : none)]
      : LT ? LT.rows(list, shownFor, row, drawLog) : list.map(row)));
    writeHash();
  }
  // The overview's lists (admin.py FIND_BY) as the Analysis tab's data
  // points (analysis.js DIMS): a group of visits analysed from the log.
  const FIND_DIMS = { country: "country", channel: "channel", ref: "site", source: "source", page: "page", lang: "lang",
                      os_version: "osv", browser: "browser", browser_version: "bv", device: "device", screen: "screen",
                      download: "dl", file: "file" };
  // A row of the overview's lists, clicked: the visits it counted.
  function showFiltered(by, value, label) {
    logFilter = { by: by, value: value, label: label };
    logVisitor = "";
    logList = [];
    if (window.LogTools) { window.LogTools.clear(); }
    setTab("visitors", true);
    $("visitor-head").hidden = true;
    $("visit-list").replaceChildren(mk("p", "muted", "Loading…"));
    window.scrollTo({ top: 0 });
    const want = logFilter;
    fetch("/admin/find?by=" + encodeURIComponent(by) + "&value=" + encodeURIComponent(value) + "&days=" + days,
          { credentials: "same-origin", cache: "no-store" })
      .then((r) => { if (!r.ok) { throw new Error("the service answered " + r.status); } return r.json(); })
      .then((res) => { if (logFilter !== want) { return; } logList = res.visits || []; drawLog(); })
      .catch((e) => $("visit-list").replaceChildren(mk("p", "error", "Could not load the visits: " + e.message + ".")));
  }
  // A group of the Analysis tab, one by one: the visits its rows name
  // ([day, start, id]), the newest first; analysis.py caps them.
  function showGroup(label, keys, withRobots) {
    logFilter = { label: label, back: "analysis", keys: keys, robots: !!withRobots };
    logVisitor = "";
    logList = [];
    if (window.LogTools) { window.LogTools.clear(); }
    setTab("visitors", true);
    $("visitor-head").hidden = true;
    $("visit-list").replaceChildren(mk("p", "muted", "Loading…"));
    window.scrollTo({ top: 0 });
    const want = logFilter;
    post("/admin/pick", { keys: keys })
      .then(([ok, res]) => {
        if (!ok) { throw new Error(res.error || "the service said no"); }
        if (logFilter !== want) { return; }
        logList = res.visits || [];
        drawLog();
      })
      .catch((e) => $("visit-list").replaceChildren(mk("p", "error", "Could not load the visits: " + e.message + ".")));
  }
  function showVisitor(id) {
    logVisitor = id;
    setTab("visitors", true);
    $("log-tools").hidden = true;
    fetch("/admin/visitor?id=" + encodeURIComponent(id), { credentials: "same-origin", cache: "no-store" })
      .then((r) => r.json())
      .then((res) => {
        if (logVisitor !== id) { return; }
        const list = res.visits || [];
        $("visitor-head").hidden = false;
        drawDl();
        $("visitor-title").textContent = "Visitor " + res.id + " · " + num.format(list.length) +
          (list.length === 1 ? " visit" : " visits") + " that day - another day is another visitor";
        $("visit-list").replaceChildren(...list.map((v) => visitRow(v, true, true)));
        window.scrollTo({ top: 0 });
        writeHash();
      });
  }
  // Where the page is, in the bar: the section (Statistics while one of its
  // views shows: "true", the view itself "page"), its views, the period.
  function showMore(on) {
    $("phone-more").hidden = !on;
    $("nav-more").setAttribute("aria-expanded", on ? "true" : "false");
  }
  $("nav-more").addEventListener("click", () => showMore($("phone-more").hidden));
  document.addEventListener("click", (e) => {
    if (!$("phone-more").hidden && !$("nav-more").contains(e.target) && !$("phone-more").contains(e.target)) { showMore(false); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("phone-more").hidden) { showMore(false); $("nav-more").focus(); }
  });
  function markNav(name) {
    const inStats = STATS.indexOf(name) >= 0;
    document.querySelectorAll(".nav a, .subtabs a").forEach((a) => {
      const on = a.dataset.section === "statistics" ? (inStats ? "page" : "") : a.dataset.tab === name ? "page" : "";
      if (on) { a.setAttribute("aria-current", on); } else { a.removeAttribute("aria-current"); }
    });
    // On a phone the places behind More light it up.
    if (document.querySelector('#phone-more a[data-tab="' + name + '"]')) { $("nav-more").setAttribute("aria-current", "page"); }
    else { $("nav-more").removeAttribute("aria-current"); }
    showMore(false);
    const [title, line] = PAGES[name] || ["", ""];
    $("page-title").textContent = title;
    $("page-sub").textContent = name === "home" ? homeSub() : line;
    document.title = title + " · dopeIPTV admin";
    $("subtabs").hidden = !inStats;
    document.querySelector(".range").hidden = WITH_RANGE.indexOf(name) < 0;
    markRange();
    $("ib-filters").hidden = name !== "feedback";
    $("rv-filters").hidden = name !== "reviews";
    document.querySelector(".foot").hidden = !inStats && name !== "tips";
    if (name !== "overview" && name !== "trends" && name !== "tips" && name !== "analysis") { status(""); }
  }
  function setTab(name, keepLog) {
    tab = name;
    markNav(name);
    if (started && STATS.indexOf(name) >= 0 && name !== lastStats) {
      lastStats = name;
      try { localStorage.setItem("admin-stats-view", name); } catch (e) { /* this time only */ }
    }
    $("tab-home").hidden = name !== "home";
    $("tab-tips").hidden = name !== "tips";
    $("tab-reviews").hidden = name !== "reviews";
    $("tab-overview").hidden = name !== "overview";
    $("tab-trends").hidden = name !== "trends";
    sinceLine();
    $("tab-visitors").hidden = name !== "visitors";
    $("tab-analysis").hidden = name !== "analysis";
    $("tab-account").hidden = name !== "account";
    $("tab-builds").hidden = name !== "builds";
    $("tab-feedback").hidden = name !== "feedback";
    $("tab-waitlist").hidden = name !== "waitlist";
    if (name === "feedback") {
      if (window.AdminFeedback) { window.AdminFeedback.show(); } else {
        $("fb-status").textContent = "The Inbox's script did not load. The service on the server serves it " +
          "once restarted: service iptv_donate restart - then reload this page.";
      }
    }
    if (name === "account" && window.AdminAccount) { window.AdminAccount.show(); }
    if (name === "account") { notifyCard(); }
    if (name === "home") { home(); }
    if (name === "tips" && !data) { status("Loading…"); }
    if (name === "tips") { tipsSeen(); }
    if (name === "reviews") {
      if (window.AdminReviews) { window.AdminReviews.show(); } else {
        $("rv-list").replaceChildren(mk("p", "error", "The Reviews' script did not load. The service on the " +
          "server serves it once restarted: service iptv_donate restart - then reload this page."));
      }
    }
    if (name === "waitlist") {
      if (window.AdminWaitlist) { window.AdminWaitlist.show(); } else {
        $("waitlist").replaceChildren(mk("p", "error", "The Waiting list tab's script did not load. The service on the " +
          "server serves it once restarted: service iptv_donate restart - then reload this page."));
      }
    }
    if (name === "builds") {
      if (window.AdminBuilds) { window.AdminBuilds.show(); } else {
        $("builds").replaceChildren(mk("p", "error", "The Builds tab's script did not load. The service on the " +
          "server serves it once restarted: service iptv_donate restart - then reload this page."));
      }
    }
    if (name === "visitors" && !keepLog) { loadDay(logDay); }
    if (name === "overview" && overviewStale && data) { quietLoad(); }
    if (liveWanted()) { liveTick(); } else { clearTimeout(liveTimer); }
    if (name === "trends") {
      if (window.AdminTrends) { window.AdminTrends.show(); } else {
        $("tr-main").replaceChildren(mk("p", "error", "The Trends' script did not load. The service on the " +
          "server serves it once restarted: service iptv_donate restart - then reload this page."));
      }
    }
    if (name === "analysis") {
      if (window.AdminAnalysis) { window.AdminAnalysis.show(); } else {
        $("an-bar").replaceChildren(mk("p", "error", "The Analysis tab's script did not load. The service on the " +
          "server serves it once restarted: service iptv_donate restart - then reload this page."));
        writeHash();
      }
    }
    // The visitor log writes the address once its visits are in, the
    // Analysis tab once drawn: a step back then scrolls to where it was.
    if (name === "overview" || name === "account" || name === "builds" || name === "feedback" ||
        name === "waitlist" || name === "home" || name === "tips" || name === "reviews" || name === "trends") { writeHash(); }
    // Drawn while the tab was hidden (data arriving, a resize), a chart
    // measured its box as 0 wide, fell back to its narrowest size and was
    // then stretched to the full width - tall as a wall. Drawn again now
    // the box has its width.
    if (name === "overview" && data) { visitsChart(); downloadsChart(); }
  }

  // -- the address and the history: where the page is, and the way back ------------
  // navStep() before a move to another view (a tab, a group, a visitor, a
  // drill-down) makes the next address a new entry in the history; anything
  // else (a filter, the sort) only rewrites the one it is on. Each entry
  // keeps how deep it is (the page's own Back shows from the second on), how
  // far down it was scrolled, and for a group of the Analysis tab its visits.
  let started = false;                 // not before readHash: the first setTab would wipe it
  let pending = false, restoreY = null;
  try { history.scrollRestoration = "manual"; } catch (e) { /* the browser's own then */ }
  let leaving = "";                    // the place a step leads from
  function navStep() {
    pending = true;
    leaving = $("page-title").textContent;
    try { history.replaceState(Object.assign({}, history.state, { scroll: window.scrollY }), ""); } catch (e) { /* fine */ }
  }
  function depth() { return (history.state && history.state.depth) || 0; }
  function writeHash() {
    if (!started) { return; }
    let h = "", extra = {};
    if (tab === "visitors") {
      const p = new URLSearchParams();
      const f = logFilter;
      if (logVisitor) { p.set("visitor", logVisitor); }
      else if (f && f.keys) { p.set("group", "1"); extra = { keys: f.keys, label: f.label, robots: f.robots }; }
      else if (f && f.by) { p.set("by", f.by); p.set("value", f.value); p.set("label", f.label); }
      else { p.set("span", logSpan); if (logDay && !logNow) { p.set("day", logDay); } }
      const t = !logVisitor && window.LogTools ? window.LogTools.toHash() : "";
      if (t) { p.set("f", t); }
      h = "visitors?" + p.toString();
    } else if (tab === "analysis") {
      h = "analysis" + (window.AdminAnalysis ? window.AdminAnalysis.toHash() : "");
    } else if (tab === "trends") {
      h = "trends" + (window.AdminTrends ? window.AdminTrends.toHash() : "");
    } else if (tab === "feedback") {
      h = window.AdminFeedback ? window.AdminFeedback.toHash() : "inbox";
    } else if (tab === "reviews") {
      h = window.AdminReviews ? window.AdminReviews.toHash() : "reviews";
    } else if (["overview", "account", "builds", "waitlist", "tips"].indexOf(tab) >= 0) {
      h = tab;
    }
    const url = h ? "#" + h : location.pathname + location.search;
    const same = h ? location.hash === "#" + h : !location.hash;
    try {
      if (pending && !same) {
        history.pushState(Object.assign({ depth: depth() + 1, scroll: 0, from: leaving }, extra), "", url);
      } else {
        history.replaceState(Object.assign({}, history.state, { depth: depth() }, extra), "", url);
      }
    } catch (e) { /* the address stays as it was */ }
    pending = false;
    if (restoreY !== null) { window.scrollTo(0, restoreY); restoreY = null; }
  }
  function from() { return (history.state && history.state.from) || ""; }
  // Back from a view the page cannot rebuild by itself (reloaded with no
  // entry behind it): where its own Back button led before.
  function back(fallback) {
    if (depth() > 0) { history.back(); } else { fallback(); }
  }
  // At start: the page opened afresh shows Home; reloaded, what it showed
  // (the scripts after this one are in by then). The addresses of before -
  // #feedback, #payments, #sync, as a notification still opens them - lead
  // to where those are now.
  function readHash() {
    started = true;
    pending = false;
    const h = location.hash.replace(/^#/, ""), name = h.split("?")[0];
    const p = new URLSearchParams(h.indexOf("?") >= 0 ? h.slice(h.indexOf("?") + 1) : "");
    const st = history.state || {};
    if (name === "visitors") {
      const narrowed = () => { if (window.LogTools) { window.LogTools.fromHash(p.get("f") || ""); } };
      narrowed();
      if (p.get("visitor")) { return showVisitor(p.get("visitor")); }
      if (p.get("group")) {
        if (Array.isArray(st.keys)) { showGroup(st.label || "Visits", st.keys, st.robots); return narrowed(); }
        if (window.AdminAnalysis) { return setTab("analysis"); }
      }
      if (p.get("by") && p.get("value")) { showFiltered(p.get("by"), p.get("value"), p.get("label") || p.get("value")); return narrowed(); }
      if (["day", "week", "month", "year"].indexOf(p.get("span")) >= 0) { logSpan = p.get("span"); }
      if (/^\d{4}-\d\d-\d\d$/.test(p.get("day") || "")) { logDay = p.get("day"); }
      return setTab("visitors");
    }
    if (name === "feedback" || name === "inbox") {
      if (window.AdminFeedback) { window.AdminFeedback.fromHash(p); }
      return setTab("feedback");
    }
    if (name === "payments" || name === "tips") { return setTab("tips"); }
    if (name === "reviews") {
      if (window.AdminReviews) { window.AdminReviews.fromHash(p); }
      return setTab("reviews");
    }
    if (name === "overview" || name === "sync") { return setTab("overview"); }
    if (name === "analysis" && window.AdminAnalysis) {
      window.AdminAnalysis.fromHash(h.slice("analysis".length));
      return setTab("analysis");
    }
    if (name === "trends") {
      if (window.AdminTrends) { window.AdminTrends.fromHash(p); }
      return setTab("trends");
    }
    if (name === "account" || name === "builds" || name === "waitlist") { return setTab(name); }
    // The section by its name: the view last used in it.
    if (name === "statistics") {
      if (lastStats === "visitors" || lastStats === "trends") { return setTab(lastStats); }
      if (lastStats === "analysis" && window.AdminAnalysis) { return setTab("analysis"); }
      return setTab("overview");
    }
    setTab("home");
  }

  function render() {
    if (!data) { return; }
    const T = data.totals, unique = T.unique !== null && T.unique !== undefined;
    $("h-visits").textContent = "Visitors and page views" + (per() === "day" ? "" : " per " + per());
    $("h-downloads").textContent = "Downloads per " + per();
    $("n-visits").textContent = num.format(unique ? T.unique : T.visitors) + (unique ? " different visitors" : " visits") +
      " · " + num.format(T.views) + " page views";
    const S = data.series, best = S.reduce((a, d, i) => (d.downloads > (S[a] || {}).downloads ? i : a), 0);
    $("n-downloads").textContent = num.format(T.downloads) + (T.downloads === 1 ? " download" : " downloads") +
      (T.downloads && S[best] ? " · most on " + pointLabel(S[best].date, best) : "");
    sinceLine(); summary(); tiles(); visitsChart(); downloadsChart(); visitsTable(); lists(); byChannel(); syncSpace(); statsTrouble(); refusedBuilds();
    $("services").hidden = $("sync").hidden && $("refused").hidden;
    tipsPage(); notifyCard();
    $("updated").textContent = data.updated ? "Counts updated " + stamp.format(new Date(data.updated)) + "." : "";
    $("kept").textContent = keptFor();
  }

  document.querySelectorAll(".range button").forEach((b) => {
    b.addEventListener("click", () => setRange(Number(b.dataset.days)));
  });
  $("table-toggle").addEventListener("click", (e) => {
    const t = $("table-visits"), open = t.hidden;
    t.hidden = !open;
    e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
    e.currentTarget.textContent = open ? "Hide table" : "Show as table";
  });
  let resizeTimer = 0, lastW = window.innerWidth;
  window.addEventListener("resize", () => {
    if (window.innerWidth === lastW) { return; }
    lastW = window.innerWidth;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { if (data) { visitsChart(); downloadsChart(); } }, 120);
  });
  // The places, Statistics' views and the links between them (Home's
  // "Inbox ›") are links (#builds, #visitors...), so one opens in a new tab
  // as well; a plain click moves here, a step in the history like any other.
  document.addEventListener("click", (e) => {
    const a = e.target.closest ? e.target.closest("a[data-tab], a[data-section]") : null;
    if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) { return; }
    e.preventDefault();
    // The place one is in already: its beginning again - the inbox's list, the
    // whole log after one visitor or a group - as in any app.
    const to = a.dataset.section === "statistics" ? (STATS.indexOf(tab) >= 0 ? tab : lastStats) : a.dataset.tab;
    showMore(false);
    if (to === tab) {
      if (a.dataset.view) { return; }
      if (tab === "feedback" && window.AdminFeedback && !window.AdminFeedback.atList()) { window.AdminFeedback.home(); }
      else if (tab === "visitors" && (logVisitor || logFilter)) { navStep(); loadDay(logDay); }
      window.scrollTo(0, 0);
      return;
    }
    navStep();
    if (to === "feedback" && window.AdminFeedback) { window.AdminFeedback.list(a.dataset.view); }
    setTab(to);
    window.scrollTo(0, 0);
  });
  // A card's longer words in the page itself (settings sync, refused builds)
  // behind its "?" too.
  document.querySelectorAll("p.explain").forEach((p) => explain(p.closest(".card"), p));
  // Who is signed in, at the foot of the places.
  fetch("/admin/account", { credentials: "same-origin", cache: "no-store" })
    .then((r) => (r.ok ? r.json() : null))
    .then((a) => {
      if (!a) { return; }
      const me = a.me || {};
      const how = (me.passkeys || []).length ? "passkey" : me.password ? "password" : "";
      $("me").textContent = a.legacy ? "Signed in · the old password" : "Signed in" + (how ? " · " + how : "");
      if (me.name) { $("me").title = "Signed in as " + me.name + (me.user && me.user !== me.name ? " (" + me.user + ")" : ""); }
    })
    .catch(() => { /* "Signed in" stays */ });
  $("day-pick").addEventListener("change", (e) => loadDay(e.target.value));
  $("day-prev").addEventListener("click", () => loadDay(logDays[logDays.indexOf(logDay) + 1]));
  $("day-next").addEventListener("click", () => loadDay(logDays[logDays.indexOf(logDay) - 1]));
  $("visitor-back").addEventListener("click", () => { navStep(); loadDay(logDay); });
  $("filter-clear").addEventListener("click", () => back(() => {
    if (logFilter && logFilter.back === "analysis") { setTab("analysis"); window.scrollTo({ top: 0 }); return; }
    loadDay(logDay);
  }));
  $("analyse-this").addEventListener("click", () => {
    const f = logFilter;
    if (!f || !window.AdminAnalysis) { return; }
    window.AdminAnalysis.focus(FIND_DIMS[f.by], f.value);
    navStep();
    setTab("analysis");
    window.scrollTo({ top: 0 });
  });
  // A day, a week, a month or a year: the period with today in it when the
  // one shown holds today, else the one that begins where this one does.
  document.querySelectorAll("#spans button").forEach((b) => b.addEventListener("click", () => {
    if (b.dataset.span === logSpan) { return; }
    const now = new Date(), today = now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0") + "-" +
      String(now.getDate()).padStart(2, "0");
    const anchor = logDay && !(today >= logDay && today <= logEnd) ? logDay : today;
    navStep();
    logSpan = b.dataset.span;
    loadDay(anchor);
  }));
  $("updates-toggle").addEventListener("click", () => {
    const LT = window.LogTools;
    if (!LT) { return; }
    LT.setFlag("upd", LT.flag("upd") === false ? undefined : false);
    drawLog();
  });
  $("robots-toggle").addEventListener("click", () => {
    showRobots = !showRobots;
    try { localStorage.setItem("admin-robots", showRobots ? "1" : "0"); } catch (e) { /* this time only */ }
    drawLog();
  });
  // What analysis.js and logtools.js build on.
  // A red count beside a place - how many wait for you there - on the
  // side's row and the phone's: none hides it.
  function navCount(ids, n) {
    ids.forEach((id) => {
      const c = $(id);
      if (!c) { return; }
      c.hidden = !n;
      c.textContent = n > 99 ? "99+" : String(n || "");
    });
  }
  // The count on a phone's More: what waits in the places behind it - the
  // waiting list and the tips not yet seen - together.
  const homeParts = {};
  function homeCount(part, n) {
    homeParts[part] = n || 0;
    navCount(["more-count"], Object.values(homeParts).reduce((a, b) => a + b, 0));
  }
  // New tips: counted beside Tips until it is opened, then seen by the
  // service (every device's count goes with it).
  let tipsNew = 0;
  function tipsSaid(n) {
    tipsNew = n;
    if (tab === "tips" && n) { tipsSeen(); return; }
    navCount(["tip-count", "tip-count-more"], n);
    homeCount("tips", n);
  }
  function tipsSeen() {
    navCount(["tip-count", "tip-count-more"], 0);
    homeCount("tips", 0);
    if (!tipsNew) { return; }
    tipsNew = 0;
    fetch("/admin/tips-seen", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: "{}" }).then((r) => r.text()).catch(() => {});
  }
  window.AdminKit = {
    navCount: navCount, homeCount: homeCount, tipsSaid: tipsSaid,
    $: $, mk: mk, svg: svg, num: num, dayFmt: dayFmt, flag: flag, countryName: countryName, duration: duration,
    showTip: showTip, hideTip: hideTip, tipRow: tipRow, PAGE_NAMES: PAGE_NAMES, langNames: langNames,
    helpName: helpName, SECTIONS: SECTIONS, partOf: partOf, partName: partName, goName: goName, OPENED: OPENED, writeHash: writeHash, step: navStep, back: back, from: from, listCard: listCard, rankList: rankList,
    showFiltered: (by, value, label) => { navStep(); showFiltered(by, value, label); },
    showGroup: (label, keys, withRobots) => { navStep(); showGroup(label, keys, withRobots); },
    busy: busyHere, decoded: decoded,
    days: reach,
    spanText: () => periodWords(reach()), periodWords: periodWords, columnsChart: columnsChart, spark: spark,
    smallTable: smallTable, day: day, dateFmt: dateFmt, monthFmt: monthFmt, longMonth: longMonth,
    since: since, stars: stars, explain: explain, home: () => { if (tab === "home") { home(); } },
  };
  setRange(days);
  // The other scripts (defer) run after this one: the address is read once
  // they are in, so a reload on the Analysis tab finds it.
  window.addEventListener("DOMContentLoaded", readHash);
  // Back and Forward, and an address typed or pasted: the view of the entry,
  // scrolled to where it was left.
  window.addEventListener("popstate", () => {
    restoreY = (history.state && history.state.scroll) || 0;
    readHash();
  });

  // Pull down to reload, in the app on the iPhone's Home Screen. iOS gives
  // a Home Screen web app no pull-to-refresh of its own (Safari's belongs
  // to the browser), and closing the app was the only way to load what was
  // new. At the top of the page, a pull past the mark reloads it.
  (function pullToReload() {
    const standalone = window.navigator.standalone === true ||
      (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
    if (!standalone || !("ontouchstart" in window)) { return; }
    const MARK = 70;                   // px of travel, after the drag's damping
    const knob = document.createElement("div");
    knob.className = "ptr";
    knob.setAttribute("aria-hidden", "true");
    document.body.append(knob);
    let from = null, travel = 0;
    const reset = () => {
      knob.classList.remove("ready");
      knob.style.transform = "";
      knob.style.opacity = "";
    };
    document.addEventListener("touchstart", (e) => {
      from = window.scrollY <= 0 && e.touches.length === 1 ? e.touches[0].clientY : null;
      travel = 0;
    }, { passive: true });
    document.addEventListener("touchmove", (e) => {
      if (from === null) { return; }
      if (window.scrollY > 0) { from = null; reset(); return; }
      travel = Math.min(Math.max(0, e.touches[0].clientY - from) * 0.5, MARK + 24);
      knob.style.transform = `translate(-50%, ${travel - 44}px) rotate(${travel * 4}deg)`;
      knob.style.opacity = String(Math.min(1, travel / MARK));
      knob.classList.toggle("ready", travel >= MARK);
    }, { passive: true });
    document.addEventListener("touchend", () => {
      if (from === null) { return; }
      from = null;
      if (travel >= MARK) {
        knob.classList.add("spin");
        window.location.reload();
      } else {
        reset();
      }
    }, { passive: true });
  })();

})();
