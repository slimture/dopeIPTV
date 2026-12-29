/* The Apple app's pages and the Android app's: whether their visitor keeps
 * to them. What follows says it of the Apple app; the Android app's page and
 * its privacy policy (/android/, /android/privacy/) are the same, with
 * Google Play (and the app itself, android-app://) in place of Apple's sites.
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
  var android = /^\/android(?:\/|$)/.test(new URL(location.href).pathname);
  var part = android ? /^\/android(?:\/|$)/ : /^\/apple(?:\/|$)/;
  var kept = /[?&]app=1(?:&|$)/.test(location.search);
  if (!kept) {
    var from = "", app = false;
    try {
      var sent = new URL(document.referrer);
      from = sent.hostname.toLowerCase();
      app = sent.protocol === "android-app:";
    } catch (e) { from = ""; }
    kept = !from || (android
      // Google's search has an app too: a search, as on the web.
      ? from === "play.google.com" || (app && from !== "com.google.android.googlequicksearchbox")
      : from === "apple.com" || /\.apple\.com$/.test(from));
  }
  var root = document.documentElement;
  if (!kept) { root.className += (root.className ? " " : "") + "ap-full"; }

  function own(a) {
    var raw = a.getAttribute("href") || "";
    // The page's own places (#top) stay where they are.
    if (!raw || raw.charAt(0) === "#" || a.target === "_blank") { return false; }
    try {
      var u = new URL(a.href, location.href);
      return u.origin === location.origin && part.test(u.pathname);
    } catch (e) { return false; }
  }
  document.addEventListener("DOMContentLoaded", function () {
    var links = document.querySelectorAll("a[href]");
    for (var i = 0; i < links.length; i++) {
      var a = links[i];
      var site = a.getAttribute("data-site-href");
      if (!kept) {
        if (site) { a.setAttribute("href", site); }
      } else if (own(a) && !/[?&]app=1(?:&|$)/.test(a.search)) {
        var u = new URL(a.href, location.href);
        u.search = u.search ? u.search + "&" + MARK : "?" + MARK;
        a.setAttribute("href", u.pathname + u.search + u.hash);
      }
    }
  });
})();
