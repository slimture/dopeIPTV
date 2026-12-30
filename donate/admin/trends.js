/* The admin page's Statistics > Trends: how the app's popularity moves
 * (/admin/trends, donate/trends.py). Only the counts kept for good are
 * drawn, so it reaches as far back as the counting does.
 *
 *   four numbers  downloads, visitors, apps in use and new copies, each
 *                 against the days before; the one picked is the big chart
 *   where from    each country, site, way in... with how it did before, by
 *                 most, by rising or by falling
 *   who stays     of the copies first started a month, how many were in use
 *                 the month after
 *
 * Nothing is drawn from before it was counted, a week or month still under
 * way is pale and says so, and a comparison names the days it is of. Shared
 * pieces come from admin.js (window.AdminKit); an external file for the CSP.
 */
(function () {
  "use strict";
  const K = window.AdminKit;
  if (!K) { return; }
  const { $, mk, num } = K;
  const MEASURES = [
    ["downloads", "Downloads", "s3", "Files fetched from the site, likely robots left out."],
    ["visitors", "Visitors", "s1", "Different visitors a week or month. One who came in two calendar months counts once in each."],
    ["apps", "Apps in use", "s1", "Different copies that asked for the newest version. A computer that moves between networks can count as several."],
    ["new", "New copies", "s3", "Copies started for the very first time, by the app's own word - from the version that says it."],
  ];
  const plain = (k) => k;
  const country = (k) => (k === "other" ? "Other countries" : k === "unknown" ? "Not known" : K.flag(k) + K.countryName(k));
  const language = (k) => { try { return k === "other" ? "Other languages" : K.langNames ? K.langNames.of(k) : k; } catch (e) { return k; } };
  // [list, its name, a row's name, what it is in a visit (admin.py FIND_BY), what is counted]
  const LISTS = [
    ["countries", "Visitors' countries", country, "country", "visitors a day, added up"],
    ["dl_countries", "Downloads' countries", country, "", "downloads"],
    ["app_countries", "Apps' countries", country, "", "copies a day, added up"],
    ["channels", "Ways in", plain, "channel", "visitors a day, added up"],
    ["refs", "Linking sites", (k) => (k === "other" ? "Other sites" : k), "ref", "visitors a day, added up"],
    ["sources", "Tagged links", plain, "source", "visitors a day, added up"],
    ["entries", "First page", (k) => K.PAGE_NAMES[k] || k, "", "visits"],
    ["langs", "Languages", language, "lang", "visitors a day, added up"],
    ["os", "Visitors' systems", plain, "", "visitors a day, added up"],
    ["downloads", "Downloads by system", plain, "", "downloads"],
    ["app_versions", "App versions", plain, "", "copies a day, added up"],
  ];
  const SORTS = [["most", "Most"], ["up", "Rising"], ["down", "Falling"]];
  const SHOWN = 15;
  let data = null, by = "", measure = "downloads", list = "countries", sort = "most", all = false, table = false, asked = 0;

  function toHash() {
    const p = new URLSearchParams();
    if (by) { p.set("by", by); }
    if (measure !== "downloads") { p.set("m", measure); }
    if (list !== "countries") { p.set("l", list); }
    if (sort !== "most") { p.set("s", sort); }
    const t = p.toString();
    return t ? "?" + t : "";
  }
  function fromHash(p) {
    const one = (k, allowed, other) => (allowed.indexOf(p.get(k)) >= 0 ? p.get(k) : other);
    by = one("by", ["week", "month"], "");
    measure = one("m", MEASURES.map((m) => m[0]), "downloads");
    list = one("l", LISTS.map((l) => l[0]), "countries");
    sort = one("s", SORTS.map((s) => s[0]), "most");
  }

  const on = (iso) => K.dateFmt.format(K.day(iso));
  const label = (iso) => (data.by === "month" ? K.longMonth.format(K.day(iso)) : "Week of " + on(iso));
  const tick = (iso) => (data.by === "month" ? K.monthFmt : K.dayFmt).format(K.day(iso));
  // What a number moved, in words and an arrow; from under ten a share says
  // nothing, so the number itself does.
  function moved(now, before) {
    const d = now - before;
    if (!d) { return { text: "no change", cls: "" }; }
    const sign = d > 0 ? "▲ " : "▼ ";
    return { text: sign + (before >= 10 ? Math.abs(Math.round(100 * d / before)) + "%" : num.format(Math.abs(d))), cls: d > 0 ? "up" : "down" };
  }
  function against(c) {
    return c.period ? "a day, against the " + c.days + " days before"
      : "last " + c.days + " days against the " + c.days + " before";
  }
  const LOOSER = "The robot check became stricter within these days: some of a fall can be robots no longer counted.";
  // The points from the first one counted.
  function counted(points) {
    const from = points.findIndex((p) => p[0] !== null);
    return from < 0 ? [] : points.map((p, i) => ({ v: p[0], whole: p[1], date: data.buckets[i] })).slice(from);
  }

  function segment(name, choices, now, pick) {
    const box = mk("div", "spans");
    box.setAttribute("role", "radiogroup");
    box.setAttribute("aria-label", name);
    choices.forEach(([k, text]) => {
      const b = mk("button", "", text);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", k === now ? "true" : "false");
      b.addEventListener("click", () => pick(k));
      box.append(b);
    });
    return box;
  }

  function numbers() {
    const grid = mk("div", "grid4 tr-kpis");
    MEASURES.forEach(([key, name, cls]) => {
      const M = data.measures[key], b = mk("button", "card tr-kpi");
      b.type = "button";
      b.setAttribute("aria-pressed", key === measure ? "true" : "false");
      b.append(mk("span", "label", name));
      const row = mk("span", "row");
      row.append(mk("span", "value", M.total === null ? "–" : num.format(M.total)));
      b.append(row);
      if (M.compare) {
        const m = moved(M.compare.now, M.compare.before);
        const chip = mk("span", "chip " + m.cls, (M.compare.rules ? "≈ " : "") + m.text);
        row.append(chip);
        b.append(mk("span", "note", against(M.compare)));
        if (M.compare.rules) { b.title = LOOSER; }
      } else {
        b.append(mk("span", "note", M.since ? "counted since " + on(M.since) + " - nothing to compare with yet" : "not counted yet"));
      }
      const whole = counted(M.points).filter((p) => p.whole).map((p) => p.v);
      b.append(K.spark(whole, cls));
      b.addEventListener("click", () => { measure = key; draw(); });
      grid.append(b);
    });
    return grid;
  }

  function chart() {
    const [key, name, , words] = MEASURES.find((m) => m[0] === measure);
    const M = data.measures[key], pts = counted(M.points);
    const c = mk("section", "card");
    const head = mk("div", "card-head"), title = mk("div");
    title.append(mk("h2", "", name + " per " + data.by));
    const whole = pts.filter((p) => p.whole);
    if (whole.length) {
      const last = whole[whole.length - 1], prev = whole[whole.length - 2];
      const best = whole.reduce((a, p) => (p.v > a.v ? p : a), whole[0]);
      let text = label(last.date) + ": " + num.format(last.v);
      if (prev) { text += " (" + moved(last.v, prev.v).text + " on the " + data.by + " before)"; }
      if (whole.length > 2 && best.v) { text += " · the most: " + num.format(best.v) + ", " + label(best.date).replace(/^W/, "w"); }
      title.append(mk("div", "head-nums", text));
    }
    head.append(title, segment("A point is a", [["week", "Week"], ["month", "Month"]], data.by, (k) => { by = k; load(); }));
    c.append(head);
    if (!pts.length) { c.append(mk("p", "empty", "Not counted yet.")); return c; }
    c.append(K.columnsChart(pts.map((p, i) => ({ v: p.v, tick: tick(p.date), partial: !p.whole,
      label: label(p.date) + (p.whole || i === pts.length - 1 ? "" : " (part of it)") })), name, name + " per " + data.by, key === "downloads" || key === "new" ? "s3" : "s1"));
    c.append(mk("p", "muted tr-words", words + (pts.some((p) => !p.whole) ? " Pale: a " + data.by + " not counted whole." : "")));
    if (key === "visitors" && data.since.robots && data.since.robots > data.first) {
      c.append(mk("p", "muted tr-words", "From " + on(data.since.robots) + " robots are told apart by stricter rules: the time before may hold some that were counted as visitors."));
    }
    const more = mk("button", "link", table ? "Hide table" : "All four as a table");
    more.type = "button";
    more.setAttribute("aria-expanded", table ? "true" : "false");
    more.addEventListener("click", () => { table = !table; draw(); });
    c.append(more);
    if (table) {
      c.append(K.smallTable([[data.by === "month" ? "Month" : "Week", ""]].concat(MEASURES.map((m) => [m[1], "num"])),
        data.buckets.map((iso, i) => [[label(iso), ""]].concat(MEASURES.map((m) => {
          const p = data.measures[m[0]].points[i];
          return p[0] === null ? ["–", "num", "Not counted yet"] : [num.format(p[0]) + (p[1] ? "" : " *"), "num", p[1] ? "" : "Not a whole " + data.by];
        }))).reverse()));
    }
    return c;
  }

  function where() {
    const [key, name, nameOf, find, what] = LISTS.find((l) => l[0] === list);
    const L = data.lists[key];
    const c = mk("section", "card");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "What rises and what falls"));
    if (L.compare) { head.append(segment("Order", SORTS, sort, (k) => { sort = k; all = false; draw(); })); }
    c.append(head);
    const chips = mk("div", "tr-lists");
    chips.setAttribute("role", "group");
    chips.setAttribute("aria-label", "What to look at");
    LISTS.forEach(([k, text]) => {
      const b = mk("button", "tr-chip", text);
      b.type = "button";
      b.setAttribute("aria-pressed", k === key ? "true" : "false");
      b.addEventListener("click", () => { list = k; all = false; draw(); });
      chips.append(b);
    });
    c.append(chips);
    const diff = (r) => r[2] - r[3];
    let rows = L.rows.slice();
    if (L.compare && sort === "up") { rows = rows.filter((r) => diff(r) > 0).sort((a, b) => diff(b) - diff(a)); }
    else if (L.compare && sort === "down") { rows = rows.filter((r) => diff(r) < 0).sort((a, b) => diff(a) - diff(b)); }
    else { rows.sort((a, b) => (a[0] === "other") - (b[0] === "other") || b[1] - a[1]); }
    const words = [name + ": " + what + (L.since ? ", counted since " + on(L.since) : "") + "."];
    if (L.compare) { words.push("The change: " + (L.compare.period ? "" : "the ") + against(L.compare) + "."); }
    else if (L.since) { words.push("Nothing to compare with yet: that takes two weeks of counting."); }
    if (L.compare && L.compare.rules) { words.push(LOOSER); }
    if (L.names > L.rows.length) { words.push("The " + L.rows.length + " largest of " + num.format(L.names) + "."); }
    c.append(mk("p", "muted tr-words", words.join(" ")));
    if (!rows.length) {
      c.append(mk("p", "empty", !L.since || !L.rows.length ? "Nothing yet." : sort === "up" ? "Nothing rises." : "Nothing falls."));
      return c;
    }
    const wrap = mk("div", "table-wrap"), t = mk("table", "tr-table"), hr = mk("tr");
    [["Name", ""], ["Over time", "tr-spark"], ["In the period", "num"], ["Share", "num tr-share"], ["Change", "num"]].forEach(([h, cl]) => {
      if (h !== "Change" || L.compare) { hr.append(mk("th", cl, h)); }
    });
    const thead = mk("thead"), tb = mk("tbody");
    thead.append(hr);
    // Only weeks and months counted whole, or a rise and a fall are the edges'.
    const start = L.since || "9", ok = data.buckets.map((iso, i) => iso >= start && data.measures.visitors.points[i][1]);
    rows.slice(0, all ? rows.length : SHOWN).forEach((r) => {
      const tr = mk("tr"), first = mk("td", "tr-name");
      if (find && r[0] !== "other") {
        const go = mk("button", "link", nameOf(r[0]));
        go.type = "button";
        go.title = "Show these visits";
        go.addEventListener("click", () => K.showFiltered(find, r[0], name + " · " + nameOf(r[0])));
        first.append(go);
      } else { first.textContent = nameOf(r[0]); }
      const line = mk("td", "tr-spark");
      line.append(K.spark(r[4].filter((v, i) => ok[i]), "s1"));
      tr.append(first, line, mk("td", "num", num.format(r[1])),
        mk("td", "num tr-share", L.all ? (100 * r[1] / L.all >= 1 ? Math.round(100 * r[1] / L.all) : r[1] ? "<1" : 0) + "%" : "–"));
      if (L.compare) {
        const m = moved(r[2], r[3]), td = mk("td", "num");
        td.append(mk("span", "chip " + m.cls, m.text));
        td.title = num.format(r[2]) + " now, " + num.format(r[3]) + " before";
        tr.append(td);
      }
      tb.append(tr);
    });
    t.append(thead, tb);
    wrap.append(t);
    c.append(wrap);
    if (rows.length > SHOWN) {
      const more = mk("button", "link more", all ? "Show the first " + SHOWN : "Show all " + num.format(rows.length));
      more.type = "button";
      more.addEventListener("click", () => { all = !all; draw(); });
      c.append(more);
    }
    return c;
  }

  function stay() {
    const c = mk("section", "card");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "How many keep the app"));
    c.append(head);
    if (!data.stay.length) {
      c.append(mk("p", "empty", data.since.copies ? "New copies are counted since " + on(data.since.copies) +
        ". The first whole answer comes when the month after a month's new copies has ended." : "Not counted yet."));
      return c;
    }
    c.append(mk("p", "muted tr-words", "Of the copies first started in a month: how many were in use the month after."));
    c.append(K.smallTable([["Started", ""], ["Copies", "num"], ["Still in use the month after", "num"]],
      data.stay.slice().reverse().map(([m, n, k]) => [[K.longMonth.format(K.day(m + "-15")), ""], [num.format(n), "num"],
        [num.format(k) + " · " + Math.round(100 * k / n) + "%", "num"]])));
    return c;
  }

  function draw() {
    if (!data) { return; }
    $("tr-main").replaceChildren(numbers(), chart(), where(), stay());
    K.writeHash();
  }
  function load() {
    const me = ++asked, days = K.days();
    if (!data) { $("tr-main").replaceChildren(mk("p", "muted", "Loading…")); }
    fetch("/admin/trends?days=" + days + (by ? "&by=" + by : ""), { credentials: "same-origin", cache: "no-store" })
      .then((r) => { if (!r.ok) { throw new Error("HTTP " + r.status); } return r.json(); })
      .then((d) => { if (me === asked) { data = d; draw(); } })
      .catch((e) => {
        if (me === asked) { $("tr-main").replaceChildren(mk("p", "error", "Could not load the trends (" + e.message + ").")); }
      });
  }
  window.AdminTrends = { show: load, toHash: toHash, fromHash: fromHash };
})();
