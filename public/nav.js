/* Counting visits, for the site's own statistics (donate/stats_collect.py):
 * the page tells /hit once it is shown in a browser, how long it was looked
 * at when it is left, and when the tip dialog opens or a tip goes
 * through. No cookie, no id, nothing kept in the browser; the server counts.
 * Robots that fetch pages without running them never send it, which is
 * what makes the numbers honest. Nothing here can get in the page's way.
 *
 * Two yes-or-no facts help tell people from the robots that do run pages:
 * whether the visitor moved the pointer, touched, scrolled or typed (once a
 * page, only that it happened - never where, what or how), and whether the
 * browser says it runs without a screen (headless Chrome names itself in
 * its brands). stats_collect.py judges the visit from them.
 */
/* Chromium (Chrome, Edge, Opera, Brave) redoes the blur behind the sticky
 * header on every frame of a scroll, and the sections rising into view and
 * moving layers clipped to rounded corners cost it too; Safari and Firefox
 * do all of it cheaply. On Chromium the header is near-opaque instead, the
 * sections are simply there and the support band is not clipped (style.css,
 * app.js). userAgentData and window.chrome are Chromium's alone; Brave can
 * hide the first, so both are asked. */
var IPTV_CR = !!(navigator.userAgentData || window.chrome || navigator.brave);
if (IPTV_CR) { document.documentElement.classList.add("cr"); }
/* A phone or tablet (app.js says how it is told): dopeIPTV is a computer's
 * app, so the header's Download button stays off on every page, not only
 * the front page (style.css, .handheld .bar .btn). */
(function () {
  var ua = navigator.userAgent || "";
  if (/iPhone|iPad|iPod|Android|Mobile/i.test(ua) ||
      (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) {
    document.documentElement.classList.add("handheld");
  }
})();
/* The header's menus (the menu and the language picker): the page behind
 * toned down while one is open on a narrow screen (style.css), and a link
 * followed in one closes it - a link to this same page's section left it
 * open; a click beside it and Escape close it below. On a
 * phone the menu's "Send the link to your computer" opens the phone's own
 * sharing (Messages, Mail, AirDrop to a Mac), or copies the link; with
 * neither it goes to the download section, which says what to do. */
(function () {
  var menus = document.querySelectorAll('header.bar details[name="hdrmenu"]');
  if (!menus.length) { return; }
  var each = function (fn) { Array.prototype.forEach.call(menus, fn); };
  var scrim = document.createElement("div");
  scrim.className = "menu-scrim";
  scrim.hidden = true;
  document.body.appendChild(scrim);
  function closeAll() { each(function (d) { d.open = false; }); }
  function sync() {
    scrim.hidden = !Array.prototype.some.call(menus, function (d) { return d.open; });
  }
  each(function (d) {
    d.addEventListener("toggle", sync);
    d.addEventListener("click", function (e) {
      var a = e.target.closest ? e.target.closest("a") : null;
      if (a && !a.hasAttribute("data-send-link")) { setTimeout(closeAll, 0); }
    });
  });
  var send = document.querySelector("a[data-send-link]");
  if (!send) { return; }
  send.addEventListener("click", function (e) {
    var url = location.origin + "/";
    if (navigator.share) {
      e.preventDefault();
      closeAll();
      navigator.share({ title: "dopeIPTV", url: url }).catch(function () { /* closed */ });
    } else if (navigator.clipboard && window.isSecureContext) {
      e.preventDefault();
      var words = send.querySelector(".mi-t");
      navigator.clipboard.writeText(url).then(function () {
        var was = words.textContent;
        words.textContent = send.getAttribute("data-copied") || was;
        setTimeout(function () { words.textContent = was; closeAll(); }, 1600);
      }, function () { location.href = send.href; });
    } else {
      closeAll();
    }
  });
})();

var iptvHit = (function () {
  "use strict";
  var since = 0, started = false, acted = false;
  var INPUT = ["pointermove", "pointerdown", "touchstart", "wheel", "keydown"];
  function send(q) {
    try {
      // The page as counted: its path, or what it says it is - the page
      // for an address that is none says /404/, never what was typed.
      var page = document.documentElement.getAttribute("data-stats-page") || location.pathname;
      var url = "/hit?p=" + encodeURIComponent(page) + "&" + q;
      if (navigator.sendBeacon && navigator.sendBeacon(url)) { return; }
      if (window.fetch) { fetch(url, { method: "POST", keepalive: true, credentials: "same-origin" }); }
    } catch (e) { /* counting never gets in the way */ }
  }
  function shown() {
    started = true;
    since = Date.now();
    var src = (/[?&](?:ref|utm_source|source)=([^&#]*)/.exec(location.search) || [])[1] || "";
    // The page that linked here without its query or fragment: those can
    // carry a search, a session or a click id, and are never needed.
    var ref = (document.referrer || "").split(/[?#]/)[0];
    send("ev=view&r=" + encodeURIComponent(ref) +
         "&s=" + encodeURIComponent(decodeURIComponent(src).slice(0, 40)) +
         "&l=" + encodeURIComponent(document.documentElement.lang || "") +
         "&bl=" + encodeURIComponent(navigator.language || "") +
         "&w=" + (screen.width || 0) + "&h=" + (screen.height || 0) +
         (headless() ? "&hl=1" : ""));
    // Counted: ?ref= leaves the address, so a link shared or bookmarked from
    // here does not count as one from the app or GitHub again.
    if (src && history.replaceState) {
      try {
        var q = location.search.replace(/([?&])(?:ref|utm_source|source)=[^&#]*&?/g, "$1").replace(/[?&]$/, "");
        history.replaceState(history.state, "", location.pathname + q + location.hash);
      } catch (e) { /* the address keeps it; harmless */ }
    }
  }
  function headless() {
    try {
      var b = navigator.userAgentData && navigator.userAgentData.brands;
      return !!b && b.some(function (x) { return /headless/i.test(x.brand || ""); });
    } catch (e) { return false; }
  }
  // Scroll is not among them: a link to #download scrolls the page by itself.
  // isTrusted: an event a script made up is no sign of anyone. A pointer
  // move only counts once the pointer has really gone somewhere - Chromium
  // sends one at a standstill when the page lays out, robots without a
  // mouse included (theirs at 0,0).
  var px = null, py = null;
  function act(e) {
    if (acted || !started || (e && e.isTrusted === false)) { return; }
    if (e && e.type === "pointermove" && (px === null || (e.clientX === px && e.clientY === py))) {
      px = e.clientX; py = e.clientY;
      return;
    }
    acted = true;
    INPUT.forEach(function (t) { document.removeEventListener(t, act, true); });
    send("ev=act");
  }
  function left() {
    if (!since) { return; }
    var secs = Math.round((Date.now() - since) / 1000);
    since = 0;
    if (secs > 0) { send("ev=leave&t=" + secs); }
  }
  try {
    if (navigator.webdriver) { return function () {}; }    // automated browsers say so
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "hidden") { left(); }
      else if (started && !since) { since = Date.now(); }
    });
    window.addEventListener("pagehide", left);
    INPUT.forEach(function (t) { document.addEventListener(t, act, { capture: true, passive: true }); });
    if (document.prerendering) {
      document.addEventListener("prerenderingchange", shown, { once: true });
    } else {
      shown();
    }
  } catch (e) { /* as above */ }
  // iptvHit(event[, what[, number]]): events.js tells what visitors do on
  // the page with it (donate/stats_events.py lists what is kept).
  return function (ev, x, n) {
    send("ev=" + encodeURIComponent(ev) +
         (x ? "&x=" + encodeURIComponent(String(x).slice(0, 80)) : "") +
         (n !== undefined ? "&n=" + encodeURIComponent(n) : ""));
  };
})();

/* Header disclosures: close them when you click away or press Escape.
 *
 * Everything the header does works without this file - <details> is a native
 * disclosure and the items are plain links. This only adds the dismissal a
 * menu is expected to have, so losing it costs politeness, not navigation.
 *
 * An EXTERNAL file, like help.js: the site's CSP is `script-src 'self'` with
 * no 'unsafe-inline' (the site's CSP), and an inline block would be
 * blocked without a word.
 */
(function () {
  var menus = [].slice.call(document.querySelectorAll("header.bar details"));
  if (!menus.length) { return; }

  function shut(except) {
    menus.forEach(function (d) {
      if (d !== except && d.open) { d.open = false; }
    });
  }

  document.addEventListener("click", function (e) {
    var inside = null;
    menus.forEach(function (d) { if (d.contains(e.target)) { inside = d; } });
    // Older browsers ignore the `name` attribute that makes the disclosures
    // an exclusive pair, so close the others here too.
    shut(inside);
  });

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") { return; }
    menus.forEach(function (d) {
      if (!d.open) { return; }
      // The keyboard goes back to the button: closed around what it stood
      // on, the menu left it nowhere, at the top of the page.
      if (d.contains(document.activeElement)) { d.querySelector("summary").focus(); }
      d.open = false;
    });
  });

  // Tab past the last row closes the menu, as a click beside it does - the
  // page behind is veiled, and the keyboard went on under the veil.
  menus.forEach(function (d) {
    d.addEventListener("focusout", function (e) {
      if (d.open && e.relatedTarget && !d.contains(e.relatedTarget)) { d.open = false; }
    });
  });
})();

/* Around the tip dialog (the next part): a tip for the app is given in the
 * dialog on the tip page (/support/) and nothing is given for it. What is
 * here:
 * - links from elsewhere: the tip dialog's old link (apps up to 1.6.4,
 *   older release notes) opens the tip dialog, the app's heart
 *   (#support) shows the band on the front page, an invitation; with the
 *   dialog off both land on /support/;
 * - back from a tip's Payment Link (/support/?paid=<Checkout Session id>):
 *   a thank-you, nothing more;
 * - the owner's note: new tips at the foot of the site's pages, in the
 *   browser that has opened /admin/.
 */
(function () {
  "use strict";
  var CALM = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  var HEART = "M12 21s-7.5-4.6-9.6-9.2C.9 8.4 3 4.5 6.9 4.5c2.1 0 3.6 1.1 5.1 3 1.5-1.9 3-3 5.1-3 3.9 0 6 3.9 4.5 7.3C19.5 16.4 12 21 12 21z";
  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text) { n.textContent = text; }
    return n;
  }
  function heart(cls) {
    var NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", cls);
    svg.setAttribute("aria-hidden", "true");
    var path = document.createElementNS(NS, "path");
    path.setAttribute("d", HEART);
    svg.append(path);
    return svg;
  }
  function thump(node) {
    if (!node || !node.animate) { return; }
    if (CALM) {                     // less motion: it glows instead of beating
      node.animate([{ opacity: 1 }, { opacity: 0.45 }, { opacity: 1 }], { duration: 620, easing: "ease-in-out" });
      return;
    }
    node.animate([1, 1.7, 0.85, 1.25, 1].map(function (v) { return { transform: "scale(" + v + ")" }; }),
      { duration: 620, easing: "ease-out" });
  }

  // -- where a link from elsewhere lands ----------------------------------------
  // The tip dialog takes its old link itself (the next part); without it -
  // the dialog off, or a browser without <dialog> - the support page has the
  // tip.
  var DIALOG = !!(document.getElementById("tip-i18n") && window.fetch && window.Promise &&
                  typeof HTMLDialogElement === "function");
  var path = window.location.pathname, onSupport = /^\/support\//.test(path);
  if (!DIALOG && window.location.hash === "#donate") {
    window.location.replace("/support/" + window.location.search);
    return;
  }
  // What an older page kept in this browser - a supporter key, gone since
  // 1.6.11 - is not kept any longer.
  try { localStorage.removeItem("dn-supporter-key"); } catch (e) { /* this browser keeps nothing */ }
  if (window.location.hash === "#support") {
    // The app's heart: the band, not a payment. The visitor reads why first.
    // A front page without it (no way to pay is set up yet) leaves that to
    // the support page.
    var band0 = document.getElementById("support");
    if (!band0 && !onSupport) {
      window.location.replace("/support/" + window.location.search);
      return;
    }
    if (band0) {
      requestAnimationFrame(function () {
        band0.scrollIntoView({ behavior: CALM ? "auto" : "smooth", block: "center" });
        var btn = band0.querySelector(".supband-btn");
        if (btn && !CALM) {
          setTimeout(function () { btn.classList.add("invite"); }, 500);
          setTimeout(function () { btn.classList.remove("invite"); }, 3100);
        }
      });
    }
  }

  // The band on the front page beats and drifts only while it is in view.
  var band = document.querySelector(".supband");
  if (band && "IntersectionObserver" in window) {
    new IntersectionObserver(function (seen) {
      seen.forEach(function (s) { band.classList.toggle("is-live", s.isIntersecting); });
    }, { threshold: 0.2 }).observe(band);
  }
  // A heart pressed beats once on its way to the support page (one that
  // opens the tip dialog beats there).
  document.addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a.navsupport, a.navheart, a.supband-btn") : null;
    if (a && !(DIALOG && a.hasAttribute("data-tip-dialog"))) { thump(a.querySelector("svg") || a); }
  });

  // -- the thank-you after paying ----------------------------------------------
  // Back from a tip's Payment Link: a thank-you, and nothing is given for it.
  var box = document.getElementById("support-thanks");
  if (box && /[?&]paid=cs_(?:live|test)_[A-Za-z0-9]{8,200}(?:&|$)/.test(window.location.search)) {
    box.append(mk("h2", "support-thanks-h", box.dataset.thanks));
    box.hidden = false;
    try {     // the session's id is not for the history or a shared link
      history.replaceState(null, "", path + window.location.search.replace(/([?&])paid=[^&]*/, "$1")
        .replace(/[?&]+$/, "").replace(/\?&+/, "?") + window.location.hash);
    } catch (e) { /* the address stays; harmless */ }
    requestAnimationFrame(function () { box.scrollIntoView({ block: "start" }); });
  }

  // -- the owner's note --------------------------------------------------------
  // In a browser that has opened /admin/ (which leaves iptv_admin_hint, no
  // secret), new tips and monthly support show at the foot of the site's
  // pages: a heart, how much, a link to the statistics. Dismissed - or the
  // admin page opened - they are seen and do not come back. /admin/news
  // answers only the signed-in admin; every other visitor's page asks
  // nothing. In English, as the admin page is. The hint is taken away before
  // Stripe.js is loaded (loadStripe), so Stripe never reads it.
  (function ownerNote() {
    if (!window.fetch || !/(?:^|;\s*)iptv_admin_hint=1(?:;|$)/.test(document.cookie)) { return; }
    var KEY = "dn-admin-seen", note = null, timer = 0;
    function seen() { try { return +localStorage.getItem(KEY) || 0; } catch (e) { return 0; } }
    function mark(t) { try { localStorage.setItem(KEY, String(t)); } catch (e) { /* none */ } }
    // Stripe's currencies without hundredths, as the tip dialog has them: a
    // browser writes others (HUF, IDR) without them too, Stripe counts them.
    var ZERO_DECIMAL = /^(bif|clp|djf|gnf|jpy|kmf|krw|mga|pyg|rwf|ugx|vnd|vuv|xaf|xof|xpf)$/;
    function money(minor, c) {
      var major = ZERO_DECIMAL.test(String(c).toLowerCase()) ? minor : minor / 100;
      try {
        return new Intl.NumberFormat(undefined, { style: "currency", currency: c }).format(major);
      } catch (e) { return major + " " + c; }
    }
    function ago(t) {
      var s = Math.max(0, Date.now() / 1000 - t), rt;
      try { rt = new Intl.RelativeTimeFormat("en", { numeric: "auto" }); } catch (e) { return ""; }
      if (s < 3600) { return rt.format(-Math.max(1, Math.round(s / 60)), "minute"); }
      if (s < 86400) { return rt.format(-Math.round(s / 3600), "hour"); }
      return rt.format(-Math.round(s / 86400), "day");
    }
    function away(rows) {
      mark(Math.max.apply(null, rows.map(function (r) { return r.t; })));
      if (!note) { return; }
      var n = note; note = null;
      n.classList.add("is-leaving");
      setTimeout(function () { n.remove(); }, 260);
    }
    function render(rows) {
      if (note) { note.remove(); }
      note = mk("aside", "owner-note");
      note.setAttribute("role", "status");
      var mark1 = heart("owner-heart"), body = mk("div", "owner-body");
      body.append(mk("strong", "", rows.length === 1 ? "New support" : rows.length + " new tips and payments"));
      var ul = mk("ul", "owner-list");
      rows.slice(0, 3).forEach(function (r) {
        var li = mk("li");
        li.append(mk("b", "", money(r.amount, r.currency)),
                  document.createTextNode([r.how, ago(r.t), r.who].filter(Boolean).map(function (x) { return " · " + x; }).join("")));
        ul.append(li);
      });
      if (rows.length > 3) { ul.append(mk("li", "owner-more", "and " + (rows.length - 3) + " more")); }
      var link = mk("a", "owner-link", "Open statistics");
      link.href = "/admin/#payments";
      link.addEventListener("click", function () { away(rows); });
      body.append(ul, link);
      var shut = mk("button", "owner-close", "×");
      shut.type = "button";
      shut.setAttribute("aria-label", "Dismiss");
      shut.addEventListener("click", function () { away(rows); });
      note.append(mark1, body, shut);
      document.body.append(note);
      setTimeout(function () { thump(mark1); }, 380);
    }
    function check() {
      if (document.hidden) { return; }
      fetch("/admin/news", { credentials: "same-origin", cache: "no-store" })
        .then(function (r) {
          if (r.status === 204) { clearInterval(timer); return null; }     // signed out: stop asking
          return r.ok ? r.json() : null;
        })
        .then(function (j) {
          if (!j || !j.list) { return; }
          var since = seen();
          if (!since) { since = Date.now() / 1000 - 3 * 86400; mark(since); }    // a first look: the last three days
          var fresh = j.list.filter(function (r) { return r.t > since; });
          if (fresh.length) { render(fresh); } else if (note) { note.remove(); note = null; }
        })
        .catch(function () { /* the note is not worth a word */ });
    }
    check();
    timer = setInterval(check, 120000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { check(); } });
  })();
})();
/* The visitor's currency, from where the device says it is: its time zone
 * first (a place, where the language is only a preference), then the
 * regions of its languages, then the part of the world its time zone is in,
 * then the page's language. Nothing is asked of anyone: the tip dialog picks
 * its currency with it, and the support page shows monthly support's price
 * in it (the one Stripe charges is the one of where the visitor is).
 * guess(offered, lang, exact): a currency code offered(code) accepts, or
 * "". *exact*: only the country's own - not the euro or the dollar for a
 * part of the world, nor the page's language - as Stripe charges a price in
 * the visitor's currency only where it has that currency, else its own. */
