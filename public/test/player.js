/* /player/: what moves on it, and what its buttons show. Nothing is fetched,
   kept or sent. The page is whole without this file. */
(function () {
  "use strict";
  var root = document.querySelector(".pv");
  if (!root) { return; }
  root.classList.add("pv-js");
  function all(q, el) { return [].slice.call((el || root).querySelectorAll(q)); }
  // Runs once *el* is seen, and says when it is out of sight.
  function seen(el, fn, share) {
    if (!("IntersectionObserver" in window)) { fn(true); return; }
    new IntersectionObserver(function (es) { fn(es[es.length - 1].isIntersecting); },
      {threshold: share || 0.35}).observe(el);
  }

  /* -- tiles that come in as they are seen --------------------------------- */
  all(".pv-tile, .pv-field, .bg").forEach(function (el) {
    seen(el, function (on) { if (on) { el.classList.add("is-in"); } }, 0.3);
  });

  /* -- computer or Apple --------------------------------------------------- */
  all("#pv-how .pv-seg button").forEach(function (b, _i, bs) {
    b.addEventListener("click", function () {
      root.setAttribute("data-dev", b.getAttribute("data-dev"));
      bs.forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
    });
  });

  /* -- what it plays, a device at a time ------------------------------------ */
  (function () {
    var box = document.getElementById("pv-plays"), bs = all("button[data-for]", box);
    bs.forEach(function (b) {
      b.addEventListener("click", function () {
        var on = b.getAttribute("data-for");
        box.setAttribute("data-for", on);
        bs.forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        all(".pk-top b", box).forEach(function (n) { n.textContent = n.getAttribute("data-" + on); });
      });
    });
  })();

  /* -- beside FFmpeg: which computer, how many cores ------------------------ */
  (function () {
    var box = document.getElementById("pv-cmp"), bs = all("button[data-set]", box);
    bs.forEach(function (b) {
      b.addEventListener("click", function () {
        var what = b.getAttribute("data-set");
        box.setAttribute("data-" + what, b.getAttribute("data-to"));
        bs.forEach(function (x) { if (x.getAttribute("data-set") === what) { x.setAttribute("aria-pressed", String(x === b)); } });
        show();
      });
    });
    function show() {
      all(".pv-cg", box).forEach(function (g) {
        g.hidden = g.getAttribute("data-on") !== box.getAttribute("data-on") || g.getAttribute("data-view") !== box.getAttribute("data-view");
      });
    }
    show();
  })();

  /* -- the tests, a colour at a time --------------------------------------- */
  (function () {
    var field = root.querySelector(".pv-field"), bs = all(".pv-legend button");
    bs.forEach(function (b) {
      b.addEventListener("click", function () {
        var on = b.getAttribute("aria-pressed") !== "true";
        bs.forEach(function (x) { x.setAttribute("aria-pressed", String(on && x === b)); });
        field.setAttribute("data-g", on ? b.getAttribute("data-g") : "");
      });
    });
  })();
})();
