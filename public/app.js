/* dopeIPTV site - detect the visitor's OS and tailor the hero download button.
   Pure progressive enhancement: the page is fully usable with JS disabled. */
(function () {
  "use strict";
  var ua = navigator.userAgent || "";
  var os = "";
  // A phone or tablet: the app is not for it (an iPhone says "like Mac OS X",
  // Android says "Linux", an iPad says Macintosh outright). No system is
  // claimed, the downloads fold away, and the visitor can send the link on.
  var phone = /iPhone|iPad|iPod|Android|Mobile/i.test(ua) ||
              (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  if (phone) { phonePage(); return; }
  // A card's other formats open as a panel over the page side by side
  // (style.css .dlx-more): a click elsewhere or Escape closes it, as the
  // header's menus close. One open at a time.
  var wide = window.matchMedia && window.matchMedia("(min-width: 861px)");
  var mores = document.querySelectorAll(".dlx-more");
  var shut = function (except) {
    [].forEach.call(mores, function (d) { if (d !== except && d.open) { d.open = false; } });
  };
  [].forEach.call(mores, function (d) {
    d.addEventListener("toggle", function () { if (d.open && wide && wide.matches) { shut(d); } });
  });
  document.addEventListener("click", function (e) {
    if (!wide || !wide.matches) { return; }
    var inside = e.target.closest && e.target.closest(".dlx-more");
    shut(inside);
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || !wide || !wide.matches) { return; }
    var open = document.querySelector(".dlx-more[open]");
    if (open) { open.open = false; open.querySelector("summary").focus(); }
  });
  if (/Mac/i.test(ua)) { os = "macOS"; }
  else if (/Windows/i.test(ua)) { os = "Windows"; }
  else if (/Linux|X11|CrOS/i.test(ua)) { os = "Linux"; }
  // The download as the Mellan design has it: the systems in a row over
  // one card - the visitor's own, else the first (Linux) - and a click on
  // another system shows its card in its place. Without script, and on a
  // phone, every card shows as before.
  var sec = document.getElementById("download");
  var tabs = document.querySelectorAll(".dlx-os");
  if (sec && tabs.length) {
    var show = function (id, scroll) {
      var card = document.getElementById("dl-" + id);
      if (!card) { return; }
      [].forEach.call(document.querySelectorAll(".dlx-card.is-shown"), function (c) { c.classList.remove("is-shown"); });
      card.classList.add("is-shown");
      [].forEach.call(tabs, function (t) {
        if (t.getAttribute("data-os") === id) { t.setAttribute("aria-current", "true"); }
        else { t.removeAttribute("aria-current"); }
      });
      if (scroll && card.getBoundingClientRect().bottom > window.innerHeight) {
        card.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    };
    sec.classList.add("dl-tabbed");
    var asked = /^#dl-([a-z]+)$/.exec(window.location.hash || "");
    show(asked && document.getElementById("dl-" + asked[1]) ? asked[1] :
         (os && document.getElementById("dl-" + os.toLowerCase()) ? os.toLowerCase() : tabs[0].getAttribute("data-os")), false);
    [].forEach.call(tabs, function (t) {
      t.addEventListener("click", function (e) {
        e.preventDefault();
        show(t.getAttribute("data-os"), true);
      });
    });
  }
  if (!os) { return; }   // unknown system: the server-rendered text stands
  // All three systems stay named - a Mac visitor should see at a glance that
  // it is theirs too, not only that a Linux app exists - with theirs marked.
  var mine = document.querySelector('#osLabel [data-os="' + os.toLowerCase() + '"]');
  if (mine) { mine.classList.add("is-mine"); }
  // The headline names the visitor's own system: "for Linux" alone read as
  // "not for me" on a Mac. Phones, unknown systems and search engines keep
  // the page's own, which names all three - and only beside a headline that
  // names one does the line under the buttons list the three (.os-known).
  var h1 = document.getElementById("heroH1");
  var own = h1 && h1.getAttribute("data-" + os.toLowerCase());
  if (own) {
    h1.innerHTML = own;
    document.documentElement.classList.add("os-known");
  }
  // The tab says the same as the headline. Search engines read the page's
  // own title, which names all three systems.
  var tt = document.querySelector("title");
  var ownTitle = tt && tt.getAttribute("data-" + os.toLowerCase());
  if (ownTitle) { document.title = ownTitle; }
  // The label comes translated from the page ("Download for %s"); this
  // file used to carry its own English and overwrite every language with it.
  var btn = document.getElementById("heroDownload");
  var fmt = btn && btn.getAttribute("data-os-label");
  if (fmt) { btn.textContent = fmt.replace("%s", os); }
  // This system's download card stands out (without script: three equal).
  var card = document.querySelector('.dlx-card[data-os="' + os.toLowerCase() + '"]');
  var box = card && card.closest(".dlx");
  if (box) {
    card.classList.add("is-mine");
    box.classList.add("has-mine");
  }

  function phonePage() {
    document.documentElement.classList.add("is-phone");
    // A phone or tablet: dopeIPTV's apps come first, before the computer
    // app it cannot run, its own system's app on top. Moved in the page
    // itself, so a screen reader and the keyboard meet them first too;
    // search engines keep the page's own order.
    var ios = /iPhone|iPad|iPod|Macintosh/.test(ua);
    var apps = document.getElementById("apps");
    var hero = document.querySelector("main > .hero");
    if ((ios || /Android/.test(ua)) && apps && hero && apps.parentNode === hero.parentNode) {
      hero.parentNode.insertBefore(apps, hero);
      var row = document.getElementById("android");
      if (!ios && row) { row.parentNode.insertBefore(row, row.parentNode.firstChild); }
    }
    var share = document.getElementById("dlShare");
    var show = document.getElementById("dlShow");
    var sec = document.getElementById("download");
    if (show && sec) {
      show.hidden = false;
      show.addEventListener("click", function () {
        var open = sec.classList.toggle("dl-open");
        show.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }
    // Opened, each system is a row that folds out: on a phone the downloads
    // are for a look, and three full cards were a long way down.
    [].forEach.call(document.querySelectorAll(".dlx-card > h3"), function (h) {
      var card = h.parentNode;
      h.setAttribute("role", "button");
      h.tabIndex = 0;
      h.setAttribute("aria-expanded", "false");
      var flip = function () {
        var open = card.classList.toggle("is-open");
        h.setAttribute("aria-expanded", open ? "true" : "false");
      };
      h.addEventListener("click", flip);
      h.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); flip(); }
      });
    });
    if (!share) { return; }
    var url = window.location.origin + "/";
    var label = share.textContent;
    var send = null;
    if (navigator.share) {
      send = function (b) {
        navigator.share({ title: "dopeIPTV", url: url }).catch(function () { /* closed */ });
      };
    } else if (navigator.clipboard && window.isSecureContext) {
      send = function (b) {
        navigator.clipboard.writeText(url).then(function () {
          var was = b.textContent;
          b.textContent = share.getAttribute("data-copied") || label;
          setTimeout(function () { b.textContent = was; }, 2200);
        }, function () { /* no permission: nothing to say */ });
      };
    }
    if (!send) { return; }
    share.hidden = false;
    share.addEventListener("click", function () { send(share); });
  }
})();