var iptvCurrency = (function () {
  "use strict";
  var EURO = " AT BE BG CY DE EE ES FI FR GR HR IE IT LT LU LV MT NL PT SI SK AD MC SM VA ME XK AX EU ";
  var BY_COUNTRY = { SE: "sek", NO: "nok", SJ: "nok", DK: "dkk", FO: "dkk", GL: "dkk",
    GB: "gbp", IM: "gbp", JE: "gbp", GG: "gbp", CH: "chf", LI: "chf", PL: "pln", CZ: "czk",
    HU: "huf", RO: "ron", US: "usd", PR: "usd", AU: "aud", CA: "cad", NZ: "nzd", JP: "jpy",
    KR: "krw", BR: "brl", MX: "mxn", IL: "ils", CN: "cny", HK: "hkd", MO: "hkd", TW: "twd",
    SG: "sgd", IN: "inr", ID: "idr", TH: "thb", VN: "vnd", PH: "php", MY: "myr", PK: "pkr",
    AE: "aed", SA: "sar", EG: "egp", TR: "try", UA: "uah", RS: "rsd", ZA: "zar", KE: "kes",
    TZ: "tzs", CO: "cop", CL: "clp" };
  var BY_ZONE = { "Europe/Stockholm": "SE", "Europe/Oslo": "NO", "Arctic/Longyearbyen": "NO",
    "Europe/Copenhagen": "DK", "Atlantic/Faroe": "FO", "America/Nuuk": "GL", "America/Godthab": "GL",
    "Europe/London": "GB", "Europe/Belfast": "GB", "Europe/Isle_of_Man": "GB", "Europe/Jersey": "GB",
    "Europe/Guernsey": "GB", "Europe/Zurich": "CH", "Europe/Vaduz": "CH", "Europe/Warsaw": "PL",
    "Europe/Prague": "CZ", "Europe/Budapest": "HU", "Europe/Bucharest": "RO", "Asia/Tokyo": "JP",
    "Asia/Seoul": "KR", "Pacific/Auckland": "NZ", "Asia/Jerusalem": "IL", "Asia/Tel_Aviv": "IL",
    "Pacific/Honolulu": "US", "America/Puerto_Rico": "PR",
    "Asia/Shanghai": "CN", "Asia/Chongqing": "CN", "Asia/Harbin": "CN", "Asia/Urumqi": "CN",
    "Asia/Hong_Kong": "HK", "Asia/Macau": "MO", "Asia/Taipei": "TW", "Asia/Singapore": "SG",
    "Asia/Kolkata": "IN", "Asia/Calcutta": "IN", "Asia/Jakarta": "ID", "Asia/Makassar": "ID",
    "Asia/Jayapura": "ID", "Asia/Pontianak": "ID", "Asia/Bangkok": "TH", "Asia/Ho_Chi_Minh": "VN",
    "Asia/Saigon": "VN", "Asia/Manila": "PH", "Asia/Kuala_Lumpur": "MY", "Asia/Kuching": "MY",
    "Asia/Karachi": "PK", "Asia/Dubai": "AE", "Asia/Riyadh": "SA", "Africa/Cairo": "EG",
    "Europe/Istanbul": "TR", "Asia/Istanbul": "TR", "Europe/Kyiv": "UA", "Europe/Kiev": "UA",
    "Europe/Uzhgorod": "UA", "Europe/Zaporozhye": "UA", "Europe/Belgrade": "RS",
    "Africa/Johannesburg": "ZA", "Africa/Nairobi": "KE", "Africa/Dar_es_Salaam": "TZ",
    "America/Bogota": "CO", "America/Santiago": "CL", "America/Punta_Arenas": "CL", "Pacific/Easter": "CL" };
  var ZONE_RX = [
    [/^Europe\/(Berlin|Paris|Madrid|Rome|Amsterdam|Brussels|Vienna|Dublin|Lisbon|Athens|Luxembourg|Helsinki|Tallinn|Riga|Vilnius|Bratislava|Ljubljana|Zagreb|Malta|Monaco|San_Marino|Vatican|Andorra|Sofia|Mariehamn|Busingen|Podgorica|Nicosia)$|^Asia\/(Nicosia|Famagusta)$|^Atlantic\/(Canary|Madeira|Azores)$|^Africa\/Ceuta$/, "EU"],
    [/^Australia\//, "AU"],
    [/^America\/(Toronto|Vancouver|Edmonton|Winnipeg|Halifax|St_Johns|Regina|Montreal|Moncton|Whitehorse|Yellowknife|Iqaluit|Glace_Bay|Goose_Bay|Swift_Current|Dawson_Creek|Fort_Nelson|Creston|Inuvik|Thunder_Bay|Rankin_Inlet|Cambridge_Bay|Atikokan)$/, "CA"],
    [/^America\/(Sao_Paulo|Bahia|Fortaleza|Recife|Belem|Manaus|Cuiaba|Campo_Grande|Porto_Velho|Boa_Vista|Rio_Branco|Maceio|Araguaina|Santarem|Noronha|Eirunepe)$/, "BR"],
    [/^America\/(Mexico_City|Monterrey|Merida|Cancun|Chihuahua|Hermosillo|Mazatlan|Tijuana|Matamoros|Ojinaga|Bahia_Banderas|Ciudad_Juarez)$/, "MX"],
    [/^America\/(New_York|Chicago|Denver|Los_Angeles|Phoenix|Anchorage|Detroit|Boise|Juneau|Sitka|Nome|Adak|Metlakatla|Yakutat|Menominee|Indiana\/.+|Kentucky\/.+|North_Dakota\/.+)$|^US\//, "US"]];
  var BY_LANG = { sv: "SE", ja: "JP", ko: "KR", pl: "PL", he: "IL", zh: "CN", hi: "IN", ur: "PK",
    id: "ID", th: "TH", vi: "VN", tr: "TR", uk: "UA", sr: "RS", sw: "KE" };
  function guess(offered, lang, exact) {
    function currencyOf(country) {
      country = (country || "").toUpperCase();
      var c = BY_COUNTRY[country] || (country && EURO.indexOf(" " + country + " ") >= 0 ? "eur" : "");
      return c && offered(c) ? c : "";
    }
    var tz = "";
    try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { /* none */ }
    var country = BY_ZONE[tz] || "";
    ZONE_RX.forEach(function (z) { if (!country && z[0].test(tz)) { country = z[1]; } });
    var got = currencyOf(country);
    (navigator.languages || [navigator.language || ""]).forEach(function (l) {
      var m = /^[a-z]{2,3}[-_]([A-Za-z]{2})\b/.exec(l || "");
      if (!got && m) { got = currencyOf(m[1]); }
    });
    if (exact) { return got; }
    if (!got && /^(Europe|Africa|Atlantic)\//.test(tz) && offered("eur")) { got = "eur"; }
    if (!got && /^(America|Asia|Pacific|Indian)\//.test(tz) && offered("usd")) { got = "usd"; }
    return got || currencyOf(BY_LANG[(lang || "").split("-")[0]]) || "";
  }
  return { guess: guess };
})();

/* Monthly support's price on the support page in the visitor's currency:
 * SUPPORT_MONTHLY_PRICES (render.jq) are the amounts its Stripe price has in
 * each currency, and Stripe's own page charges the one of where the visitor
 * is - so the same guess picks it here, and a currency the price does not
 * have is its own (data-base), as at Stripe. Without this file the page
 * says the price as SUPPORT_MONTHLY_PRICE has it. */
(function () {
  "use strict";
  var el = document.querySelector(".sway-price[data-prices]");
  if (!el) { return; }
  var prices = {};
  try { prices = JSON.parse(el.getAttribute("data-prices") || "{}") || {}; } catch (e) { return; }
  var lang = (el.closest("[lang]") || document.documentElement).getAttribute("lang") || "en";
  var c = iptvCurrency.guess(function (code) { return !!prices[code]; }, lang, true);
  if (!c) { c = el.getAttribute("data-base") || ""; }
  var amount = parseFloat(prices[c]);
  if (!c || !isFinite(amount)) { return; }
  try {
    el.textContent = new Intl.NumberFormat(lang, { style: "currency", currency: c.toUpperCase(),
      minimumFractionDigits: amount % 1 ? 2 : 0, maximumFractionDigits: amount % 1 ? 2 : 0 }).format(amount);
  } catch (e) { /* the page's own words stay */ }
})();
/* A legal page's contents (templates/legal.html): folded up on a phone - it
 * is open in the page, for a browser without this file -, and on a
 * computer, where it stays beside the text, the part being read is marked. */
(function () {
  "use strict";
  var box = document.querySelector(".legal-tocbox");
  if (!box) { return; }
  var narrow = window.matchMedia && window.matchMedia("(max-width: 1000px)");
  if (narrow && narrow.matches) { box.open = false; }
  box.addEventListener("click", function (e) {
    if (e.target.closest("a") && narrow && narrow.matches) { box.open = false; }
  });
  // On a phone one bar, not two: the contents move into the tabs' bar, a
  // button at its end (style.css); back beside the text on a wider window.
  var side = box.parentNode, bar = document.querySelector(".legal-tabbar .wrap");
  var phone = window.matchMedia && window.matchMedia("(max-width: 760px)");
  function place() {
    var there = phone.matches && bar ? bar : side;
    if (box.parentNode === there) { return; }
    there.appendChild(box);
    side.classList.toggle("is-moved", there === bar);
    box.open = !narrow.matches;
  }
  if (phone && bar) {
    place();
    if (phone.addEventListener) { phone.addEventListener("change", place); } else { phone.addListener(place); }
  }
  // A tap outside the open list on a narrow window folds it.
  document.addEventListener("click", function (e) {
    if (box.open && narrow && narrow.matches && !box.contains(e.target)) { box.open = false; }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && box.open && narrow && narrow.matches) { box.open = false; }
  });
  // On a tablet the folded contents is a bar that stays under the tabs: it
  // says the part you are in (style.css); on a phone a button in their bar.
  var summary = box.querySelector("summary"), now = null, said = "";
  if (summary) {
    var label = document.createElement("span");
    label.className = "legal-toc-label";
    label.textContent = summary.textContent;
    now = document.createElement("span");
    now.className = "legal-now";
    summary.textContent = "";
    summary.appendChild(now);
    summary.appendChild(label);
  }
  var links = {}, heads = [], queued = false;
  box.querySelectorAll('a[href^="#"]').forEach(function (a) {
    var h = document.getElementById(decodeURIComponent(a.getAttribute("href").slice(1)));
    if (h) { links[h.id] = a; heads.push(h); }
  });
  // Audit us lists every question in its overview at the top: the contents
  // beside it, the same questions, stay quiet until the first part.
  var quietable = !!document.querySelector(".tp-overview");
  function mark() {
    queued = false;
    var current = null;
    heads.forEach(function (h) { if (h.getBoundingClientRect().top < window.innerHeight * 0.35) { current = h; } });
    heads.forEach(function (h) { links[h.id].classList.toggle("is-here", h === current); });
    if (quietable) { box.classList.toggle("is-quiet", !current); }
    var id = current ? current.id : "";
    if (now && id !== said) {
      said = id;
      now.textContent = "";
      if (current) {
        var li = links[id].closest("li"), n = li ? [].indexOf.call(li.parentNode.children, li) + 1 : 0;
        var num = document.createElement("i"), name = document.createElement("span");
        num.textContent = String(n);
        name.textContent = links[id].textContent;
        now.appendChild(num);
        now.appendChild(name);
        if (li) { box.style.setProperty("--hue", getComputedStyle(li).getPropertyValue("--hue")); }
      } else {
        box.style.removeProperty("--hue");
      }
    }
  }
  function soon() { if (!queued) { queued = true; window.requestAnimationFrame(mark); } }
  window.addEventListener("scroll", soon, { passive: true });
  window.addEventListener("resize", soon);
  mark();
})();
/* The legal pages' parts drawn in as they come into view - their number and
 * their line, never their words. What is already on screen is marked before
 * the page is told it may draw (.lg-js), so nothing there blinks; nothing
 * moves for someone who asks the desktop for less motion. */
(function () {
  "use strict";
  var heads = document.querySelectorAll(".legal > h2, .legal .tp-part");
  if (!heads.length || !("IntersectionObserver" in window)) { return; }
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) { return; }
  var seen = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (e.isIntersecting) { e.target.classList.add("lg-in"); seen.unobserve(e.target); }
    });
  }, { rootMargin: "0px 0px -8% 0px" });
  [].forEach.call(heads, function (h) {
    if (h.getBoundingClientRect().top < window.innerHeight) { h.classList.add("lg-in"); }
    else { seen.observe(h); }
  });
  document.documentElement.classList.add("lg-js");
})();
/* The support page's questions are folded (render.jq support_faq): a link
 * to one - /support/#refund - opens it, on arrival and within the page. The
 * page held all of the rules until November 2026; a link to one of those
 * still lands: the four kept here by their Swedish names too, the rest in
 * the payment terms (/payments/, in the language that page is shown in). */
