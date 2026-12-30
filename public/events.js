/* What visitors do on a page, for the site's own statistics: which
 * questions of the help they open, what they search it for, how far down
 * a page they get, what they fold out or choose on it, which install steps
 * they open, which language they switch to, which links they follow, and
 * that they opened a form - never what they write in it.
 *
 * Only that it happened and what - never who; no cookie, nothing kept in
 * the browser. Each thing is told once a page, through nav.js's iptvHit
 * (which sends nothing in an automated browser), and the server keeps only
 * what donate/stats_events.py lists. An EXTERNAL file for the site's CSP;
 * with it gone the pages work exactly the same.
 */
(function () {
  "use strict";
  if (typeof iptvHit !== "function") { return; }
  var told = {};
  function once(ev, what, n) {
    var key = ev + "|" + what;
    if (!what || told[key]) { return; }
    told[key] = true;
    iptvHit(ev, what, n);
  }

  // The page's parts: its sections with an id, and its headings with one
  // where they are in no such section. The front page's go by their id
  // alone, another page's after its name: "player:pv-beside".
  var page = document.documentElement.getAttribute("data-stats-page") || location.pathname;
  var slug = page.replace(/^\/|\/$/g, "").replace(/\//g, "-");
  slug = slug ? slug + ":" : "";
  var parts = [].slice.call(document.querySelectorAll("main section[id], main h2[id]")).filter(function (el) {
    return /^[a-z0-9-]+$/.test(el.id) && !(el.tagName === "H2" && el.closest("section[id]"));
  });
  // Whether a tip button opens the dialog here (nav.js's own condition).
  var tipDialog = !!(document.getElementById("tip-i18n") && window.fetch && window.Promise &&
                     typeof HTMLDialogElement === "function");
  function partOf(el) {
    var id = "";
    parts.forEach(function (p) {
      if (p.contains(el) || (p.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) { id = p.id; }
    });
    return slug + (id || "top");
  }

  document.addEventListener("click", function (e) {
    var t = e.target;
    if (!t || !t.closest) { return; }
    // A question opened by hand (the click comes before it opens).
    var sum = t.closest(".help-item > summary");
    if (sum && !sum.parentNode.open) { once("q", sum.parentNode.id); }
    // Something else folded out, and a page's own choice (its buttons that
    // stay pressed): which one, and nothing of what it holds.
    var fold = !sum && t.closest("main details > summary");
    if (fold && !fold.parentNode.open) { once("fold", partOf(fold)); }
    var btn = t.closest("main button[aria-pressed]");
    if (btn) {
      ["data-to", "data-dev", "data-for", "data-g"].some(function (k) {
        var v = btn.getAttribute(k);
        if (!v) { return false; }
        var what = k === "data-to" ? btn.getAttribute("data-set") : k.slice(5);
        once("pick", slug + what + "-" + v);
        return true;
      });
      return;
    }
    var a = t.closest("a[href]");
    if (!a) { return; }
    // The forms: that one was opened, never what is written in it.
    if (a.hasAttribute("data-feedback")) { once("open", "feedback"); return; }
    if (a.hasAttribute("data-review")) { once("open", "review"); return; }
    if (a.protocol === "mailto:") { once("open", "mail"); return; }
    if (a.closest(".langpick")) {
      var code = (/[?&]lang=([a-z]{2,3})/.exec(a.getAttribute("href") || "") || [])[1];
      if (code) { once("lang", (document.documentElement.lang || "") + ">" + code); }
      return;
    }
    if (a.matches("a.dlx-how[data-how]")) { once("how", a.getAttribute("data-how")); return; }
    // A way to give on the support page (the tip dialog, Stripe's page,
    // GitHub Sponsors): counted as support, not as a way out.
    // The dialog tells that it opened itself (nav.js): not told twice.
    if (tipDialog && a.hasAttribute("data-tip-dialog") &&
        !(e.ctrlKey || e.metaKey || e.shiftKey || e.altKey)) { return; }
    if (a.hasAttribute("data-support")) { once("support", a.getAttribute("data-support")); return; }
    if (/^https?:$/.test(a.protocol) && a.hostname && a.hostname !== location.hostname) {
      once("out", a.hostname.replace(/^www\./, ""));
      return;
    }
    // A link within the site: the page and the part it leads to, without
    // anything after a "?". A file is no page (downloads are counted apart).
    var to = a.pathname + a.hash;
    if (a.hostname === location.hostname && /^\/[a-z0-9\/-]*(#[a-z0-9-]+)?$/.test(to)) { once("go", to); }
  }, true);

  // The help's search: what was looked for and how much it found, once
  // typing has stopped for a moment.
  var box = document.getElementById("helpSearch");
  if (box) {
    var timer = 0;
    box.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        var q = box.value.replace(/\s+/g, " ").trim().toLowerCase();
        if (q.length < 3) { return; }
        once("s", q.slice(0, 40), document.querySelectorAll(".help-item:not([hidden])").length);
      }, 1500);
    });
  }

  // How far down a page: each part once its top has come up on the screen.
  // Told a few a second at most, whatever the scrolling, and what still
  // waits as the page is left.
  var waiting = [], ticking = 0;
  function tellNext() {
    ticking = 0;
    var id = waiting.shift();
    if (id) { once("sec", id); }
    if (waiting.length) { ticking = setTimeout(tellNext, 400); }
  }
  window.addEventListener("pagehide", function () {
    clearTimeout(ticking);
    waiting.splice(0).forEach(function (id) { once("sec", id); });
  });
  if (window.IntersectionObserver) {
    var seen = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (!en.isIntersecting) { return; }
        seen.unobserve(en.target);
        waiting.push(slug + en.target.id);
        if (!ticking) { ticking = setTimeout(tellNext, 0); }
      });
    }, { rootMargin: "0px 0px -35% 0px" });
    parts.forEach(function (el) { seen.observe(el); });
  }
})();