/* The front page's pictures of the app: the view picked opens large on a
   click (or Enter on it), and the other views are fetched once the visitor reaches for the
   tabs, so a tab shows its picture at once. Built with DOM APIs (no inline
   handlers) so it stays inside a strict same-origin CSP. */
(function () {
  "use strict";
  var views = document.querySelector(".views");
  var frame = views && views.querySelector(".views-frame");
  if (!frame) { return; }

  function fetchAll() {
    [].forEach.call(frame.querySelectorAll("img.hv[loading=lazy]"), function (im) {
      im.loading = "eager";
    });
  }
  views.addEventListener("pointerover", fetchAll, { once: true });
  views.addEventListener("focusin", fetchAll, { once: true });

  var overlay = document.createElement("div");
  overlay.className = "lb-overlay";
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-modal", "true");
  overlay.setAttribute("aria-hidden", "true");

  var big = document.createElement("img");
  big.alt = "";
  var close = document.createElement("button");
  close.className = "lb-close";
  close.type = "button";
  close.setAttribute("aria-label", views.getAttribute("data-close") || "Close");
  close.textContent = "\u00d7";
  overlay.appendChild(big);
  overlay.appendChild(close);
  document.body.appendChild(overlay);

  function shown() {
    var pics = frame.querySelectorAll("img.hv");
    for (var i = 0; i < pics.length; i++) {
      if (pics[i].offsetParent) { return pics[i]; }
    }
    return null;
  }
  var from = null;
  function open(im) {
    if (!im) { return; }
    from = document.activeElement;
    // The full-size picture, not the small copy a phone was given.
    big.src = im.getAttribute("src") || im.currentSrc;
    big.alt = im.alt || "";
    overlay.setAttribute("aria-label", big.alt);
    overlay.setAttribute("aria-hidden", "false");
    overlay.classList.add("open");
    close.focus();
  }
  function hide() {
    overlay.classList.remove("open");
    overlay.setAttribute("aria-hidden", "true");
    if (from && from !== document.body) { from.focus({ preventScroll: true }); }
  }
  // The picture is a button of its own, named by what it shows.
  function named() {
    var im = shown();
    if (im) { frame.setAttribute("aria-label", im.alt); }
  }

  frame.classList.add("zoomable");
  frame.tabIndex = 0;
  frame.setAttribute("role", "button");
  frame.setAttribute("aria-haspopup", "dialog");
  named();
  views.addEventListener("change", named);
  frame.addEventListener("click", function () { open(shown()); });
  frame.addEventListener("keydown", function (e) {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(shown()); }
  });
  overlay.addEventListener("click", hide);   // backdrop, image, or the × button
  document.addEventListener("keydown", function (e) {
    if (!overlay.classList.contains("open")) { return; }
    if (e.key === "Escape") { hide(); }
    // Its close button is all there is to reach in it.
    if (e.key === "Tab") { e.preventDefault(); close.focus(); }
  });
})();