(function () {
  "use strict";
  if (!document.querySelector(".sp-q")) { return; }
  var SAME = { uppsagning: "cancel", "pengarna-tillbaka": "refund", nyckeln: "key", igen: "again",
               foretaget: "company" };
  var TERMS = { what: "vad", costs: "pengarna", how: "sa-gar-det-till", disputes: "tvister",
                "personal-data": "personuppgifter" };
  function openTarget() {
    var id = "";
    try { id = decodeURIComponent(location.hash.slice(1)); } catch (e) { return; }
    if (Object.prototype.hasOwnProperty.call(SAME, id)) { id = SAME[id]; }
    var el = id && document.getElementById(id);
    if (!el && /\/support\/$/.test(location.pathname)) {
      var en = "";
      for (var k in TERMS) {
        if (Object.prototype.hasOwnProperty.call(TERMS, k) && (k === id || TERMS[k] === id)) { en = k; }
      }
      if (en) {
        location.replace("/payments/" + location.search + "#" +
                         (document.documentElement.lang === "sv" ? TERMS[en] : en));
      }
      return;
    }
    if (el && el.classList.contains("sp-q")) { el.open = true; el.scrollIntoView(); }
    else if (el) { el.scrollIntoView(); }
  }
  window.addEventListener("hashchange", openTarget);
  openTarget();
})();
/* The tip dialog: Stripe's card form (the Payment Element) in a dialog on
 * this page - nothing leaves the site but the payment itself, which goes
 * from Stripe's iframes straight to Stripe. A tip is once and of any
 * amount, for the app; nothing is given for it.
 *
 * Every tip link (data-tip-dialog: the header's link and heart, the front
 * page's band, the support page's tip) points at the support page, so with
 * this file gone, the dialog off (no #tip-i18n, SUPPORT_TIPS) or no
 * <dialog>, a click simply goes there. Once the dialog is open it never leaves the
 * page: a failure is a sentence in the dialog and the reason in the
 * console. The page holds the dialog's words in #tip-i18n; amounts and the
 * publishable key come from /pay/config, the PaymentIntent from
 * /pay/session (donate/donate.py).
 *
 * Apple Pay and Google Pay: where the device has one, the main button opens
 * the wallet's own sheet (Stripe's Payment Request) and /pay/wallet
 * confirms the payment with what the wallet hands back; "Pay with card"
 * under it opens the card form.
 *
 * The wallet button has to be there when the dialog opens. Asked only on
 * opening, the config, Stripe.js and Stripe's wallet check ran one after
 * another, and the button turned from "Continue" into Apple Pay a second or
 * two later. So they start when a tip link is pointed at, focused or
 * touched - the visitor is about to open it - and run side by side; and the
 * button is the wallet's from the start, live as soon as Stripe is ready,
 * wherever the wallet is as good as certain: Apple Pay where Safari itself
 * says the device has it, Google Pay in Chrome (computer and Android alike),
 * and whatever Stripe answered last time on this device - which also keeps
 * "Continue" steady for a browser Stripe said has no wallet.
 *
 * The visitor pays in their own currency: guessCurrency() picks it from
 * where the device says it is, out of the ones /pay/config offers, and a
 * small menu in the dialog's head changes it on either step - on the card
 * form's step the form follows at once (remembered on this device).
 */
