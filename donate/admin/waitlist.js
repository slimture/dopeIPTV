/* The admin page's Waiting list tab: who asked to test the Apple app
 * (iPhone, iPad, Apple TV) or the Android one, a list each - /admin/waitlist in donate.py (waitlist.py).
 * How many in all, per device and invited; the list newest first, filtered
 * by device and by whether invited; the addresses picked marked invited (or
 * not), removed, copied - one per line, for TestFlight's "Add testers" - or
 * saved as a CSV file for TestFlight's import (testflightCsv: first name,
 * last name, e-mail; the names empty, the form asks for none). Nothing is
 * sent from here: no mail, no notice. An external file for the CSP.
 */
(function () {
  "use strict";
  const K = window.AdminKit;
  if (!K) { return; }
  const { $, mk, num } = K;
  const when = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  const day = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
  const APPS = { apple: ["iPhone, iPad & Apple TV", [["iphone", "iPhone"], ["ipad", "iPad"], ["appletv", "Apple TV"]]],
    android: ["Android", [["phone", "Phone"], ["tablet", "Tablet"], ["tv", "Android TV"]]] };
  const NAME = Object.fromEntries([...APPS.apple[1], ...APPS.android[1]]);
  let app = "apple";
  let res = null, loading = null, device = "", state = "", picked = new Set(), said = "";

  function post(path, body) {
    return fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) }).then((r) => r.json().then((j) => [r.ok, j]));
  }
  function shown() {
    return (res ? res.entries : []).filter((e) => (!device || e.devices.indexOf(device) >= 0) &&
      (!state || (state === "invited" ? !!e.invited : !e.invited)));
  }
  function tile(label, value, note) {
    const t = mk("div", "kpi");
    t.append(mk("div", "label", label), mk("div", "value", num.format(value)));
    if (note) { t.append(mk("div", "note", note)); }
    return t;
  }
  function seg(label, options, current, pick) {
    const box = mk("div", "wl-seg");
    box.setAttribute("role", "radiogroup");
    box.setAttribute("aria-label", label);
    options.forEach(([value, text]) => {
      const b = mk("button", "", text);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", value === current ? "true" : "false");
      b.addEventListener("click", () => pick(value));
      box.append(b);
    });
    return box;
  }
  // TestFlight's import: one tester a line - first name, last name, e-mail -
  // no header, every field quoted, CRLF. The domain in its ASCII form (the
  // URL parser's punycode). An address that begins with = + - would be read
  // as a formula by a spreadsheet the file is opened in: left out of the
  // file and said, never changed (Copy addresses still has it).
  function testflightCsv(list) {
    const quote = (v) => '"' + String(v).replace(/"/g, '""') + '"';
    const lines = [], left = [];
    list.forEach((e) => {
      const at = e.email.lastIndexOf("@");
      let mail = e.email;
      try { mail = e.email.slice(0, at + 1) + new URL("http://" + e.email.slice(at + 1)).hostname; } catch (_) { /* as kept */ }
      if (/^[=+\-@\t\r]/.test(mail)) { left.push(e.email); return; }
      lines.push([quote(""), quote(""), quote(mail)].join(","));
    });
    return { text: lines.length ? lines.join("\r\n") + "\r\n" : "", count: lines.length, left: left };
  }
  // Google Play's list of testers: one address a line, nothing else. An
  // address a spreadsheet would read as a formula is left out, as above.
  function playCsv(list) {
    const left = [], lines = [];
    list.forEach((e) => (/^[=+\-@\t\r]/.test(e.email) ? left : lines).push(e.email));
    return { text: lines.length ? lines.join("\r\n") + "\r\n" : "", count: lines.length, left: left };
  }
  function save(name, text) {
    const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
    const a = mk("a");
    a.href = url;
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function stamp(iso) {
    const d = new Date(iso);
    return isNaN(d) ? "" : when.format(d);
  }

  function row(e) {
    const r = mk("tr", picked.has(e.id) ? "on" : "");
    const pickCell = mk("td", "wl-pick");
    const box = mk("input");
    box.type = "checkbox";
    box.checked = picked.has(e.id);
    box.setAttribute("aria-label", "Pick " + e.email);
    box.addEventListener("change", () => {
      if (box.checked) { picked.add(e.id); } else { picked.delete(e.id); }
      r.classList.toggle("on", box.checked);
      drawBar();
    });
    pickCell.append(box);
    const devs = mk("td", "wl-devs");
    e.devices.forEach((d) => devs.append(mk("span", "chip", NAME[d] || d)));
    const inv = mk("td", "wl-inv");
    if (e.invited) { inv.append(mk("span", "chip up", "Invited " + day.format(new Date(e.invited)))); }
    else { inv.append(mk("span", "muted", "Waiting")); }
    r.append(pickCell, mk("td", "wl-mail", e.email), devs, mk("td", "wl-lang", e.lang),
      mk("td", "wl-when muted", stamp(e.at)), inv);
    return r;
  }

  function drawBar() {
    const bar = $("wl-bar");
    if (!bar) { return; }
    const list = shown();
    const n = list.filter((e) => picked.has(e.id)).length;
    const all = mk("button", "btn btn-small", n === list.length && n ? "Pick none" : "Pick all shown (" + num.format(list.length) + ")");
    all.type = "button";
    all.disabled = !list.length;
    all.addEventListener("click", () => {
      const every = n === list.length;
      list.forEach((e) => (every ? picked.delete(e.id) : picked.add(e.id)));
      draw();
    });
    const chosen = () => list.filter((e) => picked.has(e.id));
    const copy = mk("button", "btn btn-small", "Copy addresses");
    copy.type = "button";
    copy.disabled = !n;
    copy.addEventListener("click", () => {
      const text = chosen().map((e) => e.email).join("\n");
      const done = () => { said = "Copied " + num.format(n) + (n === 1 ? " address." : " addresses."); drawSaid(); };
      if (!navigator.clipboard) { window.prompt("The addresses:", text); return; }
      navigator.clipboard.writeText(text).then(done, () => window.prompt("The addresses:", text));
    });
    const play = app === "android";
    const csv = mk("button", "btn btn-small", play ? "Download CSV for Google Play" : "Download CSV for TestFlight");
    csv.type = "button";
    csv.disabled = !n;
    csv.title = play ? "One e-mail a line - for a tester list's Upload CSV file in Play Console"
      : "First name, last name, e-mail - for App Store Connect's Import testers";
    csv.addEventListener("click", () => {
      const got = (play ? playCsv : testflightCsv)(chosen());
      if (got.count) { save((play ? "google-play-testers-" : "testflight-testers-") + new Date().toISOString().slice(0, 10) + ".csv", got.text); }
      said = "Saved " + num.format(got.count) + (got.count === 1 ? " address" : " addresses") + (play ? " for Google Play." : " for TestFlight.") +
        (got.left.length ? " Left out, as a spreadsheet would read them as formulas - add them by hand: " +
          got.left.join(", ") + "." : "");
      drawSaid();
    });
    const mark = (invited) => {
      const b = mk("button", "btn btn-small", invited ? "Mark invited" : "Mark not invited");
      b.type = "button";
      b.disabled = !n;
      b.addEventListener("click", () => change("/admin/waitlist-mark", { app: app, ids: chosen().map((e) => e.id), invited: invited },
        (c) => (invited ? "Marked " : "Unmarked ") + num.format(c) + (c === 1 ? " address." : " addresses.")));
      return b;
    };
    const remove = mk("button", "btn btn-small danger", "Remove");
    remove.type = "button";
    remove.disabled = !n;
    remove.addEventListener("click", () => {
      if (!window.confirm("Remove " + num.format(n) + (n === 1 ? " address" : " addresses") +
        " from the waiting list? This cannot be undone.")) { return; }
      const ids = chosen().map((e) => e.id);
      change("/admin/waitlist-remove", { app: app, ids: ids }, (c) => {
        ids.forEach((i) => picked.delete(i));
        return "Removed " + num.format(c) + (c === 1 ? " address." : " addresses.");
      });
    });
    const count = mk("span", "muted wl-picked", n ? num.format(n) + " picked" : "None picked");
    bar.replaceChildren(all, count, copy, csv, mark(true), mark(false), remove);
  }
  function drawSaid() {
    const p = $("wl-said");
    if (p) { p.textContent = said; }
  }
  function change(path, body, words) {
    post(path, body).then(([ok, j]) => {
      said = ok ? words(j.changed || 0) : "Not changed: " + ((j && j.error) || "no answer") + ".";
      return load(true);
    }).catch(() => { said = "Not changed: the service did not answer."; drawSaid(); });
  }

  function draw() {
    const box = $("waitlist");
    if (!res) { return; }
    const T = res.totals, DEVICES = APPS[app][1];
    const kpis = mk("section", "kpis wl-kpis");
    kpis.setAttribute("aria-label", "The waiting list in numbers");
    kpis.append(tile("On the list", T.all), ...DEVICES.map(([k, n]) => tile(n, T[k] || 0)),
      tile("Invited", T.invited, T.all ? num.format(T.all - T.invited) + " waiting" : ""));
    const filters = mk("div", "wl-filters");
    filters.append(
      seg("App", Object.entries(APPS).map(([k, v]) => [k, v[0]]), app, (v) => {
        if (v === app) { return; }
        app = v; device = ""; picked = new Set(); said = ""; res = null;
        load(false);
      }),
      seg("Device", [["", "All devices"], ...DEVICES], device, (v) => { device = v; draw(); }),
      seg("Invited", [["", "Everyone"], ["waiting", "Waiting"], ["invited", "Invited"]], state, (v) => { state = v; draw(); }));
    const bar = mk("div", "wl-bar");
    bar.id = "wl-bar";
    const saidLine = mk("p", "muted wl-saidline");
    saidLine.id = "wl-said";
    saidLine.setAttribute("role", "status");
    saidLine.textContent = said;
    const list = shown();
    const card = mk("section", "card wl-card");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "Addresses"), mk("span", "muted", list.length === res.entries.length
      ? "the newest first" : num.format(list.length) + " of " + num.format(res.entries.length) + " shown, the newest first"));
    card.append(head);
    if (!list.length) {
      card.append(mk("p", "muted", res.entries.length ? "None matches these filters." : "Nobody has joined yet."));
    } else {
      const wrap = mk("div", "wl-scroll");
      const table = mk("table", "wl-table");
      const thead = mk("thead");
      const hr = mk("tr");
      ["", "Address", "Devices", "Language", "Joined", "Invited"].forEach((h) => {
        const th = mk("th", "", h);
        th.scope = "col";
        hr.append(th);
      });
      thead.append(hr);
      const tbody = mk("tbody");
      list.forEach((e) => tbody.append(row(e)));
      table.append(thead, tbody);
      wrap.append(table);
      card.append(wrap);
    }
    const store = app === "android" ? "Google Play" : "the App Store";
    const foot = mk("p", "muted wl-note",
      "Kept per address: the address, the devices, the page's language, when it was sent and the line agreed to - " +
      "no IP address, no name. An address leaves with its own link, or when removed here. Nothing is sent from this page: " +
      (app === "android" ? "add the addresses to the test's list of testers in Play Console, with Copy addresses or Download " +
      "CSV for Google Play - Google then has them -, send its opt-in link to who is on it, and mark them invited here after."
      : "TestFlight sends the invitation once an address is added there - Copy addresses for App Store Connect's " +
      "Add testers, or Download CSV for TestFlight for its Import testers (first name, last name, e-mail; no names " +
      "are kept, so they stay empty) - and Apple then has the address; mark it invited here after.") +
      (res.released ? " The app is in " + store + " since " + day.format(new Date(res.released + "T12:00:00")) +
        ": the whole list is deleted on " + day.format(new Date(res.deleted_on + "T12:00:00")) + "."
        : " Once the app is in " + store + ", the whole list is deleted 183 days later."));
    box.replaceChildren(kpis, filters, bar, saidLine, card, foot);
    drawBar();
  }
  function load(quiet) {
    if (loading) { return loading; }
    if (!res && !quiet) { $("waitlist").replaceChildren(mk("p", "muted", "Loading…")); }
    const asked = app;
    loading = fetch("/admin/waitlist?app=" + asked, { credentials: "same-origin", cache: "no-store" })
      .then((r) => r.json().then((j) => {
        if (!r.ok) { throw new Error(j.error || ("the service answered " + r.status)); }
        return j;
      }))
      .then((j) => {
        if (asked !== app) { return; }          // another app picked meanwhile
        res = j;
        // The red count beside Waiting list: who still waits for an invitation.
        if (K.navCount) { K.navCount(["wl-count", "wl-count-more"], j.waiting); if (K.homeCount) { K.homeCount("waitlist", j.waiting); } }
        const ids = new Set(j.entries.map((e) => e.id));
        picked = new Set([...picked].filter((i) => ids.has(i)));
        draw();
      })
      .catch((e) => {
        if (!res) { $("waitlist").replaceChildren(mk("p", "error", "Could not load the waiting list: " + e.message)); }
        else { said = "Could not load the waiting list again: " + e.message; drawSaid(); }
      })
      .then(() => { loading = null; if (asked !== app) { return load(false); } });
    return loading;
  }
  window.AdminWaitlist = { show: () => load(false) };
})();