/* The header's disclosures (language picker, narrow-window menu) close
   themselves from nav.js, which every page loads - this one does not. */

/* Motion, Apple-style: rise into view. For reduced motion the same, calm:
   sections fade in without rising (style.css). */
(function () {
  "use strict";
  if (!window.matchMedia) { return; }

  // On a phone the page is simply there: nothing rises into view.
  var phone = window.matchMedia("(max-width: 720px)").matches;
  // Nor on Chromium: the rising cost it frames on a scroll (nav.js, .cr).
  var chromium = document.documentElement.classList.contains("cr");
  if ("IntersectionObserver" in window && !phone && !chromium) {
    var sel = ".sec-head, .srv-stage, .srv-list, .split, .tile, .works, .shot, .dlx-card, .dl-phone, .supband";
    var fold = window.innerHeight * 0.92;
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (!en.isIntersecting) { return; }
        var el = en.target;
        io.unobserve(el);
        el.classList.add("in");
        // Done rising: hand the element back to its own transitions.
        setTimeout(function () { el.classList.remove("rv", "in"); el.style.removeProperty("--d"); }, 1400);
      });
    }, { rootMargin: "0px 0px -8% 0px" });
    var seen = new Map();
    [].forEach.call(document.querySelectorAll(sel), function (el) {
      if (el.getBoundingClientRect().top < fold) { return; }
      // Siblings rise one after another, a beat apart.
      var n = seen.get(el.parentNode) || 0;
      seen.set(el.parentNode, n + 1);
      el.style.setProperty("--d", Math.min(n % 6, 5) * 0.07 + "s");
      el.classList.add("rv");
      io.observe(el);
    });
  }
})();

/* A dialog over the page for what most visitors never open, a click away
   for whoever wants it:
   - "How to install" on a download card: the help page's answer for that
     system (rendered into a <template> beside the cards from the help's own
     text, so it is kept in one place), "More help" at the foot going on to
     the help page. Whoever clicks it is in the middle of a download, and a
     page of its own broke that off.
   - "What's new" beside the version: the release notes, which used to be a
     section of the page, with the full release on GitHub at the foot.
   Without script or <dialog>, or with a modifier key, each link goes where
   its address says. */
(function () {
  "use strict";
  if (typeof HTMLDialogElement !== "function") { return; }
  var dlg = null, title = null, body = null, more = null, x = null;

  function build() {
    dlg = document.createElement("dialog");
    dlg.className = "howdlg";
    dlg.setAttribute("aria-labelledby", "how-title");
    var head = document.createElement("div");
    head.className = "howdlg-head";
    title = document.createElement("h2");
    title.id = "how-title";
    x = document.createElement("button");
    x.type = "button"; x.className = "dn-x"; x.textContent = "×";
    x.addEventListener("click", function () { dlg.close(); });
    head.append(title, x);
    body = document.createElement("div");
    var foot = document.createElement("p");
    foot.className = "howdlg-foot";
    more = document.createElement("a");
    foot.append(more);
    dlg.append(head, body, foot);
    // A click beside it (on the backdrop) closes it, as Esc does.
    dlg.addEventListener("click", function (e) { if (e.target === dlg) { dlg.close(); } });
    document.body.append(dlg);
  }

  function open(tpl, kind, href, label, close) {
    if (!dlg) { build(); }
    title.textContent = tpl.getAttribute("data-title") || "";
    x.setAttribute("aria-label", close || "Close");
    body.className = "howdlg-body " + kind;
    body.replaceChildren(tpl.content.cloneNode(true));
    if (kind === "help-a" && typeof window.iptvCopyButtons === "function") {
      window.iptvCopyButtons(body);
    }
    more.href = href;
    more.textContent = label || "";
    if (/^https?:/.test(href) && href.indexOf(location.origin) !== 0) {
      more.rel = "nofollow";
    } else { more.removeAttribute("rel"); }
    dlg.showModal();
    body.scrollTop = 0;
  }

  document.addEventListener("click", function (e) {
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) { return; }
    var a = e.target.closest && e.target.closest("a.dlx-how[data-how], a[data-wn]");
    if (!a) { return; }
    var tpl, box;
    if (a.hasAttribute("data-wn")) {
      tpl = document.getElementById("wn-notes");
      if (!tpl || !tpl.content) { return; }
      e.preventDefault();
      open(tpl, "notes", a.href, tpl.getAttribute("data-more"), tpl.getAttribute("data-close"));
      return;
    }
    tpl = document.getElementById("how-" + a.getAttribute("data-how"));
    box = a.closest(".dlx");
    if (!tpl || !tpl.content || !box) { return; }
    e.preventDefault();
    open(tpl, "help-a", a.href, box.getAttribute("data-how-more"), box.getAttribute("data-close"));
  });
})();