(function () {
  "use strict";
  var words = document.getElementById("tip-i18n");
  if (!words || !window.fetch || !window.Promise ||
      typeof HTMLDialogElement !== "function") { return; }
  var T = words.dataset;
  var LANG = T.lang || document.documentElement.lang || "en";
  // The Stripe.js release solequiz.com runs on against the same account.
  var STRIPE_JS = "https://js.stripe.com/endive/stripe.js";
  var ZERO_DECIMAL = /^(bif|clp|djf|gnf|jpy|kmf|krw|mga|pyg|rwf|ugx|vnd|vuv|xaf|xof|xpf)$/;
  var cfg = null, cfgLoading = null, stripeLoading = null, dlg = null, el = {}, chosen = 0, live = null, busy = false, cur = "";
  var stripe = null, pr = null, wallet = null, walletAmount = 0, prepping = false;
  var APPLE = /iPhone|iPad|iPod|Macintosh/.test(navigator.userAgent);
  // Asked once: whoever turned motion down gets the dialog without the show.
  var CALM = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  var HEART = "M12 21s-7.5-4.6-9.6-9.2C.9 8.4 3 4.5 6.9 4.5c2.1 0 3.6 1.1 5.1 3 1.5-1.9 3-3 5.1-3 3.9 0 6 3.9 4.5 7.3C19.5 16.4 12 21 12 21z";

  function isTip(a) {
    return !!a && a.hasAttribute("data-tip-dialog");
  }
  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text) { n.textContent = text; }
    return n;
  }
  // Small line icons, drawn in the text's colour.
  var ICONS = {
    card: ["M3.5 6.5a2 2 0 0 1 2-2h13a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z",
           "M3.5 9.5h17", "M7 15h4"],
    company: ["M4.5 20.5v-15a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v15", "M14.5 9.5h4a1 1 0 0 1 1 1v10",
              "M3 20.5h18", "M8 8h3", "M8 11.5h3", "M8 15h3", "M9.5 20.5v-2.5"],
    pencil: ["M4 20l1-4.2L15.6 5.2a2 2 0 0 1 2.8 0l.4.4a2 2 0 0 1 0 2.8L8.2 19 4 20z", "M13.8 7l3.2 3.2"]
  };
  function icon(name) {
    var NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
    [["viewBox", "0 0 24 24"], ["class", "dn-ico"], ["aria-hidden", "true"], ["fill", "none"],
     ["stroke", "currentColor"], ["stroke-width", "1.8"], ["stroke-linecap", "round"],
     ["stroke-linejoin", "round"]].forEach(function (a) { svg.setAttribute(a[0], a[1]); });
    ICONS[name].forEach(function (d) {
      var path = document.createElementNS(NS, "path");
      path.setAttribute("d", d);
      svg.append(path);
    });
    return svg;
  }
  function heart(cls) {
    var NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", cls);
    svg.setAttribute("aria-hidden", "true");
    var path = document.createElementNS(NS, "path");
    path.setAttribute("d", HEART);
    svg.append(path);
    return svg;
  }

  // -- the heart's show --------------------------------------------------------
  // A heart pressed thumps, a ring goes out from it and small hearts spray
  // from it; the dialog grows out of it. On a thank-you, a bigger burst. The
  // sparks are drawn in a popover - the top layer, over the open dialog and
  // its dimmed backdrop - where the browser has one, else over the page.
  var SPARKS = ["#ff375f", "#ff6b8b", "#ff2d55", "#ff9eb5", "#ff453a"];
  function centre(node) {
    var r = node.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }
  function thump(node, big) {
    if (!node || !node.animate) { return; }
    if (CALM) {                     // less motion: it glows instead of beating
      node.animate([{ opacity: 1 }, { opacity: 0.45 }, { opacity: 1 }], { duration: big ? 900 : 620, easing: "ease-in-out" });
      return;
    }
    var k = big ? [1, 1.45, 0.92, 1.18, 1] : [1, 1.7, 0.85, 1.25, 1];
    node.animate(k.map(function (v) { return { transform: "scale(" + v + ")" }; }),
      { duration: big ? 900 : 620, easing: "ease-out" });
  }
  // A layer for the show, over everything: a popover is in the top layer,
  // above an open dialog and its backdrop. Without popovers, over the page
  // (or null, for what only makes sense on top).
  function showLayer(onTopOnly) {
    var layer = mk("div", "dn-burst");
    var top = typeof layer.showPopover === "function";
    if (!top && onTopOnly) { return null; }
    if (top) { layer.setAttribute("popover", "manual"); }
    document.body.append(layer);
    if (top) {
      try { layer.showPopover(); } catch (e) { if (onTopOnly) { layer.remove(); return null; } }
    }
    layer.done = function (ms) {
      setTimeout(function () {
        try { if (top) { layer.hidePopover(); } } catch (e) { /* gone already */ }
        layer.remove();
      }, ms);
    };
    return layer;
  }
  function burst(at, big, into, wait) {
    if (CALM || !at || !document.body.animate) { return; }
    wait = wait || 0;
    var layer = into || showLayer(false);
    var put = function (n) { n.style.left = at.x + "px"; n.style.top = at.y + "px"; layer.append(n); return n; };
    [0, 1].forEach(function (i) {
      put(mk("i", "dn-ring")).animate([
        { transform: "translate(-50%, -50%) scale(.2)", opacity: 0.85 },
        { transform: "translate(-50%, -50%) scale(" + (big ? 5 : 3) + ")", opacity: 0 }
      ], { duration: big ? 1000 : 700, delay: wait + i * (big ? 160 : 110), easing: "cubic-bezier(.2, .7, .2, 1)", fill: "forwards" });
    });
    var n = big ? 26 : 14, longest = 0;
    for (var i = 0; i < n; i++) {
      var h = put(heart("dn-spark"));
      h.style.color = SPARKS[i % SPARKS.length];
      var a = (i / n) * Math.PI * 2 + (Math.random() - 0.5) * 0.5;
      var d = (big ? 110 : 46) + Math.random() * (big ? 150 : 80);
      var dx = Math.cos(a) * d, dy = Math.sin(a) * d - (big ? 40 : 18);
      var size = (big ? 0.7 : 0.55) + Math.random() * (big ? 0.9 : 0.6);
      var rot = (Math.random() - 0.5) * 70, ms = (big ? 900 : 650) + Math.random() * 400;
      longest = Math.max(longest, ms);
      h.animate([
        { transform: "translate(-50%, -50%) scale(.1) rotate(0deg)", opacity: 1 },
        { opacity: 1, offset: 0.65 },
        { transform: "translate(calc(-50% + " + dx.toFixed(1) + "px), calc(-50% + " + dy.toFixed(1) + "px)) scale(" + size.toFixed(2) + ") rotate(" + rot.toFixed(0) + "deg)", opacity: 0 }
      ], { duration: ms, delay: wait, easing: "cubic-bezier(.12, .8, .3, 1)", fill: "forwards" });
    }
    if (!into) { layer.done(wait + longest + 250); }
    return longest;
  }

  // Pressing Donate: a big heart flies out of the one pressed to the middle
  // of the screen, beats twice - a ring going out at each beat - and opens
  // into the dialog, with a few sparks. About a second, once a page view:
  // the next time the dialog only grows out of the heart.
  var heroShown = false;
  function heroHeart(from) {
    if (heroShown || !from || !dlg.animate) { return false; }
    var layer = showLayer(true);
    if (!layer) { return false; }
    heroShown = true;
    var NS = "http://www.w3.org/2000/svg", big = heart("dn-hero");
    var defs = document.createElementNS(NS, "defs"), grad = document.createElementNS(NS, "linearGradient");
    [["id", "dn-hg"], ["x1", "0"], ["y1", "0"], ["x2", "1"], ["y2", "1"]].forEach(function (a) { grad.setAttribute(a[0], a[1]); });
    [["0", "#ff8aa5"], [".5", "#ff375f"], ["1", "#d70f45"]].forEach(function (st) {
      var stop = document.createElementNS(NS, "stop");
      stop.setAttribute("offset", st[0]); stop.setAttribute("stop-color", st[1]);
      grad.append(stop);
    });
    // Its glow is drawn in the heart itself, painted once: as a CSS filter
    // Chrome worked it out again on every frame of the show.
    var glow = document.createElementNS(NS, "filter"), drop = document.createElementNS(NS, "feDropShadow");
    [["id", "dn-hs"], ["x", "-60%"], ["y", "-60%"], ["width", "220%"], ["height", "220%"]].forEach(function (a) { glow.setAttribute(a[0], a[1]); });
    [["dx", "0"], ["dy", "2"], ["stdDeviation", "2.3"], ["flood-color", "#ff2d55"], ["flood-opacity", ".55"]].forEach(function (a) { drop.setAttribute(a[0], a[1]); });
    glow.append(drop); defs.append(grad, glow); big.prepend(defs);
    big.querySelector("path").setAttribute("fill", "url(#dn-hg)");
    big.querySelector("path").setAttribute("filter", "url(#dn-hs)");
    var size = Math.round(Math.min(240, window.innerWidth * 0.5, window.innerHeight * 0.4));
    var mid = { x: window.innerWidth / 2, y: window.innerHeight / 2 };
    big.style.width = big.style.height = size + "px";
    big.style.left = mid.x + "px"; big.style.top = mid.y + "px";
    layer.append(big);
    if (CALM) {
      // Less motion: the heart only lights up in the middle and fades into
      // the dialog. Nothing flies, grows or bursts.
      big.style.transform = "translate(-50%, -50%)";
      big.animate([{ opacity: 0 }, { opacity: 1, offset: 0.3 }, { opacity: 1, offset: 0.55 }, { opacity: 0 }],
        { duration: 1000, easing: "ease-in-out", fill: "both" });
      dlg.animate([{ opacity: 0 }, { opacity: 0, offset: 0.5 }, { opacity: 1 }], { duration: 1000 });
      try {
        dlg.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 380, pseudoElement: "::backdrop" });
      } catch (e) { /* the backdrop just appears */ }
      layer.done(1200);
      return true;
    }
    var T0 = 1150, at = function (f) { return Math.round(T0 * f); };
    var dx = (from.x - mid.x).toFixed(0), dy = (from.y - mid.y).toFixed(0);
    var c = "translate(-50%, -50%) ";
    big.animate([
      { transform: "translate(calc(-50% + " + dx + "px), calc(-50% + " + dy + "px)) scale(.05)", opacity: 0.7,
        easing: "cubic-bezier(.2, .9, .3, 1.25)" },
      { transform: c + "scale(1)", opacity: 1, offset: 0.34, easing: "ease-out" },
      { transform: c + "scale(1.15)", offset: 0.45, easing: "ease-in-out" },
      { transform: c + "scale(.96)", offset: 0.55, easing: "ease-in-out" },
      { transform: c + "scale(1.1)", offset: 0.65, easing: "ease-in-out" },
      { transform: c + "scale(1)", opacity: 1, offset: 0.74, easing: "cubic-bezier(.5, 0, .8, .4)" },
      { transform: c + "scale(1.9)", opacity: 0 }
    ], { duration: T0, fill: "both" });
    // a ring at each beat
    [0.45, 0.65].forEach(function (f) {
      var ring = mk("i", "dn-ring dn-ring--hero");
      ring.style.left = mid.x + "px"; ring.style.top = mid.y + "px";
      ring.style.width = ring.style.height = Math.round(size * 0.8) + "px";
      layer.prepend(ring);          // behind the heart: only what passes its edge shows
      ring.animate([
        { transform: c + "scale(.9)", opacity: 0.85 },
        { transform: c + "scale(2.3)", opacity: 0 }
      ], { duration: 700, delay: at(f) - 40, easing: "cubic-bezier(.2, .7, .2, 1)", fill: "forwards" });
    });
    // it opens: sparks, and the dialog where the heart was
    burst(mid, false, layer, at(0.76));
    var sheet = window.matchMedia && window.matchMedia("(max-width: 560px)").matches;
    // Hidden until the heart opens, then in. The curve goes on that last
    // step alone: on the whole animation it brought the dialog in half way,
    // behind the heart still beating.
    var hide = { opacity: 0, transform: sheet ? "translateY(100%)" : "scale(.82)" };
    dlg.animate([
      hide,
      Object.assign({ offset: at(0.72) / (at(0.72) + 420), easing: "cubic-bezier(.18, .9, .22, 1.08)" }, hide),
      { opacity: 1, transform: "none" }
    ], { duration: at(0.72) + 420 });
    try {
      dlg.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 380, pseudoElement: "::backdrop" });
    } catch (e) { /* the backdrop just appears */ }
    layer.done(T0 + 1400);
    return true;
  }
  // The dialog grows out of the heart (a phone's sheet rises from the bottom).
  function grow(from) {
    if (!dlg.animate) { return; }
    if (CALM) {                     // less motion: it fades in where it opens
      dlg.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 240, easing: "ease-out" });
      return;
    }
    var r = dlg.getBoundingClientRect();
    var sheet = r.bottom >= window.innerHeight - 2 && r.width >= window.innerWidth - 2;
    var start;
    if (sheet) {
      start = { transform: "translateY(100%)" };
    } else if (from) {
      start = { transform: "translate(" + (from.x - (r.left + r.width / 2)).toFixed(0) + "px, " +
                (from.y - (r.top + r.height / 2)).toFixed(0) + "px) scale(.08)", opacity: 0 };
    } else {
      start = { transform: "scale(.92)", opacity: 0 };
    }
    dlg.animate([start, { transform: "none", opacity: 1 }],
      { duration: sheet ? 420 : 560, easing: "cubic-bezier(.18, .9, .22, 1.08)" });
    try {
      dlg.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 320, pseudoElement: "::backdrop" });
    } catch (e) { /* the backdrop just appears */ }
  }
  function celebrate() {
    var big = el.done.querySelector(".dn-bigheart");
    if (!big) { return; }
    thump(big, true);
    burst(centre(big), true);
  }

  function code() { return cur || (cfg && cfg.currency) || "eur"; }
  // The amounts of the chosen currency: its buttons, smallest and largest.
  function C() {
    var row = cfg.currencies && cfg.currencies[code()];
    return row || { presets: cfg.presets || [], min: cfg.min, max: cfg.max };
  }
  function fmt(minor) {
    var c = code().toUpperCase();
    var major = ZERO_DECIMAL.test(c.toLowerCase()) ? minor : minor / 100;
    try {
      return new Intl.NumberFormat(LANG, { style: "currency", currency: c,
        minimumFractionDigits: major % 1 ? 2 : 0, maximumFractionDigits: major % 1 ? 2 : 0 }).format(major);
    } catch (e) { return major + " " + c; }
  }
  function toMinor(text) {
    var v = parseFloat(String(text).replace(/\s/g, "").replace(",", "."));
    if (!isFinite(v)) { return 0; }
    if (ZERO_DECIMAL.test(code())) { return Math.round(v); }
    if (/^(huf|twd|idr)$/.test(code())) { return Math.round(v) * 100; }   // whole units only
    return Math.round(v * 100);
  }

  function offered(c) { return !!(c && cfg.currencies && cfg.currencies[c]); }
  // Where the device says it is (iptvCurrency), unless a currency was
  // chosen in this dialog before on this device.
  function guessCurrency() {
    var saved = "";
    try { saved = localStorage.getItem("dn-currency") || ""; } catch (e) { /* none */ }
    if (offered(saved)) { return saved; }
    return iptvCurrency.guess(offered, LANG) || cfg.currency || "eur";
  }
  function loadStripe() {
    if (window.Stripe) { return Promise.resolve(window.Stripe); }
    if (!stripeLoading) {
      // The owner's hint (iptv_admin_hint, readable by this page's scripts)
      // goes before Stripe.js comes, which would read it here too: it would
      // tell Stripe whose browser this is. Opening /admin/ gives it back.
      document.cookie = "iptv_admin_hint=; Max-Age=0; Path=/; Secure; SameSite=Lax";
      stripeLoading = new Promise(function (ok, fail) {
        var s = document.createElement("script");
        s.src = STRIPE_JS;
        s.onload = function () { ok(window.Stripe); };
        s.onerror = function () { stripeLoading = null; s.remove(); fail(new Error("stripe.js")); };
        document.head.appendChild(s);
      });
    }
    return stripeLoading;
  }
  // /pay/config once, shared by the warm-up and the dialog.
  function getConfig() {
    if (cfg) { return Promise.resolve(cfg); }
    if (!cfgLoading) {
      cfgLoading = fetch("/pay/config", { credentials: "same-origin" })
        .then(function (r) { if (!r.ok) { throw new Error("/pay/config answered " + r.status); } return r.json(); })
        .then(function (c) { cfg = c; if (!offered(cur)) { cur = guessCurrency(); } return c; },
              function (err) { cfgLoading = null; throw err; });
    }
    return cfgLoading;
  }
  // Safari's own answer, at once and without Stripe: whether this device can
  // pay with Apple Pay at all. Stripe's check (a card in the Wallet, the
  // domain registered) comes after and has the last word.
  function applePayLikely() {
    try { return APPLE && !!window.ApplePaySession && ApplePaySession.canMakePayments(); }
    catch (e) { return false; }
  }
  // The wallet to show before Stripe has answered, or null. Chrome is not
  // asked itself: a canMakePayment() of our own for Google Pay, with other
  // data than Stripe's, can use up Chrome's quota and make Stripe's own
  // check fail - so Chrome is taken at its word until Stripe says otherwise.
  function likelyWallet() {
    var said = "";
    try { said = localStorage.getItem("dn-wallet") || ""; } catch (e) { /* none */ }
    if (said === "apple" || said === "google") { return said; }
    if (said === "none") { return null; }
    if (applePayLikely()) { return "apple"; }
    var ua = navigator.userAgent;
    if (window.PaymentRequest && /Chrome\//.test(ua) &&
        !/Edg\/|EdgA\/|OPR\/|SamsungBrowser|YaBrowser|Firefox/.test(ua)) { return "google"; }
    return null;
  }
  // The main button as the wallet's (kind "apple"/"google"; waiting: shown,
  // not yet live) or, with no wallet, as the card button it then is - it
  // opens the card form, which "Continue" did not say.
  function walletLook(kind, waiting) {
    el.go.classList.remove("dn-wallet", "dn-wallet--apple", "dn-wallet--google", "dn-wallet--wait");
    el.go.classList.add("dn-wallet");
    if (kind) {
      el.go.textContent = kind === "apple" ? T.apple.replace("Apple Pay", "\uF8FF\u00A0Pay") : T.google;
      el.go.classList.add("dn-wallet--" + kind);
      if (waiting) { el.go.classList.add("dn-wallet--wait"); }
    } else {
      el.go.replaceChildren(icon("card"), document.createTextNode(T.card));
    }
    el.go.disabled = !!waiting;
    el.card.hidden = !kind;
  }
  // Pointed at, focused or touched: get everything ready before the click.
  function warm() {
    if (!dlg) { build(); }
    loadStripe().catch(function () { /* said where it matters */ });
    getConfig().then(prepareWallet).catch(function () { /* open() says so */ });
  }
  function css(name, dflt) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || dflt;
  }
  function appearance() {
    var dark = css("color-scheme", "dark").indexOf("light") < 0;
    return {
      theme: dark ? "night" : "stripe",
      variables: {
        colorPrimary: css("--accent", "#2997ff"), colorText: css("--text", "#f5f5f7"),
        colorTextSecondary: css("--muted", "#aeaeb4"), colorBackground: css("--surface", "#202023"),
        colorDanger: "#ff6b6b", borderRadius: "12px", spacingUnit: "4px", fontSizeBase: "15px",
        fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif'
      },
      rules: {
        ".Input": { backgroundColor: css("--ink", "#0e0e10"), border: "1px solid " + css("--line-2", "#45454b"), boxShadow: "none" },
        ".Input:focus": { border: "1px solid " + css("--accent", "#2997ff"), boxShadow: "0 0 0 1px " + css("--accent", "#2997ff") },
        ".Label": { fontWeight: "600" }
      }
    };
  }
  // What went wrong goes to the console, for whoever looks after the site;
  // the visitor gets a plain sentence and stays on the page.
  function warn(what, err) { try { console.warn("[tip] " + what, err || ""); } catch (e) { /* none */ } }

  function build() {
    dlg = mk("dialog", "dn");
    dlg.setAttribute("aria-labelledby", "dn-title");
    var head = mk("div", "dn-head"), ht = mk("div");
    var h = mk("h2", "", T.title); h.id = "dn-title";
    h.prepend(heart("dn-titleheart"));
    ht.append(h, mk("p", "", T.sub));
    var x = mk("button", "dn-x", "×"); x.type = "button"; x.setAttribute("aria-label", T.close);
    x.addEventListener("click", close);
    el.curwrap = mk("span", "dn-curwrap");
    el.cur = mk("select", "dn-cur");
    el.cur.setAttribute("aria-label", T.currency || "Currency");
    el.cur.addEventListener("change", function () { setCurrency(el.cur.value, true); });
    el.curwrap.append(el.cur);
    head.append(ht, el.curwrap, x);

    el.amounts = mk("div", "dn-step");
    el.chips = mk("div", "dn-chips");
    el.chips.setAttribute("role", "radiogroup");
    var other = mk("label", "dn-other", T.other);
    el.custom = mk("input", "dn-input");
    Object.assign(el.custom, { type: "text", inputMode: "decimal", autocomplete: "off" });
    el.custom.addEventListener("input", function () { setAmount(toMinor(el.custom.value), true); });
    other.append(el.custom);
    el.err1 = mk("p", "dn-error"); el.err1.hidden = true; el.err1.setAttribute("role", "alert");
    el.go = mk("button", "btn primary dn-go"); el.go.type = "button";
    el.go.addEventListener("click", function () {
      if (wallet) { payWallet(); } else { toPay(); }
    });
    // A button of its own with a card on it: as a small link under a wallet
    // button it was easy to miss.
    el.card = mk("button", "btn dn-card"); el.card.type = "button"; el.card.hidden = true;
    el.card.append(icon("card"), document.createTextNode(T.card));
    walletLook(null, false);        // the card button until a wallet turns up
    el.card.addEventListener("click", toPay);
    // A larger gift than the dialog takes: a line to write instead (a bank
    // transfer to the company, no card fees), under the range error - shown
    // only once someone types more than the cap. Up from the start it read
    // as "is this enough?" before anyone had chosen. The cap stays - it
    // keeps stolen cards from trying big amounts.
    el.more1 = moreLine();
    el.amounts.append(el.chips, other, el.err1);
    if (el.more1) { el.amounts.append(el.more1); }
    el.amounts.append(el.go, el.card);
    el.pay = mk("div", "dn-step"); el.pay.hidden = true;
    // The amount stays open here: the same choices, smaller, and an own
    // amount - the card form and the button follow at once.
    var top = mk("div", "dn-paytop");
    el.chips2 = mk("div", "dn-chips dn-chips--sm");
    el.chips2.setAttribute("role", "radiogroup");
    el.custom2 = mk("input", "dn-input dn-input--sm");
    Object.assign(el.custom2, { type: "text", inputMode: "decimal", autocomplete: "off" });
    el.custom2.setAttribute("aria-label", T.other);
    el.custom2.placeholder = T.othershort || T.other;
    el.custom2.addEventListener("input", function () { setAmount(toMinor(el.custom2.value), true); });
    // A box to write in, not a fifth amount: a dashed edge and a pencil
    // while it is empty. "SEK …" there read as one more amount, cut short.
    var own = mk("label", "dn-own");
    own.append(el.custom2, icon("pencil"));
    top.append(el.chips2, own);
    var em = mk("label", "dn-email", T.email);
    el.email = mk("input", "dn-input");
    Object.assign(el.email, { type: "email", name: "email", autocomplete: "email", required: true, spellcheck: false });
    em.append(el.email);
    el.fields = mk("div", "dn-fields");
    el.err2 = mk("p", "dn-error"); el.err2.hidden = true; el.err2.setAttribute("role", "alert");
    el.payBtn = mk("button", "btn primary dn-paybtn"); el.payBtn.type = "button"; el.payBtn.disabled = true;
    el.payBtn.addEventListener("click", pay);
    el.more2 = moreLine();
    el.pay.append(top, em, el.fields, el.err2);
    if (el.more2) { el.pay.append(el.more2); }
    el.pay.append(el.payBtn, mk("p", "dn-lock", T.lock));

    el.loading = mk("p", "dn-loading", T.loading); el.loading.hidden = true;
    el.done = mk("div", "dn-step dn-done"); el.done.hidden = true;
    var bigHeart = mk("p", "dn-heart"); bigHeart.append(heart("dn-bigheart"));
    el.receipt = mk("p", "", T.receipt);
    el.done.append(bigHeart, mk("h3", "", T.thanks), el.receipt);

    var body = mk("div", "dn-body");
    body.append(el.loading, el.amounts, el.pay, el.done);
    // Who is paid: the company behind dopeIPTV, the name on the statement.
    // With its logotype that is the name, as in the footer and the app's
    // About: "A project by Solecraft" - an icon beside the words said less.
    if (T.payee && T.payeenote) {
      el.payee = mk("p", "dn-payee");
      var mark = icon("company"), name = document.createTextNode(T.payee);
      if (T.payeelogo) {
        name = mk("span", "dn-sole-logo", T.payee);    // the text is for screen readers
        name.style.setProperty("--logo", "url(" + T.payeelogo + ")");
        mark = null;
      }
      // The company's mark and name lead to its site, in a new tab, so the
      // dialog - and a payment begun in it - stays where it is.
      var toPayee = function (child, label) {
        if (!T.payeeurl) { return child; }
        var a = mk("a", "dn-payee-link" + (T.payeelogo && child === name ? " dn-sole" : ""));
        Object.assign(a, { href: T.payeeurl, target: "_blank", rel: "noopener" });
        if (label) { a.setAttribute("aria-label", label); }
        a.append(child);
        return a;
      };
      var parts = T.payeenote.split("{payee}"), words = mk("span");
      if (parts.length > 1) {
        words.append(parts[0], toPayee(name, T.payee), parts.slice(1).join(T.payee));
      } else {
        words.textContent = T.payeenote;
        if (mark === null) { words.append(" ", toPayee(name, T.payee)); }
      }
      if (mark) { el.payee.append(toPayee(mark, T.payee)); }
      el.payee.append(words);
      body.append(el.payee);
    }
    dlg.append(head, body);
    dlg.addEventListener("cancel", function (e) { e.preventDefault(); close(); });
    dlg.addEventListener("click", function (e) { if (e.target === dlg) { close(); } });
    document.body.appendChild(dlg);
  }
  function show(step) {
    var thanks = step === el.done && el.done.hidden;
    [el.loading, el.amounts, el.pay, el.done].forEach(function (s) { s.hidden = s !== step; });
    if (thanks) { requestAnimationFrame(function () { requestAnimationFrame(celebrate); }); }
    el.curwrap.hidden = !el.manyCur || step === el.loading || step === el.done;
    if (el.payee) { el.payee.hidden = step === el.done; }
  }
  function mark() {
    [el.chips, el.chips2].forEach(function (box) {
      [].forEach.call(box.children, function (c) {
        var on = Number(c.dataset.amount) === chosen;
        c.classList.toggle("is-on", on);
        c.setAttribute("aria-checked", on ? "true" : "false");
      });
    });
  }
  function chips() {
    [el.chips, el.chips2].forEach(function (box) {
      box.replaceChildren();
      (C().presets || []).forEach(function (minor) {
        var b = mk("button", "dn-chip", fmt(minor)); b.type = "button";
        b.setAttribute("role", "radio"); b.dataset.amount = String(minor);
        b.addEventListener("click", function () { setAmount(minor, false); });
        box.appendChild(b);
      });
    });
    var p = C().presets || [];
    if (!chosen && p.length) { chosen = p[0]; }
    mark();
  }
  function currencies() {
    var list = Object.keys(cfg.currencies || {}).sort();
    el.cur.replaceChildren();
    list.forEach(function (c) {
      var o = mk("option", "", c.toUpperCase()); o.value = c;
      el.cur.appendChild(o);
    });
    el.cur.value = code();
    el.manyCur = list.length > 1;
  }
  // The support page's "%AMOUNT% is a good start" (render.jq .sway-hint):
  // the amount the dialog chooses first - the smallest of the round ones,
  // 50 kr or 5 euro - in the currency it opens in.
  function showHint() {
    var hint = document.querySelector(".sway-hint"), p = cfg ? C().presets || [] : [];
    if (hint && p.length) { hint.textContent = fmt(p[0]); }
  }
  // A new currency: its own round amounts, the first one chosen.
  function setCurrency(c, mine) {
    if (!offered(c)) { return; }
    cur = c;
    showHint();
    if (mine) { try { localStorage.setItem("dn-currency", c); } catch (e) { /* none */ } }
    chosen = 0; el.custom.value = ""; el.custom2.value = "";
    el.err1.hidden = true; el.err2.hidden = true;
    if (el.cur.value !== c) { el.cur.value = c; }
    chips();
    // On the card form's step the form follows: a deferred intent takes a
    // new currency as it takes a new amount.
    if (live && live.elements) {
      try { live.elements.update({ currency: c, amount: chosen }); }
      catch (e) { warn("the card form did not take the currency:", e); }
    }
    if (pr) {
      try { pr.update({ currency: c, total: { label: cfg.name || T.title, amount: chosen || C().min } }); }
      catch (e) { warn("the wallet is made again for the currency:", e); pr = null; wallet = null; prepareWallet(); }
    }
    payLabel();
  }
  function inRange(minor) { return !!minor && minor >= C().min && minor <= C().max; }
  function moreLine() {
    if (!(T.more && T.moremail && T.more.indexOf("{email}") >= 0)) { return null; }
    var more = mk("p", "dn-more"), at = T.more.split("{email}");
    var mail = mk("a", "", T.moremail);
    mail.href = "mailto:" + T.moremail + "?subject=" + encodeURIComponent("dopeIPTV");
    more.append(at[0], mail, at.slice(1).join(""));
    more.hidden = true;
    return more;
  }
  // The "give more" line: only for an amount above the cap.
  function showMore() {
    var over = !!chosen && !!cfg && chosen > C().max;
    if (el.more1) { el.more1.hidden = !over; }
    if (el.more2) { el.more2.hidden = !over; }
  }
  function rangeText() {
    return (T.range || "").replace("{min}", fmt(C().min)).replace("{max}", fmt(C().max));
  }
  // Any change of amount, on either step: the chips, the button, and the
  // card form (a deferred intent - the PaymentIntent is made on "Donate").
  function setAmount(minor, typed) {
    chosen = minor;
    if (!typed) { el.custom.value = ""; el.custom2.value = ""; }
    el.err1.hidden = true; el.err2.hidden = true;
    mark();
    if (live && live.elements && inRange(minor)) { live.elements.update({ amount: minor }); }
    payLabel();
    showMore();
  }
  function payLabel() {
    if (!cfg) { return; }
    el.payBtn.textContent = (T.pay || "").replace("{amount}", fmt(chosen || 0));
    var ok = inRange(chosen);
    if (!ok && el.pay && !el.pay.hidden && chosen) { el.err2.textContent = rangeText(); el.err2.hidden = false; }
    el.payBtn.disabled = busy || !ok || !live || !live.complete;
  }
  function teardown() {
    if (live) { try { live.destroy(); } catch (e) { /* gone already */ } }
    live = null; el.fields.replaceChildren();
  }
  function close() {
    teardown(); busy = false; el.cur.disabled = false;
    if (dlg && dlg.open) { dlg.close(); }
  }

  function open(href, from, failed) {
    if (!dlg) { build(); }
    if (typeof iptvHit === "function") { iptvHit("support"); }
    el.loading.textContent = T.loading;
    show(el.loading);
    dlg.showModal();
    var hero = heroHeart(from);
    if (!hero) { grow(from); }
    open.hero = hero;
    // Stripe.js loads beside the config, not after it.
    if (window.ApplePaySession || window.PaymentRequest) { loadStripe().catch(function () { /* below */ }); }
    getConfig()
      .then(function () {
        currencies(); chips(); prepareWallet(); show(el.amounts);
        if (failed) { walletFailed(); }
      })
      .catch(function (err) {
        warn("the payment service did not answer (donate.py, nginx /pay/):", err);
        el.loading.textContent = T.failed;
      });
  }

  function amountOk() {
    if (!inRange(chosen)) {
      el.err1.textContent = rangeText();
      el.err1.hidden = false;
      return false;
    }
    return true;
  }
  function stripeFor(Stripe, key) {
    if (!stripe) { stripe = Stripe(key, { locale: LANG }); }
    return stripe;
  }
  // The wallet button, where there is a wallet: made ready when the dialog
  // opens, so a click can open the sheet at once (it must, inside the click).
  function prepareWallet() {
    if (wallet || !cfg.publishableKey || !(window.ApplePaySession || window.PaymentRequest)) { return; }
    var guess = likelyWallet();
    if (guess) { walletLook(guess, !pr); }
    if (pr || prepping) { return; }        // made already, or on its way
    prepping = true;
    loadStripe().then(function (Stripe) {
      var st = stripeFor(Stripe, cfg.publishableKey);
      pr = st.paymentRequest({
        country: cfg.country || "SE", currency: code(),
        total: { label: cfg.name || T.title, amount: chosen || C().min },
        requestPayerEmail: true, requestPayerName: true,
        disableWallets: ["link", "browserCard"]
      });
      pr.on("paymentmethod", walletPaid);
      return pr.canMakePayment().then(function (can) {
        prepping = false;
        wallet = can && ((APPLE && can.applePay && "apple") || (can.googlePay && "google")) || null;
        walletLook(wallet, false);
        try { localStorage.setItem("dn-wallet", wallet || "none"); } catch (e) { /* none */ }
      });
    }).catch(function () { prepping = false; pr = null; wallet = null; walletLook(null, false); });
  }
  function payWallet() {
    if (!amountOk() || !pr) { return; }
    walletAmount = chosen;
    pr.update({ currency: code(), total: { label: cfg.name || T.title, amount: walletAmount } });
    pr.show();
  }
  function tipped() {
    if (typeof iptvHit === "function") { iptvHit("supported"); }
  }
  function walletDone() {
    tipped(); show(el.done);
  }
  function walletFailed(msg) {
    show(el.amounts);
    el.err1.textContent = msg || T.failed; el.err1.hidden = false;
  }
  function walletPaid(ev) {
    fetch("/pay/wallet", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ amount: walletAmount, currency: code(), paymentMethod: ev.paymentMethod.id,
        email: ev.payerEmail || "", name: ev.payerName || "" }) })
      .then(function (r) { return r.json().catch(function () { return {}; }); })
      .then(function (res) {
        if (res.ok) { ev.complete("success"); walletDone(); return; }
        if (res.action) {
          ev.complete("success");
          show(el.loading);
          var next = stripe.handleNextAction ? stripe.handleNextAction({ clientSecret: res.action })
                                             : stripe.confirmCardPayment(res.action);
          return next.then(function (r) {
            if (r.error) { walletFailed(r.error.message); } else { walletDone(); }
          });
        }
        ev.complete("fail");
        walletFailed();
      }, function () { ev.complete("fail"); walletFailed(); });
  }

  function toPay() {
    if (!amountOk()) { return; }
    el.loading.textContent = T.loading;
    show(el.loading);
    el.err2.hidden = true;
    el.custom2.value = el.custom.value;
    loadStripe().catch(function () {
      throw new Error("Stripe.js did not load - is https://js.stripe.com in the site's Content-Security-Policy?");
    }).then(function (Stripe) {
      var st = stripeFor(Stripe, cfg.publishableKey);
      // A deferred intent: the form is made for an amount that can still
      // change; the PaymentIntent is made with the final one on "Donate".
      var opts = { mode: "payment", amount: chosen, currency: code(),
                   appearance: appearance() };
      if (cfg.pmc) { opts.paymentMethodConfiguration = cfg.pmc; }
      var elements = st.elements(opts);
      // The wallets have their own button above, as on solequiz.com.
      var pe = elements.create("payment", { layout: { type: "accordion", defaultCollapsed: false },
        // Link (Stripe's saved cards, any browser - Linux and Firefox too)
        // shows once it is on in the dopeIPTV payment method configuration.
        paymentMethodOrder: ["card", "link", "paypal", "revolut_pay", "amazon_pay", "klarna"],
        wallets: { applePay: "never", googlePay: "never" } });
      teardown();
      live = { elements: elements, complete: false, destroy: function () { pe.destroy(); } };
      show(el.pay);
      pe.mount(el.fields);
      pe.on("change", function (ev) { live.complete = !!ev.complete; payLabel(); });
      pe.on("loaderror", function (ev) {
        warn("the card form did not load:", ev && ev.error);
        fail();
      });
      mark();
      payLabel();
    }).catch(function (err) {
      warn("could not open the card form:", err);
      show(el.amounts);
      el.err1.textContent = T.failed; el.err1.hidden = false;
    });
  }

  function fail(msg) {
    el.err2.textContent = msg || T.failed; el.err2.hidden = false;
  }
  function payAgain(msg) {
    busy = false; el.cur.disabled = false;
    payLabel();
    fail(msg);
  }
  function pay() {
    if (!live || !live.elements || busy) { return; }
    if (!inRange(chosen)) { payLabel(); return; }
    if (!el.email.checkValidity() || !el.email.value.trim()) {
      fail(T.emailmissing); el.email.focus(); return;
    }
    busy = true; el.err2.hidden = true; el.cur.disabled = true;
    el.payBtn.disabled = true; el.payBtn.textContent = T.busy;
    var elements = live.elements, amount = chosen, currency = code();
    elements.submit().then(function (r) {
      if (r && r.error) { throw { shown: r.error.message }; }
      return fetch("/pay/session", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ amount: amount, currency: currency }) })
        .then(function (res) {
          if (!res.ok) { throw new Error("/pay/session answered " + res.status + " (the reason is in /var/log/iptv-service.log)"); }
          return res.json();
        });
    }).then(function (sess) {
      return stripe.confirmPayment({
        elements: elements,
        clientSecret: sess.clientSecret,
        redirect: "if_required",          // only a method that must leave the page (Klarna and the like)
        confirmParams: {
          return_url: window.location.origin + "/support/?tipped=1",
          receipt_email: el.email.value.trim()
        }
      });
    }).then(function (r) {
      if (r && r.error) { payAgain(r.error.message); return; }
      var state = r && r.paymentIntent && r.paymentIntent.status;
      if (state === "succeeded" || state === "processing") {
        teardown(); busy = false; tipped(); show(el.done);
        return;
      }
      warn("payment ended as", state);
      payAgain();
    }).catch(function (err) {
      if (err && err.shown) { payAgain(err.shown); return; }
      warn("the payment did not go through:", err);
      payAgain();
    });
  }

  function intent(e) {
    var a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (isTip(a)) { warm(); }
  }
  document.addEventListener("pointerover", intent, { passive: true });
  document.addEventListener("focusin", intent);
  document.addEventListener("touchstart", intent, { passive: true });

  document.addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[href]") : null;
    if (!isTip(a) || e.defaultPrevented || e.button !== 0 ||
        e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) { return; }
    e.preventDefault();
    var menu = a.closest("details");
    var mark = a.querySelector("svg") || a;
    var from = centre(mark);
    if (menu) { menu.open = false; }
    thump(mark, false);
    open(a.href, from);
    if (!open.hero) { burst(from, false); }
  });

  // Back from a payment method that left the page (Klarna and the like).
  if (/[?&]tipped=1(&|$)/.test(window.location.search)) {
    // Stripe says how it went: one that failed or was called off is not thanked for.
    var went = /[?&]redirect_status=([a-z_]+)/.exec(window.location.search);
    try {
      // Stripe's own return parameters go too: the secret is not for the history.
      history.replaceState(null, "", window.location.pathname +
        window.location.search.replace(/([?&])(tipped|payment_intent|payment_intent_client_secret|redirect_status)=[^&]*/g, "$1")
          .replace(/[?&]+$/, "").replace(/\?&+/, "?") +
        window.location.hash);
    } catch (e) { /* the address stays; harmless */ }
    if (went && went[1] !== "succeeded" && went[1] !== "processing" && went[1] !== "pending") {
      open(null, null, true);
    } else {
      build(); show(el.done); dlg.showModal();
    }
  } else if (window.location.hash === "#donate") {
    // The dialog's old link from elsewhere - apps up to 1.6.4, older
    // release notes - opens it.
    try { history.replaceState(null, "", window.location.pathname + window.location.search); } catch (e) { /* harmless */ }
    open();
  }
  if (document.querySelector(".sway-hint")) {
    getConfig().then(showHint, function () { /* the page's own words stay */ });
  }
})();

