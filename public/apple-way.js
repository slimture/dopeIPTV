/* The Apple app's pages: whether their visitor keeps to them.
 *
 * The app opens its privacy policy and the FFmpeg source page in Safari
 * (no page sends them; App Review and the App Store's links neither), and
 * from there the header and the footer lead only to the Apple part. Who
 * came from the rest of dopeiptv.org - or from a search, another site -
 * gets the whole site's header and footer instead: both are in the page
 * (render.jq nav, site_footer: .ap-mine and .ap-site), and the class put on
 * <html> here, before the body is drawn, says which shows (style.css).
 *
 * Kept to the Apple part: no page sent them here, or Apple's own sites
 * did, or the address says ?app=1 - which the links of a page kept to the
 * Apple part get, so that it stays that way from page to page. Nothing is
 * stored in the browser and nothing is sent: the address and the page that
 * linked here say it all. Without this script, the Apple part alone (the
 * page as rendered). An EXTERNAL file for the site's CSP, loaded in <head>
 * without defer so that nothing changes on screen.
 */
(function () {
  "use strict";
  var MARK = "app=1";
  var kept = /[?&]app=1(?:&|$)/.test(location.search);
  if (!kept) {
    var from = "";
    try { from = new URL(document.referrer).hostname.toLowerCase(); } catch (e) { from = ""; }
    kept = !from || from === "apple.com" || /\.apple\.com$/.test(from);
  }
  var root = document.documentElement;
  if (!kept) { root.className += (root.className ? " " : "") + "ap-full"; }

  function apple(a) {
    var raw = a.getAttribute("href") || "";
    // The page's own places (#top) stay where they are.
    if (!raw || raw.charAt(0) === "#" || a.target === "_blank") { return false; }
    try {
      var u = new URL(a.href, location.href);
      return u.origin === location.origin && /^\/apple(?:\/|$)/.test(u.pathname);
    } catch (e) { return false; }
  }
  document.addEventListener("DOMContentLoaded", function () {
    var links = document.querySelectorAll("a[href]");
    for (var i = 0; i < links.length; i++) {
      var a = links[i];
      var site = a.getAttribute("data-site-href");
      if (!kept) {
        if (site) { a.setAttribute("href", site); }
      } else if (apple(a) && !/[?&]app=1(?:&|$)/.test(a.search)) {
        var u = new URL(a.href, location.href);
        u.search = u.search ? u.search + "&" + MARK : "?" + MARK;
        a.setAttribute("href", u.pathname + u.search + u.hash);
      }
    }
  });
})();