/* A copy button on each command in the help - on the help page, in the
   install dialog on the front page (app.js calls this for what it opens) and
   under "Check it yourself" on /transparency/ (pre.tp-cmd). A
   command is there to be run, and selecting a line of it by hand on a
   trackpad is fiddly. An icon, so it is one size in every language; its
   name (the body's data-copy) is the label and the tooltip. Only where the
   page may write the clipboard; elsewhere the commands stay as they were. */
window.iptvCopyButtons = function (root) {
  "use strict";
  var body = document.body, say = body.getAttribute("data-copy"),
      done = body.getAttribute("data-copied") || say;
  if (!say || !(navigator.clipboard && window.isSecureContext)) { return; }
  var NS = "http://www.w3.org/2000/svg";
  function svg(paths) {
    var s = document.createElementNS(NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true");
    paths.forEach(function (d) {
      var p = document.createElementNS(NS, d.charAt(0) === "r" ? "rect" : "path");
      if (d.charAt(0) === "r") {
        var v = d.slice(1).split(",");
        ["x", "y", "width", "height", "rx"].forEach(function (k, i) { p.setAttribute(k, v[i]); });
      } else { p.setAttribute("d", d); }
      s.appendChild(p);
    });
    return s;
  }
  [].forEach.call(root.querySelectorAll(".help-a pre, pre.tp-cmd"), function (pre) {
    if (pre.parentNode.classList.contains("codebox")) { return; }
    var code = pre.querySelector("code") || pre;
    var box = document.createElement("div");
    box.className = "codebox";
    pre.parentNode.insertBefore(box, pre);
    box.appendChild(pre);
    var btn = document.createElement("button");
    btn.type = "button"; btn.className = "copy";
    btn.title = say; btn.setAttribute("aria-label", say);
    btn.append(svg(["r9,9,11,11,2.5", "M5 15V6.5A2.5 2.5 0 0 1 7.5 4H15"]),
               svg(["M5 12.5l4.5 4.5L19 7.5"]));
    var timer = 0;
    btn.addEventListener("click", function () {
      navigator.clipboard.writeText(code.textContent).then(function () {
        btn.classList.add("is-done");
        btn.title = done; btn.setAttribute("aria-label", done);
        clearTimeout(timer);
        timer = setTimeout(function () {
          btn.classList.remove("is-done");
          btn.title = say; btn.setAttribute("aria-label", say);
        }, 1800);
      }, function () { /* refused: the command is still there to select */ });
    });
    box.appendChild(btn);
  });
};
window.iptvCopyButtons(document);

/* What dopeIPTV is built on, under the support band: opened, the card
 * grows down, a small TV drops in and switches on, and the projects fly out
 * of it as its channels (style.css .built-more); closed, it folds back up. The page
 * follows the card down. Without motion, it simply opens and closes. */
(function () {
  "use strict";
  var box = document.querySelector(".built-more");
  if (!box || !box.animate) { return; }
  var sum = box.querySelector("summary"), body = box.querySelector(".built-body");
  var still = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var running = null;
  // The channels fly out of the TV: each project starts small at the TV's
  // screen and springs to its place, one after another (transform and
  // opacity only). Measured once, while the card is laid out at full size.
  function fly() {
    var tv = box.querySelector(".built-tv svg");
    if (!tv) { return; }
    var t = tv.getBoundingClientRect(), cx = t.left + t.width / 2, cy = t.top + t.height * .55;
    [].forEach.call(box.querySelectorAll(".credit"), function (c, i) {
      var r = c.getBoundingClientRect();
      var dx = cx - (r.left + r.width / 2), dy = cy - (r.top + r.height / 2);
      c.animate([{ transform: "translate(" + dx + "px, " + dy + "px) scale(.12)", opacity: 0 },
                 { opacity: 1, offset: .3 },
                 { transform: "none", opacity: 1 }],
                { duration: 680, delay: 420 + i * 70, easing: "cubic-bezier(.34, 1.36, .64, 1)", fill: "backwards" });
    });
  }
  // The heading stays where it was tapped: a browser that still moves the
  // page as the card opens (scroll anchoring on content drawn out of order,
  // style.css #download) is put back by as much as it moved.
  function keep(top0) {
    var d = sum.getBoundingClientRect().top - top0;
    if (Math.abs(d) > 1) { window.scrollBy(0, d); }
  }
  sum.addEventListener("click", function (e) {
    var top0 = sum.getBoundingClientRect().top;
    if (still || !body) {
      if (!box.open) { requestAnimationFrame(function () { keep(top0); }); }
      return;
    }
    e.preventDefault();
    if (running) { running.cancel(); running = null; }
    if (box.open) {
      running = body.animate([{ height: body.offsetHeight + "px", opacity: 1 }, { height: "0px", opacity: 0 }],
                             { duration: 240, easing: "cubic-bezier(.4, 0, .2, 1)" });
      running.onfinish = function () { box.open = false; running = null; };
      return;
    }
    // One smooth movement: the card grows down to its height, and the page
    // follows its foot frame by frame - never so far that the heading
    // leaves the top, under the sticky header.
    box.open = true;
    var h = body.offsetHeight;
    keep(top0);
    fly();
    running = body.animate([{ height: "0px", opacity: .4 }, { height: h + "px", opacity: 1 }],
                           { duration: 420, easing: "cubic-bezier(.2, .8, .2, 1)" });
    var follow = function () {
      var over = body.getBoundingClientRect().bottom + 24 - window.innerHeight;
      var room = sum.getBoundingClientRect().top - 76;
      if (over > 0 && room > 0) { window.scrollBy(0, Math.min(over, room)); }
    };
    var step = function () { if (running) { follow(); requestAnimationFrame(step); } };
    running.onfinish = function () { running = null; follow(); };
    requestAnimationFrame(step);
  });
})();

/* The questions this browser asked with "I'd like an answer" ticked (the
 * feedback dialog below; the help page's "Your questions", help.js): each a
 * random code that never leaves the browser - only its SHA-256 goes with the
 * question, and with the ask for answers (POST /feedback/replies) - with the
 * time it was asked, its first 80 letters and the replies sent to an answer.
 * At most 20; none kept 120 days after its last word, when the service
 * forgets the hash too (donate/feedback.py CODE_DAYS). In localStorage
 * "dopeiptv-asks"; nothing of it is a cookie or goes anywhere else.
 */
var iptvAsks = (function () {
  "use strict";
  var KEY = "dopeiptv-asks", MOST = 20, DAYS = 120, LETTERS = 80;
  function ok() {
    if (!(window.crypto && crypto.getRandomValues && crypto.subtle && window.TextEncoder)) { return false; }
    try { localStorage.setItem(KEY + "-t", "1"); localStorage.removeItem(KEY + "-t"); return true; } catch (e) { return false; }
  }
  function start(s) { return Array.from(String(s || "")).slice(0, LETTERS).join(""); }
  function when(x) { return typeof x === "number" && isFinite(x) && x > 0 ? x : 0; }
  function last(a) { return a.r.reduce(function (m, r) { return Math.max(m, r.t); }, a.t); }
  function clean(l) {
    var cut = Date.now() - DAYS * 864e5;
    return (Array.isArray(l) ? l : []).filter(function (a) {
      return a && typeof a.code === "string" && /^[0-9a-f]{64}$/.test(a.code) && when(a.t);
    }).map(function (a) {
      return { code: a.code, t: a.t, q: start(a.q),
               r: (Array.isArray(a.r) ? a.r : []).filter(function (r) { return r && when(r.t); })
                 .map(function (r) { return { t: r.t, q: start(r.q) }; }).slice(-10) };
    }).filter(function (a) { return last(a) > cut; })
      .sort(function (x, y) { return y.t - x.t; }).slice(0, MOST);
  }
  function list() {
    try { return clean(JSON.parse(localStorage.getItem(KEY) || "[]")); } catch (e) { return []; }
  }
  function put(l) {
    l = clean(l);
    try {
      if (l.length) { localStorage.setItem(KEY, JSON.stringify(l)); } else { localStorage.removeItem(KEY); }
    } catch (e) { /* not kept: the next visit asks with what is there */ }
  }
  function hex(buf) {
    return Array.prototype.map.call(new Uint8Array(buf), function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }
  function code() { var b = new Uint8Array(32); crypto.getRandomValues(b); return hex(b); }
  function hash(c) { return crypto.subtle.digest("SHA-256", new TextEncoder().encode(c)).then(hex); }
  function add(c, q) { var l = list(); l.unshift({ code: c, t: Date.now(), q: q, r: [] }); put(l); }
  function replied(c, q) {
    var l = list();
    l.forEach(function (a) { if (a.code === c) { a.r.push({ t: Date.now(), q: q }); } });
    put(l);
  }
  function remove(c) { put(list().filter(function (a) { return a.code !== c; })); }
  return { ok: ok, list: list, code: code, hash: hash, add: add, replied: replied, remove: remove };
})();

/* Feedback from the footer's link: what it is about, the app or this
 * website, a few words - to the admin page's Feedback part, as the app's
 * Send feedback does (POST /feedback/report, donate/feedback.py), marked as
 * from the website. Nothing about the visitor goes with it; the service
 * scrubs the words of addresses and e-mail addresses. Not a door for
 * spam: a field only a robot fills in, no sending in the first seconds, a
 * minute between two from one browser - and the service's own limits.
 * "I'd like an answer" (ticked for a question, and by the help page's "Ask
 * a question", a[data-ask]) sends the hash of a new random code the browser
 * keeps (iptvAsks); the answer shows on the help page, in this browser.
 * The words are in #feedback-i18n (render.jq).
 */
(function () {
  "use strict";
  var words = document.getElementById("feedback-i18n");
  if (!words || !window.fetch || typeof HTMLDialogElement !== "function") { return; }
  var T = words.dataset, dlg = null, el = {}, opened = 0, topic = "", where = "app";
  var TOPICS = ["bug", "idea", "like", "question"];
  // A question is asked to get an answer: its box ticks with it, until
  // the person ticks or unticks it themselves.
  var canAsk = iptvAsks.ok(), askTouched = false;
  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text) { n.textContent = text; }
    return n;
  }
  function chipRow(keys, pick, label) {
    var row = mk("div", "fbs-chips");
    row.setAttribute("role", "radiogroup");
    row.setAttribute("aria-label", label);
    keys.forEach(function (k) {
      var b = mk("button", "dn-chip fbs-chip", T[k]); b.type = "button";
      b.setAttribute("role", "radio"); b.dataset.key = k;
      b.addEventListener("click", function () { pick(k); mark(); });
      row.append(b);
    });
    return row;
  }
  function mark() {
    [].forEach.call(dlg.querySelectorAll(".fbs-chip"), function (b) {
      var on = b.dataset.key === topic || b.dataset.key === where;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-checked", on ? "true" : "false");
    });
    el.send.disabled = !topic || el.text.value.trim().length < 3;
  }
  function build() {
    dlg = mk("dialog", "dn fbs");
    dlg.setAttribute("aria-labelledby", "fbs-title");
    var head = mk("div", "dn-head"), ht = mk("div");
    var h = mk("h2", "", T.title); h.id = "fbs-title";
    ht.append(h, mk("p", "", T.intro));
    var x = mk("button", "dn-x", "×"); x.type = "button"; x.setAttribute("aria-label", T.close);
    x.addEventListener("click", close);
    head.append(ht, x);
    el.form = mk("div", "dn-step");
    var t1 = mk("p", "fbs-label", T.topic), t2 = mk("p", "fbs-label", T.where);
    el.text = mk("textarea", "dn-input fbs-text");
    Object.assign(el.text, { rows: 5, maxLength: 4000, placeholder: T.ph });
    el.text.setAttribute("aria-label", T.ph);
    el.text.addEventListener("input", mark);
    if (canAsk) {
      el.askRow = mk("label", "fbs-ask");
      el.ask = mk("input"); el.ask.type = "checkbox";
      el.ask.addEventListener("change", function () { askTouched = true; });
      var askWords = mk("span", "fbs-ask-t");
      askWords.append(mk("span", "fbs-ask-h", T.answer), mk("small", "", T.answernote));
      el.askRow.append(el.ask, askWords);
    }
    // Left empty by people (it is out of sight and out of the tab order);
    // a robot filling in every field gives itself away.
    var trap = mk("label", "fbs-trap"); trap.setAttribute("aria-hidden", "true");
    el.trap = mk("input"); Object.assign(el.trap, { type: "text", name: "website", tabIndex: -1, autocomplete: "off" });
    trap.append(el.trap);
    el.err = mk("p", "dn-error"); el.err.hidden = true; el.err.setAttribute("role", "alert");
    el.send = mk("button", "btn primary fbs-send", T.send); el.send.type = "button";
    el.send.addEventListener("click", send);
    el.form.append(t1, chipRow(TOPICS, function (k) {
                     topic = k;
                     if (el.ask && !askTouched) { el.ask.checked = k === "question"; }
                   }, T.topic),
                   t2, chipRow(["app", "site"], function (k) { where = k; }, T.where),
                   el.text);
    if (el.askRow) { el.form.append(el.askRow); }
    el.form.append(trap, el.err, el.send, mk("p", "dn-lock", T.privacy));
    el.done = mk("div", "dn-step fbs-done"); el.done.hidden = true;
    el.thanks = mk("p", "fbs-thanks", T.sent);
    el.to = mk("p", "fbs-to"); el.to.hidden = true;
    var toLink = mk("a", "textlink", T.toanswers); toLink.href = "/help/#your-questions";
    toLink.addEventListener("click", close);
    el.to.append(toLink);
    el.done.append(el.thanks, el.to);
    var body = mk("div", "dn-body");
    body.append(el.form, el.done);
    dlg.append(head, body);
    dlg.addEventListener("cancel", function (e) { e.preventDefault(); close(); });
    dlg.addEventListener("click", function (e) { if (e.target === dlg) { close(); } });
    document.body.appendChild(dlg);
  }
  // *ask*: the help page's "Ask a question" - a question with its answer
  // asked for.
  function open(ask) {
    if (!dlg) { build(); }
    el.form.hidden = false; el.done.hidden = true; el.err.hidden = true;
    opened = Date.now();
    if (ask) { topic = "question"; }
    if (el.ask) {
      askTouched = !!ask;
      el.ask.checked = topic === "question";
    }
    mark();
    dlg.showModal();
    if (ask) { el.text.focus(); }
  }
  function close() { if (dlg && dlg.open) { dlg.close(); } }
  function fail(text) { el.err.textContent = text; el.err.hidden = false; el.send.disabled = false; }
  function last() { try { return Number(localStorage.getItem("fbs-last") || 0); } catch (e) { return 0; } }
  function thanked(asked) {
    el.form.hidden = true; el.done.hidden = false;
    el.thanks.textContent = asked ? T.sentanswer : T.sent;
    el.to.hidden = !asked;
    el.text.value = ""; topic = ""; mark();
    if (asked) { window.dispatchEvent(new Event("dopeiptv-asked")); }
  }
  function send() {
    var text = el.text.value.trim();
    if (!topic || text.length < 3) { return; }
    // A robot: thanked, and nothing sent.
    if (el.trap.value || Date.now() - opened < 3000) { thanked(false); return; }
    if (Date.now() - last() < 60000) { fail(T.wait); return; }
    el.send.disabled = true; el.err.hidden = true;
    // An answer asked for: a new random code, kept here once the report is;
    // only its hash goes with it.
    var code = el.ask && el.ask.checked ? iptvAsks.code() : "";
    (code ? iptvAsks.hash(code) : Promise.resolve(""))
      .then(function (reply) {
        var body = { kind: "feedback", from: "site", version: "site", os: "Web", text: text,
                     topic: topic, area: where === "site" ? "website" : "", hp: el.trap.value };
        if (reply) { body.reply = reply; }
        return fetch("/feedback/report", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-Dopeiptv-Report": "1" },
          body: JSON.stringify(body) });
      })
      .then(function (r) {
        if (!r.ok) { fail(r.status === 429 ? T.wait : T.failed); return; }
        return r.json().catch(function () { return {}; }).then(function (got) {
          try { localStorage.setItem("fbs-last", String(Date.now())); } catch (e) { /* none kept */ }
          // The same words sent before are not kept again: no answer comes to this code.
          var asked = !!code && !got.duplicate;
          if (asked) { iptvAsks.add(code, text); }
          thanked(asked);
        });
      })
      .catch(function () { fail(T.failed); });
  }
  // Without this file these links, and Write a review, go to the contact
  // details; with it one opened in a new tab opens its dialog there.
  [["a[data-feedback]", "#feedback"], ["a[data-review]", "#review"]].forEach(function (kind) {
    [].forEach.call(document.querySelectorAll(kind[0]), function (a) { a.setAttribute("href", kind[1]); });
  });
  document.addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[data-feedback]") : null;
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) { return; }
    e.preventDefault();
    open(a.hasAttribute("data-ask"));
  });
  if (window.location.hash === "#feedback") { open(false); }
})();

/* Write a review, from the front page's "What people say": the stars, a few
 * words and a name if they like - to POST /reviews/send (donate/reviews.py),
 * marked as from the website, and on the page only once an admin has read
 * it. The line right above Send says what may be shown. Nothing about the
 * visitor goes with it, and the service scrubs the words as it does
 * feedback's. The stars are a group of five radio buttons: Tab to it, the
 * arrows (mirrored right to left), Home and End pick. The words are in
 * #review-i18n (render.jq reviews_section).
 *
 * A review carries a little work (reviewWork), so a robot pays for every
 * one it would send: the number that, with the stars, words and name as
 * they are sent, makes SHA-256("r1:" + the first 40 hex digits of
 * SHA-256(stars "\n" words "\n" name) + ":" + the number) begin with
 * WORK_BITS zero bits - about a quarter of a million tries, worked out a
 * slice at a time so the page stays as it is. donate/reviews.py checks it
 * (work_digest) and the app finds it the same way (core/review.py work).
 */
var reviewWork = (function () {
  "use strict";
  var WORK_BITS = 18, SLICE = 20000, MOST = 1 << 26;
  var K = new Int32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);
  var IV = new Int32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                           0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
  var W = new Int32Array(64);
  // One 64-byte block of *m* from *at* into the state *H*.
  function block(H, m, at) {
    var t, x, y;
    for (t = 0; t < 16; t++) {
      W[t] = (m[at + 4 * t] << 24) | (m[at + 4 * t + 1] << 16) | (m[at + 4 * t + 2] << 8) | m[at + 4 * t + 3];
    }
    for (t = 16; t < 64; t++) {
      x = W[t - 15]; y = W[t - 2];
      W[t] = (W[t - 16] + (((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3)) + W[t - 7] +
              (((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10))) | 0;
    }
    var a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7], t1, t2;
    for (t = 0; t < 64; t++) {
      t1 = (h + (((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7))) +
            ((e & f) ^ (~e & g)) + K[t] + W[t]) | 0;
      t2 = ((((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10))) +
            ((a & b) ^ (a & c) ^ (b & c))) | 0;
      h = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
    }
    H[0] = (H[0] + a) | 0; H[1] = (H[1] + b) | 0; H[2] = (H[2] + c) | 0; H[3] = (H[3] + d) | 0;
    H[4] = (H[4] + e) | 0; H[5] = (H[5] + f) | 0; H[6] = (H[6] + g) | 0; H[7] = (H[7] + h) | 0;
  }
  // SHA-256 of the bytes *m*, as eight words.
  function sha256(m) {
    var bits = m.length * 8, size = (m.length + 72) & ~63, p = new Uint8Array(size), H = new Int32Array(IV);
    p.set(m); p[m.length] = 0x80;
    p[size - 4] = (bits >>> 24) & 255; p[size - 3] = (bits >>> 16) & 255;
    p[size - 2] = (bits >>> 8) & 255; p[size - 1] = bits & 255;
    for (var at = 0; at < size; at += 64) { block(H, p, at); }
    return H;
  }
  function hex(H) {
    var out = "";
    for (var i = 0; i < 8; i++) { out += ("0000000" + (H[i] >>> 0).toString(16)).slice(-8); }
    return out;
  }
  // The number for this review (a Promise; rejected if none is found).
  return function (stars, text, name) {
    var enc = new TextEncoder();
    var prefix = enc.encode("r1:" + hex(sha256(enc.encode(stars + "\n" + text + "\n" + name))).slice(0, 40) + ":");
    var m = new Uint8Array(64), H = new Int32Array(8), shift = 32 - WORK_BITS;
    var n = Math.floor(Math.random() * 2147483648), last = n + MOST;
    return new Promise(function (done, fail) {
      (function slice() {
        for (var end = Math.min(n + SLICE, last); n < end; n++) {
          var s = String(n), len = prefix.length + s.length, i;
          m.fill(0); m.set(prefix);
          for (i = 0; i < s.length; i++) { m[prefix.length + i] = s.charCodeAt(i); }
          m[len] = 0x80; m[62] = (len * 8) >>> 8; m[63] = (len * 8) & 255;
          H.set(IV); block(H, m, 0);
          if ((H[0] >>> shift) === 0) { done(n); return; }
        }
        if (n >= last) { fail(new Error("no work found")); return; }
        setTimeout(slice, 0);
      })();
    });
  };
})();

(function () {
  "use strict";
  var words = document.getElementById("review-i18n");
  if (!words || !window.fetch || typeof HTMLDialogElement !== "function") { return; }
  var T = words.dataset, dlg = null, el = {}, unlockTimer = null, stars = 0, sending = false;
  var STAR = "M12 2.6l2.9 6 6.5.8-4.8 4.5 1.2 6.5L12 17.2l-5.8 3.2 1.2-6.5-4.8-4.5 6.5-.8z";
  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text) { n.textContent = text; }
    return n;
  }
  function starIcon() {
    var ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"),
        p = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    p.setAttribute("d", STAR);
    svg.append(p);
    return svg;
  }
  // *n* stars lit: the pick, or where the pointer is while it is over them.
  function paint(n) {
    el.stars.forEach(function (b, i) { b.classList.toggle("is-on", i < n); });
  }
  function pick(n, focus) {
    if (sending) { return; }
    stars = n;
    var question = T["q" + n] || T.words || T.ph;
    el.question.textContent = question;
    el.text.placeholder = n && T.words ? T.words : T.ph;
    el.text.setAttribute("aria-label", n && T.words ? question + " " + T.words : question);
    el.stars.forEach(function (b, i) {
      b.setAttribute("aria-checked", i + 1 === n ? "true" : "false");
      b.tabIndex = (n ? i + 1 === n : i === 0) ? 0 : -1;
    });
    paint(n);
    if (focus && n) { el.stars[n - 1].focus(); }
    updateSend();
  }
  function keys(e) {
    var rtl = window.getComputedStyle(el.row).direction === "rtl", k = e.key, n = null;
    if (k === "ArrowDown" || k === (rtl ? "ArrowLeft" : "ArrowRight")) { n = stars + 1; }
    else if (k === "ArrowUp" || k === (rtl ? "ArrowRight" : "ArrowLeft")) { n = stars - 1; }
    else if (k === "Home") { n = 1; }
    else if (k === "End") { n = 5; }
    if (n === null) { return; }
    e.preventDefault();
    pick(Math.max(1, Math.min(5, n)), true);
  }
  function topicGroup() {
    var group = mk("div", "rvd-topics");
    var title = mk("p", "fbs-label", T.topics), note = mk("p", "rvd-note", T.topicsPrivate);
    title.id = "rvd-topics"; note.id = "rvd-note";
    group.setAttribute("role", "group");
    group.setAttribute("aria-labelledby", title.id);
    group.setAttribute("aria-describedby", note.id);
    var row = mk("div", "fbs-chips");
    el.topics = [
      ["picture", T.topicPicture], ["stability", T.topicStability], ["design", T.topicDesign],
      ["server", T.topicServer], ["features", T.topicFeatures], ["usability", T.topicUsability]
    ].map(function (topic) {
      var b = mk("button", "dn-chip rvd-topic", topic[1]);
      b.type = "button";
      b.value = topic[0];
      b.setAttribute("aria-pressed", "false");
      b.addEventListener("click", function () {
        b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") === "true" ? "false" : "true");
      });
      row.append(b);
      return b;
    });
    group.append(title, row, note);
    return group;
  }
  function build() {
    dlg = mk("dialog", "dn rvd");
    dlg.setAttribute("aria-labelledby", "rvd-title");
    var head = mk("div", "dn-head"), ht = mk("div");
    var h = mk("h2", "", T.title); h.id = "rvd-title";
    ht.append(h);
    var x = mk("button", "dn-x", "×"); x.type = "button"; x.setAttribute("aria-label", T.close);
    x.addEventListener("click", close);
    head.append(ht, x);
    el.form = mk("div", "dn-step");
    var label = mk("p", "fbs-label", T.stars); label.id = "rvd-stars";
    el.row = mk("div", "rvd-stars");
    el.row.setAttribute("role", "radiogroup");
    el.row.setAttribute("aria-labelledby", "rvd-stars");
    el.stars = [];
    [1, 2, 3, 4, 5].forEach(function (n) {
      var b = mk("button", "rvd-star"); b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-label", T.of5.replace("%N%", String(n)));
      b.append(starIcon());
      b.addEventListener("click", function () { pick(n, false); });
      b.addEventListener("mouseenter", function () { paint(n); });
      el.stars.push(b);
      el.row.append(b);
    });
    el.row.addEventListener("mouseleave", function () { paint(stars); });
    el.row.addEventListener("keydown", keys);
    el.question = mk("label", "rvd-question");
    el.question.htmlFor = "rvd-text";
    el.question.setAttribute("aria-live", "polite");
    // Reserve the tallest translation at this width so changing the rating
    // leaves both the stars and the rest of the form where they were.
    var prompt = mk("div", "rvd-prompt");
    prompt.append(el.question);
    [T.words, T.q1, T.q2, T.q3, T.q4, T.q5].forEach(function (question) {
      prompt.append(mk("span", "", question));
    });
    var intro = mk("p", "rvd-intro", T.intro);
    el.text = mk("textarea", "dn-input fbs-text");
    Object.assign(el.text, { id: "rvd-text", rows: 4, maxLength: 1000 });
    var nameRow = mk("label", "dn-other rvd-name");
    el.name = mk("input", "dn-input");
    Object.assign(el.name, { type: "text", maxLength: 40, autocomplete: "off", spellcheck: false });
    nameRow.append(mk("span", "", T.name), el.name);
    // Left empty by people (out of sight and out of the tab order); a robot
    // filling in every field gives itself away.
    var trap = mk("label", "fbs-trap"); trap.setAttribute("aria-hidden", "true");
    el.trap = mk("input"); Object.assign(el.trap, { type: "text", name: "website", tabIndex: -1, autocomplete: "off" });
    trap.append(el.trap);
    el.err = mk("p", "dn-error"); el.err.hidden = true; el.err.setAttribute("role", "alert");
    el.send = mk("button", "btn primary fbs-send", T.send); el.send.type = "button";
    el.send.addEventListener("click", send);
    el.form.append(label, el.row, prompt, intro, el.text, topicGroup(), nameRow, trap,
                   el.err, mk("p", "rvd-consent", T.consent), el.send);
    el.done = mk("div", "dn-step fbs-done"); el.done.hidden = true;
    el.done.append(mk("p", "fbs-thanks", T.sent));
    var body = mk("div", "dn-body");
    body.append(el.form, el.done);
    dlg.append(head, body);
    dlg.addEventListener("cancel", function (e) { e.preventDefault(); close(); });
    dlg.addEventListener("click", function (e) { if (e.target === dlg) { close(); } });
    document.body.appendChild(dlg);
  }
  function open() {
    if (!dlg) { build(); }
    el.form.hidden = false; el.done.hidden = true; el.err.hidden = true;
    dlg.showModal();
    // Keep the three-second wait visible. Fast selections must never
    // clear the draft or show a thank-you without a submission.
    clearTimeout(unlockTimer);
    unlockTimer = setTimeout(function () { unlockTimer = null; updateSend(); }, 3000);
    pick(stars, false);
    el.stars[stars ? stars - 1 : 0].focus();
  }
  function close() {
    clearTimeout(unlockTimer);
    unlockTimer = null;
    dlg.close();
    updateSend();
  }
  function canSend() { return dlg.open && unlockTimer === null && !!stars && !sending; }
  function updateSend() { el.send.disabled = !canSend(); }
  function setSending(value) {
    sending = value;
    el.stars.concat(el.topics, el.text, el.name).forEach(function (control) { control.disabled = value; });
    updateSend();
  }
  function fail(text) { el.err.textContent = text; el.err.hidden = false; setSending(false); }
  function thanked() {
    setSending(false);
    el.form.hidden = true; el.done.hidden = false;
    el.topics.forEach(function (b) { b.setAttribute("aria-pressed", "false"); });
    el.text.value = ""; el.name.value = ""; pick(0, false);
  }
  function send() {
    if (!canSend()) { return; }
    // A robot: thanked, and nothing sent.
    if (el.trap.value) { thanked(); return; }
    setSending(true); el.err.hidden = true;
    var said = { stars: stars, text: el.text.value.trim(), name: el.name.value.trim(),
                 lang: document.documentElement.lang || "en", from: "site", version: "site",
                 os: "Web", consent: true, hp: el.trap.value };
    var topics = el.topics.filter(function (b) {
      return b.getAttribute("aria-pressed") === "true";
    }).map(function (b) { return b.value; });
    if (topics.length) { said.topics = topics; }
    reviewWork(said.stars, said.text, said.name)
      .then(function (work) {
        said.work = work;
        return fetch("/reviews/send", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(said) });
      })
      .then(function (r) {
        if (r.ok) { thanked(); return; }
        fail(r.status === 429 ? T.busy : T.failed);
      })
      .catch(function () { fail(T.failed); });
  }
  document.addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[data-review]") : null;
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) { return; }
    e.preventDefault();
    open();
  });
  if (window.location.hash === "#review") { open(); }
})();

/* The legal pages' tabs: the bar's frosted look once the page is scrolled
   (style.css keeps them in view under the site's bar), and on a phone the
   page you are on brought into the middle of their row. */
(function () {
  "use strict";
  var bar = document.querySelector(".legal-tabbar");
  if (!bar) { return; }
  // A phone's row that scrolls sideways: the page you are on in its middle.
  var tabs = bar.querySelector(".legal-tabs"), cur = tabs && tabs.querySelector('[aria-current="page"]');
  if (cur && tabs.scrollWidth > tabs.clientWidth + 1) {
    var t = tabs.getBoundingClientRect(), c = cur.getBoundingClientRect();
    tabs.scrollLeft += (c.left + c.width / 2) - (t.left + t.width / 2);
  }
  var stuck = false, queued = false;
  function look() {
    queued = false;
    var now = window.scrollY > 2;
    if (now !== stuck) { stuck = now; bar.classList.toggle("is-stuck", now); }
  }
  window.addEventListener("scroll", function () {
    if (!queued) { queued = true; window.requestAnimationFrame(look); }
  }, {passive: true});
  look();
})();

/* The footer's groups (render.jq, site_footer): open in the page, for a
   browser without this file; on a computer they stay open, their names
   only names (not a Tab stop, a click nothing); on a phone folded, a tap on
   a name opening its group. Back to open on a wider window. */
(function () {
  "use strict";
  var groups = document.querySelectorAll("footer details.foot-col");
  if (!groups.length || !window.matchMedia) { return; }
  var phone = window.matchMedia("(max-width: 720px)");
  function fit() {
    for (var i = 0; i < groups.length; i++) {
      groups[i].open = !phone.matches;
      var name = groups[i].querySelector("summary");
      if (name) { name.tabIndex = phone.matches ? 0 : -1; }
    }
  }
  for (var i = 0; i < groups.length; i++) {
    var name = groups[i].querySelector("summary");
    if (name) {
      name.addEventListener("click", function (e) { if (!phone.matches) { e.preventDefault(); } });
    }
  }
  fit();
  if (phone.addEventListener) { phone.addEventListener("change", fit); } else { phone.addListener(fit); }
})();

/* The Apple app's pictures (/apple/, render.jq apple_gallery): a click
   opens the picture as large as the window lets it, over the page, in the
   theme it is shown in - the next and the one before it with the buttons,
   the arrow keys or a swipe; Escape, the close button or a click beside it
   closes. Without this file, or a browser without <dialog>, or with a
   modifier key, the link opens the file itself. */
(function () {
  "use strict";
  var gallery = document.querySelector(".ap-gallery");
  var links = gallery ? gallery.querySelectorAll("a.ap-shot[href]") : [];
  if (!links.length || typeof HTMLDialogElement !== "function") { return; }
  var svg = function (d) {
    return '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="' + d + '"/></svg>';
  };
  var dlg = document.createElement("dialog");
  dlg.className = "ap-view";
  var fig = document.createElement("figure");
  fig.className = "ap-view-fig";
  var img = document.createElement("img");
  img.decoding = "async";
  fig.appendChild(img);
  function button(cls, label, d) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.setAttribute("aria-label", label);
    b.title = label;
    b.innerHTML = svg(d);
    return b;
  }
  var close = button("ap-view-x", gallery.getAttribute("data-close") || "Close", "M6 6l12 12M18 6 6 18");
  var prev = button("ap-view-prev", gallery.getAttribute("data-prev") || "Previous", "M15 5l-7 7 7 7");
  var next = button("ap-view-next", gallery.getAttribute("data-next") || "Next", "M9 5l7 7-7 7");
  dlg.appendChild(fig);
  dlg.appendChild(prev);
  dlg.appendChild(next);
  dlg.appendChild(close);
  document.body.appendChild(dlg);
  var row = null, at = 0;
  function shots() { return row ? row.querySelectorAll("a.ap-shot[href]") : []; }
  function show(i) {
    var list = shots();
    if (!list.length) { return; }
    at = (i + list.length) % list.length;
    var pic = list[at].querySelector("img");
    // The picture as the page shows it: the dark one in dark mode.
    img.src = (pic && (pic.currentSrc || pic.src)) || list[at].href;
    img.alt = pic ? pic.alt : "";
    dlg.setAttribute("aria-label", img.alt);
    prev.hidden = next.hidden = list.length < 2;
  }
  for (var i = 0; i < links.length; i++) {
    links[i].addEventListener("click", function (e) {
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) { return; }
      e.preventDefault();
      row = this.closest(".ap-row");
      var list = shots();
      for (var j = 0; j < list.length; j++) { if (list[j] === this) { at = j; } }
      show(at);
      dlg.showModal();
      close.focus();
    });
  }
  var rtl = document.documentElement.dir === "rtl";
  prev.addEventListener("click", function () { show(at - 1); });
  next.addEventListener("click", function () { show(at + 1); });
  close.addEventListener("click", function () { dlg.close(); });
  dlg.addEventListener("click", function (e) { if (e.target === dlg || e.target === fig) { dlg.close(); } });
  dlg.addEventListener("keydown", function (e) {
    if (e.key === "ArrowRight") { show(at + (rtl ? -1 : 1)); e.preventDefault(); }
    else if (e.key === "ArrowLeft") { show(at + (rtl ? 1 : -1)); e.preventDefault(); }
  });
  var x0 = null;
  dlg.addEventListener("touchstart", function (e) {
    x0 = e.touches.length === 1 ? e.touches[0].clientX : null;
  }, {passive: true});
  dlg.addEventListener("touchend", function (e) {
    if (x0 === null || !e.changedTouches.length) { return; }
    var dx = e.changedTouches[0].clientX - x0;
    x0 = null;
    if (Math.abs(dx) > 50) { show(at + ((dx < 0) !== rtl ? 1 : -1)); }
  }, {passive: true});
  dlg.addEventListener("close", function () {
    var list = shots();
    if (list[at]) { list[at].focus(); }
    img.removeAttribute("src");
  });
})();

/* The Apple app's pictures with a mouse (/apple/): a device's row that does
   not fit gets a button at either end that steps one picture on - the
   stylesheet shows them only where the pointer is a mouse, and not at the
   row's start or end; a soft fade says where there is more. A finger swipes
   the row as before, and Tab brings each picture into view. */
(function () {
  "use strict";
  var gallery = document.querySelector(".ap-gallery");
  var rows = gallery ? gallery.querySelectorAll(".ap-row") : [];
  if (!rows.length) { return; }
  var rtl = document.documentElement.dir === "rtl";
  var calm = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  function setUp(row, n) {
    var wrap = document.createElement("div");
    wrap.className = "ap-rowwrap";
    row.parentNode.insertBefore(wrap, row);
    wrap.appendChild(row);
    if (!row.id) { row.id = "ap-row-" + n; }
    function size() {
      var li = row.querySelector("li");
      if (!li) { return row.clientWidth * 0.8; }
      var gap = parseFloat(window.getComputedStyle(row).columnGap) || 16;
      return li.getBoundingClientRect().width + gap;
    }
    function step(dir) {
      // dir 1: the next picture in the reading direction.
      row.scrollBy({left: size() * dir * (rtl ? -1 : 1),
                    behavior: calm && calm.matches ? "auto" : "smooth"});
    }
    function button(cls, label, d, dir) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "ap-step " + cls;
      b.setAttribute("aria-label", label);
      b.setAttribute("aria-controls", row.id);
      b.title = label;
      b.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="' + d + '"/></svg>';
      b.addEventListener("click", function () { step(dir); });
      wrap.appendChild(b);
      return b;
    }
    var prev = button("ap-step-prev", gallery.getAttribute("data-prev") || "Previous", "M15 5l-7 7 7 7", -1);
    var next = button("ap-step-next", gallery.getAttribute("data-next") || "Next", "M9 5l7 7-7 7", 1);
    function update() {
      var max = row.scrollWidth - row.clientWidth;
      var over = max > 2;
      // In a right-to-left page scrollLeft runs from 0 to minus the rest.
      var at = Math.abs(row.scrollLeft);
      var start = !over || at <= 2;
      var end = !over || at >= max - 2;
      wrap.classList.toggle("ap-over", over);
      wrap.classList.toggle("ap-at-start", start);
      wrap.classList.toggle("ap-at-end", end);
      prev.disabled = start;
      next.disabled = end;
    }
    row.addEventListener("scroll", update, {passive: true});
    if (typeof ResizeObserver === "function") { new ResizeObserver(update).observe(row); }
    else { window.addEventListener("resize", update); }
    update();
  }
  for (var i = 0; i < rows.length; i++) { setUp(rows[i], i); }
})();
